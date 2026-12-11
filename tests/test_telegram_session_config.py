"""Tests for optional Telegram API server and proxy configuration."""

import os
import importlib.util
import sys
import types
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

# Keep importing main isolated from any local .env file or real credentials.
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
    bot_api_base_url="",
    bot_proxy="",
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

# Exercise the real settings parser while disabling dotenv file loading.
import dotenv  # noqa: E402
_config_path = Path(__file__).parents[1] / "config.py"
_config_spec = importlib.util.spec_from_file_location("stage3_config_test", _config_path)
_settings_module = importlib.util.module_from_spec(_config_spec)
with patch.object(dotenv, "load_dotenv"):
    _config_spec.loader.exec_module(_settings_module)


class TelegramSessionConfigTests(unittest.TestCase):
    def setUp(self):
        self.session = Mock()
        self.session.timeout = None
        self.session_factory = patch.object(app_main, "AiohttpSession", return_value=self.session)
        self.api_factory = patch.object(app_main.TelegramAPIServer, "from_base", return_value="custom-api")
        self.session_constructor = self.session_factory.start()
        self.api_constructor = self.api_factory.start()
        self.addCleanup(patch.stopall)

    def test_empty_api_base_uses_aiogram_official_default(self):
        result = app_main._create_telegram_session(api_base_url="", proxy="")

        self.assertIs(result, self.session)
        self.api_constructor.assert_not_called()
        self.session_constructor.assert_called_once_with()
        self.assertEqual(self.session.timeout, 1800)

    def test_valid_custom_api_base_uses_local_server_configuration(self):
        result = app_main._create_telegram_session("http://127.0.0.1:8081")

        self.assertIs(result, self.session)
        self.api_constructor.assert_called_once_with("http://127.0.0.1:8081", is_local=True)
        self.session_constructor.assert_called_once_with(api="custom-api")

    def test_proxy_is_passed_to_aiohttp_session(self):
        result = app_main._create_telegram_session(proxy="socks5://127.0.0.1:10808")

        self.assertIs(result, self.session)
        self.api_constructor.assert_not_called()
        self.session_constructor.assert_called_once_with(proxy="socks5://127.0.0.1:10808")

    def test_no_proxy_omits_proxy_argument(self):
        app_main._create_telegram_session(proxy="")

        self.session_constructor.assert_called_once_with()

    def test_custom_api_and_proxy_are_combined(self):
        app_main._create_telegram_session(
            "http://127.0.0.1:8081/",
            "socks5://127.0.0.1:10808",
        )

        self.api_constructor.assert_called_once_with("http://127.0.0.1:8081/", is_local=True)
        self.session_constructor.assert_called_once_with(
            api="custom-api",
            proxy="socks5://127.0.0.1:10808",
        )

    def test_invalid_custom_api_base_is_rejected(self):
        for value in ("not a url", "http://bad host:8081", "file:///tmp/api", "http://[bad"):
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, "BOT_API_BASE_URL"):
                app_main._create_telegram_session(value)

        self.api_constructor.assert_not_called()
        self.session_constructor.assert_not_called()

    def test_environment_settings_read_optional_api_and_proxy_values(self):
        with patch.dict(os.environ, {
            "BOT_TOKEN": "dummy-token-for-settings-test",
            "BOT_API_BASE_URL": "http://127.0.0.1:8081",
            "BOT_PROXY": "socks5://127.0.0.1:10808",
        }, clear=True):
            settings = _settings_module.Settings.from_env()

        self.assertEqual(settings.bot_api_base_url, "http://127.0.0.1:8081")
        self.assertEqual(settings.bot_proxy, "socks5://127.0.0.1:10808")


if __name__ == "__main__":
    unittest.main()
