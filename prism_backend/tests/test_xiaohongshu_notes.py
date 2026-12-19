"""The recent-notes tool is read-only, including when invoked outside local mode."""
import asyncio
from unittest.mock import AsyncMock

from fastapi import FastAPI
from starlette.testclient import TestClient

from fastapi_app.api.v1.tool_catalog.router import router
from fastapi_app.services import tool_catalog, xiaohongshu_notes


REMOVED = "delete_xiaohongshu_note"
LIST = "list_xiaohongshu_notes"


def test_delete_unavailable_in_catalog_and_unrestricted_api():
    assert tool_catalog.get(REMOVED) is None
    assert "error" in asyncio.run(tool_catalog.invoke(REMOVED, account_id="fixture", confirm=True))
    app = FastAPI()
    app.include_router(router, prefix="/api/v1")
    with TestClient(app) as client:
        path = "/api/v1/tool-catalog/"
        assert client.get(path + REMOVED).status_code == 404
        assert client.post(path + REMOVED, json={"account_id": "fixture", "confirm": True}).status_code == 404
        assert client.get(path + LIST).status_code == 200


def test_read_only_tool_rejects_mutation_arguments(monkeypatch):
    reader = AsyncMock(return_value={"success": True, "notes": []})
    monkeypatch.setattr(xiaohongshu_notes, "list_notes", reader)
    assert set(tool_catalog.get(LIST).parameters["properties"]) == {"account_id"}
    response = asyncio.run(tool_catalog.invoke(
        LIST, account_id="fixture", note_id="a" * 24, title="示例", confirm=True
    ))
    assert "error" in response
    reader.assert_not_called()
    assert asyncio.run(tool_catalog.invoke(LIST, account_id="fixture")) == {"success": True, "notes": []}
    reader.assert_awaited_once_with("fixture")
