"""Regression tests for forwarding BOT_PROXY to media extractors."""

import os
import shutil
import sys
import tempfile
import types
import unittest
from threading import RLock
from unittest.mock import Mock, patch

# Import the application without reading a real .env or token.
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
    bot_proxy="",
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
    options_seen = []

    def __init__(self, options):
        self.__class__.options_seen.append(options)

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def download(self, _urls):
        return None


class DownloaderProxyTests(unittest.TestCase):
    PROXY = "socks5://127.0.0.1:10808"

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.downloader = app_main.Downloader.__new__(app_main.Downloader)
        self.downloader.base_dir = self.temp.name
        self.downloader._progress_hook = Mock()
        FakeYoutubeDL.options_seen = []
        self.fake_ytdlp = types.ModuleType("yt_dlp")
        self.fake_ytdlp.YoutubeDL = FakeYoutubeDL
        self.ytdlp_patch = patch.dict(sys.modules, {"yt_dlp": self.fake_ytdlp})
        self.ytdlp_patch.start()
        self.addCleanup(self.ytdlp_patch.stop)
        self.proxy_patch = patch.object(app_main, "BOT_PROXY", self.PROXY)
        self.proxy_patch.start()
        self.addCleanup(self.proxy_patch.stop)

    def test_youtube_ytdlp_fallback_receives_configured_proxy(self):
        self.downloader._download_youtube_with_cookies(
            "https://www.youtube.com/watch?v=example", self.temp.name
        )
        self.assertEqual(FakeYoutubeDL.options_seen[-1]["proxy"], self.PROXY)

    def test_shared_ytdlp_download_receives_configured_proxy(self):
        self.downloader._download_ytdlp("https://www.youtube.com/watch?v=example", self.temp.name)
        options = FakeYoutubeDL.options_seen[-1]
        self.assertEqual(options["proxy"], self.PROXY)
        self.assertIn("youtube", options["extractor_args"])

    def test_optional_pytubefix_primary_receives_protocol_proxy_map(self):
        pytubefix = types.ModuleType("pytubefix")
        pytubefix.YouTube = Mock(side_effect=RuntimeError("stop before any network access"))
        exceptions = types.ModuleType("pytubefix.exceptions")
        exceptions.VideoUnavailable = type("VideoUnavailable", (Exception,), {})
        exceptions.RegexMatchError = type("RegexMatchError", (Exception,), {})
        exceptions.BotDetection = type("BotDetection", (Exception,), {})
        with patch.dict(sys.modules, {"pytubefix": pytubefix, "pytubefix.exceptions": exceptions}):
            with self.assertRaisesRegex(RuntimeError, "stop before"):
                self.downloader._download_youtube_pytubefix(
                    "https://www.youtube.com/watch?v=example", self.temp.name
                )
        self.assertEqual(
            pytubefix.YouTube.call_args.kwargs["proxies"],
            {"http": self.PROXY, "https": self.PROXY},
        )

    def test_main_gallery_dl_invocation_receives_proxy_flag(self):
        with patch.object(self.downloader, "_get_cookies_file", return_value=None), patch.object(
            app_main.subprocess, "run"
        ) as run:
            self.downloader._download_gallery_dl("https://www.tiktok.com/photo/example", self.temp.name)
        command = run.call_args.args[0]
        self.assertEqual(command[command.index("--proxy") + 1], self.PROXY)
        self.assertEqual(command[-1], "https://www.tiktok.com/photo/example")

    def test_gallery_dl_runs_as_module_when_script_is_absent_from_windows_path(self):
        url = "https://www.instagram.com/p/example/"
        with patch.dict(os.environ, {"PATH": self.temp.name}), patch.object(
            self.downloader, "_get_cookies_file", return_value=None
        ), patch.object(app_main.subprocess, "run") as run:
            self.assertIsNone(shutil.which("gallery-dl"))
            self.downloader._download_gallery_dl(url, self.temp.name)

        command = run.call_args.args[0]
        self.assertEqual(command[:3], [sys.executable, "-m", "gallery_dl"])
        self.assertIn("--dest", command)
        self.assertIn(self.temp.name, command)
        self.assertEqual(command[command.index("--proxy") + 1], self.PROXY)
        self.assertEqual(command[-1], url)

    def test_instagram_gallery_dl_runs_as_current_python_module(self):
        url = "https://www.instagram.com/p/example/"
        service = InstagramDownloader(
            cookies_base_dir=self.temp.name,
            progress_hook=Mock(),
            ytdlp_lock=RLock(),
            url_validator=app_main.is_supported_url,
            proxy=self.PROXY,
        )
        with patch.dict(os.environ, {"PATH": self.temp.name}), patch(
            "app.services.instagram.subprocess.run"
        ) as run:
            self.assertIsNone(shutil.which("gallery-dl"))
            service._download_gallery_dl(url, self.temp.name)

        command = run.call_args.args[0]
        self.assertEqual(command[:3], [sys.executable, "-m", "gallery_dl"])
        self.assertEqual(command[command.index("--proxy") + 1], self.PROXY)
        self.assertEqual(command[-1], url)

    def test_gallery_dl_logs_launch_and_download_failures_without_raw_details(self):
        url = "https://www.instagram.com/p/example/?token=do-not-log"
        with patch.object(self.downloader, "_get_cookies_file", return_value=None), patch.object(
            app_main.subprocess, "run", side_effect=FileNotFoundError("sensitive launch detail")
        ):
            with self.assertLogs(app_main.logger, level="ERROR") as captured:
                with self.assertRaises(FileNotFoundError):
                    self.downloader._download_gallery_dl(url, self.temp.name)
        launch_log = "\n".join(captured.output)
        self.assertIn("Unable to start gallery-dl", launch_log)
        self.assertNotIn("sensitive launch detail", launch_log)
        self.assertNotIn("do-not-log", launch_log)

        failure = app_main.subprocess.CalledProcessError(1, "gallery-dl", stderr="download detail")
        with patch.object(self.downloader, "_get_cookies_file", return_value=None), patch.object(
            app_main.subprocess, "run", side_effect=failure
        ):
            with self.assertLogs(app_main.logger, level="WARNING") as captured:
                with self.assertRaises(app_main.subprocess.CalledProcessError):
                    self.downloader._download_gallery_dl(url, self.temp.name)
        download_log = "\n".join(captured.output)
        self.assertIn("started but exited with a download error", download_log)
        self.assertNotIn("download detail", download_log)

    def test_no_proxy_omits_extractor_proxy_options(self):
        with patch.object(app_main, "BOT_PROXY", ""):
            self.downloader._download_ytdlp("https://www.youtube.com/watch?v=example", self.temp.name)
            self.assertNotIn("proxy", FakeYoutubeDL.options_seen[-1])
            with patch.object(self.downloader, "_get_cookies_file", return_value=None), patch.object(
                app_main.subprocess, "run"
            ) as run:
                self.downloader._download_gallery_dl("https://www.tiktok.com/photo/example", self.temp.name)
            self.assertNotIn("--proxy", run.call_args.args[0])

    def test_instagram_ytdlp_and_gallery_dl_receive_proxy(self):
        service = InstagramDownloader(
            cookies_base_dir=self.temp.name,
            progress_hook=Mock(),
            ytdlp_lock=RLock(),
            url_validator=app_main.is_supported_url,
            proxy=self.PROXY,
        )
        service._download_ytdlp("https://www.instagram.com/p/example/", self.temp.name)
        self.assertEqual(FakeYoutubeDL.options_seen[-1]["proxy"], self.PROXY)
        with patch("app.services.instagram.subprocess.run") as run:
            service._download_gallery_dl("https://www.instagram.com/p/example/", self.temp.name)
        command = run.call_args.args[0]
        self.assertEqual(command[command.index("--proxy") + 1], self.PROXY)
        self.assertEqual(command[-1], "https://www.instagram.com/p/example/")

    def test_instagram_reel_options_receive_proxy(self):
        service = InstagramDownloader(
            cookies_base_dir=self.temp.name,
            progress_hook=Mock(),
            ytdlp_lock=RLock(),
            url_validator=app_main.is_supported_url,
            proxy=self.PROXY,
        )
        self.assertEqual(service._reel_options(self.temp.name)["proxy"], self.PROXY)


if __name__ == "__main__":
    unittest.main()
