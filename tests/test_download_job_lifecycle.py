"""Deterministic tests for tracked downloader worker jobs."""

import asyncio
import sys
import tempfile
import threading
import types
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

# Keep module-level configuration inert; never load local credentials.
_test_config = types.ModuleType("config")
_test_config.get_settings = lambda: SimpleNamespace(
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
finally:
    if _previous_config is None:
        sys.modules.pop("config", None)
    else:
        sys.modules["config"] = _previous_config


class DownloadJobLifecycleTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.old_semaphore = app_main.download_semaphore
        app_main.download_semaphore = asyncio.Semaphore(1)
        app_main._download_jobs.clear()
        app_main.active_downloads.clear()
        self.downloader = Mock()
        self.downloader.download.side_effect = self.fake_download
        self.get_downloader_patch = patch.object(app_main, "get_downloader", return_value=self.downloader)
        self.get_downloader_patch.start()
        self.addCleanup(self.get_downloader_patch.stop)
        self.addAsyncCleanup(self.restore_state)

    async def restore_state(self):
        app_main.download_semaphore = self.old_semaphore
        app_main._download_jobs.clear()
        app_main.active_downloads.clear()

    def fake_download(self, _url):
        path = Path(self.temp.name) / "result.mp4"
        path.write_bytes(b"video")
        return [str(path)], self.temp.name

    async def wait_for_job_callback(self, task):
        callback_ran = asyncio.Event()
        task.add_done_callback(lambda _completed: callback_ran.set())
        await callback_ran.wait()

    async def test_timeout_keeps_worker_tracked_and_semaphore_owned_until_completion(self):
        started = threading.Event()
        release = threading.Event()
        self.addCleanup(release.set)

        def blocking_download(_url):
            started.set()
            release.wait()
            return self.fake_download(_url)

        self.downloader.download.side_effect = blocking_download
        key = "https://www.instagram.com/reel/lifecycle/"
        with self.assertRaises(asyncio.TimeoutError):
            await app_main._await_download_job(key, key, timeout=0.01)

        self.assertTrue(await asyncio.to_thread(started.wait, 2))
        job = app_main._download_jobs[key]
        self.assertFalse(job.done())
        self.assertTrue(app_main._has_active_download_work())
        self.assertEqual(app_main.download_semaphore._value, 0)

        next_started = threading.Event()
        self.downloader.download.side_effect = lambda url: (next_started.set(), self.fake_download(url))[1]
        next_key = "https://www.instagram.com/p/second/"
        next_waiter = asyncio.create_task(app_main._await_download_job(next_key, next_key, timeout=2))
        self.assertFalse(next_started.is_set())

        release.set()
        await job
        await self.wait_for_job_callback(job)
        self.assertTrue(await asyncio.to_thread(next_started.wait, 2))
        await next_waiter
        self.assertNotIn(key, app_main._download_jobs)
        self.assertNotIn(next_key, app_main._download_jobs)
        self.assertFalse(app_main._has_active_download_work())
        self.assertEqual(app_main.download_semaphore._value, 1)

    async def test_direct_wrapper_cancellation_retains_job_until_thread_completion(self):
        started = threading.Event()
        release = threading.Event()
        self.addCleanup(release.set)

        def blocking_download(url):
            started.set()
            release.wait()
            return self.fake_download(url)

        self.downloader.download.side_effect = blocking_download
        key = "https://www.instagram.com/reel/wrapper-cancel/"
        cancellation_handled = asyncio.Event()
        real_shield = asyncio.shield
        shield_calls = 0

        def observed_shield(awaitable):
            nonlocal shield_calls
            shield_calls += 1
            protected = real_shield(awaitable)
            if shield_calls == 2:
                cancellation_handled.set()
            return protected

        with patch.object(app_main.asyncio, "shield", side_effect=observed_shield):
            job = app_main._get_or_start_download_job(key, key)
            self.assertTrue(await asyncio.to_thread(started.wait, 2))
            job.cancel()
            await cancellation_handled.wait()
            self.assertFalse(job.done())
            self.assertIs(app_main._download_jobs.get(key), job)
            self.assertEqual(app_main.download_semaphore._value, 0)

            release.set()
            with self.assertRaises(asyncio.CancelledError):
                await job
        await self.wait_for_job_callback(job)
        self.assertNotIn(key, app_main._download_jobs)
        self.assertEqual(app_main.download_semaphore._value, 1)

    async def test_timed_out_and_cancelled_waiters_do_not_cancel_shared_worker(self):
        started = threading.Event()
        release = threading.Event()
        self.addCleanup(release.set)

        def blocking_download(url):
            started.set()
            release.wait()
            return self.fake_download(url)

        self.downloader.download.side_effect = blocking_download
        key = "https://www.instagram.com/p/shared/"
        with self.assertRaises(asyncio.TimeoutError):
            await app_main._await_download_job(key, key, timeout=0.01)
        self.assertTrue(await asyncio.to_thread(started.wait, 2))
        job = app_main._download_jobs[key]

        waiter = asyncio.create_task(app_main._await_download_job(key, key, timeout=30))
        waiter.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await waiter
        self.assertFalse(job.cancelled())
        self.assertFalse(job.done())

        release.set()
        self.assertEqual(await asyncio.shield(job), ([str(Path(self.temp.name) / "result.mp4")], self.temp.name))
        await self.wait_for_job_callback(job)
        self.assertNotIn(key, app_main._download_jobs)

    async def test_timeout_does_not_cancel_shared_producer_future(self):
        producer = asyncio.get_running_loop().create_future()
        with self.assertRaises(asyncio.TimeoutError):
            await app_main._wait_for_active_download(producer, timeout=0.01)
        self.assertFalse(producer.cancelled())
        producer.set_result((["telegram-file-id"], "video"))
        self.assertEqual(await app_main._wait_for_active_download(producer), (["telegram-file-id"], "video"))

    async def test_cancellation_does_not_cancel_shared_producer_future(self):
        producer = asyncio.get_running_loop().create_future()
        entered_wait = asyncio.Event()
        real_shield = asyncio.shield
        entered_count = 0

        def observed_shield(future):
            nonlocal entered_count
            protected = real_shield(future)
            entered_count += 1
            if entered_count == 2:
                entered_wait.set()
            return protected

        with patch.object(app_main.asyncio, "shield", side_effect=observed_shield):
            waiter = asyncio.create_task(app_main._wait_for_active_download(producer))
            other_waiter = asyncio.create_task(app_main._wait_for_active_download(producer))
            await entered_wait.wait()
            waiter.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await waiter
        self.assertFalse(producer.cancelled())
        producer.set_result((["telegram-file-id"], "video"))
        self.assertEqual(await other_waiter, (["telegram-file-id"], "video"))
        self.assertEqual(await app_main._wait_for_active_download(producer), (["telegram-file-id"], "video"))

    async def test_same_url_requests_share_one_extraction_job(self):
        started = threading.Event()
        release = threading.Event()
        self.addCleanup(release.set)

        def blocking_download(url):
            started.set()
            release.wait()
            return self.fake_download(url)

        self.downloader.download.side_effect = blocking_download
        key = "https://www.instagram.com/reel/duplicate/"
        first = asyncio.create_task(app_main._await_download_job(key, key, timeout=10))
        self.assertTrue(await asyncio.to_thread(started.wait, 2))
        second = asyncio.create_task(app_main._await_download_job(key, key, timeout=10))
        self.assertEqual(len(app_main._download_jobs), 1)
        release.set()
        first_result, second_result = await asyncio.gather(first, second)
        self.assertEqual(first_result, second_result)
        self.downloader.download.assert_called_once_with(key)

    async def test_failure_after_caller_timeout_is_consumed_and_registry_clears(self):
        started = threading.Event()
        release = threading.Event()
        self.addCleanup(release.set)
        loop_errors = []
        loop = asyncio.get_running_loop()
        previous_handler = loop.get_exception_handler()
        loop.set_exception_handler(lambda _loop, context: loop_errors.append(context))
        self.addCleanup(loop.set_exception_handler, previous_handler)

        def failing_download(_url):
            started.set()
            release.wait()
            raise RuntimeError("mock worker failure")

        self.downloader.download.side_effect = failing_download
        key = "https://www.instagram.com/p/failure/"
        with self.assertRaises(asyncio.TimeoutError):
            await app_main._await_download_job(key, key, timeout=0.01)
        self.assertTrue(await asyncio.to_thread(started.wait, 2))
        job = app_main._download_jobs[key]
        release.set()
        await self.wait_for_job_callback(job)
        self.assertNotIn(key, app_main._download_jobs)
        self.assertEqual(loop_errors, [])

    async def test_cancellation_during_download_finalizes_active_entry_but_keeps_worker(self):
        started = threading.Event()
        release = threading.Event()
        self.addCleanup(release.set)

        def blocking_download(url):
            started.set()
            release.wait()
            return self.fake_download(url)

        self.downloader.download.side_effect = blocking_download
        url = "https://www.instagram.com/p/cancel/"
        key = app_main.normalize_url(url)
        self.db_patch = patch.object(app_main, "db")
        self.db_patch.start()
        app_main.db.get_cached_file.return_value = None
        app_main.db.get_downloaded_file.return_value = None
        self.addCleanup(self.db_patch.stop)
        completed_futures = []
        finish_active = app_main._finish_active_download

        def capture_finalized_future(key, future, result=(None, None)):
            completed_futures.append(future)
            return finish_active(key, future, result)

        with patch.object(app_main, "_finish_active_download", new=capture_finalized_future), patch.object(
            app_main, "get_bot_username", new=MockAsyncResult("test_bot")
        ), patch.object(
            app_main, "expand_short_url", new=MockAsyncResult(key)
        ), patch.object(app_main, "is_supported_url", return_value=True):
            message = Mock()
            message.from_user = SimpleNamespace(id=1)
            message.chat = SimpleNamespace(id=2)
            message.answer = MockAsyncResult(None)
            task = asyncio.create_task(app_main.process_single_url(message, url))
            self.assertTrue(await asyncio.to_thread(started.wait, 2))
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task

        self.assertNotIn(key, app_main.active_downloads)
        self.assertEqual(len(completed_futures), 1)
        self.assertTrue(completed_futures[0].done())
        self.assertIsNone(completed_futures[0].result()[0])
        job = app_main._download_jobs[key]
        self.assertFalse(job.done())
        release.set()
        await job
        await self.wait_for_job_callback(job)
        self.assertNotIn(key, app_main._download_jobs)


class MockAsyncResult:
    def __init__(self, value):
        self.value = value

    async def __call__(self, *_args, **_kwargs):
        return self.value


if __name__ == "__main__":
    unittest.main()
