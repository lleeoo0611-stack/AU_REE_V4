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
