"""Offline regression tests for the creator center's published list and daily metrics."""
import asyncio
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from fastapi_app.services import creator_center_crawler as cc


def test_xhs_dates_are_shanghai_local():
    for raw in (1704038400000, 1704038400, "20240101", "2023-12-31T16:00:00Z"):
        assert cc._xhs_datetime(raw).isoformat() == "2024-01-01T00:00:00"
    assert cc._xhs_datetime("2024-01-01 17:05").isoformat() == "2024-01-01T17:05:00"
    for raw in (None, "", "20240231", "unknown"):
        assert cc._xhs_datetime(raw) is None


def test_xhs_daily_does_not_overwrite_reads_with_impressions_or_visits():
    days = {}
    def point(n):
        return [{"date": 1704038400000, "count": n}]
    cc._merge_xhs_daily({"thirty": {
        "view_list": point(5), "home_view_list": point(3), "view_time_list": point(80),
        "avg_view_time_list": point(11), "impl_count_list": point(30),
        "net_rise_fans_count_list": point(-2), "loss_fans_count_list": point(2),
        "rise_fans_list": point(0), "publish_note_num_list": point(1),
        "like_list": point(0), "collect_list": point(1), "share_list": point(1),
        "comment_list": point(2), "unknown_list": point(23),
    }, "seven": {"view_list": point(900)}}, days)
    assert days == {"2024-01-01": {
        "statDate": "2024-01-01", "views": 5, "likes": 0, "comments": 2, "shares": 1,
        "favorites": 1, "netFollowers": -2,
        "extraMetrics": {"profileVisits": 3, "exposureCount": 30, "newFollowers": 0,
                         "unfollows": 2, "publishedPosts": 1},
    }}


def test_xhs_daily_skips_missing_invalid_and_unsupported_series():
    days = {}
    cc._merge_xhs_daily({"thirty": {"view_list": [None, {"date": "bad", "count": 9}]},
                         "seven": {"view_list": [{"day": "20240102", "value": 0}],
                                   "total_fans_list": [{"day": "20240102"}]}}, days)
    assert days == {"2024-01-02": {"statDate": "2024-01-02", "views": 0, "extraMetrics": {}}}


def test_xhs_scroll_stops_when_complete_or_stalled():
    works = {"initial": {}}
    panel = SimpleNamespace(evaluate_all=AsyncMock(return_value=True))
    page = SimpleNamespace(locator=Mock(return_value=panel))
    def more(_):
        works["next"] = {}
    with patch.object(cc.asyncio, "sleep", new=AsyncMock(side_effect=more)):
        asyncio.run(cc._load_more_xhs_notes(page, works, 2))
        assert panel.evaluate_all.await_count == 1
        asyncio.run(cc._load_more_xhs_notes(page, works, 2))
        assert panel.evaluate_all.await_count == 1
        asyncio.run(cc._load_more_xhs_notes(page, works, 3))
        assert panel.evaluate_all.await_count == 2
