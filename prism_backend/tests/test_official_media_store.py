import sqlite3
import sys
from contextlib import closing
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from fastapi_app.services.official_media_store import OfficialMediaStore
from myUtils.analytics_db import ensure_analytics_schema


def test_ingest_deep_creator_metrics_and_idempotency(tmp_path):
    db_file = tmp_path / "official_media.db"
    store = OfficialMediaStore(db_path=db_file)

    # 1. Ingest Douyin with 5s completion -> auto-derives 5s bounce rate
    dy_payload = {
        "runId": "run-dy-1",
        "platform": "douyin",
        "publicAccountId": "dy_brand_001",
        "accountName": "测试抖音官号",
        "collectorVersion": "1.3.0",
        "works": [
            {
                "workId": "740000000001",
                "title": "抖音深度测试视频",
                "workUrl": "https://www.douyin.com/video/740000000001",
                "publishedAt": "2026-12-01T10:00:00",
                "views": 120000,
                "likes": 4500,
                "comments": 320,
                "shares": 210,
                "favorites": 890,
                "extraMetrics": {
                    "completionRate5s": 62.5,
                    "bounceRate2s": 18.2,
                    "fullPlayRate": 24.8,
                    "avgPlayTimeSec": 19.4,
                    "followCount": 145,
                },
            }
        ],
        "daily": [
            {
                "statDate": "2026-12-01",
                "views": 50000,
                "likes": 2000,
                "comments": 120,
                "shares": 80,
                "followersTotal": 85000,
                "netFollowers": 310,
                "extraMetrics": {"newFollowers": 360, "unfollows": 50, "profileVisits": 1240},
            }
        ],
    }
    receipt1 = store.ingest(dy_payload, sync_to_analytics=True)
    assert receipt1["works"] == {"total": 1, "inserted": 1, "updated": 0}
    assert receipt1["daily"] == {"total": 1, "inserted": 1, "updated": 0}
    assert receipt1["syncedAnalytics"] == 1

    # Re-ingest same work -> idempotent update
    receipt2 = store.ingest(dy_payload, sync_to_analytics=True)
    assert receipt2["works"] == {"total": 1, "inserted": 0, "updated": 1}
    assert receipt2["daily"] == {"total": 1, "inserted": 0, "updated": 1}

    # 2. Check single-work professional diagnostics & derived 5s bounce rate
    detail = store.get_work_detail("douyin", "740000000001")
    assert detail is not None
    assert detail["completionRate5s"] == 62.5
    assert detail["bounceRate5s"] == 37.5
    assert detail["bounceRate2s"] == 18.2
    assert detail["fullPlayRate"] == 24.8
    assert detail["avgPlayTimeSec"] == 19.4
    assert detail["followCount"] == 145
    assert detail["benchmarks"]["sampleSize"] == 1

    # 3. Ingest Channels (real play count + fullPlayRate) & Xiaohongshu (CTR + exposure) & Bilibili (coin/danmaku)
    ch_receipt = store.ingest(
        {
            "platform": "channels",
            "publicAccountId": "sph_test_01",
            "accountName": "测试视频号",
            "works": [
                {
                    "workId": "ch_work_1",
                    "title": "视频号深度视频",
                    "publishedAt": "2026-12-02T09:00:00",
                    "views": 88000,
                    "likes": 1200,
                    "comments": 90,
                    "shares": 650,
                    "favorites": 980,
                    "extraMetrics": {"fullPlayRate": 31.2, "avgPlayTimeSec": 26.5, "followCount": 88},
                }
            ],
            "daily": [],
        },
        sync_to_analytics=True,
    )
    assert ch_receipt["syncedAnalytics"] == 1

    xhs_receipt = store.ingest(
        {
            "platform": "xiaohongshu",
            "publicAccountId": "xhs_01",
            "accountName": "测试小红书",
            "works": [
                {
                    "workId": "note_01",
                    "title": "小红书封面CTR测试",
                    "publishedAt": "2026-12-02T12:00:00",
                    "views": 18500,
                    "likes": 620,
                    "comments": 45,
                    "favorites": 710,
                    "shares": 33,
                    "extraMetrics": {"exposureCount": 95000, "coverCtr": 19.47, "avgPlayTimeSec": 14.2, "followCount": 42},
                }
            ],
            "daily": [],
        },
        sync_to_analytics=True,
    )
    assert xhs_receipt["works"]["inserted"] == 1

    bili_receipt = store.ingest(
        {
            "platform": "bilibili",
            "publicAccountId": "123456",
            "accountName": "测试B站官号",
            "followersTotal": 42000,
            "works": [
                {
                    "workId": "BV1xx411c7mD",
                    "title": "B站硬币弹幕测试",
                    "publishedAt": "2026-12-03T15:00:00",
                    "views": 54000,
                    "likes": 3200,
                    "comments": 210,
                    "shares": 180,
                    "favorites": 1400,
                    "extraMetrics": {"coin": 850, "danmaku": 430, "fullPlayRate": 41.0},
                }
            ],
            "daily": [
                {
                    "statDate": "2026-12-03",
                    "views": 12000,
                    "likes": 600,
                    "netFollowers": 95,
                    "followersTotal": 42000,
                    "extraMetrics": {"coins": 220, "danmaku": 110},
                }
            ],
        },
        sync_to_analytics=True,
    )
    assert bili_receipt["works"]["inserted"] == 1

    # 4. Verify overview aggregations
    ov = store.overview(days=30)
    cc = ov["creator_center"]
    assert cc["accounts_count"] == 4
    assert cc["works_count"] == 4
    assert cc["bounce_5s_covered"] == 1
    assert cc["ctr_covered"] == 1
    assert cc["full_play_covered"] == 3
    assert cc["coin_covered"] == 1
    assert cc["followers_total"] == 127000

    # 5. Verify daily & runs
    daily = store.daily_series(days=30)
    assert len(daily) == 2
    runs = store.list_runs()
    assert len(runs) == 5


