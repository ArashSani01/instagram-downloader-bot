"""Behavioral checks for Persian UI and removal of the channel gate."""

import sys
import types
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

# Import the application without loading a local .env file or real credentials.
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


class PersianLocalizationTests(unittest.TestCase):
    def test_conversion_keyboard_labels_are_persian(self):
        markup = app_main.get_convert_options_keyboard_with_cache_id(42)
        labels = [button.text for row in markup.inline_keyboard for button in row]

        self.assertIn("ویدیوی گرد", labels)
        self.assertIn("پیام صوتی", labels)
        self.assertIn("دریافت فایل", labels)
        self.assertTrue(any("بهینه‌سازی" in label for label in labels))
        self.assertTrue(all(not any("\u0400" <= char <= "\u04ff" for char in label) for label in labels))

    def test_web_and_admin_pages_declare_persian_rtl(self):
        root = Path(__file__).parents[1]
        site = (root / "site.html").read_text(encoding="utf-8")
        admin = (root / "admin.html").read_text(encoding="utf-8")

        self.assertIn('<html lang="fa" dir="rtl">', site)
        self.assertIn('<html lang="fa" dir="rtl">', admin)
        self.assertIn("دانلود و تبدیل کن", site)
        self.assertIn("نمای کلی", admin)


class NoMandatoryMembershipTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.old_accepting_work = app_main._accepting_work
        app_main._accepting_work = True
        self.addCleanup(setattr, app_main, "_accepting_work", self.old_accepting_work)
        self.member_check = patch.object(app_main.bot, "get_chat_member", new_callable=AsyncMock)
        self.member_check_mock = self.member_check.start()
        self.addCleanup(self.member_check.stop)

    async def test_start_reaches_normal_persian_welcome_without_channel_check(self):
        user = SimpleNamespace(id=101, username="tester", first_name="Test", last_name="", language_code="fa")
        message = SimpleNamespace(
            from_user=user,
            text="/start",
            answer=AsyncMock(),
        )
        with patch.object(app_main.db, "add_user") as add_user, patch.object(
            app_main, "get_bot_username", new=AsyncMock(return_value="test_bot")
        ):
            await app_main.cmd_start(message)

        add_user.assert_called_once_with(user)
        self.member_check_mock.assert_not_awaited()
        welcome = message.answer.await_args.args[0]
        self.assertIn("سلام!", welcome)
        self.assertIn("Instagram", welcome)
        self.assertNotRegex(welcome, r"[А-Яа-яЁё]")

    async def test_text_download_route_reaches_url_processing_without_channel_check(self):
        user = SimpleNamespace(id=102)
        chat = SimpleNamespace(type="private")
        status = SimpleNamespace(delete=AsyncMock())
        message = SimpleNamespace(
            from_user=user,
            chat=chat,
            text="https://www.instagram.com/p/example/",
            answer=AsyncMock(return_value=status),
        )
        with patch.object(app_main.db, "add_user") as add_user, patch.object(
            app_main, "get_bot_username", new=AsyncMock(return_value="test_bot")
        ), patch.object(app_main, "process_single_url", new=AsyncMock()) as process_url:
            await app_main.handle_text(message)

        add_user.assert_called_once_with(user)
        process_url.assert_awaited_once()
        self.assertEqual(process_url.await_args.args[1], "https://www.instagram.com/p/example/")
        self.member_check_mock.assert_not_awaited()

    async def test_inline_query_is_available_without_channel_check(self):
        user = SimpleNamespace(id=103)
        query = SimpleNamespace(
            from_user=user,
            query="https://www.instagram.com/p/example/",
            answer=AsyncMock(),
        )
        with patch.object(app_main.db, "add_user") as add_user, patch.object(
            app_main, "expand_short_url", new=AsyncMock(return_value=query.query)
        ), patch.object(app_main.db, "get_cached_file", return_value=(["telegram-file-id"], "photo")), patch.object(
            app_main, "get_cache_id_for_url", return_value=1
        ), patch.object(app_main, "get_bot_username", new=AsyncMock(return_value="test_bot")):
            await app_main.inline_handler(query)

        add_user.assert_called_once_with(user)
        query.answer.assert_awaited_once()
        self.member_check_mock.assert_not_awaited()

    async def test_photo_and_voice_handlers_are_available_without_channel_check(self):
        user = SimpleNamespace(id=104)
        photo_message = SimpleNamespace(
            from_user=user,
            photo=[SimpleNamespace(file_id="photo-id")],
            caption=None,
            answer=AsyncMock(),
        )
        voice_message = SimpleNamespace(from_user=user, content_type="voice")
        with patch.object(app_main.db, "add_user") as add_user, patch.object(
            app_main.bot, "get_file", new=AsyncMock(return_value=SimpleNamespace(file_path="photos/image.jpg"))
        ), patch.object(app_main.bot, "download_file", new=AsyncMock(return_value=b"not-a-qr")), patch.object(
            app_main, "decode_qr_code", return_value=None
        ), patch.object(app_main, "add_message_to_batch") as add_to_batch:
            await app_main.handle_photo(photo_message)
            await app_main.handle_voice_or_video_note(voice_message)

        self.assertEqual(add_user.call_count, 2)
        add_to_batch.assert_called_once_with(user.id, voice_message)
        self.member_check_mock.assert_not_awaited()

    async def test_summary_callback_is_available_without_channel_check(self):
        user = SimpleNamespace(id=105)
        callback = SimpleNamespace(
            from_user=user,
            data="summarize:missing",
            answer=AsyncMock(),
        )
        with patch.object(app_main, "_resolve_transcription_payload", return_value=None):
            await app_main.handle_summarize_callback(callback)

        callback.answer.assert_awaited_once()
        self.assertIn("پیدا نشد", callback.answer.await_args.args[0])
        self.member_check_mock.assert_not_awaited()

    async def test_membership_gate_and_subscription_keyboards_are_removed(self):
        self.assertFalse(hasattr(app_main, "is_subscribed"))
        self.assertFalse(hasattr(app_main, "get_subscription_keyboard"))
        self.assertFalse(hasattr(app_main, "CHANNEL_ID"))
        self.assertFalse(hasattr(app_main, "CHANNEL_USERNAME"))
        self.member_check_mock.assert_not_awaited()


if __name__ == "__main__":
    unittest.main()
