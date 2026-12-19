"""Regression checks for single-note deletion, without contacting an account."""
import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from fastapi_app.services import xiaohongshu_notes as notes


def test_delete_requires_one_exact_id_and_unique_title():
    first = {"id": "a" * 24, "title": "第一篇"}
    second = {"id": "b" * 24, "title": "第二篇"}
    assert notes._target_index([first, second], second["id"], second["title"]) == 1
    for rows in ([], [first], [second, second], [second, {**first, "title": second["title"]}]):
        with pytest.raises(notes.NoteError):
            notes._target_index(rows, second["id"], second["title"])
    with pytest.raises(notes.NoteError):
        notes._target_index([first, second], first["id"], second["title"])


def test_mismatched_or_bulk_requests_are_blocked():
    request = SimpleNamespace(url="https://creator.xiaohongshu.com/note/delete", post_data='{"note_id":"target"}')
    assert notes._matches_target(request, "target")
    assert not notes._matches_target(request, "another")
    request.post_data = '{"note_ids":["target","another"]}'
    assert not notes._matches_target(request, "target")
    request.post_data = "noteId=target"
    request.url += "?note_id=another"
    assert not notes._matches_target(request, "target")
    request.url = "https://example.invalid/note/delete"
    assert not notes._matches_target(request, "target")


def test_confirmation_must_be_explicit_and_work_mode_required(monkeypatch):
    manage = AsyncMock()
    monkeypatch.setattr(notes, "manage_notes", manage)
    for mode, confirm in [("verification", True), ("work", False), ("work", "true"), ("work", 1)]:
        monkeypatch.setattr(notes, "read_local_mode", lambda: mode)
        with pytest.raises(notes.NoteError):
            asyncio.run(notes.delete_note("fixture", "a" * 24, "标题", confirm))
    manage.assert_not_called()
