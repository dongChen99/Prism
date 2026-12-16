"""Run the publish task locally with a fake uploader and no broker or browser."""
import sys
import unittest
from contextlib import ExitStack, nullcontext
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from celery.exceptions import Retry

from fastapi_app.services import runtime_lock_service as locks
from fastapi_app.tasks import publish_tasks as tasks


class PublishRuntimeGuardTests(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.lock = Mock()
        self.upload = Mock()
        self.upload.return_value.handle_single_publish = AsyncMock(return_value={"saved_as": "preview"})
        stack.enter_context(patch.dict(sys.modules, {
            "myUtils.batch_publish_service": SimpleNamespace(BatchPublishService=self.upload),
        }))
        stack.enter_context(patch.object(tasks, "workspace_mismatch", return_value=None))
        stack.enter_context(patch.object(tasks, "task_state_manager", Mock(get_task_state=Mock(return_value={}))))
        stack.enter_context(patch.object(tasks.concurrency_controller, "acquire", return_value=nullcontext()))
        stack.enter_context(patch.object(tasks, "_claim_execution", return_value=True))
        self.release = stack.enter_context(patch.object(tasks, "_release_execution"))
        self.manual = stack.enter_context(patch.object(tasks, "_save_to_manual_tasks"))
        stack.enter_context(patch.object(locks, "get_runtime_lock_service", return_value=self.lock))
        self.heartbeat = stack.enter_context(patch.object(locks, "LockHeartbeat"))
        self.task = tasks.publish_single_task
        self.task.push_request(id="offline-task", retries=0)
        stack.callback(self.task.pop_request)
        self.retry = stack.enter_context(patch.object(self.task, "retry", side_effect=Retry()))
        self.data = {"account_id": "offline-account", "platform": 3}

    def test_unavailable_lock_blocks_upload_and_requires_manual_retry(self):
        self.lock.acquire_or_raise.side_effect = locks.RuntimeLockUnavailable("offline")
        with self.assertRaises(locks.RuntimeLockUnavailable):
            self.task.run(self.data)
        self.upload.assert_not_called()
        self.heartbeat.assert_not_called()
        self.lock.release.assert_not_called()
        self.manual.assert_called_once()
        self.retry.assert_not_called()

    def test_invalid_receipt_cannot_start_upload(self):
        for receipt in (None, {}, {"token": ""}):
            with self.subTest(receipt=receipt):
                self.lock.acquire_or_raise.return_value = receipt
                with self.assertRaises(locks.RuntimeLockUnavailable):
                    self.task.run(self.data)
        self.upload.assert_not_called()
        self.lock.release.assert_not_called()

    def test_busy_account_still_requeues(self):
        self.lock.acquire_or_raise.side_effect = locks.RuntimeLockConflict("offline-account", {})
        with self.assertRaises(Retry):
            self.task.run(self.data)
        self.upload.assert_not_called()
        self.release.assert_called_once_with("offline-task")
        self.retry.assert_called_once()
        self.manual.assert_not_called()

    def test_valid_lock_allows_one_call_and_is_released(self):
        self.lock.acquire_or_raise.return_value = {"token": "fixture"}
        self.assertEqual(self.task.run(self.data), {"saved_as": "preview"})
        self.upload.return_value.handle_single_publish.assert_awaited_once_with(self.data)
        self.heartbeat.return_value.start.assert_called_once()
        self.heartbeat.return_value.stop.assert_called_once()
        self.lock.release.assert_called_once_with("offline-account", "fixture")
