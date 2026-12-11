"""Deterministic tests for streamed Aiogram upload progress handling."""

import asyncio
import os
import sys
import tempfile
import types
import unittest
from unittest.mock import AsyncMock, Mock, patch

# Import the application without reading local credentials or .env values.
_test_config = types.ModuleType("config")
_test_config.get_settings = lambda: types.SimpleNamespace(
    bot_token="123456789:ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghi",
    enable_cleanup=True,
    enable_api=False,
    admin_id=0,
    admin_username="test-admin",
    admin_password_salt="",
    admin_password_hash="",
    admin_secret_key="test-only-secret",
)
_previous_config = sys.modules.get("config")
sys.modules["config"] = _test_config
try:
    import main as app_main  # noqa: E402
    from app.utils.upload_progress import ProgressInputFile, UploadProgress, send_with_progress  # noqa: E402
finally:
    if _previous_config is None:
        sys.modules.pop("config", None)
    else:
        sys.modules["config"] = _previous_config


class UploadProgressTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = os.path.join(self.temp.name, "media.bin")
        with open(self.path, "wb") as media:
            media.write(b"0123456789")
        self.status = Mock()
        self.status.edit_text = AsyncMock()

    async def read_all(self, input_file):
        chunks = []
        async for chunk in input_file.read(None):
            chunks.append(chunk)
        return b"".join(chunks)

    async def test_stream_counts_bytes_and_computes_percentage(self):
        reporter = UploadProgress([self.path], status_message=self.status, label="📤 در حال ارسال ویدیو...")
        upload_file = reporter.input_file(self.path)
        self.assertIsInstance(upload_file, ProgressInputFile)
        async with reporter:
            body = await self.read_all(upload_file)
            await reporter._wait_for_edits()
            self.assertEqual(body, b"0123456789")
            self.assertEqual(reporter.uploaded_bytes, 10)
            self.assertIn("99%", self.status.edit_text.await_args.args[0])
        self.assertIn("100%", self.status.edit_text.await_args_list[-1].args[0])

    async def test_progress_edits_are_throttled_to_one_per_interval(self):
        now = [100.0]
        reporter = UploadProgress(
            [self.path], status_message=self.status, throttle_seconds=1.0,
            clock=lambda: now[0],
        )
        reporter.record_bytes(2)
        await reporter._wait_for_edits()
        reporter.record_bytes(2)
        now[0] += 1.01
        reporter.record_bytes(2)
        await reporter._wait_for_edits()
        progress_texts = [call.args[0] for call in self.status.edit_text.await_args_list]
        self.assertEqual(len(progress_texts), 2)
        self.assertIn("20%", progress_texts[0])
        self.assertIn("60%", progress_texts[1])
        await reporter.complete()

    async def test_unknown_file_size_displays_uploaded_bytes_without_percentage(self):
        reporter = UploadProgress(
            [os.path.join(self.temp.name, "not-created")], status_message=self.status,
        )
        self.assertIsNone(reporter.total_bytes)
        reporter.record_bytes(2048)
        await reporter._wait_for_edits()
        current_text = self.status.edit_text.await_args.args[0]
        self.assertNotIn("%", current_text)
        self.assertIn("حجم کل نامشخص", current_text)
        await reporter.complete()

    async def test_success_shows_100_only_after_send_operation_returns(self):
        async def send(files):
            self.assertIsInstance(files[0], ProgressInputFile)
            await self.read_all(files[0])
            await asyncio.sleep(0)
            self.assertFalse(any("100%" in call.args[0] for call in self.status.edit_text.await_args_list))
            return "telegram-result"

        result = await send_with_progress(
            send, [self.path], status_message=self.status, label="📤 در حال ارسال تصویر...",
        )
        self.assertEqual(result, "telegram-result")
        self.assertIn("100%", self.status.edit_text.await_args_list[-1].args[0])

    async def test_successful_upload_keeps_the_existing_status_message_visible(self):
        status_state = {"deleted": False}

        async def succeed(files):
            await self.read_all(files[0])
            return True

        await send_with_progress(
            succeed, [self.path], status_message=self.status, status_state=status_state,
        )
        self.assertTrue(status_state["preserve_upload_result"])
        with patch.object(self.status, "delete", new=AsyncMock()) as delete:
            await app_main.delete_status_message_safe(self.status, status_state)
        delete.assert_not_awaited()

    async def test_send_failure_reports_failure_without_100_or_raw_exception(self):
        async def fail(files):
            await self.read_all(files[0])
            raise RuntimeError("sensitive failure detail")

        with self.assertLogs("app.utils.upload_progress", level="WARNING") as captured:
            with self.assertRaisesRegex(RuntimeError, "sensitive failure detail"):
                await send_with_progress(fail, [self.path], status_message=self.status)
        log_text = "\n".join(captured.output)
        self.assertIn("category=RuntimeError", log_text)
        self.assertNotIn("sensitive failure detail", log_text)
        self.assertTrue(all("100%" not in call.args[0] for call in self.status.edit_text.await_args_list))
        self.assertIn("ناموفق", self.status.edit_text.await_args_list[-1].args[0])

    async def test_cancellation_propagates_and_never_reports_success(self):
        started = asyncio.Event()
        release = asyncio.Event()

        async def block_after_read(files):
            await self.read_all(files[0])
            started.set()
            await release.wait()

        task = asyncio.create_task(send_with_progress(block_after_read, [self.path], status_message=self.status))
        await started.wait()
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertTrue(all("100%" not in call.args[0] for call in self.status.edit_text.await_args_list))

    async def test_status_edit_failures_do_not_interrupt_upload(self):
        self.status.edit_text.side_effect = RuntimeError("edit failed")

        async def succeed(files):
            await self.read_all(files[0])
            return "sent"

        result = await send_with_progress(succeed, [self.path], status_message=self.status)
        self.assertEqual(result, "sent")
        self.status.edit_text.assert_awaited()

    async def test_concurrent_uploads_keep_independent_progress_state(self):
        second_status = Mock()
        second_status.edit_text = AsyncMock()
        first = UploadProgress([self.path], status_message=self.status)
        second = UploadProgress([self.path], status_message=second_status)
        first.record_bytes(3)
        second.record_bytes(8)
        await asyncio.gather(first._wait_for_edits(), second._wait_for_edits())
        self.assertEqual((first.uploaded_bytes, second.uploaded_bytes), (3, 8))
        self.assertIn("30%", self.status.edit_text.await_args.args[0])
        self.assertIn("80%", second_status.edit_text.await_args.args[0])
        await asyncio.gather(first.complete(), second.complete())

    async def test_metrics_include_size_times_speed_and_failure_category(self):
        async def fail(_files):
            raise OSError("private request detail")

        with self.assertLogs("app.utils.upload_progress", level="WARNING") as captured:
            with self.assertRaises(OSError):
                await send_with_progress(fail, [self.path])
        output = "\n".join(captured.output)
        self.assertIn("bytes=10", output)
        self.assertIn("started_at_utc=", output)
        self.assertIn("completed_at_utc=", output)
        self.assertIn("average_mib_per_second=", output)
        self.assertIn("category=OSError", output)
        self.assertNotIn("private request detail", output)


if __name__ == "__main__":
    unittest.main()
