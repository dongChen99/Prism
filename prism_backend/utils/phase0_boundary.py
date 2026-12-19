"""Local-only ASGI policy for the desktop launcher."""
import os
import re
import tempfile
from pathlib import Path

from starlette.datastructures import Headers
from starlette.responses import JSONResponse

_LOCAL = ("127.0.0.1", "localhost", "[::1]")
_ORIGINS = {f"http://{name}:{port}" for name in _LOCAL for port in (3000, 7000)}
_WEIBO_QR = "/api/v1/platforms/weibo/qrcode"
_LOGIN_SESSION_PATHS = {"/api/v1/auth/login/browser/cancel", _WEIBO_QR}
LOCAL_MODE_PATH = "/api/v1/system/local-mode"
LOCAL_MODES = ("verification", "work")
_PLATFORM_LOGIN_POSTS = {
    f"{_WEIBO_QR}/start",
    f"{_WEIBO_QR}/finish",
    "/api/v1/accounts/twitter/whoami",
    "/api/v1/accounts/twitter/login",
    "/api/v1/accounts/twitter/bind",
}
_PREVIEW = {
    "preview_note_douyin", "preview_xiaohongshu", "preview_note_xiaohongshu",
    "preview_note_wechat_mp", "preview_video_channels",
}


def local_mode_file():
    configured = os.environ.get("PRISM_LOCAL_MODE_FILE")
    return Path(configured) if configured and os.environ.get("PRISM_PHASE_ZERO") == "1" else None


def read_local_mode():
    path = local_mode_file()
    try:
        mode = path.read_text(encoding="utf-8").strip() if path else ""
        return mode if mode in LOCAL_MODES else "verification"
    except (OSError, ValueError):
        return "verification"


def write_local_mode(mode):
    path = local_mode_file()
    if path is None or mode not in LOCAL_MODES:
        raise ValueError("本机运行模式不可用")
    pending = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as handle:
            pending = Path(handle.name)
            handle.write(mode + "\n")
        pending.replace(path)
    finally:
        if pending is not None:
            pending.unlink(missing_ok=True)


def _work_write(method, path):
    if method == "POST" and path in {"/api/v1/verification/submit-code", "/api/v1/verification/resend-code"}:
        return True
    if method == "POST" and re.fullmatch(r"/api/v1/accounts/[^/]+/creator-center/open", path):
        return True
    if any(path == root or path.startswith(root + "/") for root in (
        "/api/v1/files", "/api/v1/plans", "/api/v1/tasks", "/api/v1/campaigns",
    )):
        return method in {"POST", "PUT", "PATCH", "DELETE"}
    relative = path.removeprefix("/api/v1/publish/")
    if relative != path:
        if method == "POST":
            return relative in {"batch", "single", "note", "presets", "note-presets"} or bool(
                re.fullmatch(r"presets/\d+/use", relative)
            )
        return method in {"PUT", "DELETE"} and bool(
            re.fullmatch(r"(?:note-)?presets/[^/]+", relative)
        )
    tool = path.removeprefix("/api/v1/tool-catalog/")
    return method == "POST" and tool != path and (
        tool in {"open_creator_publish_page", "list_xiaohongshu_notes", "create_note_collection_douyin"} or bool(re.fullmatch(
            r"(?:preview_|publish_(?:video|note|article)_to_|save_draft_(?:note_)?to_)[a-z0-9_]+",
            tool,
        ))
    )


def permitted(method, path, worker=False, mode="verification"):
    if method in {"HEAD", "GET", "OPTIONS"}:
        return True
    if worker:
        return path.startswith(("/qrcode/", "/sms/", "/creator/", "/account/"))
    if mode == "work" and _work_write(method, path):
        return True
    if method == "DELETE":
        parent, _, target = path.rpartition("/")
        return path.startswith("/api/v1/auth/sessions/") or bool(target and (
            parent in _LOGIN_SESSION_PATHS
            or (parent == "/api/v1/accounts" and target != "invalid")
        ))
    if method == "PUT":
        return path in {"/api/v1/official-data/interaction-sync/settings", LOCAL_MODE_PATH}
    if method != "POST":
        return False
    if path.startswith(("/api/v1/auth/", "/api/v1/platforms/wechat-mp/login/")):
        return True
    if path in _PLATFORM_LOGIN_POSTS:
        return True
    if path in {"/api/v1/official-data/crawler/run", "/api/v1/creator/check-login-status"}:
        return True
    return path.startswith("/api/v1/tool-catalog/") and path.removeprefix("/api/v1/tool-catalog/") in _PREVIEW


class LocalVerification:
    def __init__(self, app, worker=False):
        self.app = app
        self.worker = worker
        ports = (7001,) if worker else (7000, 3000)
        self.hosts = {f"{name}:{port}" for name in _LOCAL for port in ports}

    async def __call__(self, scope, receive, send):
        if scope["type"] not in ("http", "websocket"):
            return await self.app(scope, receive, send)
        headers = Headers(scope=scope)
        origins = headers.getlist("origin")
        trusted = (
            len(headers.getlist("host")) == 1
            and headers["host"].lower() in self.hosts
            and (not origins or (len(origins) == 1 and origins[0] in _ORIGINS))
            and headers.get("sec-fetch-site", "") != "cross-site"
        )
        if scope["type"] == "websocket":
            if not trusted:
                await send({"type": "websocket.close", "code": 1008})
                return
        elif not trusted or not permitted(scope["method"], scope["path"], self.worker, read_local_mode()):
            detail = "本机服务拒绝了该访问来源。" if not trusted else "当前本机模式未开放此操作。"
            response = JSONResponse({"detail": detail}, status_code=403)
            return await response(scope, receive, send)
        return await self.app(scope, receive, send)
