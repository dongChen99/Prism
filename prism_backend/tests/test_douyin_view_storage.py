"""Owner-scoped handling of unverified private Douyin plays, using synthetic rows only."""

import json
import sys
from types import SimpleNamespace

import pytest

from fastapi_app.services.official_media_store import OfficialMediaStore
from myUtils.analytics_db import (
    ensure_analytics_schema,
    get_analytics_summary,
    get_analytics_videos,
    upsert_video_analytics_by_key,
)


@pytest.fixture
def db(tmp_path, monkeypatch):
    # The second creator shares this nickname but is not in the local account list.
    accounts = [{"platform": "douyin", "user_id": "owner-A", "account_id": "local-A", "name": "same"}]
    manager = SimpleNamespace(list_flat_accounts=lambda: accounts)
    monkeypatch.setitem(sys.modules, "myUtils.cookie_manager", SimpleNamespace(cookie_manager=manager))
    return tmp_path / "stats.db"


def ingest(db, views, *, unverified=False, work="one", owner="owner-A", platform="douyin"):
    extra = {"viewsStatus": "private_zero_unverified", "reportedViews": 0} if unverified else {}
    receipt = OfficialMediaStore(db_path=db).ingest({
        "platform": platform,
        "publicAccountId": owner,
        "accountName": "same",
        "works": [{"workId": work, "views": views, "likes": 4, "extraMetrics": extra}],
    }, sync_to_analytics=True)
    assert receipt["syncedAnalytics"] == 1
    if unverified:
        assert extra["viewsStatus"] == "private_zero_unverified"


def generic(db, plays, owner="local-A"):
    upsert_video_analytics_by_key(
        db, platform="douyin", video_id="one",
        data={"account_id": owner, "play_count": plays, "raw_data": {"source": "generic"}},
    )


def check_both(db, plays, status):
    store = OfficialMediaStore(db_path=db)
    official, = store.list_works(platform="douyin", public_account_id="owner-A")["items"]
    analytics, = get_analytics_videos(db, platform="douyin", account_ids=["local-A"])
    assert official["views"] == analytics["playCount"] == plays
    for extra in (official["extraMetrics"], json.loads(analytics["rawData"])):
        assert extra.get("viewsStatus") == status
        assert extra.get("viewsSource") == ("historical" if status == "historical_positive" else None)
        assert extra.get("reportedViews") == (0 if status else None)


@pytest.mark.parametrize("initial", ["new", 0, None])
def test_private_zero_clears_only_unknown_plays(db, initial):
    if initial != "new":
        ingest(db, initial)
    ingest(db, None, unverified=True)
    ingest(db, None, unverified=True)
    generic(db, 0)
    ingest(db, None)  # Partial refresh without a new play count.
    check_both(db, None, "private_zero_unverified")
    store = OfficialMediaStore(db_path=db)
    detail = store.get_work_detail("douyin", "one")
    assert detail["views"] is None and detail["engagementRate"] is None
    assert detail["benchmarks"]["avgViews"] is None
    assert detail["benchmarks"]["viewsSampleSize"] == 0
    assert store.list_accounts("douyin")[0]["views_covered"] == 0
    summary = get_analytics_summary(db)
    assert summary["playsCovered"] == 0 and summary["avgPlayCount"] is None


def test_positive_survives_private_zero_and_is_superseded_by_new_reading(db):
    ingest(db, 67)
    generic(db, 0)
    check_both(db, 67, None)
    ingest(db, None, unverified=True)
    generic(db, 0)
    ingest(db, None)
    check_both(db, 67, "historical_positive")
    ingest(db, 83)
    check_both(db, 83, None)
    ingest(db, 0)  # An explicit zero from an ordinary creator work is still a real sample.
    check_both(db, 0, None)


def test_coverage_and_means_use_known_plays_including_real_zero(db):
    ingest(db, None, unverified=True)
    ingest(db, 100, work="two")
    ingest(db, 0, work="three")
    store = OfficialMediaStore(db_path=db)
    benchmark = store.get_work_detail("douyin", "one")["benchmarks"]
    assert benchmark["sampleSize"] == 3
    assert benchmark["viewsSampleSize"] == 2 and benchmark["avgViews"] == 50
    account, = store.list_accounts("douyin")
    assert account["views_covered"] == 2 and account["total_views"] == 100
    overview = store.overview(platform="douyin")
    platform = next(p for p in overview["platforms"] if p["key"] == "douyin")
    assert platform["analytics_plays_covered"] == platform["views_covered"] == 2
    assert overview["creator_center"]["views_covered"] == 2
    summary = get_analytics_summary(db)
    assert summary["playsCovered"] == 2 and summary["avgPlayCount"] == 50


@pytest.mark.parametrize("other", ["owner-B", "owner-a"])
def test_matches_only_explicit_owner_work_and_platform(db, other):
    ensure_analytics_schema(db)
    generic(db, 15, owner=None)
    ingest(db, 125, owner=other)
    ingest(db, 71, platform="channels")
    ingest(db, None, unverified=True)
    check_both(db, None, "private_zero_unverified")
    plays = {r["accountId"]: r["playCount"] for r in get_analytics_videos(db, platform="douyin")}
    assert plays == {None: 15, other: 125, "local-A": None}
    assert get_analytics_videos(db, platform="channels")[0]["playCount"] == 71
    ingest(db, 0, platform="channels")
    assert get_analytics_videos(db, platform="channels")[0]["playCount"] == 0


def test_numeric_string_owner_survives_legacy_integer_affinity(db):
    ingest(db, 0, owner="12345")
    ingest(db, None, owner="12345", unverified=True)
    generic(db, 0, owner="12345")
    analytics, = get_analytics_videos(db, account_ids=["12345"])
    assert analytics["playCount"] is None
    assert json.loads(analytics["rawData"])["viewsStatus"] == "private_zero_unverified"


def test_existing_analytics_only_positive_not_inferred_in_creator_table(db):
    ensure_analytics_schema(db)
    generic(db, 73)
    ingest(db, None, unverified=True)
    analytics, = get_analytics_videos(db)
    assert analytics["playCount"] == 73
    assert json.loads(analytics["rawData"])["viewsStatus"] == "historical_positive"
    assert OfficialMediaStore(db_path=db).get_work_detail("douyin", "one")["views"] is None
