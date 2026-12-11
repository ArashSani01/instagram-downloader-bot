"""Deterministic URL validation and fetch-boundary security tests."""

import asyncio
import importlib.util
import os
import sys
import tempfile
import types
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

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
    from flask import Flask
    _mcp_path = Path(__file__).parents[1] / "mcp" / "mcp_server.py"
    _mcp_spec = importlib.util.spec_from_file_location("project_mcp_server", _mcp_path)
    mcp_server = importlib.util.module_from_spec(_mcp_spec)
    _fake_mcp = types.ModuleType("mcp")
    _fake_mcp.__path__ = []
    _fake_mcp_server = types.ModuleType("mcp.server")
    _fake_mcp_server.__path__ = []
    _fake_fastmcp = types.ModuleType("mcp.server.fastmcp")
    _fake_transport = types.ModuleType("mcp.server.transport_security")

    class _FakeFastMCP:
        def __init__(self, *_args, **_kwargs):
            pass

        def tool(self, *_args, **_kwargs):
            return lambda function: function

        def run(self, *_args, **_kwargs):
            pass

    class _FakeImage:
        def __init__(self, **_kwargs):
            pass

    class _FakeTransportSecuritySettings:
        def __init__(self, **_kwargs):
            pass

    _fake_fastmcp.FastMCP = _FakeFastMCP
    _fake_fastmcp.Image = _FakeImage
    _fake_transport.TransportSecuritySettings = _FakeTransportSecuritySettings
    with patch.dict(sys.modules, {
        "mcp": _fake_mcp,
        "mcp.server": _fake_mcp_server,
        "mcp.server.fastmcp": _fake_fastmcp,
        "mcp.server.transport_security": _fake_transport,
    }):
        _mcp_spec.loader.exec_module(mcp_server)
finally:
    if _previous_config is None:
        sys.modules.pop("config", None)
    else:
        sys.modules["config"] = _previous_config


class UrlValidationTests(unittest.TestCase):
    def test_supported_platform_urls_are_accepted(self):
        urls = (
            "https://instagram.com/example",
            "https://www.instagram.com/p/example/?img_index=2",
            "https://www.youtube.com/watch?v=abc&t=4",
            "https://youtu.be/abc?t=4",
            "https://www.tiktok.com/@creator/video/123",
            "https://vt.tiktok.com/short-code/",
            "https://soundcloud.com/artist/track?si=tracking",
            "http://instagram.com/example",
        )
        for url in urls:
            with self.subTest(url=url):
                self.assertTrue(app_main.is_supported_url(url))

    def test_legitimate_platform_subdomains_and_terminal_dot_are_accepted(self):
        for url in (
            "https://m.instagram.com/p/abc/",
            "https://a.b.youtube.com/watch?v=abc",
            "https://vm.tiktok.com/code/",
            "https://www.soundcloud.com/a/b",
            "https://www.instagram.com./p/abc/",
        ):
            with self.subTest(url=url):
                self.assertTrue(app_main.is_supported_url(url))

    def test_lookalikes_and_platform_strings_outside_hostname_are_rejected(self):
        for url in (
            "https://instagram.com.attacker.example/example",
            "https://attacker.example/instagram.com/example",
            "https://attacker.example/?url=youtube.com",
            "https://notinstagram.com/example",
            "https://soundcloud.com.attacker.example/track",
        ):
            with self.subTest(url=url):
                self.assertFalse(app_main.is_supported_url(url))

    def test_unsupported_schemes_credentials_and_ports_are_rejected(self):
        for url in (
            "ftp://instagram.com/file",
            "file:///etc/passwd",
            "javascript:https://instagram.com/",
            "https://user:password@instagram.com/example",
            "https://@instagram.com/example",
            "https://instagram.com:8443/example",
            "http://instagram.com:443/example",
        ):
            with self.subTest(url=url):
                self.assertFalse(app_main.is_supported_url(url))

    def test_default_ports_are_accepted(self):
        self.assertTrue(app_main.is_supported_url("https://instagram.com:443/p/abc"))
        self.assertTrue(app_main.is_supported_url("http://instagram.com:80/p/abc"))

    def test_malformed_and_ip_literal_hosts_are_rejected(self):
        for url in (
            "https://[::1",
            "https://instagram.com:bad/p/abc",
            "https:///instagram.com/p/abc",
            "https://instagram.com..example/p/abc",
            "https://instagram.com../p/abc",
            "http://127.0.0.1/instagram.com",
            "http://192.168.1.1/youtube.com",
            "http://[::1]/tiktok.com",
            "https://instagram%2ecom.example/path",
        ):
            with self.subTest(url=url):
                self.assertFalse(app_main.is_supported_url(url))

    def test_scheme_less_platform_urls_are_safely_assumed_https(self):
        self.assertTrue(app_main.is_supported_url("www.instagram.com/p/abc/?img_index=1"))
        self.assertTrue(app_main.is_supported_url("youtu.be/abc"))
        self.assertFalse(app_main.is_supported_url("//instagram.com/p/abc"))
        self.assertFalse(app_main.is_supported_url("attacker.example/instagram.com"))

    def test_normalization_remains_separate_and_preserves_platform_parameters(self):
        original = "https://www.youtube.com/watch?v=abc&t=9&feature=share"
        self.assertTrue(app_main.is_supported_url(original))
        self.assertEqual(app_main.normalize_url(original), "https://www.youtube.com/watch?v=abc&t=9")

    def test_redacted_url_hides_userinfo_and_all_query_values(self):
        safe = app_main.redact_url("https://user:secret@instagram.com/p/abc?access_token=secret&img_index=1")
        self.assertNotIn("user", safe)
        self.assertNotIn("secret", safe)
        self.assertNotIn("access_token", safe)
        self.assertNotIn("img_index", safe)


