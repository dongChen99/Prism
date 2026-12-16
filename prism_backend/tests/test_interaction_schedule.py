"""Regression coverage for persisted cadence and concurrent API processes."""

from datetime import datetime
from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from fastapi_app.services import interaction_sync
from fastapi_app.services.interaction_sync import InteractionSchedule, InteractionSyncSettings


@pytest.fixture
def schedule(tmp_path, monkeypatch):
    clock = SimpleNamespace(now=1_800_000_000)
    monkeypatch.setattr(interaction_sync, "time", SimpleNamespace(time=lambda: clock.now))
    first = InteractionSchedule(tmp_path / "workspace.db")
    second = InteractionSchedule(first.db_path)
    first.setup()
    second.setup()
    return clock, first, second


def test_default_cadence_and_atomic_claim(schedule):
    clock, first, second = schedule
    assert first.status()["interval_minutes"] == 5
    assert first.status()["enabled"] is True
    token = first.claim()
    assert token and first.status()["running"]
    assert second.claim() is None

    first.finish(token, {"status": "success"})
    assert first.status()["last_result"] == {"status": "success"}
    clock.now += 299
    assert second.claim() is None
    clock.now += 1
    assert second.claim() and second.status()["running"]


def test_configuration_persists_disable_and_reschedule(schedule):
    clock, first, second = schedule
    first.configure(InteractionSyncSettings(enabled=True, interval_minutes=10))
    next_due = datetime.fromisoformat(second.status()["next_run_at"])
    assert next_due.timestamp() == clock.now + 600
    assert second.claim() is None
    second.configure(InteractionSyncSettings(enabled=False, interval_minutes=10))
    clock.now += 3600
    assert first.claim() is None and first.status()["next_run_at"] is None
    first.configure(InteractionSyncSettings(enabled=True, interval_minutes=3))
    assert second.status()["interval_minutes"] == 3 and second.claim()


def test_expired_cycle_cannot_override_new_owner(schedule):
    clock, first, second = schedule
    old_token = first.claim()
    clock.now += 301
    new_token = second.claim()
    assert old_token and new_token and old_token != new_token
    assert not first.renew(old_token)
    first.finish(old_token, {"status": "failed"})
    assert second.status()["running"] and second.status()["last_result"] is None
    second.finish(new_token, {"status": "success"})
    assert second.status()["last_result"] == {"status": "success"}


@pytest.mark.parametrize("minutes", [False, "5", 0, 1441, 5.5])
def test_interval_requires_valid_whole_minutes(minutes):
    with pytest.raises(ValidationError):
        InteractionSyncSettings(enabled=True, interval_minutes=minutes)
