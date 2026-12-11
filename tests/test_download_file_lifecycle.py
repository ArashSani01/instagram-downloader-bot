"""Deterministic tests for cleanup, cache, lock, shutdown, and API lifecycles."""

import asyncio
import os
import shutil
import sys
import tempfile
import threading
import types
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch
from flask import Flask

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


class DownloadFileLifecycleTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.db = app_main.Database(str(self.root / "test.db"))
        self.addCleanup(self.db.close)

    def make_cached_file(self, url, *, expires_hours=1):
        task_dir = self.root / "downloads" / "job"
        task_dir.mkdir(parents=True, exist_ok=True)
        media = task_dir / "media.mp4"
        media.write_bytes(b"video-data")
        self.db.save_downloaded_file(
            url, str(media), media.stat().st_size, ".mp4", "video", str(task_dir), expires_hours=expires_hours
        )
        return task_dir, media

    def test_idle_cleanup_preserves_unexpired_retained_media(self):
        task_dir, media = self.make_cached_file("https://youtube.com/watch?v=keep")
        with patch.object(app_main, "get_db", return_value=self.db), patch.object(
            app_main, "active_downloads", {}
        ), patch.object(app_main, "_download_jobs", {}), patch.object(
            app_main, "_inline_download_tasks", set()
        ):
            result = app_main.cleanup_downloads_once(max_age_hours=0, downloads_root=str(task_dir.parent))
        self.assertEqual(result, (0, 0))
        self.assertTrue(media.is_file())
        self.assertTrue(task_dir.is_dir())

    def test_idle_cleanup_does_not_delete_active_download_directory(self):
        task_dir = self.root / "downloads" / "active-job"
        task_dir.mkdir(parents=True)
        old_time = 1
        os.utime(task_dir, (old_time, old_time))
        with patch.object(app_main, "get_db", return_value=self.db), patch.object(
            app_main, "_download_jobs", {"active": object()}
        ), patch.object(app_main, "active_downloads", {}), patch.object(
            app_main, "_inline_download_tasks", set()
        ):
            app_main.cleanup_downloads_once(max_age_hours=0, downloads_root=str(task_dir.parent))
        self.assertTrue(task_dir.is_dir())

    def test_expiry_cleanup_does_not_delete_files_owned_by_active_operation(self):
        task_dir, media = self.make_cached_file("https://youtube.com/watch?v=expired", expires_hours=-1)
        operation = app_main._begin_file_operation(task_dir)
        try:
            self.assertEqual(self.db.cleanup_expired_files(), 0)
            self.assertTrue(media.is_file())
            self.db.cursor.execute("SELECT COUNT(*) FROM downloaded_files")
            self.assertEqual(self.db.cursor.fetchone()[0], 1)
        finally:
            app_main._end_file_operation(operation)
        self.assertEqual(self.db.cleanup_expired_files(), 1)
        self.assertFalse(task_dir.exists())

    def test_missing_local_cache_file_invalidates_its_record(self):
        _task_dir, media = self.make_cached_file("https://youtube.com/watch?v=missing")
        media.unlink()
        self.assertIsNone(self.db.get_downloaded_file("https://youtube.com/watch?v=missing"))
        self.db.cursor.execute("SELECT COUNT(*) FROM downloaded_files")
        self.assertEqual(self.db.cursor.fetchone()[0], 0)

    def test_same_url_concurrent_requests_remain_serialized(self):
        downloader = app_main.Downloader.__new__(app_main.Downloader)
        downloader.base_dir = str(self.root / "extracts")
        Path(downloader.base_dir).mkdir()
        url = "https://www.instagram.com/reel/lock-test/"
        key = app_main.normalize_url(url)
        started = threading.Event()
        release = threading.Event()
        errors = []
        results = []
        cache_guard = threading.Lock()
        cached = {}

        class FakeDb:
            def get_downloaded_file(_self, _key):
                with cache_guard:
                    return cached.get(_key)

            def save_downloaded_file(_self, url_key, path, *_args, **_kwargs):
                with cache_guard:
                    cached[url_key] = {"file_path": path}
                return 1

        def extract(_url):
            started.set()
            release.wait()
            directory = Path(downloader.base_dir) / "first"
            directory.mkdir()
            media = directory / "result.mp4"
            media.write_bytes(b"video")
            return [str(media)], str(directory)

        def run_download():
            try:
                results.append(downloader.download(url))
            except BaseException as error:
                errors.append(error)

        def release_and_join():
            release.set()
            for worker in (first, second):
                if worker.ident is not None:
                    worker.join(3)

        self.addCleanup(release_and_join)

        with patch.object(app_main, "db", FakeDb()), patch.object(app_main.logger, "info"), patch.object(downloader, "_download_impl", side_effect=extract) as extraction:
            first = threading.Thread(target=run_download)
            second = threading.Thread(target=run_download)
            first.start()
            self.assertTrue(started.wait(2))
            second.start()
            with app_main._download_locks_guard:
                entry = app_main._download_locks[key]
                self.assertTrue(app_main._download_locks_guard.wait_for(lambda: entry["users"] == 2, timeout=2))
                self.assertIs(app_main._download_locks[key], entry)
            release.set()
            first.join(3)
            second.join(3)
            self.assertFalse(first.is_alive())
            self.assertFalse(second.is_alive())
            self.assertEqual(errors, [])
            extraction.assert_called_once_with(url)
        self.assertEqual(len(results), 2)
        self.assertNotIn(key, app_main._download_locks)

    def test_unused_url_locks_are_removed_but_waiters_and_holders_keep_entry(self):
        key = "https://instagram.com/p/lock-lifecycle/"
        first_entered, release_first = threading.Event(), threading.Event()
        second_entered, release_second = threading.Event(), threading.Event()

        def hold_lock(entered, release):
            with app_main._url_lock(key):
                entered.set()
                release.wait()

        first = threading.Thread(target=hold_lock, args=(first_entered, release_first))
        second = threading.Thread(target=hold_lock, args=(second_entered, release_second))
        first.start()
        self.addCleanup(lambda: (release_first.set(), release_second.set(), first.join(3), second.join(3)))
        self.assertTrue(first_entered.wait(2))
        second.start()
        with app_main._download_locks_guard:
            entry = app_main._download_locks[key]
            self.assertTrue(app_main._download_locks_guard.wait_for(lambda: entry["users"] == 2, timeout=2))
        release_first.set()
        self.assertTrue(second_entered.wait(2))
        with app_main._download_locks_guard:
            self.assertIs(app_main._download_locks.get(key), entry)
            self.assertEqual(entry["users"], 1)
        release_second.set()
        first.join(3)
        second.join(3)
        self.assertNotIn(key, app_main._download_locks)


