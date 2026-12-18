#!/usr/bin/env python3
"""Manage only the local Prism core processes. No login or publish commands."""
import argparse
import json
import os
from pathlib import Path
import shutil
import signal
import socket
import subprocess
import sys
import time
from phase0_redact import redacted_log

ROOT = Path(__file__).resolve().parents[1]
BACKEND = ROOT / "prism_backend"
WEB = ROOT / "prism_frontend"
RUN = ROOT / ".phase0"
DATA = ROOT / "runtime-data"
PY = str(BACKEND / ".venv/bin/python")
BROWSERS = DATA / "components/browsers/patchright/versions/current"
REDIS = RUN / "bin/redis-server"
HOST = "127.0.0.1"
SERVICES = {
    "redis": (ROOT, 6379, [str(REDIS) if REDIS.is_file() else "redis-server", "scripts/prism-redis.conf",
                           "--dir", str(DATA / "redis"), "--bind", HOST]),
    "api": (BACKEND, 7000, [PY, "-m", "uvicorn", "fastapi_app.main:app", "--host", HOST, "--port", "7000",
                             "--no-access-log"]),
    "worker": (BACKEND, 7001, [PY, "automation_worker/worker.py"]),
    "celery": (BACKEND, None, [PY, "-m", "celery", "-A", "fastapi_app.tasks.celery_app", "worker",
                               "-l", "warning", "-P", "threads", "--concurrency=2"]),
    "web": (WEB, 3000, ["node", "node_modules/next/dist/bin/next", "dev", "-H", HOST, "-p", "3000"]),
}


def environment():
    # Do not pass unrelated credentials to the app.
    env = {k: os.environ[k] for k in ("PATH", "HOME", "LANG", "LC_ALL", "TMPDIR", "USER", "LOGNAME",
                                      "TERM", "SHELL", "SSL_CERT_FILE") if k in os.environ}
    env.update(
        PRISM_RUNTIME_DATA_DIR=str(DATA), PRISM_DATA_DIR=str(DATA / "data"),
        PRISM_WORKSPACE="default", PRISM_BACKEND_HOST=HOST, PRISM_BACKEND_PORT="7000",
        PRISM_PHASE_ZERO="1", PRISM_LOCAL_MODE_FILE=str(RUN / "local-mode"), PRISM_FILTERED_LOGS="1",
        PRISM_PM2_MANAGES_HERMES_UI="1", PRISM_RELOAD_MODE="off",
        HERMES_HOME=str(DATA / "hermes-home"), PRISM_HERMES_HOME=str(DATA / "hermes-home"),
        NEXT_PUBLIC_BACKEND_URL=f"http://{HOST}:7000", NEXT_TELEMETRY_DISABLED="1",
        REDIS_URL=f"redis://{HOST}:6379/0", AUTOMATION_WORKER_HOST=HOST,
        PLAYWRIGHT_BROWSERS_PATH=str(BROWSERS), PYTHONUNBUFFERED="1", PYTHONDONTWRITEBYTECODE="1",
    )
    for platform in ("XIAOHONGSHU", "CREATOR_CENTER"):
        env["PRISM_PLATFORM_BROWSER_" + platform] = "firefox"
    return env


def started(pid):
    # macOS process titles may change (Redis and Next.js). Check start time and session ownership.
    if pid <= 1:
        return ""
    try:
        if os.getpgid(pid) != pid:
            return ""
        return subprocess.check_output(["ps", "-p", str(pid), "-o", "lstart="],
                                       text=True, stderr=subprocess.DEVNULL).strip()
    except (OSError, subprocess.CalledProcessError):
        return ""


def live(marker):
    if marker.is_file():
        pid, stamp = json.loads(marker.read_text())
        if stamp and started(pid) == stamp:
            return pid
    return None


def listening(port):
    try:
        with socket.create_connection((HOST, port), timeout=0.5):
            return True
    except OSError:
        return False


def manage(action, name):
    cwd, port, command = SERVICES[name]
    marker = RUN / (name + ".pid.json")
    pid = live(marker)
    if action == "stop":
        if pid:
            os.killpg(pid, signal.SIGTERM)
            for _ in range(100):
                if not live(marker):
                    break
                time.sleep(0.1)
            if live(marker):
                raise SystemExit(f"{name} is still stopping. Check {RUN}/{name}.log")
        marker.unlink(missing_ok=True)
        print(name, "stopped")
        return
    if action == "start" and not pid:
        if port and listening(port):
            raise SystemExit(f"Port {port} is already in use. No external process was stopped.")
        if not shutil.which(command[0]):
            raise SystemExit(f"Missing {command[0]}")
        with redacted_log(RUN / (name + ".log")) as log:
            proc = subprocess.Popen(command, cwd=cwd, env=environment(), stdin=subprocess.DEVNULL,
                                    stdout=log, stderr=log, start_new_session=True)
        pid = proc.pid
        marker.write_text(json.dumps([pid, started(pid)]))
        since = time.monotonic()
        for _ in range(180):
            time.sleep(0.25)
            if proc.poll() is not None:
                raise SystemExit(f"{name} exited. Check {RUN}/{name}.log")
            if (listening(port) if port else time.monotonic() > since + 1):
                break
    ready = bool(pid and (not port or listening(port)))
    print(name, pid or "-", ("listening" if port else "running") if ready else "not ready", flush=True)
    return ready


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("start", "status", "stop"))
    parser.add_argument("services", nargs="*", help="redis api worker celery web (default all)")
    args = parser.parse_args()
    os.umask(0o077)
    for folder in [RUN, DATA / "redis", DATA / "data/db"]:
        folder.mkdir(parents=True, exist_ok=True)
    if args.action == "start":
        for example in (BACKEND / "douyin_tiktok_api/crawlers").rglob("config.example.yaml"):
            target = example.with_name("config.yaml")
            if not target.exists():
                with target.open("xb") as dst:
                    dst.write(example.read_bytes())
    names = args.services or list(SERVICES)
    if set(names) - SERVICES.keys():
        parser.error("Unexpected service")
    if args.action == "stop":
        names = list(reversed(names))
    success = True
    for service in names:
        if manage(args.action, service) is False:
            success = False
            if args.action == "start":
                break
    sys.exit(0 if success else 1)
