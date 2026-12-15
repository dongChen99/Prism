"""Reproduce the DouYinNote preview defect at 04a2e178, offline.

Run with Python 3.10+ from the project root:
    python -B prism_backend/scripts/dev/diagnose_douyin_note_preview.py -v

A passing diagnostic confirms the known failure, not a successful preview.
Keep this outside the regression suite so a future fix can remove it.
"""

import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch


class DouyinNotePreviewDiagnostic(unittest.IsolatedAsyncioTestCase):
    async def test_known_missing_note_settings(self):
        """Known issue: the note form stops at set_collection before preview."""
        backend = Path(__file__).resolve().parents[2]
        with TemporaryDirectory() as tmp:
            # Import the actual uploader and base classes. Isolate side effects
            # from config, logging, browser drivers and package initialization.
            deps = {name: MagicMock() for name in (
                "utils.automation_provider", "utils.base_social_media",
                "utils.login_qrcode", "utils.log", "myUtils.browser_context",
                "myUtils.publish_page_controls", "platforms.douyin.schedule_tz",
            )}
            deps["config.conf"] = SimpleNamespace(
                BASE_DIR=Path(tmp), DEBUG_MODE=False,
                LOCAL_CHROME_HEADLESS=True, LOCAL_CHROME_PATH="",
            )
            with patch.object(sys, "path", [str(backend), *sys.path]), patch.dict(sys.modules, deps):
                from uploader.douyin_uploader.main_refactored import DouYinNote, DouYinVideo

                note = DouYinNote(["offline.png"], "离线图文", [], 0, "", preview_only=True)
                note.dismiss_version_prompt = AsyncMock()
                note.fill_title_and_description = AsyncMock()
                note._handle_browser_permission = AsyncMock()
                page = MagicMock()
                page.get_by_text.return_value.click = AsyncMock()
                page.locator.return_value.set_input_files = AsyncMock()
                page.wait_for_timeout = AsyncMock()
                page.wait_for_url = AsyncMock()

                for method in (
                    "set_collection", "set_mount_object", "set_hotspot",
                    "set_who_can_see", "set_save_permission",
                ):
                    with self.subTest(method=method), patch("asyncio.sleep", new_callable=AsyncMock):
                        self.assertTrue(callable(getattr(DouYinVideo, method)))
                        with self.assertRaises(AttributeError) as error:
                            await note.upload_note_content(page)
                        self.assertIs(error.exception.obj, note)
                        self.assertEqual(error.exception.name, method)
                        page.get_by_role.assert_not_called()
                        self.assertIsNone(note.preview_result)
                        self.assertIsNone(note.draft_result)
                        print(f"Reproduced {error.exception}")
                        # Only the first failure occurs without intervention.
                        # Stub just that missing method to expose the next one.
                        setattr(note, method, AsyncMock(return_value=True))


if __name__ == "__main__":
    unittest.main()
