"""Mocked regression tests for the existing non-Instagram downloader paths."""

import json
import os
import sys
import tempfile
import types
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

# Keep import-time configuration inert; never load local credentials or .env.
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


class NonInstagramDownloaderRegressionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.downloader = app_main.Downloader.__new__(app_main.Downloader)
        self.downloader.base_dir = str(self.root)
        self.downloader.instagram = Mock()
        self.downloader.auto_fix_for_telegram = Mock(side_effect=lambda path, _directory: path)

    @staticmethod
    def write_file(path: Path, size: int = 32 * 1024) -> str:
        path.write_bytes(b"x" * size)
        return str(path)

    def test_youtube_uses_pytubefix_first_then_ytdlp_fallback_and_returns_files(self):
        url = "https://www.youtube.com/watch?v=test-video"
        calls = []

        def pytube(_url, _task_dir):
            calls.append("pytubefix")
            raise RuntimeError("primary extractor failed")

        def ytdlp(_url, task_dir):
            calls.append("yt-dlp")
            self.write_file(Path(task_dir) / "youtube.mp4")

        with patch.object(self.downloader, "_download_youtube_pytubefix", side_effect=pytube) as primary, patch.object(
            self.downloader, "_download_youtube_with_cookies", side_effect=ytdlp
        ) as fallback:
            files, task_dir = self.downloader._download_impl(url)

        self.assertEqual(calls, ["pytubefix", "yt-dlp"])
        primary.assert_called_once_with(url, task_dir)
        fallback.assert_called_once_with(url, task_dir)
        self.assertEqual(files, [str(Path(task_dir) / "youtube.mp4")])
        self.assertTrue(Path(task_dir).is_dir())
        self.downloader.auto_fix_for_telegram.assert_called_once_with(files[0], task_dir)

    def test_youtube_primary_success_does_not_invoke_fallback(self):
        url = "https://youtu.be/test-video"

        def pytube(_url, task_dir):
            self.write_file(Path(task_dir) / "youtube.mp4")

        with patch.object(self.downloader, "_download_youtube_pytubefix", side_effect=pytube), patch.object(
            self.downloader, "_download_youtube_with_cookies"
        ) as fallback:
            files, task_dir = self.downloader._download_impl(url)

        fallback.assert_not_called()
        self.assertEqual(files, [str(Path(task_dir) / "youtube.mp4")])

    def test_tiktok_photo_uses_existing_gallery_dl_path(self):
        url = "https://www.tiktok.com/photo/123"

        def gallery(_url, task_dir):
            self.write_file(Path(task_dir) / "tiktok-photo.jpg")

        with patch.object(self.downloader, "_download_gallery_dl", side_effect=gallery) as gallery_dl, patch.object(
            self.downloader, "_download_ytdlp"
        ) as ytdlp:
            files, task_dir = self.downloader._download_impl(url)

        gallery_dl.assert_called_once_with(url, task_dir)
        ytdlp.assert_not_called()
        self.assertEqual(files, [str(Path(task_dir) / "tiktok-photo.jpg")])

    def test_tiktok_video_uses_existing_ytdlp_path(self):
        url = "https://www.tiktok.com/@creator/video/123"

        def ytdlp(_url, task_dir):
            self.write_file(Path(task_dir) / "tiktok-video.mp4")

        with patch.object(self.downloader, "_download_ytdlp", side_effect=ytdlp) as ytdlp_mock, patch.object(
            self.downloader, "_download_gallery_dl"
        ) as gallery_dl:
            files, task_dir = self.downloader._download_impl(url)

        ytdlp_mock.assert_called_once_with(url, task_dir)
        gallery_dl.assert_not_called()
        self.assertEqual(files, [str(Path(task_dir) / "tiktok-video.mp4")])

    def test_tiktok_gallery_dl_is_retried_after_extraction_failure(self):
        url = "https://www.tiktok.com/photo/123"
        gallery_calls = []

        def gallery(_url, task_dir):
            gallery_calls.append(task_dir)
            if len(gallery_calls) == 1:
                raise RuntimeError("initial gallery failure")
            self.write_file(Path(task_dir) / "fallback.jpg")

        with patch.object(self.downloader, "_download_gallery_dl", side_effect=gallery) as gallery_dl, patch.object(
            self.downloader, "_download_ytdlp", side_effect=RuntimeError("yt-dlp failure")
        ) as ytdlp:
            files, task_dir = self.downloader._download_impl(url)

        self.assertEqual(gallery_dl.call_count, 2)
        self.assertEqual(gallery_calls, [task_dir, task_dir])
        ytdlp.assert_called_once_with(url, task_dir)
        self.assertEqual(files, [str(Path(task_dir) / "fallback.jpg")])

    def test_soundcloud_dispatches_audio_and_writes_sanitized_metadata(self):
        url = "https://soundcloud.com/artist/track"
        metadata = {
            "title": "A Track: Title/Live",
            "uploader": "Artist * Name",
            "thumbnail": None,
            "description": "test metadata",
        }

        def ytdlp(_url, task_dir):
            self.write_file(Path(task_dir) / "original.mp3")

        with patch.object(self.downloader, "_download_ytdlp", side_effect=ytdlp) as ytdlp_mock, patch.object(
            self.downloader, "_get_soundcloud_metadata", return_value=metadata
        ) as metadata_mock:
            files, task_dir = self.downloader._download_impl(url)

        ytdlp_mock.assert_called_once_with(url, task_dir)
        metadata_mock.assert_called_once_with(url)
        expected = str(Path(task_dir) / "Artist  Name - A Track TitleLive.mp3")
        self.assertEqual(files, [expected])
        self.assertTrue(Path(expected).is_file())
        self.assertEqual(json.loads((Path(task_dir) / "metadata.json").read_text(encoding="utf-8")), metadata)

    def test_shared_cookie_selection_prefers_youtube_then_generic_fallback(self):
        self.write_file(self.root / "yt_cookies.txt", 0)
        self.write_file(self.root / "cookies.txt", 0)
        fake_main = self.root / "main.py"
        fake_main.touch()

        with patch.object(app_main, "__file__", str(fake_main)):
            self.assertEqual(
                self.downloader._get_cookies_file("https://youtube.com/watch?v=x"),
                str(self.root / "yt_cookies.txt"),
            )
            self.assertEqual(
                self.downloader._get_cookies_file("https://www.tiktok.com/@x/video/1"),
                str(self.root / "cookies.txt"),
            )
            self.assertEqual(
                self.downloader._get_cookies_file("https://soundcloud.com/a/b"),
                str(self.root / "cookies.txt"),
            )

    def test_instagram_cookie_selection_stays_in_instagram_service(self):
        self.write_file(self.root / "cookies.txt", 0)
        service = InstagramDownloader(
            cookies_base_dir=str(self.root),
            progress_hook=Mock(),
            ytdlp_lock=Mock(),
            url_validator=app_main.is_supported_url,
        )
        self.assertEqual(service.get_cookies_file(), str(self.root / "cookies.txt"))
        instagram_cookie = self.root / "ig_cookies.txt"
        instagram_cookie.touch()
        self.assertEqual(service.get_cookies_file(), str(instagram_cookie))

    def test_auto_fix_remuxes_h264_video_with_expected_ffmpeg_arguments(self):
        del self.downloader.auto_fix_for_telegram
        input_path = Path(self.temp.name) / "source.mp4"
        self.write_file(input_path, 4096)
        output_path = Path(self.temp.name) / "source_fast.mp4"
        ffprobe = SimpleNamespace(
            returncode=0,
            stdout=json.dumps({"streams": [
                {"codec_type": "video", "codec_name": "h264"},
                {"codec_type": "audio", "codec_name": "aac"},
            ]}),
            stderr="",
        )

        def subprocess_side_effect(cmd, **_kwargs):
            if cmd[0] == "ffprobe":
                return ffprobe
            output_path.write_bytes(b"f" * 2048)
            return SimpleNamespace(returncode=0, stdout="", stderr="")

        with patch.object(app_main.subprocess, "run", side_effect=subprocess_side_effect) as run:
            result = self.downloader.auto_fix_for_telegram(str(input_path), self.temp.name)

        self.assertEqual(result, str(output_path))
        self.assertFalse(input_path.exists())
        self.assertEqual(run.call_count, 2)
        ffmpeg_cmd = run.call_args.args[0]
        self.assertEqual(ffmpeg_cmd[0], "ffmpeg")
        self.assertIn("-c", ffmpeg_cmd)
        self.assertEqual(ffmpeg_cmd[ffmpeg_cmd.index("-c") + 1], "copy")
        self.assertIn("+faststart", ffmpeg_cmd)
        self.assertEqual(ffmpeg_cmd[-1], str(output_path))

    def test_auto_fix_falls_back_to_transcode_when_remux_fails(self):
        del self.downloader.auto_fix_for_telegram
        input_path = Path(self.temp.name) / "source.mp4"
        self.write_file(input_path, 4096)
        fixed_path = Path(self.temp.name) / "source_fixed.mp4"
        ffprobe = SimpleNamespace(
            returncode=0,
            stdout=json.dumps({"streams": [
                {"codec_type": "video", "codec_name": "h264"},
                {"codec_type": "audio", "codec_name": "aac"},
            ]}),
            stderr="",
        )

        def subprocess_side_effect(cmd, **_kwargs):
            if cmd[0] == "ffprobe":
                return ffprobe
            return SimpleNamespace(returncode=1, stdout="", stderr="remux error")

        def transcode(_input, _output_dir):
            fixed_path.write_bytes(b"f" * 2048)
            return str(fixed_path)

        with patch.object(app_main.subprocess, "run", side_effect=subprocess_side_effect) as run, patch.object(
            self.downloader, "fix_video_for_telegram", side_effect=transcode
        ) as fix:
            result = self.downloader.auto_fix_for_telegram(str(input_path), self.temp.name)

        self.assertEqual(result, str(fixed_path))
        self.assertEqual(run.call_count, 2)
        fix.assert_called_once_with(str(input_path), self.temp.name)
        self.assertFalse(input_path.exists())


if __name__ == "__main__":
    unittest.main()
