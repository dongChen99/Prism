"""Scheduled readback of current work likes and comments in one workspace."""

from __future__ import annotations

import asyncio
import json
import secrets
import sqlite3
import time
from contextlib import closing
from datetime import datetime
from functools import lru_cache
from pathlib import Path
from typing import Any, Optional

from loguru import logger
from pydantic import BaseModel, ConfigDict, Field

from fastapi_app.core.config import settings
from fastapi_app.core.timezone_utils import BEIJING_TZ, now_beijing
from fastapi_app.services.official_media_store import OfficialMediaStore

PLATFORMS = ("douyin", "xiaohongshu")
_ACCOUNT_TIMEOUT = 90
_LEASE_SECONDS = 180
_CHECK_SECONDS = 2

_SCHEMA = """
CREATE TABLE IF NOT EXISTS official_media_interaction_schedule (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    enabled INTEGER NOT NULL DEFAULT 1,
    interval_minutes INTEGER NOT NULL DEFAULT 5,
    next_run_at REAL,
    last_started_at REAL,
    last_finished_at REAL,
    last_result TEXT,
    run_token TEXT,
    lease_until REAL
);
INSERT OR IGNORE INTO official_media_interaction_schedule (id, next_run_at) VALUES (1, 0);
"""


class InteractionSyncSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: bool = Field(strict=True)
    interval_minutes: int = Field(strict=True, ge=1, le=1440)


def _iso(timestamp: Optional[float]) -> Optional[str]:
    if timestamp is None:
        return None
    return datetime.fromtimestamp(timestamp, tz=BEIJING_TZ).isoformat(timespec="seconds")


class InteractionSchedule:
    def __init__(self, db_path: Optional[Path | str] = None):
        self.db_path = Path(db_path or settings.DATABASE_PATH)

    def _connect(self) -> sqlite3.Connection:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(self.db_path, timeout=5)
        conn.row_factory = sqlite3.Row
        return conn

    def setup(self) -> None:
        with closing(self._connect()) as conn:
            conn.executescript(_SCHEMA)

    def status(self) -> dict[str, Any]:
        with closing(self._connect()) as conn:
            row = conn.execute(
                "SELECT * FROM official_media_interaction_schedule WHERE id = 1"
            ).fetchone()
        enabled = bool(row["enabled"])
        now = time.time()
        running = row["lease_until"] is not None and row["lease_until"] > now
        next_at = row["next_run_at"]
        if next_at is not None:
            next_at = max(next_at, now)
        return {
            "enabled": enabled,
            "interval_minutes": row["interval_minutes"],
            "last_started_at": _iso(row["last_started_at"]),
            "last_finished_at": _iso(row["last_finished_at"]),
            "next_run_at": _iso(next_at) if enabled else None,
            "running": running,
            "last_result": json.loads(row["last_result"]) if row["last_result"] else None,
        }

    def configure(self, config: InteractionSyncSettings) -> dict[str, Any]:
        with closing(self._connect()) as conn, conn:
            conn.execute(
                """
                UPDATE official_media_interaction_schedule
                SET next_run_at = CASE
                    WHEN NOT :enabled THEN NULL
                    WHEN NOT enabled THEN :now
                    WHEN interval_minutes != :interval THEN :now + :interval * 60
                    ELSE next_run_at
                END,
                enabled = :enabled, interval_minutes = :interval
                WHERE id = 1
                """,
                {"enabled": config.enabled, "interval": config.interval_minutes, "now": time.time()},
            )
        return self.status()

    def claim(self) -> Optional[str]:
        now = time.time()
        # A cheap read prevents write-lock contention every time the worker wakes.
        with closing(self._connect()) as conn:
            due = conn.execute(
                """SELECT 1 FROM official_media_interaction_schedule
                   WHERE id = 1 AND enabled = 1 AND next_run_at <= ?
                     AND (lease_until IS NULL OR lease_until <= ?)""",
                (now, now),
            ).fetchone()
            if due is None:
                return None
            token = secrets.token_hex(16)
            with conn:
                changed = conn.execute(
                    """
                    UPDATE official_media_interaction_schedule
                    SET run_token = :token, lease_until = :expires, last_started_at = :now,
                        next_run_at = :now + interval_minutes * 60
                    WHERE id = 1 AND enabled = 1 AND next_run_at <= :now
                      AND (lease_until IS NULL OR lease_until <= :now)
                    """,
                    {"token": token, "now": now, "expires": now + _LEASE_SECONDS},
                ).rowcount
            return token if changed else None

    def renew(self, token: str) -> bool:
        with closing(self._connect()) as conn, conn:
            now = time.time()
            return bool(conn.execute(
                """UPDATE official_media_interaction_schedule SET lease_until = ?
                   WHERE id = 1 AND enabled = 1 AND run_token = ? AND lease_until > ?""",
                (now + _LEASE_SECONDS, token, now),
            ).rowcount)

    def finish(self, token: str, result: dict[str, Any]) -> None:
        now = time.time()
        with closing(self._connect()) as conn, conn:
            conn.execute(
                """
                UPDATE official_media_interaction_schedule
                SET last_finished_at = :now, last_result = :result, run_token = NULL, lease_until = NULL,
                    next_run_at = CASE
                        WHEN enabled = 1 AND next_run_at <= :now THEN :now + interval_minutes * 60
                        ELSE next_run_at
                    END
                WHERE id = 1 AND run_token = :token
                """,
                {"now": now, "token": token, "result": json.dumps(result)},
            )