class DownloadAsyncLifecycleTests(unittest.IsolatedAsyncioTestCase):
    async def test_background_cleanup_remains_tracked_until_worker_finishes(self):
        started, release = threading.Event(), threading.Event()
        self.addCleanup(release.set)
        task_dir = Path(tempfile.mkdtemp())

        def cleanup(path):
            started.set()
            release.wait()
            shutil.rmtree(path, ignore_errors=True)

        with patch.object(app_main, "get_downloader", return_value=SimpleNamespace(cleanup=cleanup)):
            task = app_main._schedule_directory_cleanup(str(task_dir))
            self.assertTrue(await asyncio.to_thread(started.wait, 2))
            self.assertIn(task, app_main._cleanup_tasks)
            self.assertFalse(task.done())
            finalized = asyncio.Event()
            task.add_done_callback(lambda _task: finalized.set())
            release.set()
            await finalized.wait()
            self.assertNotIn(task, app_main._cleanup_tasks)
            self.assertFalse(task_dir.exists())

    async def test_shutdown_waits_for_active_download_worker(self):
        started, release = threading.Event(), threading.Event()
        self.addCleanup(release.set)
        old_accepting, old_complete = app_main._accepting_work, app_main._shutdown_complete
        old_semaphore = app_main.download_semaphore
        app_main._accepting_work = True
        app_main._shutdown_complete = False
        app_main.download_semaphore = asyncio.Semaphore(1)
        app_main._download_jobs.clear()
        app_main.active_downloads.clear()

        def blocking_download(_url):
            started.set()
            release.wait()
            return (["done.mp4"], "task-dir")

        downloader = SimpleNamespace(download=blocking_download)
        shutdown_entered_drain = asyncio.Event()
        real_drain = app_main._drain_active_work

        async def observed_drain():
            shutdown_entered_drain.set()
            await real_drain()

        with patch.object(app_main, "get_downloader", return_value=downloader), patch.object(
            app_main.dp, "stop_polling", new=AsyncMock()
        ), patch.object(app_main, "_drain_active_work", new=observed_drain):
            job = app_main._get_or_start_download_job("shutdown", "https://instagram.com/reel/shutdown/")
            self.assertTrue(await asyncio.to_thread(started.wait, 2))
            shutdown = asyncio.create_task(app_main.graceful_shutdown())
            await shutdown_entered_drain.wait()
            self.assertFalse(shutdown.done())
            self.assertIs(app_main._download_jobs.get("shutdown"), job)
            release.set()
            await shutdown
            self.assertTrue(job.done())
            self.assertNotIn("shutdown", app_main._download_jobs)
        app_main.download_semaphore = old_semaphore
        app_main._accepting_work = old_accepting
        app_main._shutdown_complete = old_complete

    async def test_smart_restart_declines_while_tracked_work_is_active(self):
        old_accepting = app_main._accepting_work
        app_main._accepting_work = True
        stop_polling = AsyncMock()
        with patch.object(app_main, "_has_active_download_work", return_value=True), patch.object(
            app_main.dp, "stop_polling", new=stop_polling
        ):
            self.assertFalse(await app_main._request_coordinated_restart())
        stop_polling.assert_not_awaited()
        self.assertTrue(app_main._accepting_work)
        app_main._accepting_work = old_accepting

    async def test_dispatcher_shutdown_callback_does_not_reenter_polling_stop(self):
        old_accepting, old_complete = app_main._accepting_work, app_main._shutdown_complete
        app_main._accepting_work = True
        app_main._shutdown_complete = False
        stop_polling = AsyncMock()
        with patch.object(app_main.dp, "stop_polling", new=stop_polling), patch.object(
            app_main, "_drain_active_work", new=AsyncMock()
        ):
            await app_main._on_dispatcher_shutdown(bot=object())
        stop_polling.assert_not_awaited()
        app_main._accepting_work = old_accepting
        app_main._shutdown_complete = old_complete

    async def test_graceful_shutdown_cancels_waiting_smart_restart_monitor(self):
        old_accepting = app_main._accepting_work
        old_complete = app_main._shutdown_complete
        old_activity = app_main._last_activity_time
        old_restart = app_main._restart_cooldown
        app_main._accepting_work = True
        app_main._shutdown_complete = False
        app_main._last_activity_time = 0
        app_main._restart_cooldown = 0

        stop_entered = asyncio.Event()
        stop_release = asyncio.Event()
        self.addAsyncCleanup(stop_release.set)
        original_sleep = asyncio.sleep

        async def fast_monitor_sleep(delay):
            if delay == 60:
                return
            await original_sleep(delay)

        class FakeProcess:
            def memory_info(self):
                return SimpleNamespace(rss=200 * 1024 * 1024)

        fake_psutil = SimpleNamespace(
            Process=FakeProcess,
            virtual_memory=lambda: SimpleNamespace(percent=30),
        )

        async def waiting_stop_polling():
            stop_entered.set()
            await stop_release.wait()

        monitor = None
        shutdown = None
        try:
            with patch.dict(sys.modules, {"psutil": fake_psutil}), patch.object(
                app_main.asyncio, "sleep", new=fast_monitor_sleep
            ), patch.object(
                app_main.dp, "stop_polling", new=AsyncMock(side_effect=waiting_stop_polling)
            ), patch.object(app_main, "_has_active_download_work", return_value=False):
                monitor = app_main._spawn_background_task(
                    app_main.smart_restart_monitor(), kind="service", name="test-smart-restart-monitor"
                )
                await asyncio.wait_for(stop_entered.wait(), timeout=1)
                shutdown = asyncio.create_task(app_main.graceful_shutdown())
                await asyncio.wait_for(shutdown, timeout=1)
                self.assertTrue(monitor.cancelled())
        finally:
            stop_release.set()
            for task in (shutdown, monitor):
                if task is not None and not task.done():
                    task.cancel()
            pending = [task for task in (shutdown, monitor) if task is not None]
            if pending:
                await asyncio.gather(*pending, return_exceptions=True)
            app_main._accepting_work = old_accepting
            app_main._shutdown_complete = old_complete
            app_main._last_activity_time = old_activity
            app_main._restart_cooldown = old_restart

    async def test_api_download_uses_global_download_semaphore(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        previous_cwd = os.getcwd()
        self.addCleanup(os.chdir, previous_cwd)
        os.chdir(temp.name)

        loop = asyncio.get_running_loop()
        old_loop, old_semaphore = app_main._main_loop, app_main.download_semaphore
        old_accepting = app_main._accepting_work
        app_main._main_loop = loop
        app_main._accepting_work = True

        class SignalSemaphore(asyncio.Semaphore):
            def __init__(self):
                super().__init__(1)
                self.waiting = asyncio.Event()

            async def acquire(self):
                if self.locked():
                    self.waiting.set()
                return await super().acquire()

        semaphore = SignalSemaphore()
        app_main.download_semaphore = semaphore
        api_started, release_api, second_started = threading.Event(), threading.Event(), threading.Event()
        self.addCleanup(release_api.set)
        api_url = "https://www.instagram.com/reel/api-concurrency/"
        second_url = "https://www.instagram.com/reel/second-concurrency/"

        def download(url):
            if url == api_url:
                api_started.set()
                release_api.wait()
            else:
                second_started.set()
            source_dir = Path(temp.name) / ("source-" + ("api" if url == api_url else "second"))
            source_dir.mkdir()
            file_path = source_dir / "video.mp4"
            file_path.write_bytes(b"v" * 2048)
            return [str(file_path)], str(source_dir)

        downloader = SimpleNamespace(download=download)
        fake_db = Mock()
        fake_db.get_downloaded_file.return_value = None
        fake_db.get_cached_file.return_value = None
        app_main._API_TASKS.clear()
        with patch.object(app_main, "get_downloader", return_value=downloader), patch.object(app_main, "db", fake_db):
            test_app = Flask("lifecycle-api-test")
            test_app.add_url_rule("/api/download", view_func=app_main.api_download, methods=["POST"])
            client = test_app.test_client()
            api_request = asyncio.create_task(asyncio.to_thread(
                lambda: client.post("/api/download", json={"url": api_url})
            ))
            self.assertTrue(await asyncio.to_thread(api_started.wait, 2))
            second_job = asyncio.create_task(app_main._await_download_job("second-job", second_url, timeout=5))
            await semaphore.waiting.wait()
            self.assertFalse(second_started.is_set())
            self.assertEqual(semaphore._value, 0)
            release_api.set()
            response = await api_request
            self.assertEqual(response.status_code, 200)
            await second_job
            self.assertTrue(second_started.is_set())
        app_main._API_TASKS.clear()
        app_main.download_semaphore = old_semaphore
        app_main._main_loop = old_loop
        app_main._accepting_work = old_accepting


if __name__ == "__main__":
    unittest.main()
