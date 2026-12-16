"""Only synthetic statistics, no live platform requests or account data."""
import asyncio
from datetime import date, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from fastapi_app.services import creator_center_crawler as cc


def test_douyin_duplicates_are_not_independent_and_private_zero_is_unconfirmed():
    meta = {}
    assert cc._douyin_views(0, "0", True, meta) is None
    assert meta == {"viewsStatus": "private_zero_unverified", "reportedViews": 0, "reportedListViews": 0}
    assert cc._douyin_views(0, 0, False, {}) == 0
    assert cc._douyin_views(27, "27", True, {}) == 27
    assert cc._douyin_views(None, "17", True, {}) == 17
    assert cc._douyin_views(None, None, False, {}) is None


def test_profile_must_match_owner_and_zero_followers_is_a_valid_count():
    cc._check_creator_identity("bound", "internal", "bound")
    with pytest.raises(RuntimeError):
        cc._check_creator_identity("bound", "other")
    assert cc._xhs_followers({"red_num": "a", "fans_count": 0}, {"a"}) == 0
    assert cc._xhs_followers({"red_num": "b", "fans_count": 45}, {"a"}) is None
    assert cc._xhs_followers({"red_num": "a", "follow_count": 45}, {"a"}) is None


def test_xhs_metrics_by_id_and_posted_counters_have_priority():
    works = {"a": {"views": 50, "likes": 4}, "b": {"views": 20}}
    reports = {"other": {"read_count": 80, "imp_count": 150}, "a": {
        "read_count": 1, "like_count": 0, "imp_count": 93, "coverClickRate": 0.132,
        "view_time_avg": 5, "increase_fans_count": 0, "danmaku_count": 0,
    }}
    assert cc._xhs_apply_analysis(works, reports) == 1
    assert set(works) == {"a", "b"} and works["b"] == {"views": 20}
    assert works["a"]["views"] == 50 and works["a"]["likes"] == 4
    assert works["a"]["extraMetrics"] == {"exposureCount": 93, "coverCtr": 13.2,
                                           "avgPlayTimeSec": 5, "followCount": 0, "danmaku": 0}
    assert cc._pct("0.7%") == 0.7


def test_douyin_short_dashboard_is_loaded_even_with_long_series(monkeypatch):
    class Client:
        def __init__(self, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

        async def get(self, url, **kwargs):
            if url.endswith("/work_list"):
                return SimpleNamespace(status_code=200, json=lambda: {"status_code": 0, "aweme_list": []})
            metric = "total_fans_cnt" if url.endswith("=180") else "new_fans_cnt" if "/fans?" in url else "play_cnt"
            sample = {"english_metric_name": metric, "trends": [
                {"date_time": "20261010", "douyin_value": 7 if metric == "play_cnt" else 0},
            ]}
            return SimpleNamespace(status_code=200, json=lambda: {"metrics": [sample]})

    monkeypatch.setattr(cc.httpx, "AsyncClient", Client)
    monkeypatch.setattr(cc, "_read_cookie_for", lambda *_: {})
    monkeypatch.setattr(cc, "_extract_cookie_header", lambda *_: "placeholder")
    monkeypatch.setattr(cc, "OfficialMediaStore", lambda: SimpleNamespace(has_collected_works=lambda **_: False))
    day = asyncio.run(cc.crawl_douyin_account({"user_id": "test"}))["daily"][0]
    assert day["views"] == 7
    assert day["followersTotal"] == 0
    assert day["extraMetrics"]["newFollowers"] == 0


def test_supported_window_keeps_end_date(monkeypatch):
    start = SimpleNamespace(count=AsyncMock(return_value=1), input_value=AsyncMock(return_value="2026-10-01"),
                            fill=AsyncMock(), press=AsyncMock())
    end = SimpleNamespace(count=AsyncMock(return_value=1), input_value=AsyncMock(return_value="2026-10-31"))
    page = SimpleNamespace(locator=Mock(side_effect=[start, end]), expect_response=Mock(return_value=AsyncMock()))
    monkeypatch.setattr(cc.asyncio, "sleep", AsyncMock())
    asyncio.run(cc._xhs_expand_analysis(page, {"a": {}}, [1]))
    assert start.fill.await_args.args[0] == (date(2026, 10, 31) - timedelta(days=179)).isoformat()
    assert start.press.await_args.args[0] == "Enter"
