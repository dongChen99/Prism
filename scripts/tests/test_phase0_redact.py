"""Standard-library tests using only synthetic log records."""
import io
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import time
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from phase0_redact import filter_stream, redacted_log


def filtered(raw):
    output = io.BytesIO()
    filter_stream(io.BytesIO(raw), output)
    return output.getvalue()


class RedactionTests(unittest.TestCase):
    def test_sensitive_records_omitted_in_full(self):
        for label in (
            "QR", "qr_image", "qr_id", "QR code extracted", "二维码",
            "扫码", "session", "sessionId", "worker_session_id", "sid", "会话",
            "Cookie", "Set-Cookie", "cookiesFile", "Authorization", "Bearer",
            "password", "clientSecret", "api_key", "accessToken", "email",
            "user_id", "account", "验证码", "手机号", "proxy", "data:image/png",
            "user@example.invalid", "192.0.2.10", "se\x1b[32mssion\x1b[0m",
        ):
            with self.subTest(label=label):
                raw = f'prefix "{label}": "synthetic" suffix\n'.encode()
                self.assertEqual(filtered(raw), b"[sensitive line omitted]\n")

    def test_regular_record_retained(self):
        clean = "INFO API ready at 127.0.0.1:7000\n队列启动完成\n".encode()
        self.assertEqual(filtered(clean), clean)

    def test_long_lines_binary_and_unterminated_records(self):
        data = (b"first\n" + b"x" * 65536 + b"tail\n" + b"binary\xff\n"
                + b"session=synthetic")
        self.assertEqual(filtered(data), b"first\n" + 3 * b"[sensitive line omitted]\n")

    def test_child_stdout_and_stderr_are_filtered_before_append(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "dummy.log"
            path.write_bytes(b"existing\n")
            path.chmod(0o644)
            with redacted_log(path) as pipe:
                service = subprocess.Popen(
                    [sys.executable, "-I", "-u", "-c",
                     "import sys; print('cookie=synthetic'); "
                     "print('session_id=synthetic', file=sys.stderr); print('ready')"],
                    stdout=pipe, stderr=subprocess.STDOUT, env={},
                )
            self.assertEqual(service.wait(timeout=10), 0)
            deadline = time.monotonic() + 5
            while not path.read_bytes().endswith(b"ready\n") and time.monotonic() < deadline:
                time.sleep(0.01)
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
            expected = b"existing\n" + b"[sensitive line omitted]\n" * 2 + b"ready\n"
            self.assertEqual(path.read_bytes(), expected)

    def test_symlink_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "original"
            target.write_bytes(b"unchanged")
            link = Path(tmp) / "dummy.log"
            link.symlink_to(target)
            with self.assertRaises(OSError), redacted_log(link):
                self.fail("Unexpectedly opened symlink")
            self.assertEqual(target.read_bytes(), b"unchanged")


if __name__ == "__main__":
    unittest.main()
