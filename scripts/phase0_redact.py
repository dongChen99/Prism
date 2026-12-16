"""Filter phase-zero subprocess stdout/stderr before writing local logs.

Standalone: python3 scripts/phase0_redact.py < input > filtered
Only the selected stream is filtered. App-managed log files are independent.
"""
from contextlib import contextmanager
import os
import re
import stat
import subprocess
import sys
from pathlib import Path
from threading import Thread
from typing import BinaryIO, Iterator


_LIMIT = 16 * 1024
_OMITTED = b"[sensitive line omitted]\n"
_ANSI = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")
_SENSITIVE = re.compile(
    r"session|cookie|authorization|bearer|token|password|passwd|secret|credential"
    r"|(?:api|access|private|signing|client)[- _]?key|signature|csrf|xsrf|basic [a-z0-9+/=]+"
    r"|qr(?:[- _]?(?:code|id|image|url)|\b)|data:image|base64"
    r"|(?:^|[^a-z])(?:sid|jwt|otp|pwd|sms|auth|uid|proxy)(?:[^a-z]|$)"
    r"|account|user[- _]?(?:id|name)|phone|mobile|email|verification[- _]?code"
    r"|二维码|扫码|会话|账号|用户|验证码|密码|口令|密钥|令牌|登录态|手机号|代理地址"
    r"|[\w.+-]@[\w.-]+\.[a-z]{2,}|(?<!\d)1[3-9]\d{9}(?!\d)"
    r"|(?<![\d.])(?!(?:127\.0\.0\.1|0\.0\.0\.0)\b)(?:\d{1,3}\.){3}\d{1,3}\b"
    r"|https?://[^\s/]+@|[a-z0-9+/_=-]{48,}",
    re.IGNORECASE,
)


def filter_stream(source: BinaryIO, destination: BinaryIO) -> None:
    """Omit a suspect record in full, including the tail of an oversized line."""
    while True:
        line = source.readline(_LIMIT + 1)
        if not line:
            return
        output = _OMITTED
        if len(line) > _LIMIT:
            while line and not line.endswith(b"\n"):
                line = source.readline(_LIMIT + 1)
        else:
            text = _ANSI.sub("", line.decode("utf-8", errors="replace"))
            if "\ufffd" not in text and not _SENSITIVE.search(text):
                output = text.encode("utf-8")
        destination.write(output)
        destination.flush()


@contextmanager
def redacted_log(path: Path) -> Iterator[BinaryIO]:
    """Yield a pipe for Popen(stdout=...). The detached filter exits on EOF."""
    flags = os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW
    with os.fdopen(os.open(path, flags, 0o600), "ab") as log:
        metadata = os.fstat(log.fileno())
        if not stat.S_ISREG(metadata.st_mode) or metadata.st_nlink != 1:
            raise ValueError("Expected a regular, non-shared local log file")
        os.fchmod(log.fileno(), 0o600)
        reader = subprocess.Popen(
            [sys.executable, "-I", "-B", str(Path(__file__).resolve())],
            stdin=subprocess.PIPE, stdout=log, stderr=subprocess.DEVNULL,
            env={}, start_new_session=True,
        )
    # The service inherits a duplicate of this descriptor. Never give it the
    # raw log descriptor, even if the filter is unavailable.
    Thread(target=reader.wait, daemon=True).start()
    with reader.stdin as pipe:
        yield pipe


if __name__ == "__main__":
    filter_stream(sys.stdin.buffer, sys.stdout.buffer)
