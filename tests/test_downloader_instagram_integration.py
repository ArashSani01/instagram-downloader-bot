"""P0 integration tests for shared Downloader/Instagram service behavior."""

import os
import sys
import tempfile
import types
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

# Import main.py with inert settings so config.py/dotenv never reads a local
# .env file and no real credential can enter the test process through config.
_test_config = types.ModuleType("config")
_test_config.get_settings = lambda: SimpleNamespace(
    # Syntactically valid placeholder accepted by Aiogram; no API call is made.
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
    from main import Downloader  # noqa: E402
finally:
    if _previous_config is None:
        sys.modules.pop("config", None)
    else:
        sys.modules["config"] = _previous_config


class DownloaderInstagramIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.downloader = Downloader.__new__(Downloader)
        self.downloader.base_dir = self.temp.name
        self.downloader.instagram = Mock()
        self.downloader.auto_fix_for_telegram = Mock(side_effect=lambda path, _directory: path)

    @staticmethod
    def write_sized_file(path: Path, size: int) -> str:
        path.write_bytes(b"x" * size)
        return str(path)

    def test_p0_1_successful_reel_returns_file_and_task_directory(self):
        url = "https://www.instagram.com/reel/example/"
        expected_files = []

        def extract(_url, task_dir, content_type):
            self.assertEqual(_url, url)
            self.assertEqual(content_type, "video")
            expected_files.append(
                self.write_sized_file(Path(task_dir) / "reel.mp4", 256 * 1024)
            )

        self.downloader.instagram.download.side_effect = extract

        result = self.downloader._download_impl(url)

        self.assertIsInstance(result, tuple)
        files, task_dir = result
        self.assertEqual(files, expected_files)
        self.assertTrue(os.path.isdir(task_dir))
        self.assertEqual(os.path.dirname(files[0]), task_dir)
        self.downloader.instagram.download.assert_called_once_with(url, task_dir, "video")
        self.downloader.auto_fix_for_telegram.assert_called_once_with(files[0], task_dir)

    def test_p0_2_post_and_carousel_enumerate_only_eligible_files(self):
        url = "https://www.instagram.com/p/example/"
        expected_files = []

        def extract(_url, task_dir, content_type):
            self.assertEqual(_url, url)
            self.assertEqual(content_type, "photo")
            directory = Path(task_dir)
            expected_files.extend([
                self.write_sized_file(directory / "01-image.jpg", 24 * 1024),
                self.write_sized_file(directory / "02-video.mp4", 180 * 1024),
                self.write_sized_file(directory / "03-small.jpg", 8 * 1024),
            ])
            self.write_sized_file(directory / "04-incomplete.jpg.part", 50 * 1024)
            self.write_sized_file(directory / "05-incomplete.ytdl", 50 * 1024)

        self.downloader.instagram.download.side_effect = extract

        result = self.downloader._download_impl(url)

        self.assertIsInstance(result, tuple)
        files, task_dir = result
        self.assertCountEqual(files, expected_files)
        self.assertEqual(len(files), 3)
        self.assertTrue(os.path.isdir(task_dir))
        self.assertTrue(all(os.path.isfile(path) for path in files))
        self.downloader.instagram.download.assert_called_once_with(url, task_dir, "photo")
        self.downloader.auto_fix_for_telegram.assert_called_once_with(expected_files[1], task_dir)

    def test_p0_3_extraction_failure_uses_gallery_fallback_and_returns_files(self):
        url = "https://www.instagram.com/reel/example/"
        fallback_files = []
        self.downloader.instagram.download.side_effect = RuntimeError("extract failed")

        def fallback(_url, task_dir):
            self.assertEqual(_url, url)
            fallback_files.append(
                self.write_sized_file(Path(task_dir) / "fallback.mp4", 80 * 1024)
            )

        self.downloader.instagram.download_gallery_fallback.side_effect = fallback

        files, task_dir = self.downloader._download_impl(url)

        self.assertEqual(files, fallback_files)
        self.assertTrue(os.path.isdir(task_dir))
        self.downloader.instagram.download_gallery_fallback.assert_called_once_with(url, task_dir)

    def test_p0_3_photo_extractor_failure_does_not_repeat_gallery_fallback(self):
        url = "https://www.instagram.com/p/example/"
        self.downloader.instagram.download.side_effect = RuntimeError("extract failed")

        with self.assertRaisesRegex(RuntimeError, "extract failed"):
            self.downloader._download_impl(url)

        task_dir = self.downloader.instagram.download.call_args.args[1]
        self.downloader.instagram.download_gallery_fallback.assert_not_called()
        self.assertFalse(os.path.exists(task_dir))

    def test_p0_4_empty_output_raises_and_removes_task_directory(self):
        url = "https://www.instagram.com/p/example/"

        with self.assertRaisesRegex(Exception, "No files downloaded"):
            self.downloader._download_impl(url)

        task_dir = self.downloader.instagram.download.call_args.args[1]
        self.downloader.instagram.download.assert_called_once_with(url, task_dir, "photo")
        self.assertFalse(os.path.exists(task_dir))
        self.downloader.instagram.download_gallery_fallback.assert_not_called()


if __name__ == "__main__":
    unittest.main()
