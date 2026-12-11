"""Mocked Telegram delivery integration tests for process_single_url."""

import asyncio
import os
import shutil
import sys
import tempfile
import types
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

# Import the legacy application with inert settings, avoiding config.py's
# dotenv loading and ensuring Aiogram receives only a dummy test token.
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
    from app.utils.upload_progress import ProgressInputFile  # noqa: E402
finally:
    if _previous_config is None:
        sys.modules.pop("config", None)
    else:
        sys.modules["config"] = _previous_config


class ProcessSingleUrlDeliveryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.events = []
        self.db = Mock()
        self.db.get_cached_file.return_value = None
        self.db.get_downloaded_file.return_value = None
        self.db.save_file_to_cache.side_effect = self.record_cache
        self.db.save_activity.side_effect = self.record_activity
        self.db.save_downloaded_file.side_effect = self.record_local_file

        self.downloader = Mock()
        self.downloader.cleanup.side_effect = self.cleanup_dir
        self.downloader.get_video_info.return_value = None
        self.downloader.generate_thumbnail.return_value = None

        self.message = Mock()
        self.message.from_user = SimpleNamespace(id=42)
        self.message.chat = SimpleNamespace(id=9001)
        self.message.answer = AsyncMock()
        self.message.answer_photo = AsyncMock(side_effect=self.record_photo)
        self.message.answer_video = AsyncMock(side_effect=self.record_video)
        self.message.answer_audio = AsyncMock()
        self.message.answer_media_group = AsyncMock(side_effect=self.record_media_group)

        self.patches = [
            patch.object(app_main, "db", self.db),
            patch.object(app_main, "get_downloader", return_value=self.downloader),
            patch.object(app_main, "get_bot_username", new=AsyncMock(return_value="test_bot")),
            patch.object(app_main, "expand_short_url", new=AsyncMock(side_effect=lambda url: url)),
            patch.object(app_main, "is_supported_url", return_value=True),
            patch.object(app_main, "get_convert_keyboard", return_value="test-keyboard"),
            patch.object(app_main, "ENABLE_CLEANUP", False),
        ]
        for patcher in self.patches:
            patcher.start()
            self.addCleanup(patcher.stop)
        app_main.active_downloads.clear()

    def tearDown(self):
        app_main.active_downloads.clear()

    @staticmethod
    def make_file(path: Path, size: int = 32 * 1024) -> str:
        path.write_bytes(b"m" * size)
        return str(path)

    def record_photo(self, photo, **kwargs):
        self.events.append(("send_photo", photo.path, kwargs))
        return SimpleNamespace(
            photo=[SimpleNamespace(file_id="telegram-photo-1")],
            video=None,
            audio=None,
            message_id=11,
        )

    def record_video(self, **kwargs):
        video = kwargs["video"]
        self.events.append(("send_video", video.path, kwargs))
        return SimpleNamespace(
            photo=None,
            video=SimpleNamespace(file_id="telegram-video-1"),
            audio=None,
            message_id=12,
        )

    def record_media_group(self, media):
        batch_result = []
        for item in media:
            file_path = item.media.path
            if isinstance(item, app_main.InputMediaPhoto):
                result = SimpleNamespace(
                    photo=[SimpleNamespace(file_id=f"photo:{Path(file_path).name}")],
                    video=None,
                )
            else:
                result = SimpleNamespace(
                    photo=None,
                    video=SimpleNamespace(file_id=f"video:{Path(file_path).name}"),
                )
            batch_result.append(result)
        self.events.append(("send_media_group", media))
        return batch_result

    def record_cache(self, url, file_ids, media_type, user_id):
        self.events.append(("cache", url, list(file_ids), media_type, user_id))
        return "cache-123"

    def record_activity(self, user_id, kind, **kwargs):
        self.events.append(("activity", user_id, kind, kwargs))

    def record_local_file(self, url, file_path, *args, **kwargs):
        self.events.append(("local_file", url, file_path, kwargs))

    def cleanup_dir(self, task_dir):
        self.events.append(("cleanup", task_dir))
        shutil.rmtree(task_dir, ignore_errors=True)

    def run_handler(self, url):
        asyncio.run(app_main.process_single_url(self.message, url))

    def test_p1_1_single_image_delivers_before_cache_and_activity_persistence(self):
        url = "https://www.instagram.com/p/image/"
        task_dir = Path(self.temp.name) / "image-task"
        task_dir.mkdir()
        image_path = self.make_file(task_dir / "image.jpg")
        self.downloader.download.return_value = ([image_path], str(task_dir))

        self.run_handler(url)

        self.message.answer_photo.assert_awaited_once()
        sent_photo = self.message.answer_photo.await_args.args[0]
        self.assertIsInstance(sent_photo, ProgressInputFile)
        self.assertEqual(sent_photo.path, image_path)
        self.assertIn("send_photo", [event[0] for event in self.events])
        send_index = next(i for i, event in enumerate(self.events) if event[0] == "send_photo")
        cache_index = next(i for i, event in enumerate(self.events) if event[0] == "cache")
        activity_index = next(i for i, event in enumerate(self.events) if event[0] == "activity")
        self.assertLess(send_index, cache_index)
        self.assertLess(cache_index, activity_index)
        self.assertEqual(self.events[cache_index][2:5], (["telegram-photo-1"], "photo", 42))
        self.assertEqual(self.events[activity_index][1:3], (42, "download"))

    def test_p1_2_single_video_delivers_persists_and_retains_task_directory(self):
        url = "https://www.instagram.com/reel/video/"
        task_dir = Path(self.temp.name) / "video-task"
        task_dir.mkdir()
        video_path = self.make_file(task_dir / "video.mp4", 64 * 1024)
        self.downloader.download.return_value = ([video_path], str(task_dir))

        self.run_handler(url)

        self.message.answer_video.assert_awaited_once()
        sent_video = self.message.answer_video.await_args.kwargs["video"]
        self.assertIsInstance(sent_video, ProgressInputFile)
        self.assertEqual(sent_video.path, video_path)
        self.assertFalse(any(event[0] == "cleanup" for event in self.events))
        cache_event = next(event for event in self.events if event[0] == "cache")
        activity_event = next(event for event in self.events if event[0] == "activity")
        local_event = next(event for event in self.events if event[0] == "local_file")
        self.assertEqual(cache_event[2:5], (["telegram-video-1"], "video", 42))
        self.assertEqual(activity_event[1:3], (42, "download"))
        self.assertEqual(local_event[1:3], (app_main.normalize_url(url), video_path))
        self.assertEqual(local_event[3]["expires_hours"], 2)
        self.assertTrue(task_dir.is_dir())

    def test_instagram_video_post_is_delivered_as_video_from_file_type(self):
        url = "https://www.instagram.com/p/video-post/"
        task_dir = Path(self.temp.name) / "video-post-task"
        task_dir.mkdir()
        video_path = self.make_file(task_dir / "post.mp4", 64 * 1024)
        self.downloader.download.return_value = ([video_path], str(task_dir))

        self.run_handler(url)

        self.message.answer_video.assert_awaited_once()
        self.message.answer_photo.assert_not_awaited()
        sent_video = self.message.answer_video.await_args.kwargs["video"]
        self.assertIsInstance(sent_video, ProgressInputFile)
        self.assertEqual(sent_video.path, video_path)

    def test_instagram_image_carousel_delivers_each_image_in_order(self):
        url = "https://www.instagram.com/p/image-carousel/"
        task_dir = Path(self.temp.name) / "image-carousel-task"
        task_dir.mkdir()
        paths = [
            self.make_file(task_dir / f"post_{index}.jpg")
            for index in (1, 2, 3)
        ]
        self.downloader.download.return_value = (paths, str(task_dir))

        self.run_handler(url)

        self.message.answer_media_group.assert_awaited_once()
        group = self.message.answer_media_group.await_args.args[0]
        self.assertEqual([Path(item.media.path).name for item in group], ["post_1.jpg", "post_2.jpg", "post_3.jpg"])
        self.assertTrue(all(isinstance(item, app_main.InputMediaPhoto) for item in group))

    def test_instagram_unsupported_single_output_is_not_sent_as_video(self):
        url = "https://www.instagram.com/p/unsupported/"
        task_dir = Path(self.temp.name) / "unsupported-task"
        task_dir.mkdir()
        unsupported_path = self.make_file(task_dir / "asset.avif")
        self.downloader.download.return_value = ([unsupported_path], str(task_dir))

        self.run_handler(url)

        self.message.answer_video.assert_not_awaited()
        self.message.answer_photo.assert_not_awaited()
        self.message.answer_media_group.assert_not_awaited()
        self.db.save_file_to_cache.assert_not_called()
        self.assertTrue(self.message.answer.await_count >= 1)

    def test_instagram_carousel_order_uses_numeric_extractor_sequence(self):
        url = "https://www.instagram.com/p/numbered-carousel/"
        task_dir = Path(self.temp.name) / "numbered-carousel-task"
        task_dir.mkdir()
        paths = [
            self.make_file(task_dir / "post_1_10.jpg"),
            self.make_file(task_dir / "post_1_2.mp4"),
            self.make_file(task_dir / "post_1_1.jpg"),
        ]
        self.downloader.download.return_value = (paths, str(task_dir))

        self.run_handler(url)

        self.message.answer_media_group.assert_awaited_once()
        group = self.message.answer_media_group.await_args.args[0]
        self.assertEqual(
            [Path(item.media.path).name for item in group],
            ["post_1_1.jpg", "post_1_2.mp4", "post_1_10.jpg"],
        )
        self.assertIsInstance(group[0], app_main.InputMediaPhoto)
        self.assertIsInstance(group[1], app_main.InputMediaVideo)
        self.assertIsInstance(group[2], app_main.InputMediaPhoto)

    def test_instagram_mixed_carousel_skips_unsupported_item_without_reordering(self):
        url = "https://www.instagram.com/p/mixed-unsupported/"
        task_dir = Path(self.temp.name) / "mixed-unsupported-task"
        task_dir.mkdir()
        paths = [
            self.make_file(task_dir / "post_1.jpg"),
            self.make_file(task_dir / "post_2.avif"),
            self.make_file(task_dir / "post_3.mp4"),
        ]
        self.downloader.download.return_value = (paths, str(task_dir))

        self.run_handler(url)

        self.message.answer_media_group.assert_awaited_once()
        group = self.message.answer_media_group.await_args.args[0]
        self.assertEqual([Path(item.media.path).name for item in group], ["post_1.jpg", "post_3.mp4"])
        self.assertIsInstance(group[0], app_main.InputMediaPhoto)
        self.assertIsInstance(group[1], app_main.InputMediaVideo)

    def test_cached_mixed_carousel_replays_each_item_with_its_media_type(self):
        url = "https://www.instagram.com/p/cached-mixed/"
        self.db.get_cached_file.return_value = (
            ["cached-photo-id", "cached-video-id"],
            "carousel:photo,video",
        )
        self.message.answer_media_group = AsyncMock(return_value=[])

        with patch.object(app_main, "get_cache_id_for_url", return_value=7):
            self.run_handler(url)

        self.message.answer_media_group.assert_awaited_once()
        group = self.message.answer_media_group.await_args.args[0]
        self.assertIsInstance(group[0], app_main.InputMediaPhoto)
        self.assertEqual(group[0].media, "cached-photo-id")
        self.assertIsInstance(group[1], app_main.InputMediaVideo)
        self.assertEqual(group[1].media, "cached-video-id")

    def test_inline_cached_mixed_carousel_preserves_item_types(self):
        results = app_main._build_cached_inline_results(
            "result", ["photo-id", "video-id"], "carousel:photo,video", "caption", None, "test_bot",
        )

        self.assertIsInstance(results[0], app_main.InlineQueryResultCachedPhoto)
        self.assertEqual(results[0].photo_file_id, "photo-id")
        self.assertIsInstance(results[1], app_main.InlineQueryResultCachedVideo)
        self.assertEqual(results[1].video_file_id, "video-id")

    def test_sqlite_cache_preserves_ordered_carousel_types_without_schema_changes(self):
        database_path = Path(self.temp.name) / "carousel-cache.sqlite3"
        isolated_db = app_main.Database(str(database_path))
        self.addCleanup(isolated_db.connection.close)
        file_ids = ["photo-id", "video-id", "photo-id-2"]
        media_type = "carousel:photo,video,photo"

        isolated_db.save_file_to_cache("test-url", file_ids, media_type, 42)

        self.assertEqual(isolated_db.get_cached_file("test-url"), (file_ids, media_type))

    def test_instagram_eleven_item_carousel_uses_valid_9_and_2_groups(self):
        url = "https://www.instagram.com/p/eleven-items/"
        task_dir = Path(self.temp.name) / "eleven-item-task"
        task_dir.mkdir()
        paths = [self.make_file(task_dir / f"post_{index:02d}.jpg") for index in range(11)]
        self.downloader.download.return_value = (paths, str(task_dir))

        with patch.object(app_main.asyncio, "sleep", new=AsyncMock(return_value=None)):
            self.run_handler(url)

        groups = [call.args[0] for call in self.message.answer_media_group.await_args_list]
        self.assertEqual([len(group) for group in groups], [9, 2])
        self.assertTrue(all(2 <= len(group) <= 10 for group in groups))

    def test_p1_3_carousel_chunks_media_groups_and_persists_every_file_id(self):
        url = "https://www.instagram.com/p/carousel/"
        task_dir = Path(self.temp.name) / "carousel-task"
        task_dir.mkdir()
        paths = []
        for index in range(12):
            extension = ".jpg" if index % 2 == 0 else ".mp4"
            paths.append(self.make_file(task_dir / f"{index:02d}{extension}", 32 * 1024))
        self.downloader.download.return_value = (paths, str(task_dir))

        with patch.object(app_main.asyncio, "sleep", new=AsyncMock(return_value=None)):
            self.run_handler(url)

        self.assertEqual(self.message.answer_media_group.await_count, 2)
        first_batch, second_batch = [call.args[0] for call in self.message.answer_media_group.await_args_list]
        self.assertEqual((len(first_batch), len(second_batch)), (10, 2))
        self.assertTrue(all(isinstance(item.media, ProgressInputFile) for item in first_batch + second_batch))
        normalized_url = app_main.normalize_url(url)
        expected_caption = f"@test_bot\n🔗 {normalized_url}"
        self.assertEqual(first_batch[0].caption, expected_caption)
        self.assertTrue(all(item.caption is None for item in first_batch[1:] + second_batch))
        self.assertTrue(all(isinstance(item, (app_main.InputMediaPhoto, app_main.InputMediaVideo)) for item in first_batch + second_batch))

        cache_event = next(event for event in self.events if event[0] == "cache")
        expected_ids = [
            f"{'photo' if index % 2 == 0 else 'video'}:{Path(paths[index]).name}"
            for index in range(12)
        ]
        self.assertEqual(cache_event[2], expected_ids)
        self.assertEqual(cache_event[1], normalized_url)
        self.assertEqual(cache_event[4], 42)

    def test_p1_4_failed_photo_delivery_does_not_persist_and_cleans_task(self):
        url = "https://www.instagram.com/p/failing/"
        task_dir = Path(self.temp.name) / "failed-task"
        task_dir.mkdir()
        image_path = self.make_file(task_dir / "failure.jpg")
        self.downloader.download.return_value = ([image_path], str(task_dir))
        self.message.answer_photo.side_effect = RuntimeError("Telegram send failed")
        with patch.object(app_main, "ENABLE_CLEANUP", True):
            self.run_handler(url)

        self.message.answer_photo.assert_awaited_once()
        self.message.answer.assert_awaited_once()
        self.db.save_file_to_cache.assert_not_called()
        self.db.save_activity.assert_not_called()
        self.db.save_downloaded_file.assert_not_called()
        self.assertFalse(task_dir.exists())
        self.assertIn("cleanup", [event[0] for event in self.events])

    def test_partial_carousel_delivery_does_not_persist_cache_or_local_file(self):
        url = "https://www.instagram.com/p/partial-carousel/"
        task_dir = Path(self.temp.name) / "partial-carousel-task"
        task_dir.mkdir()
        paths = [self.make_file(task_dir / f"{index:02d}.jpg") for index in range(11)]
        self.downloader.download.return_value = (paths, str(task_dir))
        group_calls = 0

        def send_group(media):
            nonlocal group_calls
            group_calls += 1
            if group_calls == 2:
                raise RuntimeError("second group delivery failed")
            return self.record_media_group(media)

        self.message.answer_media_group.side_effect = send_group

        with patch.object(app_main, "ENABLE_CLEANUP", True):
            self.run_handler(url)

        self.assertEqual(self.message.answer_media_group.await_count, 2)
        self.db.save_file_to_cache.assert_not_called()
        self.db.save_downloaded_file.assert_not_called()
        self.db.delete_downloaded_file_for_task.assert_any_call(app_main.normalize_url(url), str(task_dir))
        result = app_main.active_downloads.get(app_main.normalize_url(url))
        self.assertIsNone(result)


if __name__ == "__main__":
    unittest.main()
