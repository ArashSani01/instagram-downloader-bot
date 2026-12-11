"""Central environment-backed configuration for the existing application."""

import os
from dataclasses import dataclass

from dotenv import load_dotenv

load_dotenv()


@dataclass(frozen=True)
class Settings:
    bot_token: str
    admin_id: int
    admin_username: str
    admin_password_salt: str
    admin_password_hash: str
    admin_secret_key: str
    enable_cleanup: bool
    enable_api: bool
    bot_api_base_url: str = ""
    bot_proxy: str = ""

    @classmethod
    def from_env(cls) -> "Settings":
        token = os.environ.get("BOT_TOKEN", "").strip()
        if not token:
            raise ValueError("BOT_TOKEN is required; set it in the environment or .env")
        try:
            admin_id = int(os.environ.get("ADMIN_ID", "0"))
        except ValueError as exc:
            raise ValueError("ADMIN_ID must be an integer") from exc
        return cls(
            bot_token=token,
            admin_id=admin_id,
            admin_username=os.environ.get("ADMIN_USERNAME", "admin"),
            admin_password_salt=os.environ.get("ADMIN_PASSWORD_SALT", ""),
            admin_password_hash=os.environ.get("ADMIN_PASSWORD_HASH", ""),
            admin_secret_key=os.environ.get("ADMIN_SECRET_KEY", ""),
            enable_cleanup=os.environ.get("ENABLE_CLEANUP", "1") == "1",
            enable_api=os.environ.get("ENABLE_API", "1") == "1",
            bot_api_base_url=os.environ.get("BOT_API_BASE_URL", "").strip(),
            bot_proxy=os.environ.get("BOT_PROXY", "").strip(),
        )


def get_settings() -> Settings:
    """Validate settings when called by the application entry point."""
    return Settings.from_env()