def test_zero_followers_overrides_older_values_without_filling_missing_days(tmp_path):
    db = tmp_path / "followers.db"
    store = OfficialMediaStore(db_path=db)
    account = {"platform": "douyin", "publicAccountId": "zero", "accountName": "零值测试"}
    store.ingest({**account, "followersTotal": 9, "daily": [
        {"statDate": "2026-12-02", "followersTotal": 9, "netFollowers": 2},
    ]}, sync_to_analytics=False)
    store.ingest({**account, "daily": [
        {"statDate": "2026-12-01", "followers_total": 8, "net_followers": -1},
        {"stat_date": "2026-12-02", "followersTotal": 0, "netFollowers": 0},
        {"statDate": "2026-12-03", "views": 20},
    ]}, sync_to_analytics=False)
    assert store.list_accounts()[0]["followers_total"] == 0
    # The daily aggregate can coalesce NULL to zero. Verify the actual stored values.
    with closing(sqlite3.connect(db)) as conn:
        assert conn.execute(
            "SELECT followers_total, net_followers FROM official_media_daily ORDER BY stat_date"
        ).fetchall() == [(8, -1), (0, 0), (None, None)]


def test_top_level_follower_zero_has_priority_over_alias_and_daily(tmp_path):
    store = OfficialMediaStore(db_path=tmp_path / "account.db")
    account = {"platform": "bilibili", "publicAccountId": "new", "accountName": "新账号"}
    store.ingest({**account, "followersTotal": None, "followers_total": 5}, sync_to_analytics=False)
    assert store.list_accounts()[0]["followers_total"] == 5
    store.ingest({
        **account, "followersTotal": 0, "followers_total": 5,
        "daily": [{"statDate": "2026-12-01", "followersTotal": 6}],
    }, sync_to_analytics=False)
    assert store.list_accounts()[0]["followers_total"] == 0


