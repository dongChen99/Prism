"""Synthetic Starlette requests only, no browsers or platform calls."""
from starlette.applications import Starlette
from starlette.responses import PlainTextResponse
from starlette.routing import Route
from starlette.testclient import TestClient
from utils.phase0_boundary import LocalVerification


async def echo(request):
    return PlainTextResponse("test handler")


app = Starlette(routes=[Route("/{path:path}", echo, methods=["GET", "POST", "DELETE"])])
client = TestClient(LocalVerification(app), base_url="http://127.0.0.1:7000")
worker = TestClient(LocalVerification(app, worker=True), base_url="http://127.0.0.1:7001")


def test_local_console_can_read_and_collect():
    origin = {"Origin": "http://localhost:3000"}
    assert client.get("/health").status_code == 200
    for path in ["creator/check-login-status", "official-data/crawler/run", "platforms/wechat-mp/login/start",
                 "auth/qrcode/generate", "tool-catalog/preview_note_xiaohongshu"]:
        assert client.post("/api/v1/" + path, headers=origin).status_code == 200
    assert worker.post("/qrcode/generate").status_code == 200


def test_local_verification_excludes_submission_and_remote_control():
    for path in ["publish/batch", "publish/note", "tool-catalog/publish_video_to_douyin",
                 "tool-catalog/save_draft_note_to_wechat_mp", "mcp"]:
        assert client.post("/api/v1/" + path).status_code == 403
    assert worker.post("/admin/reload-workspace").status_code == 403


def test_local_only_headers():
    for c in (client, worker):
        for headers in ({"Origin": "https://example.invalid"}, {"Origin": "null"},
                        {"Host": "example.invalid"}, {"Sec-Fetch-Site": "cross-site"}):
            assert c.get("/health", headers=headers).status_code == 403
