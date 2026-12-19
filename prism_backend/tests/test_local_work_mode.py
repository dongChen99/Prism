"""Exercise the local mode switch with real routes and isolated storage."""

import io
import sqlite3

from fastapi import FastAPI
from PIL import Image
from starlette.testclient import TestClient

from utils.phase0_boundary import LocalVerification


def test_local_mode_unlocks_uploads_and_material_presets(tmp_path, monkeypatch):
    from fastapi_app.api.v1.files import router as files
    from fastapi_app.api.v1.system import router as system
    from fastapi_app.core.config import settings
    from fastapi_app.db.schema import ensure_main_db_schema
    from fastapi_app.services import storage_locations

    monkeypatch.setenv("PRISM_PHASE_ZERO", "1")
    monkeypatch.setenv("PRISM_LOCAL_MODE_FILE", str(tmp_path / "mode"))
    monkeypatch.setattr(settings, "VIDEO_FILES_DIR", str(tmp_path / "video"))
    monkeypatch.setattr(storage_locations, "config_path", lambda: tmp_path / "storage.json")

    db = tmp_path / "db.sqlite"
    with sqlite3.connect(db) as conn:
        ensure_main_db_schema(conn)

    async def database():
        with sqlite3.connect(db) as conn:
            conn.row_factory = sqlite3.Row
            yield conn

    app = FastAPI()
    app.include_router(files.router, prefix="/api/v1")
    app.include_router(system.router, prefix="/api/v1")
    app.dependency_overrides[files.get_db] = database
    asgi = LocalVerification(app)
    moment = io.BytesIO()
    Image.new("RGB", (200, 200), "#345678").save(moment, "PNG")
    png = moment.getvalue()
    upload = "/api/v1/files/upload-save"
    mode_route = "/api/v1/system/local-mode"
    with TestClient(asgi, base_url="http://127.0.0.1:7000") as client:
        assert client.get(mode_route).json() == {"available": True, "mode": "verification"}
        assert client.post(upload, files={"file": ("fixture.png", png, "image/png")}).status_code == 403
        assert client.put(mode_route, json={"mode": "work"}, headers={"Origin": "https://example.invalid"}).status_code == 403
        assert client.put(mode_route, json={"mode": "work"}).status_code == 200
        response = client.post(upload, files={"file": ("fixture.png", png, "image/png")}, data={"kind": "image"})
        assert response.status_code == 200, response.text
        file_id = response.json()["data"]["id"]
        path = f"/api/v1/files/{file_id}/presets/fixture"
        preset = {"name": "Fixture preset", "platform": "all", "data": {"form": {"title": "Fixture title"}}}
        assert client.put(path, json=preset).status_code == 200
        assert client.get(path.rsplit("/", 1)[0]).json()["data"]["fixture"] == preset
        assert client.put(path, json=preset, headers={"Sec-Fetch-Site": "cross-site"}).status_code == 403
        assert client.put(mode_route, json={"mode": "verification"}).status_code == 200
        assert client.put(path, json=preset).status_code == 403


def test_work_mode_enables_only_relevant_publish_requests(tmp_path, monkeypatch):
    from starlette.applications import Starlette
    from starlette.responses import PlainTextResponse
    from starlette.routing import Route
    from utils.phase0_boundary import write_local_mode

    monkeypatch.setenv("PRISM_PHASE_ZERO", "1")
    monkeypatch.setenv("PRISM_LOCAL_MODE_FILE", str(tmp_path / "mode"))

    async def echo(_request):
        return PlainTextResponse("accepted")

    app = Starlette(routes=[Route("/{path:path}", echo, methods=["POST"])])
    with TestClient(LocalVerification(app), base_url="http://localhost:7000") as client:
        routes = (
            "/api/v1/publish/batch",
            "/api/v1/publish/note",
            "/api/v1/tool-catalog/save_draft_to_douyin",
            "/api/v1/tool-catalog/save_draft_note_to_xiaohongshu",
            "/api/v1/tool-catalog/publish_video_to_channels",
            "/api/v1/plans/3/publish",
            "/api/v1/accounts/fixture/creator-center/open",
            "/api/v1/tool-catalog/open_creator_publish_page",
            "/api/v1/tool-catalog/list_xiaohongshu_notes",
            "/api/v1/tool-catalog/delete_xiaohongshu_note",
        )
        for path in routes:
            assert client.post(path).status_code == 403
        write_local_mode("work")
        for path in routes:
            assert client.post(path).status_code == 200
            assert client.post(path, headers={"Origin": "https://example.invalid"}).status_code == 403
            assert client.post(path, headers={"Host": "example.invalid"}).status_code == 403
        for path in (
            "/mcp", "/api/v1/publish/debug/capture", "/api/v1/system/celery-concurrency",
            "/api/v1/accounts/fixture/creator-center/open-biliup",
            "/api/v1/accounts/fixture/creator-center/open/extra",
            "/api/v1/tool-catalog/delete_xiaohongshu_notes",
        ):
            assert client.post(path).status_code == 403