def test_daily_series_anchors_to_latest_stat_date_for_exact_n_days(tmp_path):
    """7天窗口按最新有数据的日期回推满 7 天（闭区间），不会因同步滞后只剩 5 栏，也不会在当天有数据时多出第 8 栏。"""
    from datetime import date, timedelta

    store = OfficialMediaStore(db_path=tmp_path / "daily_window.db")
    latest = date.today() - timedelta(days=3)
    daily_rows = [
        {
            "statDate": (latest - timedelta(days=offset)).strftime("%Y-%m-%d"),
            "views": 100 + offset,
            "netFollowers": 10,
        }
        for offset in range(10)
    ]
    store.ingest(
        {
            "platform": "douyin",
            "publicAccountId": "dy_window_test",
            "accountName": "测试抖音号",
            "daily": daily_rows,
        },
        sync_to_analytics=False,
    )

    series_7 = store.daily_series(days=7, platform="douyin", public_account_id="dy_window_test")
    assert len(series_7) == 7
    assert series_7[0]["statDate"] == (latest - timedelta(days=6)).strftime("%Y-%m-%d")
    assert series_7[-1]["statDate"] == latest.strftime("%Y-%m-%d")

    ov_7 = store.overview(days=7, platform="douyin")
    assert ov_7["creator_center"]["daily_days"] == 7
    assert ov_7["creator_center"]["net_followers"] == 70

    # 当最新日期就是今天时，7天也应严格返回 7 天而非 8 天
    today = date.today()
    store.ingest(
        {
            "platform": "douyin",
            "publicAccountId": "dy_today_test",
            "accountName": "测试今日抖音号",
            "daily": [
                {"statDate": (today - timedelta(days=offset)).strftime("%Y-%m-%d"), "views": 50}
                for offset in range(10)
            ],
        },
        sync_to_analytics=False,
    )
    series_today_7 = store.daily_series(days=7, platform="douyin", public_account_id="dy_today_test")
    assert len(series_today_7) == 7
    assert series_today_7[0]["statDate"] == (today - timedelta(days=6)).strftime("%Y-%m-%d")
    assert series_today_7[-1]["statDate"] == today.strftime("%Y-%m-%d")


def test_daily_series_keeps_unknown_metrics_distinct_from_zero(tmp_path):
    store = OfficialMediaStore(db_path=tmp_path / "daily.db")
    store.ingest({
        "platform": "douyin", "publicAccountId": "first", "accountName": "测试",
        "daily": [
            {"statDate": "2026-12-01", "followersTotal": 5},
            {"statDate": "2026-12-02", "views": 0, "likes": 0, "netFollowers": -1},
        ],
    }, sync_to_analytics=False)
    first, second = store.daily_series(platform="douyin")
    assert first["views"] is None and first["likes"] is None and first["netFollowers"] is None
    assert second["views"] == second["likes"] == 0 and second["netFollowers"] == -1
    assert first["followersTotal"] == 5 and second["followersTotal"] is None
    summary = store.overview(platform="douyin")["creator_center"]
    assert summary["daily_views"] == 0 and summary["daily_likes"] == 0
    assert summary["daily_comments"] is None and summary["profile_visits"] is None
    store.ingest({
        "platform": "douyin", "publicAccountId": "second", "accountName": "测试",
        "daily": [{"statDate": "2026-12-01", "views": 6}],
    }, sync_to_analytics=False)
    combined = store.daily_series(platform="douyin")[0]
    assert combined["accountsReporting"] == 2 and combined["views"] == 6 and combined["likes"] is None


def test_incremental_collection_requires_same_account_version_and_works(tmp_path):
    store = OfficialMediaStore(db_path=tmp_path / "versions.db")
    account = {"platform": "douyin", "public_account_id": "first", "collector_version": "v2"}
    payload = {"platform": "douyin", "publicAccountId": "first", "accountName": "测试", "collectorVersion": "v2"}
    store.ingest(payload, sync_to_analytics=False)
    assert not store.has_collected_works(**account)
    store.ingest({**payload, "works": [{"workId": "sample", "views": 5}]}, sync_to_analytics=False)
    assert store.has_collected_works(**account)
    for other in ({"platform": "channels"}, {"public_account_id": "second"}, {"collector_version": "v3"}):
        assert not store.has_collected_works(**{**account, **other})