class BoundaryValidationTests(unittest.TestCase):
    def test_downloader_direct_call_rejects_before_cache_or_extractor(self):
        downloader = app_main.Downloader.__new__(app_main.Downloader)
        with patch.object(app_main, "db") as database, patch.object(downloader, "_download_impl") as extract:
            with self.assertRaisesRegex(ValueError, "Unsupported or invalid"):
                downloader.download("https://attacker.example/?url=instagram.com")
        database.get_downloaded_file.assert_not_called()
        extract.assert_not_called()

    def test_api_download_rejects_lookalike_before_downloader_or_cache(self):
        flask_app = Flask("url-security-test")
        with flask_app.test_request_context(
            "/api/download", method="POST", json={"url": "https://instagram.com.attacker.example/p/x"}
        ), patch.object(app_main, "get_downloader") as get_downloader, patch.object(app_main, "db") as database:
            response, status = app_main.api_download()
        self.assertEqual(status, 400)
        self.assertFalse(response.json["success"])
        get_downloader.assert_not_called()
        database.get_downloaded_file.assert_not_called()
        database.get_cached_file.assert_not_called()

    def test_url_transcription_is_rejected_before_downloader_or_clients(self):
        flask_app = Flask("url-security-test")
        with tempfile.TemporaryDirectory() as working_dir:
            previous_cwd = os.getcwd()
            try:
                os.chdir(working_dir)
                with flask_app.test_request_context(
                    "/api/transcribe", method="POST", json={"url": "http://127.0.0.1/"}
                ), patch.object(app_main, "get_downloader") as get_downloader, patch.object(
                    app_main, "requests"
                ) as requests_client:
                    response, status = app_main.api_transcribe()
            finally:
                os.chdir(previous_cwd)
        self.assertEqual(status, 400)
        self.assertIn("پیاده‌سازی گفتار از طریق پیوند غیرفعال است", response.json["error"])
        get_downloader.assert_not_called()
        requests_client.get.assert_not_called()
        requests_client.post.assert_not_called()

    def test_api_qr_url_input_is_rejected_without_fetch(self):
        flask_app = Flask("url-security-test")
        with flask_app.test_request_context(
            "/api/qr/decode", method="POST", json={"url": "http://localhost/private.png"}
        ), patch.object(app_main, "requests") as requests_client:
            response, status = app_main.api_qr_decode()
        self.assertEqual(status, 400)
        self.assertIn("خواندن کد QR از طریق پیوند غیرفعال است", response.json["error"])
        requests_client.get.assert_not_called()

    def test_mcp_url_transcription_is_rejected_before_api_call(self):
        with patch.object(mcp_server, "_api_json") as api_call:
            with self.assertRaisesRegex(ValueError, "پیاده‌سازی گفتار از طریق پیوند غیرفعال است"):
                mcp_server.transcribe_media(url="http://127.0.0.1/")
        api_call.assert_not_called()

    def test_mcp_qr_url_is_rejected_before_requests_get(self):
        with patch.object(mcp_server.requests, "get") as get:
            with self.assertRaisesRegex(ValueError, "خواندن کد QR از طریق پیوند غیرفعال است"):
                mcp_server.decode_qr(url="http://localhost/private.png")
        get.assert_not_called()


