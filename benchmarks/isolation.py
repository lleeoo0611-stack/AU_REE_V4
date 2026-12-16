"""Linux-only restriction for a dedicated, single-threaded offline ranking worker.

Install after importing trusted code and before reading the first task. This is
irreversible. The parent supplies only approved input through stdin. Never load
labels, paths to labels or credentials into the child before installing the filter.
"""
import ctypes
import errno
import os
import stat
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
