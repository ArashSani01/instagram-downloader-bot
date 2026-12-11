import ast
import logging
import os
import sys
import subprocess
import tempfile
import types
import unittest
from pathlib import Path
from threading import RLock
from types import SimpleNamespace
from unittest.mock import Mock, patch

# Import the application's actual validator without reading a local .env.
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
    from app.services.instagram import InstagramDownloader  # noqa: E402
finally:
    if _previous_config is None:
        sys.modules.pop("config", None)
    else:
        sys.modules["config"] = _previous_config


class FakeYoutubeDL:
    calls = []

    def __init__(self, options):
        self.options = options
        self.__class__.calls.append(options)

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def download(self, urls):
        self.__class__.calls.append(urls)


class InstagramServiceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.downloader = InstagramDownloader(
            cookies_base_dir=self.temp.name,
            progress_hook=Mock(),
            ytdlp_lock=RLock(),
            url_validator=app_main.is_supported_url,
            logger_instance=logging.getLogger("test.instagram"),
        )
        FakeYoutubeDL.calls = []
        self.yt_dlp = Mock(YoutubeDL=FakeYoutubeDL)
        self.modules = patch.dict("sys.modules", {"yt_dlp": self.yt_dlp})
        self.modules.start()
        self.addCleanup(self.modules.stop)

    def test_reel_dispatch_tries_no_cookie_then_cookie(self):
        with patch.object(self.downloader, "_download_reel_no_cookies", side_effect=RuntimeError("first")) as no_cookie, patch.object(self.downloader, "_download_reel_with_cookies") as with_cookie:
            self.downloader.download("https://www.instagram.com/reel/id/", "task", "video")
        no_cookie.assert_called_once()
        with_cookie.assert_called_once()

    def test_reel_method_configures_yt_dlp(self):
        self.downloader._download_reel_no_cookies("https://www.instagram.com/reel/id/", self.temp.name)
        options = FakeYoutubeDL.calls[0]
        self.assertIn("%(id)s.%(ext)s", options["outtmpl"])
        self.assertEqual(options["extractor_args"], {"instagram": {"include_carousel": True}})
        self.assertEqual(FakeYoutubeDL.calls[1], ["https://www.instagram.com/reel/id/"])

    def test_story_video_dispatch_remains_on_existing_ytdlp_path(self):
        url = "https://www.instagram.com/stories/example/123/"
        with patch.object(self.downloader, "_download_ytdlp") as ytdlp, patch.object(
            self.downloader, "_download_gallery_dl"
        ) as gallery:
            self.downloader.download(url, "task", "video")
        ytdlp.assert_called_once_with(url, "task")
        gallery.assert_not_called()

    def test_photo_dispatch_uses_gallery_without_video_only_fallback(self):
        url = "https://www.instagram.com/p/id/"
        with patch.object(self.downloader, "_download_gallery_dl", side_effect=RuntimeError("gallery")) as gallery, patch.object(
            self.downloader, "_download_ytdlp"
        ) as ytdlp:
            with self.assertRaisesRegex(RuntimeError, "gallery"):
                self.downloader.download(url, "task", "photo")
        gallery.assert_called_once_with(url, "task")
        ytdlp.assert_not_called()

    def test_gallery_failure_logs_sanitized_return_code_and_diagnostic_category(self):
        secret_diagnostic = (
            "HttpError: InvalidSchema: Missing dependencies for SOCKS support; "
            "session=DO_NOT_LOG url=https://instagram.com/p/id/?token=DO_NOT_LOG"
        )
        error = subprocess.CalledProcessError(
            4, ["gallery_dl"], stderr=secret_diagnostic,
        )

        with patch("app.services.instagram.subprocess.run", side_effect=error), self.assertLogs(
            "test.instagram", level="WARNING"
        ) as captured:
            with self.assertRaises(subprocess.CalledProcessError):
                self.downloader.download("https://www.instagram.com/p/id/", self.temp.name, "photo")

        logged = "\n".join(captured.output)
        self.assertIn("returncode=4", logged)
        self.assertIn("SOCKS proxy support dependency is missing", logged)
        self.assertNotIn("DO_NOT_LOG", logged)
        self.assertNotIn("token=", logged)

    def test_direct_service_rejects_unsupported_and_lookalike_hosts_before_extractors(self):
        for url in (
            "https://attacker.example/p/id/",
            "https://instagram.com.attacker.example/p/id/",
        ):
            with self.subTest(url=url), patch.object(self.downloader, "_download_gallery_dl") as gallery, patch.object(
                self.downloader, "_download_ytdlp"
            ) as ytdlp, patch.object(self.downloader, "_download_reel_no_cookies") as reel:
                with self.assertRaisesRegex(ValueError, "Unsupported or invalid Instagram URL"):
                    self.downloader.download(url, "task", "photo")
                gallery.assert_not_called()
                ytdlp.assert_not_called()
                reel.assert_not_called()

    def test_direct_service_accepts_valid_instagram_url_and_dispatches(self):
        url = "https://www.instagram.com/p/id/?img_index=2"
        with patch.object(self.downloader, "_download_gallery_dl") as gallery:
            self.downloader.download(url, "task", "photo")
        gallery.assert_called_once_with(url, "task")

    def test_gallery_fallback_rejects_unsupported_url_before_extractor(self):
        with patch.object(self.downloader, "_download_gallery_dl") as gallery:
            with self.assertRaisesRegex(ValueError, "Unsupported or invalid Instagram URL"):
                self.downloader.download_gallery_fallback("https://attacker.example/p/id", "task")
        gallery.assert_not_called()

    def test_cookie_selection_prefers_instagram_file_then_generic(self):
        instagram_cookie = Path(self.temp.name) / "ig_cookies.txt"
        generic_cookie = Path(self.temp.name) / "cookies.txt"
        generic_cookie.touch()
        self.assertEqual(self.downloader.get_cookies_file(), str(generic_cookie))
        instagram_cookie.touch()
        self.assertEqual(self.downloader.get_cookies_file(), str(instagram_cookie))

    def test_cookie_reel_uses_only_nonempty_selected_file(self):
        cookie = Path(self.temp.name) / "ig_cookies.txt"
        cookie.write_text("placeholder only", encoding="utf-8")
        self.downloader._download_reel_with_cookies("https://www.instagram.com/reel/id/", self.temp.name)
        self.assertEqual(FakeYoutubeDL.calls[0]["cookiefile"], str(cookie))

    def test_gallery_fallback_passes_returned_file_paths_through(self):
        expected = [os.path.join(self.temp.name, "post_1_1.jpg")]
        with patch("app.services.instagram.subprocess.run") as run:
            self.downloader.download_gallery_fallback("https://www.instagram.com/p/id/", self.temp.name)
        args, kwargs = run.call_args
        self.assertEqual(args[0][-1], "https://www.instagram.com/p/id/")
        self.assertTrue(kwargs["check"])
        self.assertEqual(expected[0], os.path.join(self.temp.name, "post_1_1.jpg"))

    def test_extraction_errors_propagate(self):
        with patch.object(self.downloader, "_download_ytdlp", side_effect=RuntimeError("extract failed")):
            with self.assertRaisesRegex(RuntimeError, "extract failed"):
                self.downloader.download("https://www.instagram.com/p/id/", "task", "video")


class DispatchPreservationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        source = Path(__file__).parents[1].joinpath("main.py").read_text(encoding="utf-8")
        cls.tree = ast.parse(source)

    def test_youtube_tiktok_and_soundcloud_dispatch_remain_in_legacy_downloader(self):
        downloader = next(node for node in self.tree.body if isinstance(node, ast.ClassDef) and node.name == "Downloader")
        impl = next(node for node in downloader.body if isinstance(node, ast.FunctionDef) and node.name == "_download_impl")
        text = ast.get_source_segment(Path(__file__).parents[1].joinpath("main.py").read_text(encoding="utf-8"), impl)
        self.assertIn("self._download_youtube_pytubefix(url, task_dir)", text)
        self.assertIn("self._download_youtube_with_cookies(url, task_dir)", text)
        self.assertIn("self._download_gallery_dl(url, task_dir)", text)
        self.assertIn("self._get_soundcloud_metadata(url)", ast.get_source_segment(Path(__file__).parents[1].joinpath("main.py").read_text(encoding="utf-8"), downloader))


if __name__ == "__main__":
    unittest.main()
