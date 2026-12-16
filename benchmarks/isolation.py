"""Linux-only restriction for a dedicated, single-threaded offline evaluation worker.

Install after importing trusted code and before reading the first task. This is
irreversible. The parent supplies only approved input through stdin. Never load
labels, paths to labels or credentials into the child before installing the filter.
"""
import ctypes
import errno
import hashlib
import json
import os
import stat
import struct
import sys


def _check_process():
    if sys.platform != "linux" or len(os.listdir("/proc/self/task")) != 1:
        raise RuntimeError("requires a single-threaded Linux worker")
    for entry in os.listdir("/proc/self/fd"):
        fd = int(entry)
        try:
            mode = os.fstat(fd).st_mode
        except OSError as error:
            # listdir closes its own temporary directory descriptor on return.
            if error.errno == errno.EBADF and fd > 2:
                continue
            raise
        if fd > 2 or not stat.S_ISFIFO(mode):
            raise RuntimeError("unexpected descriptor, require only three pipes")
    for fd in range(3):
        os.fstat(fd)


def seal_worker():
    """Allow memory and stream operations. Abort on any unsupported restriction."""
    lib = ctypes.CDLL("libseccomp.so.2")
    lib.seccomp_init.restype = ctypes.c_void_p
    lib.seccomp_syscall_resolve_name.argtypes = [ctypes.c_char_p]
    lib.seccomp_rule_add.argtypes = [ctypes.c_void_p, ctypes.c_uint32, ctypes.c_int, ctypes.c_uint]
    lib.seccomp_load.argtypes = [ctypes.c_void_p]
    lib.seccomp_release.argtypes = [ctypes.c_void_p]
    lib.seccomp_release.restype = None
    _check_process()
    allow = 0x7FFF0000  # SCMP_ACT_ALLOW
    deny = 0x00050000 | errno.EACCES  # SCMP_ACT_ERRNO(EACCES)
    ctx = lib.seccomp_init(deny)
    if not ctx:
        raise RuntimeError("seccomp_init failed")
    names = (
        "read write close fstat lseek pread64 fcntl mmap mprotect munmap "
        "brk madvise mremap futex getpid gettid rt_sigaction rt_sigprocmask rt_sigreturn "
        "clock_gettime gettimeofday time getrandom getrusage sched_yield exit exit_group"
    )
    try:
        for name in names.split():
            nr = lib.seccomp_syscall_resolve_name(name.encode())
            if nr < 0 or lib.seccomp_rule_add(ctx, allow, nr, 0):
                raise RuntimeError(f"cannot install worker rule for {name}")
        rc = lib.seccomp_load(ctx)
        if rc:
            raise RuntimeError(f"seccomp_load failed ({rc})")
    finally:
        lib.seccomp_release(ctx)


def _packet(stream, limit, *, allow_eof=False):
    prefix = stream.read(8)
    if not prefix and allow_eof:
        return None
    if len(prefix) != 8:
        raise ValueError("missing or incomplete frame length")
    size, = struct.unpack("<Q", prefix)
    if not 0 < size <= limit:
        raise ValueError("invalid frame length")
    data = stream.read(size)
    if len(data) != size:
        raise ValueError("incomplete input")
    return data


def serve_documents(process):
    """Seal before input. Each callback parses, indexes and ranks one raw document."""
    seal_worker()
    print("SEALED", flush=True)
    stream = sys.stdin.buffer
    while (raw := _packet(stream, 1024 * 1024, allow_eof=True)) is not None:
        header = json.loads(raw)
        body = _packet(stream, 128 * 1024 * 1024)
        if not isinstance(header, dict) or hashlib.sha256(body).hexdigest() != header.get("sha256"):
            raise ValueError("document digest mismatch")
        result = process(header, body)
        print(json.dumps(result, sort_keys=True, allow_nan=False), flush=True)
