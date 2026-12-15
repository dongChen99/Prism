"""Offline creator-data checks. From the repository root:

    python3 -I -B prism_backend/tests/test_phase_zero_creator_data.py -v

Only synthetic accounts and normalized crawler payloads enter the real dispatcher,
official media store and analytics queries. No browser or platform is contacted.
"""

import logging
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch


# Official store key -> account provider, analytics key, sample work metrics.
CASES = {
    "douyin": ("douyin", "douyin", {"completionRate5s": 61.5, "followCount": 4}),
    "xiaohongshu": ("xiaohongshu", "xiaohongshu", {"coverCtr": 6.2, "exposureCount": 7200}),
    "channels": ("tencent", "channels", {"fullPlayRate": 39.5, "avgPlayTimeSec": 13.4}),
    "wechat": ("wechat_mp", "wechat_mp", {"shares": 7, "favorites": 3}),
}


class CreatorDataTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        # Keep imports independent of .env, runtime files and the HTTP client.
        backend = str(Path(__file__).resolve().parents[1])
        sys.path.insert(0, backend)
        cls.addClassCleanup(sys.path.remove, backend)
        modules = patch.dict(sys.modules, {
            "fastapi_app.core.config": SimpleNamespace(settings=SimpleNamespace()),
            "fastapi_app.core.timezone_utils": None,  # analytics_db has a standalone fallback
            "httpx": SimpleNamespace(),
            "loguru": SimpleNamespace(logger=logging.getLogger(__name__)),
        })
        modules.start()
        cls.addClassCleanup(modules.stop)
        from fastapi_app.services import creator_center_crawler
        from myUtils import analytics_db

        cls.crawler = creator_center_crawler
        cls.analytics = analytics_db

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db = Path(tmp.name) / "creator.db"
        self.store = self.crawler.OfficialMediaStore(db_path=self.db)
        self.accounts = [
            {"account_id": f"{platform}-{owner}", "platform": provider,
             "user_id": owner, "name": "同名测试号"}
            for platform, (provider, _, _) in CASES.items()
            for owner in ("A", "B")
        ]
        manager = SimpleNamespace(list_flat_accounts=lambda: self.accounts)
        cookies = patch.dict(sys.modules, {
            "myUtils.cookie_manager": SimpleNamespace(cookie_manager=manager)
        })
        cookies.start()
        self.addCleanup(cookies.stop)

    async def collect(self, platform, owner, views, **metrics):
        account_id = f"{platform}-{owner}"
        payload = {
            "platform": platform,
            "publicAccountId": owner,
            "accountName": "同名测试号",
            "works": [{"workId": "same-work", "title": "同标题", "views": views, **metrics}],
            "daily": [{"statDate": "2026-12-01", "views": views}],
        }
        fetch = AsyncMock(return_value=payload)
        self.assertIn(platform, self.crawler._CRAWLERS)
        with patch.dict(self.crawler._CRAWLERS, {platform: fetch}, clear=True):
            result = await self.crawler.run_local_creator_crawl(
                platform=platform, account_ids=[account_id], db_path=str(self.db)
            )
        self.assertEqual(result["errors"], [])
        self.assertEqual(result["success_accounts"], 1)
        fetch.assert_awaited_once()
        self.assertEqual(fetch.await_args.args[0]["account_id"], account_id)
        receipt = result["results"][0]["receipt"]
        self.assertEqual(receipt["syncedAnalytics"], 1)
        return receipt

    async def test_four_platforms_two_owners_and_recollection(self):
        for index, (platform, (_, _, metrics)) in enumerate(CASES.items(), start=1):
            with self.subTest(platform=platform):
                for owner in ("A", "B"):
                    fields = metrics if platform == "wechat" else {"extraMetrics": metrics}
                    receipt = await self.collect(platform, owner, index * 100, **fields)
                    self.assertEqual(receipt["works"]["inserted"], 1)
                    self.assertEqual(receipt["daily"]["inserted"], 1)
                receipt = await self.collect(platform, "A", index * 100 + 1)
                self.assertEqual(receipt["works"]["updated"], 1)
                self.assertEqual(receipt["daily"]["updated"], 1)

        self.assertEqual(self.store.counts(), {"accounts": 8, "works": 8, "daily": 8, "runs": 12})
        self.assertEqual(len(self.analytics.get_analytics_videos(self.db)), 8)
        for index, (platform, (_, analytics_key, metrics)) in enumerate(CASES.items(), start=1):
            for owner in ("A", "B"):
                with self.subTest(platform=platform, owner=owner):
                    expected = index * 100 + (1 if owner == "A" else 0)
                    filters = {"platform": platform, "public_account_id": owner}
                    work, = self.store.list_works(**filters)["items"]
                    day, = self.store.daily_series(**filters)
                    self.assertEqual(work["publicAccountId"], owner)
                    self.assertEqual(work["views"], expected)
                    self.assertEqual(day["views"], expected)
                    for field, value in metrics.items():
                        self.assertEqual(work[field], value)
                    row, = self.analytics.get_analytics_videos(
                        self.db, platform=analytics_key, account_ids=[f"{platform}-{owner}"]
                    )
                    self.assertEqual(row["playCount"], expected)
                    self.assertEqual(row["videoId"], "same-work")

    async def test_missing_values_and_explicit_zero(self):
        await self.collect("channels", "A", None, likes=0)
        work = self.store.get_work_detail("channels", "same-work")
        self.assertIsNone(work["views"])
        self.assertEqual(work["likes"], 0)
        self.assertIsNone(work["engagementRate"])
        # The general analytics table defaults a missing first count to zero.
        row, = self.analytics.get_analytics_videos(self.db)
        self.assertEqual(row["playCount"], 0)

        await self.collect("channels", "A", 23, likes=4)
        await self.collect("channels", "A", None, likes=0)
        work = self.store.get_work_detail("channels", "same-work")
        row, = self.analytics.get_analytics_videos(self.db)
        self.assertEqual((work["views"], work["likes"]), (23, 0))
        self.assertEqual((row["playCount"], row["likeCount"]), (23, 0))

    async def test_one_failed_account_does_not_block_the_next(self):
        async def fetch(account):
            if account["user_id"] == "A":
                raise RuntimeError("fixture unavailable")
            return {
                "platform": "douyin", "publicAccountId": "B", "accountName": account["name"],
                "works": [{"workId": "same-work", "views": 12}],
            }

        with patch.dict(self.crawler._CRAWLERS, {"douyin": fetch}, clear=True), \
                patch.object(self.crawler, "logger"):
            result = await self.crawler.run_local_creator_crawl(
                platform="douyin", db_path=str(self.db)
            )
        self.assertEqual(result["total_accounts"], 2)
        self.assertEqual(result["failed_accounts"], 1)
        self.assertEqual(result["success_accounts"], 1)
        self.assertEqual(result["errors"][0]["account_id"], "douyin-A")
        account, = self.store.list_accounts()
        self.assertEqual(account["public_account_id"], "B")
        self.assertEqual(account["total_views"], 12)


if __name__ == "__main__":
    unittest.main()
