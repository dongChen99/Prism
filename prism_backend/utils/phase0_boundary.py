"""Local-only ASGI policy for the phase-zero verification profile."""
from starlette.datastructures import Headers
from starlette.responses import JSONResponse

_LOCAL = ("127.0.0.1", "localhost", "[::1]")
_ORIGINS = {f"http://{name}:{port}" for name in _LOCAL for port in (3000, 7000)}
_WEIBO_QR = "/api/v1/platforms/weibo/qrcode"
_LOGIN_SESSION_PATHS = {"/api/v1/auth/login/browser/cancel", _WEIBO_QR}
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


def permitted(method, path, worker=False):
    if method in {"HEAD", "GET", "OPTIONS"}:
        return True
    if worker:
        return path.startswith(("/qrcode/", "/sms/", "/creator/", "/account/"))
    if method == "DELETE":
        parent, _, target = path.rpartition("/")
        return path.startswith("/api/v1/auth/sessions/") or bool(target and (
            parent in _LOGIN_SESSION_PATHS
            or (parent == "/api/v1/accounts" and target != "invalid")
        ))
    if method == "PUT":
        return path == "/api/v1/official-data/interaction-sync/settings"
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
        elif not trusted or not permitted(scope["method"], scope["path"], self.worker):
            response = JSONResponse({"detail": "Prism 本机验证模式未开放此操作。"}, status_code=403)
            return await response(scope, receive, send)
        return await self.app(scope, receive, send)