def test_interaction_sync_archives_changes_and_patches_matching_owner_only(tmp_path):
    database = tmp_path / "interactions.db"
    store = OfficialMediaStore(database)
    ensure_analytics_schema(database)
    for account in ("public-owner", "other-owner"):
        store.ingest({
            "platform": "douyin",
            "publicAccountId": account,
            "accountName": "测试",
            "works": [{"workId": "sample", "likes": 8, "comments": 5, "views": 20, "shares": 4}],
        }, sync_to_analytics=False)
    with sqlite3.connect(database) as conn:
        conn.executemany(
            """
            INSERT INTO video_analytics (platform, video_id, account_id, like_count, comment_count,
                play_count, share_count, last_updated, raw_data)
            VALUES ('douyin', 'sample', ?, 8, 5, 20, 4, '2026-12-01', '{}')
            """,
            [("local-owner",), ("other-local",), (None,)],
        )

    def observe(time, **values):
        return store.apply_work_interactions(
            "douyin", "public-owner", [{"workId": "sample", **values}], f"2026-12-16T{time}+08:00",
            analytics_account_id="local-owner",
        )

    assert observe("12:00:00", likes=8, comments=5) == 1
    assert observe("12:05:00", likes=8, comments=5) == 1
    assert observe("12:10:00", likes=0, comments=None) == 1
    assert observe("12:15:00", likes=True, comments=-1) == 0
    assert observe("12:07:00", likes=10, comments=10) == 0
    assert store.apply_work_interactions(
        "douyin", "public-owner", [{"workId": "missing", "likes": 4}], "2026-12-16T12:15:00+08:00"
    ) == 0

    changed, baseline = store.list_work_interactions("douyin", "public-owner", "sample")
    assert (changed["likes"], changed["comments"]) == (0, 5)
    assert (baseline["likes"], baseline["comments"]) == (8, 5)
    assert baseline["observed_at"] == "2026-12-16 12:00:00.000000"
    assert baseline["last_observed_at"] == "2026-12-16 12:05:00.000000"
    assert store.list_work_interactions("douyin", "other-owner", "sample") == []

    with closing(sqlite3.connect(database)) as conn:
        assert conn.execute(
            "SELECT likes, comments, views, shares FROM official_media_works ORDER BY id"
        ).fetchall() == [(0, 5, 20, 4), (8, 5, 20, 4)]
        assert conn.execute(
            "SELECT like_count, comment_count, play_count, share_count, last_updated, raw_data FROM video_analytics ORDER BY id"
        ).fetchall() == [(0, 5, 20, 4, '2026-12-01', '{}'), (8, 5, 20, 4, '2026-12-01', '{}'),
                        (8, 5, 20, 4, '2026-12-01', '{}')]

    assert store.clear_works(platform="douyin") == 2
    with closing(sqlite3.connect(database)) as conn:
        assert conn.execute("SELECT COUNT(*) FROM official_media_work_interactions").fetchone()[0] == 0


def test_interaction_sync_can_discover_confirmed_published_works_without_faking_metrics(tmp_path):
    database = tmp_path / "new_works.db"
    store = OfficialMediaStore(database)
    assert store.apply_work_interactions("xiaohongshu", "public", [
        {"workId": "published", "publishStatus": "已发布", "publishedAt": "2026-12-15T11:23:00",
         "title": "", "likes": 0, "comments": None},
        {"workId": "draft", "publishStatus": "草稿", "publishedAt": "2026-12-15T11:23:00", "likes": 0},
        {"workId": "no-date", "publishStatus": "已发布", "likes": 0},
        {"workId": "future", "publishStatus": "已发布", "publishedAt": "2026-12-17T11:23:00", "likes": 0},
    ], "2026-12-16T12:00:00+08:00", analytics_account_id="local", account_name="测试") == 1

    detail = store.get_work_detail("xiaohongshu", "published")
    assert detail["likes"] == 0 and detail["comments"] is None
    assert detail["views"] is None and detail["shares"] is None
    assert store.list_works(platform="xiaohongshu")["total"] == 1
    assert store.list_accounts(platform="xiaohongshu")[0]["works_count"] == 1
    with closing(sqlite3.connect(database)) as conn:
        assert conn.execute(
            "SELECT account_id, like_count, comment_count, play_count, share_count FROM video_analytics"
        ).fetchall() == [("local", 0, None, None, None)]