class TikTokShortLinkTests(unittest.TestCase):
    def test_verified_short_host_expands_and_keeps_tls_verification_enabled(self):
        calls = []

        class FakeYoutubeDL:
            def __init__(self, options):
                calls.append(options)

            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

            def extract_info(self, _url, download=False):
                self.assert_download_false = download is False
                return {"webpage_url": "https://www.tiktok.com/@creator/video/123"}

        fake_module = types.ModuleType("yt_dlp")
        fake_module.YoutubeDL = FakeYoutubeDL
        with patch.dict("sys.modules", {"yt_dlp": fake_module}):
            expanded = asyncio.run(app_main.expand_short_url("https://vt.tiktok.com/short-code"))

        self.assertEqual(expanded, "https://www.tiktok.com/@creator/video/123")
        self.assertFalse(calls[0].get("nocheckcertificate", False))

    def test_lookalike_initial_host_is_rejected_without_extractor(self):
        fake_ytdlp = Mock()
        with patch.dict("sys.modules", {"yt_dlp": fake_ytdlp}):
            expanded = asyncio.run(app_main.expand_short_url("https://vt.tiktok.com.attacker.example/code"))
        self.assertIsNone(expanded)
        fake_ytdlp.YoutubeDL.assert_not_called()

    def test_unsupported_expanded_url_is_rejected(self):
        class FakeYoutubeDL:
            def __init__(self, _options):
                pass

            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

            def extract_info(self, _url, download=False):
                return {"webpage_url": "https://attacker.example/redirected"}

        fake_module = types.ModuleType("yt_dlp")
        fake_module.YoutubeDL = FakeYoutubeDL
        with patch.dict("sys.modules", {"yt_dlp": fake_module}):
            expanded = asyncio.run(app_main.expand_short_url("https://vt.tiktok.com/short-code"))
        self.assertIsNone(expanded)


class AdminAvatarLoggingTests(unittest.TestCase):
    def test_inner_and_outer_avatar_errors_log_only_exception_class(self):
        secret_marker = "FAKE_TOKEN_AND_QUERY_MARKER"
        sensitive_error = RuntimeError(
            f"request failed https://api.telegram.org/bot{secret_marker}/getFile?access_token={secret_marker}"
        )
        flask_app = Flask("avatar-logging-test")

        with tempfile.TemporaryDirectory() as cache_dir:
            bot_instance = Mock()
            bot_instance.get_user_profile_photos = AsyncMock(side_effect=sensitive_error)
            bot_instance.session.close = AsyncMock()
            with patch.object(app_main, "ADMIN_CACHE_DIR", cache_dir), patch.object(
                app_main, "_admin_login_ok", return_value=True
            ), patch.object(app_main, "Bot", return_value=bot_instance), patch.object(
                app_main, "logger"
            ) as logger:
                with flask_app.test_request_context("/admin/avatar/42"):
                    response = app_main.admin_avatar(42)

            self.assertEqual(response.status_code, 200)
            self.assertEqual(logger.warning.call_count, 1)
            self.assertNotIn(secret_marker, repr(logger.warning.call_args_list))
            self.assertIn("RuntimeError", repr(logger.warning.call_args_list))

        with tempfile.TemporaryDirectory() as cache_dir:
            def fail_run(coro):
                coro.close()
                raise sensitive_error

            with patch.object(app_main, "ADMIN_CACHE_DIR", cache_dir), patch.object(
                app_main, "_admin_login_ok", return_value=True
            ), patch.object(app_main.asyncio, "run", side_effect=fail_run), patch.object(
                app_main, "logger"
            ) as logger:
                with flask_app.test_request_context("/admin/avatar/43"):
                    response = app_main.admin_avatar(43)

            self.assertEqual(response.status_code, 200)
            self.assertEqual(logger.warning.call_count, 1)
            self.assertNotIn(secret_marker, repr(logger.warning.call_args_list))
            self.assertIn("RuntimeError", repr(logger.warning.call_args_list))
if __name__ == "__main__":
    unittest.main()
