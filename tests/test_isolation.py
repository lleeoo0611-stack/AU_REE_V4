import subprocess
import sys
from pathlib import Path
import tempfile
import unittest


@unittest.skipUnless(sys.platform == "linux", "Linux seccomp required for isolated ranking")
class Isolation(unittest.TestCase):
    def test_worker_can_use_pipes_but_not_files_or_network(self):
        code = """
from benchmarks.isolation import seal_worker
import errno, os, socket, sys
seal_worker()
assert input() == 'request'
for operation in (lambda: open(sys.argv[1], 'rb'),
                  lambda: os.open(sys.argv[1], os.O_RDONLY),
                  lambda: open(sys.argv[1], 'wb'), socket.socket):
    try:
        operation()
    except PermissionError as exc:
        assert exc.errno == errno.EACCES
    else:
        raise RuntimeError('worker boundary failed')
print('isolated')
"""
        with tempfile.TemporaryDirectory() as tmp:
            secret = Path(tmp) / "synthetic"
            secret.write_text("canary")
            result = subprocess.run([sys.executable, "-B", "-c", code, secret],
                                    cwd=Path(__file__).resolve().parents[1], text=True,
                                    input="request\n", capture_output=True, timeout=15)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(result.stdout.strip(), "isolated")
            self.assertEqual(secret.read_text(), "canary")

    def test_refuse_inherited_file(self):
        code = """
from benchmarks.isolation import seal_worker
try:
    seal_worker()
except RuntimeError as error:
    assert 'descriptor' in str(error)
else:
    raise RuntimeError('unsafe descriptors accepted')
"""
        with tempfile.TemporaryFile() as f:
            subprocess.run([sys.executable, "-B", "-c", code], check=True, timeout=15,
                           cwd=Path(__file__).resolve().parents[1], pass_fds=(f.fileno(),),
                           input=b"", capture_output=True)

    def test_seal_failure_never_reads_input_or_emits_ready(self):
        from unittest.mock import patch
        from benchmarks import isolation
        with patch.object(isolation, "seal_worker", side_effect=RuntimeError("unavailable")), \
                patch.object(isolation, "sys") as streams:
            with self.assertRaisesRegex(RuntimeError, "unavailable"):
                isolation.serve_documents(lambda *_: self.fail("unexpected callback"))
        self.assertFalse(streams.mock_calls)

    def test_document_protocol(self):
        import hashlib
        import json
        import struct
        code = """
from benchmarks.isolation import serve_documents
import sqlite3, sys

def execute(header, raw):
    def denied():
        try:
            open(sys.argv[1], "rb")
        except PermissionError:
            return
        raise RuntimeError("file accessible")
    denied()
    lines = raw.decode().splitlines()
    denied()
    with sqlite3.connect(":memory:") as db:
        db.execute("create table words(word text)")
        db.executemany("insert into words values (?)", [(line,) for line in lines])
        denied()
        return db.execute("select count(*) from words where word=?", (header["q"],)).fetchone()[0]

serve_documents(execute)
"""
        def packet(data):
            return struct.pack("<Q", len(data)) + data

        body = b"alpha\nbeta"
        header = packet(json.dumps(dict(sha256=hashlib.sha256(body).hexdigest(),
                                         q="beta")).encode())
        with tempfile.TemporaryDirectory() as tmp:
            secret = Path(tmp) / "reference"
            secret.write_text("synthetic")
            for suffix, ok in [(packet(body), True), (packet(b"changed"), False),
                               (packet(body)[:-1], False), (b"", False)]:
                with self.subTest(ok=ok, length=len(suffix)):
                    proc = subprocess.run([sys.executable, "-B", "-c", code, secret],
                                          cwd=Path(__file__).resolve().parents[1],
                                          input=header + suffix, capture_output=True, timeout=15)
                    self.assertEqual(proc.returncode == 0, ok, proc.stderr)
                    self.assertEqual(proc.stdout, b"SEALED\n1\n" if ok else b"SEALED\n")
