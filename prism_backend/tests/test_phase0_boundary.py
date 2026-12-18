"""Synthetic local requests with no browsers or platform calls."""
from unittest.mock import AsyncMock, Mock

from fastapi import FastAPI
from starlette.applications import Starlette
from starlette.responses import PlainTextResponse
from starlette.routing import Route
from starlette.testclient import TestClient
from utils.phase0_boundary import LocalVerification


async def echo(request):
    return PlainTextResponse("test handler")


app = Starlette(routes=[Route("/{path:path}", echo, methods=["GET", "POST", "PUT", "DELETE"])])
client = TestClient(LocalVerification(app), base_url="http://127.0.0.1:7000")
worker = TestClient(LocalVerification(app, worker=True), base_url="http://127.0.0.1:7001")


def test_local_console_can_read_and_collect():
    origin = {"Origin": "http://localhost:3000"}
    assert client.get("/health").status_code == 200
    for path in ["creator/check-login-status", "official-data/crawler/run", "platforms/wechat-mp/login/start",
                 "auth/qrcode/generate", "tool-catalog/preview_note_xiaohongshu"]:
        assert client.post("/api/v1/" + path, headers=origin).status_code == 200
    assert worker.post("/qrcode/generate").status_code == 200


def test_local_console_can_set_only_the_interaction_schedule():
    path = "/api/v1/official-data/interaction-sync/settings"
    assert client.put(path, headers={"Origin": "http://localhost:3000"}).status_code == 200
    assert client.put(path, headers={"Origin": "https://example.invalid"}).status_code == 403
    assert worker.put(path).status_code == 403
    assert client.put("/api/v1/system/celery-concurrency").status_code == 403


def test_local_console_can_start_finish_and_cancel_only_supported_login_routes():
    origin = {"Origin": "http://localhost:3000"}
    weibo = "/api/v1/platforms/weibo/qrcode"
    browser = "/api/v1/auth/login/browser/cancel"
    for path in (f"{weibo}/start", f"{weibo}/finish"):
        assert client.post(path, headers=origin).status_code == 200
        assert client.post(path, headers={"Origin": "https://example.invalid"}).status_code == 403
    for path in (f"{weibo}/fixture-qr", f"{browser}/fixture-login"):
        assert client.delete(path, headers=origin).status_code == 200
        assert client.delete(path, headers={"Sec-Fetch-Site": "cross-site"}).status_code == 403
        assert client.delete(f"{path}/extra", headers=origin).status_code == 403
    assert client.post(f"{weibo}/rotate", headers=origin).status_code == 403


def test_local_console_can_open_only_the_x_oauth_routes():
    base = "/api/v1/accounts/twitter"
    for name in ("whoami", "login", "bind"):
        path = f"{base}/{name}"
        assert client.post(path, headers={"Origin": "http://localhost:3000"}).status_code == 200
        assert client.post(path, headers={"Origin": "https://example.invalid"}).status_code == 403
        assert client.post(path, headers={"Sec-Fetch-Site": "cross-site"}).status_code == 403
        assert client.delete(path).status_code == 403
    assert client.post(f"{base}/publish").status_code == 403
    assert client.post(f"{base}/login/extra").status_code == 403


def test_x_oauth_reports_missing_cli_and_rejects_invalid_app_names(monkeypatch):
    from fastapi_app.api.v1.accounts.router import router
    from platforms.twitter import xurl_client

    app = FastAPI()
    app.include_router(router, prefix="/api/v1/accounts")
    local = TestClient(LocalVerification(app), base_url="http://127.0.0.1:7000")
    available = Mock(return_value=False)
    status = AsyncMock()
    launch = Mock()
    monkeypatch.setattr(xurl_client, "xurl_available", available)
    monkeypatch.setattr(xurl_client, "auth_status", status)
    monkeypatch.setattr(xurl_client, "start_oauth_browser", launch)
    base = "/api/v1/accounts/twitter"

    for endpoint in ("whoami", "login", "bind"):
        for invalid in ("-option", "one@two", "one/two", ["fixture"]):
            response = local.post(f"{base}/{endpoint}", json={"app": invalid})
            assert response.status_code == 400
            assert "xurl 应用名称" in response.json()["detail"]
    available.assert_not_called()

    response = local.post(f"{base}/whoami", json={})
    assert response.status_code == 200
    assert response.json()["success"] is False
    assert "未找到 xurl" in response.json()["data"]["reason"]
    for endpoint in ("login", "bind"):
        response = local.post(f"{base}/{endpoint}", json={"app": "Fixture_app.v2-1"})
        assert response.status_code == 400
        assert "未找到 xurl" in response.json()["detail"]
    status.assert_not_called()
    launch.assert_not_called()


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