def _result() -> dict[str, Any]:
    return {
        "status": "no_accounts",
        "successful_accounts": 0,
        "failed_accounts": 0,
        "updated_works": 0,
        "platforms": {},
    }


async def _collect(schedule: InteractionSchedule, token: str, result: dict[str, Any]) -> None:
    from fastapi_app.services.creator_center_crawler import (
        _list_platform_accounts,
        collect_work_interactions,
        creator_collection_lock,
    )

    store = OfficialMediaStore(db_path=schedule.db_path)
    for platform in PLATFORMS:
        summary = {"successful_accounts": 0, "failed_accounts": 0, "updated_works": 0}
        result["platforms"][platform] = summary
        seen: set[str] = set()
        for account in _list_platform_accounts(platform):
            public_id = str(account.get("user_id") or "").strip()
            local_id = str(account.get("account_id") or account.get("id") or "").strip()
            if not public_id or not local_id or public_id in seen or account.get("status") != "valid":
                continue
            if not schedule.renew(token):
                result["status"] = "paused"
                return
            seen.add(public_id)
            try:
                async with asyncio.timeout(_ACCOUNT_TIMEOUT):
                    async with creator_collection_lock(platform, public_id):
                        samples = await collect_work_interactions(platform, account)
                        observed_at = now_beijing().isoformat(timespec="seconds")
                        updated = store.apply_work_interactions(
                            platform, public_id, samples, observed_at, analytics_account_id=local_id,
                            account_name=str(account.get("name") or account.get("original_name") or public_id),
                        )
                summary["successful_accounts"] += 1
                result["successful_accounts"] += 1
                summary["updated_works"] += updated
                result["updated_works"] += updated
            except Exception:
                summary["failed_accounts"] += 1
                result["failed_accounts"] += 1
                logger.warning("作品互动采集失败，平台 {}", platform)
    if result["failed_accounts"]:
        result["status"] = "partial" if result["successful_accounts"] else "failed"
    elif result["successful_accounts"]:
        result["status"] = "success"


@lru_cache(maxsize=8)
def _configured_schedule(db_path: str) -> InteractionSchedule:
    schedule = InteractionSchedule(db_path)
    schedule.setup()
    return schedule


def get_interaction_schedule() -> InteractionSchedule:
    return _configured_schedule(str(settings.DATABASE_PATH))


async def run_interaction_schedule(schedule: InteractionSchedule) -> None:
    """Use the persisted schedule. Late or interrupted cycles never build a backlog."""
    while True:
        try:
            token = schedule.claim()
            if token:
                result = _result()
                try:
                    await _collect(schedule, token, result)
                except asyncio.CancelledError:
                    result["status"] = "interrupted"
                    raise
                except Exception:
                    result["status"] = "failed"
                    logger.warning("作品互动采集任务执行失败")
                finally:
                    schedule.finish(token, result)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.warning("作品互动采集暂时无法读写调度状态")
        await asyncio.sleep(_CHECK_SECONDS)
