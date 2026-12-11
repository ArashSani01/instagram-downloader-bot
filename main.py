import os
import shutil
import uuid
import logging
import time
import subprocess
import sys
import json
import gc
import threading
import sqlite3
import tempfile
import asyncio
import re
import io
import html
import functools
import ipaddress
from contextlib import contextmanager
from datetime import datetime, timedelta
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urlparse, urlsplit, parse_qs, urlencode, urlunparse, urlunsplit, unquote
from config import get_settings
from app.services.instagram import InstagramDownloader
from app.utils.upload_progress import UploadProgress, send_with_progress

_settings = get_settings()

from aiogram import Bot, Dispatcher, types, F
from aiogram.filters import CommandStart, Command
from aiogram.types import (
    FSInputFile, BufferedInputFile, InputMediaPhoto, InputMediaVideo, 
    InlineQueryResultCachedVideo, InlineQueryResultCachedPhoto, InlineQueryResultCachedAudio,
    InlineQueryResultCachedVoice, InlineQueryResultCachedDocument,
    InlineQueryResultArticle, InputTextMessageContent,
    InlineKeyboardMarkup, InlineKeyboardButton, CallbackQuery
)
from aiogram.client.session.aiohttp import AiohttpSession
from aiogram.client.telegram import TelegramAPIServer
from aiogram.exceptions import TelegramEntityTooLarge, TelegramNetworkError
import aiohttp
import requests

# ==========================================
# CONFIG
# ==========================================
BOT_TOKEN = _settings.bot_token

ENABLE_CLEANUP = _settings.enable_cleanup
ENABLE_API = _settings.enable_api
ADMIN_ID = _settings.admin_id

# Локальный Telegram Bot API сервер (без лимита 20 МБ), опционально
BOT_API_BASE_URL = getattr(_settings, "bot_api_base_url", "")
BOT_PROXY = getattr(_settings, "bot_proxy", "")


def _downloader_proxy_options():
    """Return proxy options for extractor libraries without exposing its value."""
    proxy = (BOT_PROXY or "").strip()
    return {"proxy": proxy} if proxy else {}

# ==========================================
# ADMIN PANEL (/admin)
# Все креды задаются через переменные окружения.
# ==========================================
ADMIN_USERNAME = _settings.admin_username
ADMIN_PASSWORD_SALT = _settings.admin_password_salt
ADMIN_PASSWORD_HASH = _settings.admin_password_hash
ADMIN_SECRET_KEY = _settings.admin_secret_key

MAX_MESSAGE_LENGTH = 4096
# Лимит загрузки Telegram Bot API — 50 МБ (локальный сервер). Больше — сжимаем до 48 МБ с запасом.
TELEGRAM_UPLOAD_LIMIT = 50 * 1024 * 1024
COMPRESS_TARGET_MB = 48
# === dreamAI — LLM-шлюз (OpenAI-совместимый API) ===
DREAMAI_API_URL = os.environ.get("DREAMAI_API_URL", "http://127.0.0.1:8002/v1/chat/completions")
DREAMAI_API_KEY = os.environ.get("DREAMAI_API_KEY", "YOUR_AI_API_KEY")
# Основная модель + фолбэки по скорости (переключение автоматическое при ошибке/таймауте)
DREAMAI_MODELS = [
    "dreamai/deepseek-v4-flash",
    "nvidia/nemotron-3.5-lightning-30b-a3b",
    "dreamai/step-3.7-flash",
]
# === dreamASR: речь -> текст через локальный сервис (OpenAI-совместимый /v1/audio/transcriptions) ===
DREAM_ASR_URL = os.environ.get("DREAM_ASR_URL", "http://127.0.0.1:3000/v1/audio/transcriptions")
DREAM_ASR_TOKEN = os.environ.get("DREAM_ASR_TOKEN", "YOUR_ASR_TOKEN")
DREAM_ASR_MODEL = "auto"
DREAM_ASR_LANGUAGE = "auto"
DREAM_ASR_MAX_UPLOAD = 25 * 1024 * 1024  # MAX_UPLOAD_BYTES из /opt/dreamasr/.env
PROMPT = """از متن پیاده‌سازی‌شدهٔ پیام صوتی یا ویدیویی، خلاصه‌ای کوتاه، روان و طبیعی تهیه کن. خلاصه را از زبان گوینده و با حفظ زاویهٔ دید او بنویس؛ هرگز با مخاطب ربات («شما» یا «تو») صحبت نکن، چون ممکن است فرستندهٔ فایل گوینده نباشد. عبارت‌های مصنوعی مانند «گوینده توضیح می‌دهد» را بی‌دلیل تکرار نکن. اگر چند نفر صحبت می‌کنند، آن‌ها را بر اساس نقششان (مانند پزشک یا دوست) مشخص کن. دستورالعمل‌ها: ۱) منظور را از بافت گفتگو بفهم و خطاهای واضح تشخیص گفتار را بی‌سروصدا اصلاح کن. ۲) پنج تا ده نکتهٔ مهم را بنویس؛ هر نکته فقط یک فکر یا واقعیت اصلی باشد. ۳) نکته‌ها را فقط با شماره و نقطه بنویس؛ پیش‌گفتار یا نتیجه‌گیری اضافه نکن. ۴) ترتیب زمانی و همهٔ واقعیت‌ها، نام‌ها، اعداد، مکان‌ها و تشخیص‌ها را حفظ کن و چیزی از خودت اضافه نکن. ۵) عبارت‌های توهین‌آمیز را بدون تغییر معنا، خنثی و محترمانه بازنویسی کن. ۶) پاسخ را فقط به زبان فارسی بنویس. ۷) اگر پیام خیلی کوتاه یا نامفهوم است، همین موضوع را در یک نکته بیان کن."""

# Промпт для кнопки "привести в порядок" — чистка расшифровки от артефактов без потери смысла
CLEAN_PROMPT = """متن پیاده‌سازی‌شدهٔ پیام صوتی را پاک‌سازی کن. ممکن است خطاهای تشخیص، واژه‌های نادرست، تکرار، جمله‌های ناتمام و نویز فنی داشته باشد. متن را با رعایت این موارد ویرایش کن: ۱) خطاهای واضح را با توجه به معنا اصلاح کن. ۲) نویز و تکرارهای بی‌فایده را حذف کن. ۳) نشانه‌گذاری و پاراگراف‌بندی را اصلاح کن. ۴) همهٔ واقعیت‌ها، نام‌ها، اعداد و معنا را حفظ کن و چیزی اضافه یا حذف نکن. ۵) زاویهٔ دید و لحن گوینده را حفظ کن. ۶) اگر بخشی نامفهوم است و از بافت قابل بازیابی نیست، همان را دست‌نخورده بگذار. ۷) فقط متن ویرایش‌شده را بدون مقدمه یا توضیح برگردان. ۸) زبان خروجی باید با زبان متن ورودی یکسان باشد."""

# ==========================================
# LOGGING & UTILS
# ==========================================
class UnbufferedStreamHandler(logging.StreamHandler):
    def emit(self, record):
        super().emit(record)
        self.stream.flush()

handler = UnbufferedStreamHandler(sys.stdout)
handler.setFormatter(logging.Formatter('%(asctime)s - %(name)s - %(levelname)s - %(message)s'))
# Только stdout - systemd journal сам пишет логи. Файлы НЕ создаём чтобы не накапливалось.
logging.basicConfig(level=logging.INFO, handlers=[handler], force=True)
# Снижаем шум от aiogram/httpx
logging.getLogger('aiogram.event').setLevel(logging.WARNING)
logging.getLogger('aiogram.dispatcher').setLevel(logging.WARNING)
logging.getLogger('aiohttp').setLevel(logging.WARNING)
logging.getLogger('httpx').setLevel(logging.WARNING)
logger = logging.getLogger(__name__)

# File operations and cleanup share a path-level ownership registry. A cleanup
# claim and a live operation are mutually exclusive, including parent/child
# paths, so an expiry sweep cannot remove a directory while it is in use.
_file_lifecycle_condition = threading.Condition(threading.RLock())
_active_file_operations = {}
_file_cleanup_claims = set()

def _normalized_fs_path(path):
    return os.path.normcase(os.path.abspath(os.fspath(path))) if path else None

def _paths_overlap(first, second):
    if first == second:
        return True
    try:
        return os.path.commonpath((first, second)) in (first, second)
    except (ValueError, OSError):
        return False

def _begin_file_operation(path):
    key = _normalized_fs_path(path)
    if not key:
        return None
    with _file_lifecycle_condition:
        while any(_paths_overlap(key, claimed) for claimed in _file_cleanup_claims):
            _file_lifecycle_condition.wait()
        _active_file_operations[key] = _active_file_operations.get(key, 0) + 1
    return key

def _end_file_operation(key):
    if not key:
        return
    with _file_lifecycle_condition:
        count = _active_file_operations.get(key, 0)
        if count <= 1:
            _active_file_operations.pop(key, None)
        else:
            _active_file_operations[key] = count - 1
        _file_lifecycle_condition.notify_all()

def _path_is_in_use(path):
    key = _normalized_fs_path(path)
    if not key:
        return False
    with _file_lifecycle_condition:
        return any(_paths_overlap(key, active) for active in _active_file_operations)

@contextmanager
def _claim_path_for_cleanup(path):
    key = _normalized_fs_path(path)
    claimed = False
    if key:
        with _file_lifecycle_condition:
            if not any(_paths_overlap(key, active) for active in _active_file_operations) and not any(
                _paths_overlap(key, other) for other in _file_cleanup_claims
            ):
                _file_cleanup_claims.add(key)
                claimed = True
    try:
        yield claimed
    finally:
        if claimed:
            with _file_lifecycle_condition:
                _file_cleanup_claims.discard(key)
                _file_lifecycle_condition.notify_all()

def _safe_remove_file(path):
    if not path:
        return True
    with _claim_path_for_cleanup(path) as claimed:
        if not claimed:
            return False
        try:
            if os.path.isfile(path):
                os.remove(path)
            return not os.path.exists(path)
        except OSError:
            return False

def _safe_remove_directory(path):
    if not path:
        return True
    with _claim_path_for_cleanup(path) as claimed:
        if not claimed:
            return False
        try:
            if os.path.isdir(path):
                shutil.rmtree(path)
            return not os.path.exists(path)
        except OSError:
            return False

_ytdlp_lock = threading.Lock()

def unload_heavy_modules():
    pass

def log_resource_usage(context: str):
    try:
        import psutil
        process = psutil.Process(os.getpid())
        memory_info = process.memory_info()
        rss_mb = memory_info.rss / (1024 * 1024)
        cpu_percent = process.cpu_percent(interval=0.1)
        system_memory = psutil.virtual_memory()
        logger.info(f"[RESOURCES] {context} | RAM: {rss_mb:.2f} MB | CPU: {cpu_percent:.1f}% | Sys RAM: {system_memory.percent:.1f}% used")
        sys.stdout.flush()
    except:
        pass

# ==========================================
# DATABASE
# ==========================================
# Пишем datetime в том же формате, что и старый дефолтный адаптер sqlite —
# чтобы отключить DeprecationWarning и не менять формат хранения.
sqlite3.register_adapter(datetime, lambda dt: dt.strftime('%Y-%m-%d %H:%M:%S.%f'))

class Database:
    def __init__(self, db_file="bot_database.db"):
        self.db_file = db_file
        # Каждый поток получает СВОЁ соединение и курсор.
        # Это убирает "Recursive use of cursors not allowed" и гонки при
        # одновременной работе event loop бота и фоновых потоков (cleanup и т.д.)
        self._local = threading.local()
        self.create_tables()

    @property
    def connection(self):
        if not hasattr(self._local, 'conn'):
            self._local.conn = sqlite3.connect(self.db_file, check_same_thread=False, timeout=30)
        return self._local.conn

    @property
    def cursor(self):
        if not hasattr(self._local, 'cursor'):
            self._local.cursor = self.connection.cursor()
        return self._local.cursor

    def create_tables(self):
        try:
            self.cursor.execute("""
                CREATE TABLE IF NOT EXISTS users (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    telegram_id INTEGER UNIQUE,
                    username TEXT,
                    first_name TEXT,
                    last_name TEXT,
                    language_code TEXT,
                    registration_date DATETIME
                )
            """)
            self.cursor.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='file_cache'")
            if self.cursor.fetchone():
                self.cursor.execute("PRAGMA table_info(file_cache)")
                columns =[col[1] for col in self.cursor.fetchall()]
                if 'id' not in columns:
                    self.cursor.execute("""
                        CREATE TABLE file_cache_new (
                            id INTEGER PRIMARY KEY AUTOINCREMENT,
                            url TEXT UNIQUE,
                            file_id TEXT,
                            media_type TEXT,
                            uploader_id INTEGER,
                            created_at DATETIME
                        )
                    """)
                    self.cursor.execute("INSERT INTO file_cache_new (url, file_id, media_type, uploader_id, created_at) SELECT url, file_id, media_type, uploader_id, created_at FROM file_cache")
                    self.cursor.execute("DROP TABLE file_cache")
                    self.cursor.execute("ALTER TABLE file_cache_new RENAME TO file_cache")
            else:
                self.cursor.execute("""
                    CREATE TABLE file_cache (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        url TEXT UNIQUE,
                        file_id TEXT,
                        media_type TEXT,
                        uploader_id INTEGER,
                        created_at DATETIME
                    )
                """)
            self.cursor.execute("CREATE INDEX IF NOT EXISTS idx_url ON file_cache(url)")
            self.cursor.execute("CREATE INDEX IF NOT EXISTS idx_id ON file_cache(id)")
            
            self.cursor.execute("""
                CREATE TABLE IF NOT EXISTS transcriptions (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    file_unique_id TEXT UNIQUE,
                    user_id INTEGER,
                    transcription_text TEXT,
                    created_at DATETIME
                )
            """)
            try:
                self.cursor.execute("PRAGMA table_info(transcriptions)")
                t_cols = [col[1] for col in self.cursor.fetchall()]
                if 'file_id' not in t_cols:
                    self.cursor.execute("ALTER TABLE transcriptions ADD COLUMN file_id TEXT")
                if 'voice_type' not in t_cols:
                    self.cursor.execute("ALTER TABLE transcriptions ADD COLUMN voice_type TEXT")
                if 'cache_id' not in t_cols:
                    self.cursor.execute("ALTER TABLE transcriptions ADD COLUMN cache_id INTEGER")
            except Exception as e:
                logger.warning(f"transcriptions migration: {e}")
            self.cursor.execute("CREATE INDEX IF NOT EXISTS idx_file_unique_id ON transcriptions(file_unique_id)")
            self.cursor.execute("CREATE INDEX IF NOT EXISTS idx_user_id ON transcriptions(user_id)")
            self.cursor.execute("""
                CREATE TABLE IF NOT EXISTS bot_settings (
                    key TEXT PRIMARY KEY,
                    value TEXT
                )
            """)
            
            self.cursor.execute("""
                CREATE TABLE IF NOT EXISTS batch_summaries (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id INTEGER,
                    combined_text TEXT,
                    created_at DATETIME
                )
            """)
            
            self.cursor.execute("""
                CREATE TABLE IF NOT EXISTS activities (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id INTEGER,
                    kind TEXT,
                    source TEXT,
                    text TEXT,
                    file_id TEXT,
                    voice_type TEXT,
                    cache_id INTEGER,
                    created_at DATETIME
                )
            """)
            self.cursor.execute("CREATE INDEX IF NOT EXISTS idx_act_kind ON activities(kind)")
            self.cursor.execute("CREATE INDEX IF NOT EXISTS idx_act_user ON activities(user_id)")
            self.cursor.execute("CREATE INDEX IF NOT EXISTS idx_act_created ON activities(created_at)")
            
            self.cursor.execute("""
                CREATE TABLE IF NOT EXISTS downloaded_files (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    url TEXT UNIQUE,
                    file_path TEXT,
                    file_size INTEGER,
                    file_type TEXT,
                    media_type TEXT,
                    task_dir TEXT,
                    downloaded_at DATETIME,
                    expires_at DATETIME,
                    cache_id INTEGER,
                    FOREIGN KEY (cache_id) REFERENCES file_cache(id)
                )
            """)
            self.cursor.execute("CREATE INDEX IF NOT EXISTS idx_downloaded_url ON downloaded_files(url)")
            self.cursor.execute("CREATE INDEX IF NOT EXISTS idx_downloaded_cache_id ON downloaded_files(cache_id)")
            self.cursor.execute("CREATE INDEX IF NOT EXISTS idx_downloaded_expires ON downloaded_files(expires_at)")
            self.connection.commit()
        except Exception as e:
            logger.error(f"Error creating tables: {e}")

    def add_user(self, user):
        try:
            self.cursor.execute("INSERT OR IGNORE INTO users (telegram_id, username, first_name, last_name, language_code, registration_date) VALUES (?, ?, ?, ?, ?, ?)", 
                                (user.id, user.username, user.first_name, user.last_name, user.language_code, datetime.now()))
            self.connection.commit()
        except Exception as e:
            logger.error(f"Error adding user: {e}")

    def get_cached_file(self, url):
        try:
            self.cursor.execute("SELECT file_id, media_type FROM file_cache WHERE url = ?", (url,))
            result = self.cursor.fetchone()
            if result:
                file_id_str, media_type = result
                try:
                    file_ids = json.loads(file_id_str)
                    return file_ids if isinstance(file_ids, list) else[file_ids], media_type
                except:
                    return[file_id_str], media_type
            return None
        except Exception as e:
            return None

    def save_file_to_cache(self, url, file_ids, media_type, user_id):
        try:
            if isinstance(file_ids, list):
                file_id_str = json.dumps(file_ids)
                if len(file_ids) > 1 and not (isinstance(media_type, str) and media_type.startswith('carousel:')):
                    media_type = 'carousel'
            else:
                file_id_str = str(file_ids)
            
            self.cursor.execute("SELECT id FROM file_cache WHERE url = ?", (url,))
            existing = self.cursor.fetchone()
            if existing:
                cache_id = existing[0]
                self.cursor.execute("UPDATE file_cache SET file_id = ?, media_type = ?, uploader_id = ?, created_at = ? WHERE id = ?", (file_id_str, media_type, user_id, datetime.now(), cache_id))
            else:
                self.cursor.execute("INSERT INTO file_cache (url, file_id, media_type, uploader_id, created_at) VALUES (?, ?, ?, ?, ?)", (url, file_id_str, media_type, user_id, datetime.now()))
                cache_id = self.cursor.lastrowid
            self.connection.commit()
            return cache_id
        except Exception as e:
            return None
    
    def get_file_by_id(self, cache_id):
        try:
            self.cursor.execute("SELECT file_id, media_type FROM file_cache WHERE id = ?", (cache_id,))
            result = self.cursor.fetchone()
            if result:
                file_id_str, media_type = result
                try:
                    file_ids = json.loads(file_id_str)
                    return file_ids if isinstance(file_ids, list) else [file_ids], media_type
                except:
                    return[file_id_str], media_type
            return None
        except Exception as e:
            return None
    
    def get_cache_id_by_url(self, url):
        try:
            self.cursor.execute("SELECT id FROM file_cache WHERE url = ?", (url,))
            result = self.cursor.fetchone()
            return result[0] if result else None
        except Exception as e:
            return None

    def save_transcription(self, file_unique_id, user_id, transcription_text, file_id=None, voice_type=None, cache_id=None):
        try:
            self.cursor.execute("""
                INSERT INTO transcriptions (file_unique_id, user_id, transcription_text, created_at, file_id, voice_type, cache_id)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(file_unique_id) DO UPDATE SET
                    transcription_text = excluded.transcription_text,
                    user_id = excluded.user_id,
                    created_at = excluded.created_at,
                    file_id = COALESCE(excluded.file_id, transcriptions.file_id),
                    voice_type = COALESCE(excluded.voice_type, transcriptions.voice_type),
                    cache_id = COALESCE(excluded.cache_id, transcriptions.cache_id)
            """, (file_unique_id, user_id, transcription_text, datetime.now(), file_id, voice_type, cache_id))
            self.connection.commit()
            return True
        except Exception as e:
            logger.error(f"save_transcription: {e}")
            return False
    
    def get_transcription(self, file_unique_id, user_id=None):
        try:
            if user_id:
                self.cursor.execute("SELECT transcription_text FROM transcriptions WHERE file_unique_id = ? AND user_id = ?", (file_unique_id, user_id))
            else:
                self.cursor.execute("SELECT transcription_text FROM transcriptions WHERE file_unique_id = ?", (file_unique_id,))
            result = self.cursor.fetchone()
            return result[0] if result else None
        except Exception as e:
            return None
    
    def get_user_transcriptions(self, user_id):
        try:
            self.cursor.execute("SELECT file_unique_id, transcription_text FROM transcriptions WHERE user_id = ? ORDER BY created_at DESC", (user_id,))
            return dict(self.cursor.fetchall())
        except Exception as e:
            return {}

    def get_setting(self, key, default=None):
        try:
            self.cursor.execute("SELECT value FROM bot_settings WHERE key = ?", (key,))
            row = self.cursor.fetchone()
            return row[0] if row else default
        except Exception as e:
            logger.error(f"get_setting: {e}")
            return default

    def set_setting(self, key, value):
        try:
            self.cursor.execute(
                "INSERT INTO bot_settings (key, value) VALUES (?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (key, str(value))
            )
            self.connection.commit()
        except Exception as e:
            logger.error(f"set_setting: {e}")

    def save_batch_summary(self, user_id, combined_text):
        try:
            self.cursor.execute("INSERT INTO batch_summaries (user_id, combined_text, created_at) VALUES (?, ?, ?)", (user_id, combined_text, datetime.now()))
            self.connection.commit()
            return self.cursor.lastrowid
        except Exception as e:
            return None
    
    def get_batch_summary(self, batch_id):
        try:
            self.cursor.execute("SELECT combined_text FROM batch_summaries WHERE id = ?", (batch_id,))
            result = self.cursor.fetchone()
            return result[0] if result else None
        except Exception as e:
            return None
    
    def delete_transcription(self, file_unique_id, user_id=None):
        try:
            if user_id:
                self.cursor.execute("DELETE FROM transcriptions WHERE file_unique_id = ? AND user_id = ?", (file_unique_id, user_id))
            else:
                self.cursor.execute("DELETE FROM transcriptions WHERE file_unique_id = ?", (file_unique_id,))
            self.connection.commit()
            return True
        except Exception as e:
            return False
    
    def save_downloaded_file(self, url, file_path, file_size, file_type, media_type, task_dir, cache_id=None, expires_hours=24):
        try:
            if not os.path.isfile(file_path) or os.path.getsize(file_path) <= 0 or str(file_path).lower().endswith(('.part', '.ytdl')):
                return None
            actual_size = os.path.getsize(file_path)
            if file_size is not None and int(file_size) > actual_size:
                return None
            expires_at = datetime.now() + timedelta(hours=expires_hours)
            self.cursor.execute("SELECT id FROM downloaded_files WHERE url = ?", (url,))
            existing = self.cursor.fetchone()
            if existing:
                file_id = existing[0]
                self.cursor.execute("UPDATE downloaded_files SET file_path = ?, file_size = ?, file_type = ?, media_type = ?, task_dir = ?, downloaded_at = ?, expires_at = ?, cache_id = ? WHERE id = ?", 
                                    (file_path, file_size, file_type, media_type, task_dir, datetime.now(), expires_at, cache_id, file_id))
            else:
                self.cursor.execute("INSERT INTO downloaded_files (url, file_path, file_size, file_type, media_type, task_dir, downloaded_at, expires_at, cache_id) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)", 
                                    (url, file_path, file_size, file_type, media_type, task_dir, datetime.now(), expires_at, cache_id))
                file_id = self.cursor.lastrowid
            self.connection.commit()
            return file_id
        except Exception as e:
            return None
    
    def get_downloaded_file(self, url):
        try:
            self.cursor.execute("SELECT file_path, file_size, file_type, media_type, task_dir, cache_id, expires_at FROM downloaded_files WHERE url = ? AND expires_at > ?", (url, datetime.now()))
            result = self.cursor.fetchone()
            if result:
                file_path, file_size, file_type, media_type, task_dir, cache_id, expires_at = result
                actual_size = os.path.getsize(file_path) if os.path.isfile(file_path) else 0
                if actual_size > 0 and (file_size is None or actual_size >= int(file_size)) and not str(file_path).lower().endswith(('.part', '.ytdl')):
                    return {'file_path': file_path, 'file_size': file_size, 'file_type': file_type, 'media_type': media_type, 'task_dir': task_dir, 'cache_id': cache_id}
                else:
                    self.cursor.execute("DELETE FROM downloaded_files WHERE url = ?", (url,))
                    self.connection.commit()
            return None
        except Exception as e:
            return None

    def get_downloaded_file_by_cache_id(self, cache_id):
        try:
            self.cursor.execute("SELECT file_path, file_size, file_type, media_type, task_dir, url, expires_at FROM downloaded_files WHERE cache_id = ? AND expires_at > ? ORDER BY downloaded_at DESC LIMIT 1", (cache_id, datetime.now()))
            result = self.cursor.fetchone()
            if result:
                file_path, file_size, file_type, media_type, task_dir, url, expires_at = result
                actual_size = os.path.getsize(file_path) if os.path.isfile(file_path) else 0
                if actual_size > 0 and (file_size is None or actual_size >= int(file_size)) and not str(file_path).lower().endswith(('.part', '.ytdl')):
                    return {'file_path': file_path, 'file_size': file_size, 'file_type': file_type, 'media_type': media_type, 'task_dir': task_dir, 'url': url}
                else:
                    self.cursor.execute("DELETE FROM downloaded_files WHERE cache_id = ?", (cache_id,))
                    self.connection.commit()
            return None
        except Exception as e:
            return None
    
    def delete_downloaded_file(self, url):
        try:
            self.cursor.execute("DELETE FROM downloaded_files WHERE url = ?", (url,))
            self.connection.commit()
            return True
        except Exception as e:
            return False

    def delete_downloaded_file_path(self, file_path):
        try:
            self.cursor.execute("DELETE FROM downloaded_files WHERE file_path = ?", (file_path,))
            self.connection.commit()
            return True
        except Exception:
            return False

    def delete_downloaded_file_for_task(self, url, task_dir):
        try:
            self.cursor.execute("DELETE FROM downloaded_files WHERE url = ? AND task_dir = ?", (url, task_dir))
            self.connection.commit()
            return True
        except Exception:
            return False
    
    def cleanup_expired_files(self):
        try:
            now = datetime.now()
            self.cursor.execute("SELECT id, file_path, task_dir FROM downloaded_files WHERE expires_at <= ?", (now,))
            expired = self.cursor.fetchall()
            deleted_count = 0
            for file_id, file_path, task_dir in expired:
                owned_path = task_dir or file_path
                if owned_path and _path_is_in_use(owned_path):
                    continue
                # Another unexpired row may still own the same task directory.
                if task_dir:
                    self.cursor.execute(
                        "SELECT 1 FROM downloaded_files WHERE task_dir = ? AND id != ? AND expires_at > ? LIMIT 1",
                        (task_dir, file_id, now),
                    )
                    if self.cursor.fetchone():
                        task_dir = None
                cleanup_root = task_dir or file_path
                with _claim_path_for_cleanup(cleanup_root) as claimed:
                    if not claimed:
                        continue
                    try:
                        if file_path and os.path.isfile(file_path):
                            os.remove(file_path)
                        if task_dir and os.path.isdir(task_dir):
                            shutil.rmtree(task_dir)
                    except OSError:
                        continue
                    if (file_path and os.path.exists(file_path)) or (task_dir and os.path.exists(task_dir)):
                        continue
                self.cursor.execute("DELETE FROM downloaded_files WHERE id = ?", (file_id,))
                deleted_count += 1
            self.connection.commit()
            return deleted_count
        except Exception as e:
            return 0

    def get_owned_task_dirs(self):
        """Return every task directory referenced by a local-cache row."""
        try:
            self.cursor.execute("SELECT DISTINCT task_dir FROM downloaded_files WHERE task_dir IS NOT NULL")
            return {row[0] for row in self.cursor.fetchall() if row and row[0]}
        except Exception:
            return set()

    def get_owned_file_paths(self):
        try:
            self.cursor.execute("SELECT DISTINCT file_path FROM downloaded_files WHERE file_path IS NOT NULL")
            return {row[0] for row in self.cursor.fetchall() if row and row[0]}
        except Exception:
            return set()
    
    # ============= ADMIN HELPERS =============
    def admin_all_users(self):
        try:
            self.cursor.execute("""
                SELECT u.telegram_id, u.username, u.first_name, u.last_name, u.language_code, u.registration_date,
                       (SELECT COUNT(*) FROM file_cache fc WHERE fc.uploader_id = u.telegram_id) AS dl_count,
                       (SELECT COUNT(*) FROM transcriptions t WHERE t.user_id = u.telegram_id) AS tr_count
                FROM users u ORDER BY u.registration_date DESC
            """)
            rows = self.cursor.fetchall()
            result = []
            for r in rows:
                result.append({
                    'telegram_id': r[0], 'username': r[1], 'first_name': r[2], 'last_name': r[3],
                    'language_code': r[4],
                    'registration_date': r[5].isoformat() if hasattr(r[5], 'isoformat') else str(r[5]),
                    'downloads': r[6], 'transcriptions': r[7]
                })
            return result
        except Exception as e:
            logger.error(f"admin_all_users: {e}")
            return []

    def admin_user(self, tg_id):
        try:
            self.cursor.execute("""
                SELECT u.telegram_id, u.username, u.first_name, u.last_name, u.language_code, u.registration_date,
                       (SELECT COUNT(*) FROM file_cache fc WHERE fc.uploader_id = u.telegram_id),
                       (SELECT COUNT(*) FROM transcriptions t WHERE t.user_id = u.telegram_id)
                FROM users u WHERE u.telegram_id = ?
            """, (tg_id,))
            r = self.cursor.fetchone()
            if not r: return None
            return {
                'telegram_id': r[0], 'username': r[1], 'first_name': r[2], 'last_name': r[3],
                'language_code': r[4],
                'registration_date': r[5].isoformat() if hasattr(r[5], 'isoformat') else str(r[5]),
                'downloads': r[6], 'transcriptions': r[7]
            }
        except Exception as e:
            logger.error(f"admin_user: {e}")
            return None

    def admin_user_downloads(self, tg_id):
        try:
            self.cursor.execute("""
                SELECT id, url, media_type, file_id, created_at FROM file_cache
                WHERE uploader_id = ? ORDER BY created_at DESC LIMIT 200
            """, (tg_id,))
            rows = self.cursor.fetchall()
            result = []
            for r in rows:
                try:
                    ids = json.loads(r[3])
                    cnt = len(ids) if isinstance(ids, list) else 1
                except:
                    cnt = 1
                result.append({
                    'cache_id': r[0], 'url': r[1], 'media_type': r[2], 'count': cnt,
                    'created_at': r[4].isoformat() if hasattr(r[4], 'isoformat') else str(r[4])
                })
            return result
        except Exception as e:
            logger.error(f"admin_user_downloads: {e}")
            return []

    def admin_all_downloads(self, limit=100, offset=0, platform=None, tg_id=None):
        try:
            query = "SELECT id, url, media_type, file_id, uploader_id, created_at FROM file_cache"
            conds = []
            params = []
            if platform:
                conds.append("url LIKE ?")
                params.append('%' + platform + '%')
            if tg_id:
                conds.append("uploader_id = ?")
                params.append(tg_id)
            if conds:
                query += " WHERE " + " AND ".join(conds)
            query += " ORDER BY created_at DESC LIMIT ? OFFSET ?"
            params += [limit, offset]
            self.cursor.execute(query, params)
            rows = self.cursor.fetchall()
            users = {u['telegram_id']: u for u in self.admin_all_users()}
            result = []
            for r in rows:
                u = users.get(r[4])
                try:
                    ids = json.loads(r[3])
                    cnt = len(ids) if isinstance(ids, list) else 1
                except:
                    cnt = 1
                result.append({
                    'cache_id': r[0], 'url': r[1], 'media_type': r[2], 'count': cnt,
                    'uploader_id': r[4],
                    'created_at': r[5].isoformat() if hasattr(r[5], 'isoformat') else str(r[5]),
                    'user_name': (u['first_name'] or '') + (' ' + (u['last_name'] or '') if u and u['last_name'] else ''),
                    'username': (u or {}).get('username'),
                    'platform': self._admin_platform(r[1])
                })
            return result
        except Exception as e:
            logger.error(f"admin_all_downloads: {e}")
            return []

    def admin_transcriptions(self, limit=100, offset=0, tg_id=None):
        try:
            query = """
                SELECT t.id, t.file_unique_id, t.user_id, t.transcription_text, t.created_at,
                       t.file_id, t.voice_type, t.cache_id
                FROM transcriptions t
            """
            params = []
            if tg_id:
                query += " WHERE t.user_id = ?"
                params.append(tg_id)
            query += " ORDER BY t.created_at DESC LIMIT ? OFFSET ?"
            params += [limit, offset]
            self.cursor.execute(query, params)
            rows = self.cursor.fetchall()
            users = {u['telegram_id']: u for u in self.admin_all_users()}
            cache_types = {}
            cids = [r[7] for r in rows if r[7] is not None]
            if cids:
                qmarks = ','.join('?' * len(cids))
                self.cursor.execute(f"SELECT id, media_type FROM file_cache WHERE id IN ({qmarks})", cids)
                cache_types = dict(self.cursor.fetchall())
            result = []
            for r in rows:
                u = users.get(r[2])
                result.append({
                    'id': r[0], 'file_unique_id': r[1], 'user_id': r[2],
                    'text': r[3],
                    'created_at': r[4].isoformat() if hasattr(r[4], 'isoformat') else str(r[4]),
                    'has_audio': bool(r[5]),
                    'voice_type': r[6] or 'voice',
                    'cache_id': r[7],
                    'cache_media_type': cache_types.get(r[7]),
                    'user_name': ((u or {}).get('first_name') or '') + (' ' + ((u or {}).get('last_name') or '') if u and u.get('last_name') else ''),
                    'username': (u or {}).get('username')
                })
            return result
        except Exception as e:
            logger.error(f"admin_transcriptions: {e}")
            return []

    def admin_transcription_count(self):
        try:
            self.cursor.execute("SELECT COUNT(*) FROM transcriptions")
            return self.cursor.fetchone()[0]
        except Exception as e:
            return 0

    def admin_transcription_by_id(self, trid):
        try:
            self.cursor.execute("""
                SELECT t.id, t.file_unique_id, t.user_id, t.transcription_text, t.created_at,
                       t.file_id, t.voice_type, t.cache_id
                FROM transcriptions t WHERE t.id = ?
            """, (trid,))
            r = self.cursor.fetchone()
            if not r: return None
            return {
                'id': r[0], 'file_unique_id': r[1], 'user_id': r[2], 'text': r[3],
                'created_at': r[4].isoformat() if hasattr(r[4], 'isoformat') else str(r[4]),
                'file_id': r[5], 'voice_type': r[6] or 'voice', 'cache_id': r[7]
            }
        except Exception as e:
            logger.error(f"admin_transcription_by_id: {e}")
            return None

    def save_activity(self, user_id, kind, source=None, text=None, file_id=None, voice_type=None, cache_id=None):
        try:
            self.cursor.execute("""
                INSERT INTO activities (user_id, kind, source, text, file_id, voice_type, cache_id, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """, (user_id, kind, source, text, file_id, voice_type, cache_id, datetime.now()))
            self.connection.commit()
            return self.cursor.lastrowid
        except Exception as e:
            logger.error(f"save_activity: {e}")
            return None

    def admin_activities(self, kind=None, tg_id=None, limit=100, offset=0, today=False):
        try:
            query = """
                SELECT a.id, a.user_id, a.kind, a.source, a.text, a.file_id, a.voice_type, a.cache_id, a.created_at
                FROM activities a
            """
            conds, params = [], []
            if kind:
                conds.append("a.kind = ?")
                params.append(kind)
            if tg_id:
                conds.append("a.user_id = ?")
                params.append(tg_id)
            if today:
                conds.append("a.created_at >= ?")
                params.append(datetime.now().replace(hour=0, minute=0, second=0, microsecond=0))
            if conds:
                query += " WHERE " + " AND ".join(conds)
            query += " ORDER BY a.created_at DESC LIMIT ? OFFSET ?"
            params += [limit, offset]
            self.cursor.execute(query, params)
            rows = self.cursor.fetchall()
            users = {u['telegram_id']: u for u in self.admin_all_users()}
            cache_types = {}
            cids = [r[7] for r in rows if r[7] is not None]
            if cids:
                qmarks = ','.join('?' * len(cids))
                self.cursor.execute(f"SELECT id, media_type FROM file_cache WHERE id IN ({qmarks})", cids)
                cache_types = dict(self.cursor.fetchall())
            result = []
            for r in rows:
                u = users.get(r[1])
                result.append({
                    'id': r[0], 'user_id': r[1], 'kind': r[2], 'source': r[3], 'text': r[4],
                    'file_id': r[5], 'voice_type': r[6], 'cache_id': r[7],
                    'cache_media_type': cache_types.get(r[7]),
                    'created_at': r[8].isoformat() if hasattr(r[8], 'isoformat') else str(r[8]),
                    'user_name': ((u or {}).get('first_name') or '') + (' ' + ((u or {}).get('last_name') or '') if u and u.get('last_name') else ''),
                    'username': (u or {}).get('username')
                })
            return result
        except Exception as e:
            logger.error(f"admin_activities: {e}")
            return []

    def admin_activity_count(self, kind=None, tg_id=None, today=False):
        try:
            query = "SELECT COUNT(*) FROM activities"
            conds, params = [], []
            if kind:
                conds.append("kind = ?")
                params.append(kind)
            if tg_id:
                conds.append("user_id = ?")
                params.append(tg_id)
            if today:
                conds.append("created_at >= ?")
                params.append(datetime.now().replace(hour=0, minute=0, second=0, microsecond=0))
            if conds:
                query += " WHERE " + " AND ".join(conds)
            self.cursor.execute(query, params)
            return self.cursor.fetchone()[0]
        except Exception as e:
            return 0

    def admin_stats(self):
        try:
            today = datetime.now().replace(hour=0, minute=0, second=0, microsecond=0)
            self.cursor.execute("SELECT COUNT(*) FROM users")
            users = self.cursor.fetchone()[0]
            self.cursor.execute("SELECT COUNT(*) FROM file_cache")
            total_dl = self.cursor.fetchone()[0]
            self.cursor.execute("SELECT COUNT(*) FROM file_cache WHERE created_at >= ?", (today,))
            dl_today = self.cursor.fetchone()[0]
            self.cursor.execute("SELECT COUNT(*) FROM transcriptions")
            transcriptions = self.cursor.fetchone()[0]
            self.cursor.execute("SELECT COUNT(*) FROM batch_summaries")
            summaries = self.cursor.fetchone()[0]
            self.cursor.execute("SELECT COUNT(*) FROM downloaded_files")
            local_files = self.cursor.fetchone()[0]
            self.cursor.execute("SELECT media_type, COUNT(*) FROM file_cache GROUP BY media_type")
            by_type = dict(self.cursor.fetchall())
            self.cursor.execute("SELECT url, COUNT(*) FROM file_cache GROUP BY url ORDER BY COUNT(*) DESC")
            total_by_url = sum(cnt for _, cnt in self.cursor.fetchall())
            # активность за сегодня по типам (из activities + скачивания из file_cache)
            today_acts = {}
            for kind in ['download', 'convert', 'transcription', 'summary', 'clean', 'qr-make', 'qr-decode']:
                self.cursor.execute("SELECT COUNT(*) FROM activities WHERE kind = ? AND created_at >= ?", (kind, today))
                today_acts[kind] = self.cursor.fetchone()[0]
            self.cursor.execute("SELECT COUNT(*) FROM file_cache WHERE created_at >= ?", (today,))
            today_acts['download_cache'] = self.cursor.fetchone()[0]
            self.cursor.execute("SELECT COUNT(*) FROM transcriptions WHERE created_at >= ?", (today,))
            today_acts['transcription_db'] = self.cursor.fetchone()[0]
            return {
                'users': users,
                'total_downloads': total_dl,
                'downloads_today': dl_today,
                'transcriptions': transcriptions,
                'summaries': summaries,
                'local_files': local_files,
                'by_type': by_type,
                'total_by_url': total_by_url,
                'today': today_acts
            }
        except Exception as e:
            logger.error(f"admin_stats: {e}")
            return {}

    @staticmethod
    def _admin_platform(url):
        url = (url or '').lower()
        for p in ['instagram.com', 'tiktok.com', 'vt.tiktok.com', 'youtube.com', 'youtu.be', 'soundcloud.com']:
            if p in url: return p
        return 'other'

    def close(self):
        self.connection.close()

# ==========================================
# DOWNLOADER
# ==========================================
# На одноядерном VPS параллельные x264-кодирования задушивают всё (load > 10).
# Тяжёлые транскоды ограничиваем глобально; лёгкие операции (remux, аудио) — без лимита.
HEAVY_ENCODE_SEM = threading.Semaphore(2)

# Дедупликация скачиваний: один URL = одно скачивание, остальные ждут его результат.
_download_locks = {}
_download_locks_guard = threading.Condition()

@contextmanager
def _url_lock(key):
    """Serialize a URL while retaining the lock entry for owners and waiters."""
    with _download_locks_guard:
        entry = _download_locks.get(key)
        if entry is None:
            entry = {"lock": threading.Lock(), "users": 0}
            _download_locks[key] = entry
        entry["users"] += 1
        _download_locks_guard.notify_all()
    acquired = False
    try:
        entry["lock"].acquire()
        acquired = True
        yield
    finally:
        if acquired:
            entry["lock"].release()
        with _download_locks_guard:
            entry["users"] -= 1
            if entry["users"] == 0 and _download_locks.get(key) is entry:
                _download_locks.pop(key, None)
            _download_locks_guard.notify_all()

class Downloader:
    def __init__(self):
        self.base_dir = "downloads"
        if not os.path.exists(self.base_dir):
            os.makedirs(self.base_dir)
        self.instagram = InstagramDownloader(
            cookies_base_dir=os.path.dirname(os.path.abspath(__file__)),
            progress_hook=self._progress_hook,
            ytdlp_lock=_ytdlp_lock,
            url_validator=is_supported_url,
            proxy=BOT_PROXY,
            logger_instance=logger,
        )

    def _progress_hook(self, d):
        if d['status'] == 'downloading':
            try:
                percent = d.get('_percent_str', 'N/A')
                speed = d.get('_speed_str', 'N/A')
                eta = d.get('_eta_str', 'N/A')
                print(f"[download] {percent} of {d.get('_total_bytes_str', 'N/A')} at {speed} ETA {eta}")
                sys.stdout.flush()
            except: pass
        elif d['status'] == 'finished':
            print(f"[download] Download completed: {d.get('filename', 'unknown')}")
            sys.stdout.flush()

    def detect_content_type(self, url):
        if 'soundcloud.com' in url: return 'audio'
        if 'youtube.com' in url or 'youtu.be' in url: return 'video'
        if 'instagram.com' in url:
            if '/reel/' in url or '/tv/' in url: return 'video'
            elif '/p/' in url: return 'photo'
        if 'tiktok.com' in url or 'vt.tiktok.com' in url:
            if '/photo/' in url: return 'photo'
            elif '/video/' in url or '/@' in url: return 'video'
        return 'video'

    def download(self, url):
        if not is_supported_url(url):
            raise ValueError("Unsupported or invalid download URL")
        if not url.lstrip().lower().startswith(("http://", "https://")):
            url = "https://" + url.strip()
        # Дедупликация: если этот URL прямо сейчас качает другой поток/запрос —
        # ждём его результат и переиспользуем свежую копию, а не качаем заново.
        key = normalize_url(url)
        with _url_lock(key):
            try:
                cached = db.get_downloaded_file(key)
                if cached and os.path.exists(cached.get('file_path', '')):
                    src = cached['file_path']
                    reuse_dir = os.path.join(self.base_dir, str(uuid.uuid4()))
                    os.makedirs(reuse_dir, exist_ok=True)
                    dest = os.path.join(reuse_dir, os.path.basename(src))
                    shutil.copy2(src, dest)
                    logger.info(f"[dedup] переиспользую свежую копию: {key}")
                    return [dest], reuse_dir
            except Exception as e:
                logger.warning(f"[dedup] recheck failed: {e}")
            files, task_dir = self._download_impl(url)
            # Централизованно кладём оригинал в общий кэш — его видят и бот, и API.
            try:
                originals = [f for f in files if _media_type_for_file(f) in ('video', 'audio')]
                if len(originals) == 1:
                    fp = originals[0]
                    db.save_downloaded_file(
                        key, fp, os.path.getsize(fp),
                        os.path.splitext(fp)[1].lower(),
                        _media_type_for_file(fp), task_dir, expires_hours=2,
                    )
            except Exception as e:
                logger.warning(f"[dedup] save cache failed: {e}")
            return files, task_dir

    def _download_impl(self, url):
        task_id = str(uuid.uuid4())
        task_dir = os.path.join(self.base_dir, task_id)
        os.makedirs(task_dir)

        content_type = self.detect_content_type(url)
        logger.info(f"Detected content type: {content_type} for {redact_url(url)}")
        
        try:
            if 'instagram.com' in url:
                self.instagram.download(url, task_dir, content_type)
            elif content_type == 'photo':
                try: self._download_gallery_dl(url, task_dir)
                except Exception as e:
                    logger.warning(f"gallery-dl failed ({type(e).__name__}), trying yt-dlp...")
                    self._download_ytdlp(url, task_dir)
            elif content_type == 'video' and ('youtube.com' in url or 'youtu.be' in url):
                try: self._download_youtube_pytubefix(url, task_dir)
                except Exception as e:
                    logger.warning(f"pytubefix failed ({type(e).__name__}), trying yt-dlp with cookies...")
                    self._download_youtube_with_cookies(url, task_dir)
            elif content_type == 'video' and '/reel/' in url:
                try: self._download_instagram_reel_no_cookies(url, task_dir)
                except Exception as e:
                    logger.warning(f"Instagram reel without cookies failed ({type(e).__name__}), trying with cookies...")
                    self._download_instagram_reel_with_cookies(url, task_dir)
            else:
                self._download_ytdlp(url, task_dir)
        except Exception as e:
            logger.warning("Download extractor path failed (%s)", type(e).__name__)
            found_files =[]
            for root, dirs, filenames in os.walk(task_dir):
                for f in filenames:
                    if not (f.endswith('.part') or f.endswith('.ytdl')):
                        file_path = os.path.join(root, f)
                        if os.path.getsize(file_path) > 100 * 1024:
                            found_files.append(file_path)
            if found_files:
                logger.info(f"Using {len(found_files)} files found after error")
                return found_files, task_dir
                
            if _is_instagram_download_url(url) and content_type == 'photo':
                # The Instagram gallery-dl photo extractor was already tried.
                # Do not retry it or send a photo-only post to yt-dlp.
                self.cleanup(task_dir)
                raise e
            if 'instagram.com' in url or 'tiktok.com' in url or 'vt.tiktok.com' in url:
                try:
                    if 'instagram.com' in url:
                        self.instagram.download_gallery_fallback(url, task_dir)
                    else:
                        self._download_gallery_dl(url, task_dir)
                except Exception as e2:
                    for root, dirs, filenames in os.walk(task_dir):
                        for f in filenames:
                            if not (f.endswith('.part') or f.endswith('.ytdl')):
                                file_path = os.path.join(root, f)
                                if os.path.getsize(file_path) > 10 * 1024:
                                    found_files.append(file_path)
                    if not found_files:
                        self.cleanup(task_dir)
                        raise e2
            else:
                self.cleanup(task_dir)
                raise e

        files =[]
        for root, dirs, filenames in os.walk(task_dir):
            for f in filenames:
                if not (f.endswith('.part') or f.endswith('.ytdl')):
                    file_path = os.path.join(root, f)
                    file_size = os.path.getsize(file_path)
                    min_size = 0 if _is_instagram_download_url(url) and _instagram_album_media_type(file_path) else 10 * 1024
                    if file_size > min_size:
                        files.append(file_path)
        
        if not files:
            self.cleanup(task_dir)
            raise Exception("No files downloaded.")
        
        audio_files =[]
        if 'soundcloud.com' in url:
            for f in files:
                ext = os.path.splitext(f)[1].lower()
                if ext in['.mp3', '.m4a', '.aac', '.ogg', '.wav', '.opus', '.flac']:
                    audio_files.append(f)
            
            if audio_files:
                try:
                    metadata = self._get_soundcloud_metadata(url)
                    if metadata:
                        old_path = audio_files[0]
                        ext = os.path.splitext(old_path)[1]
                        artist = "".join(c for c in metadata.get('uploader', 'Unknown') if c.isalnum() or c in (' ', '-', '_')).strip()
                        title = "".join(c for c in metadata.get('title', 'Track') if c.isalnum() or c in (' ', '-', '_')).strip()
                        new_filename = f"{artist} - {title}{ext}"
                        new_path = os.path.join(task_dir, new_filename)
                        os.rename(old_path, new_path)
                        audio_files = [new_path]
                        
                        with open(os.path.join(task_dir, 'metadata.json'), 'w', encoding='utf-8') as f:
                            json.dump(metadata, f, ensure_ascii=False)
                except Exception as e:
                    logger.warning(f"Failed to rename SoundCloud file: {e}")
            files = audio_files if audio_files else files
        
        # Авто-фикс всех видео (remux с +faststart, чтобы moov atom был в начале -
        # это лечит "застывший первый кадр" на iPhone). Для НЕ-инстаграм видео
        # тоже применяем т.к. почти всегда быстрее остального и безопасно.
        try:
            fixed_files = []
            video_exts = {'.mp4', '.mov', '.m4v', '.mkv', '.webm', '.avi'}
            for fp in files:
                ext = os.path.splitext(fp)[1].lower()
                if ext in video_exts and os.path.exists(fp):
                    try:
                        new_fp = self.auto_fix_for_telegram(fp, task_dir)
                        if new_fp and os.path.exists(new_fp):
                            fixed_files.append(new_fp)
                            continue
                    except Exception as e:
                        logger.warning(f"auto_fix_for_telegram failed for {fp}: {e}")
                fixed_files.append(fp)
            files = fixed_files
        except Exception as e:
            logger.warning(f"auto-fix loop failed: {e}")
        
        return files, task_dir

    def _get_cookies_file(self, url):
        base_dir = os.path.dirname(__file__)
        if 'youtube.com' in url or 'youtu.be' in url:
            c_file = os.path.join(base_dir, 'yt_cookies.txt')
            if os.path.exists(c_file): return c_file
        c_file = os.path.join(base_dir, 'cookies.txt')
        if os.path.exists(c_file): return c_file
        return None

    def _download_gallery_dl(self, url, task_dir):
        logger.info("Using gallery-dl for supported platform URL")
        cookies_file = self._get_cookies_file(url)
        cmd =[sys.executable, '-m', 'gallery_dl', '--dest', task_dir, '--directory', '.', '--filename', '{category}_{id}_{num}.{extension}']
        if BOT_PROXY and BOT_PROXY.strip():
            cmd.extend(['--proxy', BOT_PROXY.strip()])
        if cookies_file:
            cmd.extend(['--cookies', cookies_file])
        cmd.append(url)
        try:
            subprocess.run(cmd, capture_output=True, text=True, check=True)
        except FileNotFoundError:
            logger.error("Unable to start gallery-dl with the current Python interpreter")
            raise
        except subprocess.CalledProcessError:
            logger.warning("gallery-dl started but exited with a download error")
            raise

    def _get_soundcloud_metadata(self, url):
        import yt_dlp
        try:
            ydl_opts = {'quiet': True, 'no_warnings': True, 'skip_download': True, 'extract_flat': False}
            ydl_opts.update(_downloader_proxy_options())
            cookies_file = self._get_cookies_file(url)
            if cookies_file and os.path.exists(cookies_file) and os.path.getsize(cookies_file) > 0:
                ydl_opts['cookiefile'] = cookies_file
            
            with _ytdlp_lock:
                with yt_dlp.YoutubeDL(ydl_opts) as ydl:
                    info = ydl.extract_info(url, download=False)
                    if info:
                        return {
                            'title': info.get('title', 'Unknown'),
                            'uploader': info.get('uploader', info.get('artist', 'Unknown')),
                            'thumbnail': info.get('thumbnail') or info.get('artwork_url'),
                            'description': info.get('description', '')
                        }
        except Exception as e:
            logger.warning(f"Failed to get SoundCloud metadata ({type(e).__name__})")
        return None

    def _download_ytdlp(self, url, task_dir):
        import yt_dlp
        ydl_opts = {
            'outtmpl': os.path.join(task_dir, '%(id)s.%(ext)s'),
            'quiet': True,
            'no_warnings': True,
            'restrictfilenames': True,
            'progress_hooks':[self._progress_hook],
            'continue_dl': True,
            'concurrent_fragment_downloads': 5,
            'nopart': False,
            'socket_timeout': 120,
            'retries': 10,
            'fragment_retries': 10,
            'file_access_retries': 5,
            'extractor_retries': 5,
        }
        ydl_opts.update(_downloader_proxy_options())
        
        if 'soundcloud.com' in url:
            ydl_opts['format'] = 'bestaudio/best'
            ydl_opts['postprocessors'] =[{'key': 'FFmpegExtractAudio', 'preferredcodec': 'mp3', 'preferredquality': '192'}]
            ydl_opts['writethumbnail'] = True
            ydl_opts['embedthumbnail'] = False
        elif 'youtube.com' in url or 'youtu.be' in url:
            ydl_opts['format'] = 'bestvideo[height<=1080]+bestaudio/best[height<=1080]/bestvideo+bestaudio/best'
            ydl_opts['extractor_args'] = {'youtube': {'player_client': ['android', 'ios', 'web'], 'player_skip':['webpage', 'configs']}}
            ydl_opts['user_agent'] = 'Mozilla/5.0 (Linux; Android 10; SM-G973F) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Mobile Safari/537.36'
        elif 'tiktok.com' in url or 'vt.tiktok.com' in url:
            ydl_opts['format'] = 'bestvideo[ext=mp4]+bestaudio[ext=m4a]/best[ext=mp4]/best'
        else:
            ydl_opts['format'] = 'best'

        cookies_file = self._get_cookies_file(url)
        if cookies_file and os.path.exists(cookies_file) and os.path.getsize(cookies_file) > 0:
            ydl_opts['cookiefile'] = cookies_file
            
        with _ytdlp_lock:
            with yt_dlp.YoutubeDL(ydl_opts) as ydl:
                ydl.download([url])

    def _download_youtube_with_cookies(self, url, task_dir):
        import yt_dlp
        ydl_opts = {
            'outtmpl': os.path.join(task_dir, '%(id)s.%(ext)s'),
            'quiet': True,
            'no_warnings': True,
            'restrictfilenames': True,
            'progress_hooks':[self._progress_hook],
            'format': 'bestvideo[height<=1080]+bestaudio/best[height<=1080]/bestvideo+bestaudio/best',
            'extractor_args': {'youtube': {'player_client':['android', 'ios', 'web'], 'player_skip':['webpage', 'configs'], 'skip':['dash', 'hls']}},
            'user_agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36',
        }
        ydl_opts.update(_downloader_proxy_options())
        cookies_file = self._get_cookies_file(url)
        if cookies_file and os.path.exists(cookies_file) and os.path.getsize(cookies_file) > 0:
            ydl_opts['cookiefile'] = cookies_file
        with _ytdlp_lock:
            with yt_dlp.YoutubeDL(ydl_opts) as ydl:
                ydl.download([url])

    def _download_youtube_pytubefix(self, url, task_dir):
        from pytubefix import YouTube
        from pytubefix.exceptions import VideoUnavailable, RegexMatchError, BotDetection
        
        youtube_options = {'use_oauth': True, 'allow_oauth_cache': True}
        if BOT_PROXY and BOT_PROXY.strip():
            youtube_options['proxies'] = {
                'http': BOT_PROXY.strip(),
                'https': BOT_PROXY.strip(),
            }
        yt = YouTube(url, **youtube_options)
        progressive_streams = list(yt.streams.filter(file_extension='mp4', progressive=True))
        if progressive_streams:
            filtered =[s for s in progressive_streams if s.resolution and int(s.resolution.replace('p', '')) <= 1080]
            if filtered: stream = max(filtered, key=lambda s: int(s.resolution.replace('p', '')))
            else: stream = max(progressive_streams, key=lambda s: int(s.resolution.replace('p', '')) if s.resolution else 0)
            stream.download(output_path=task_dir, filename=f"{yt.video_id}.mp4")
            return
        
        try:
            best_stream = yt.streams.get_highest_resolution()
            if best_stream:
                best_stream.download(output_path=task_dir, filename=f"{yt.video_id}")
                return
        except: pass
        
        video_streams = list(yt.streams.filter(adaptive=True, only_video=True, file_extension='mp4'))
        audio_streams = list(yt.streams.filter(adaptive=True, only_audio=True))
        
        if video_streams and audio_streams:
            video_filtered =[s for s in video_streams if s.resolution and int(s.resolution.replace('p', '')) <= 1080]
            video_stream = max(video_filtered, key=lambda s: int(s.resolution.replace('p', ''))) if video_filtered else max(video_streams, key=lambda s: int(s.resolution.replace('p', '')) if s.resolution else 0)
            audio_stream = max(audio_streams, key=lambda s: s.abr if s.abr else 0)
            
            video_path = video_stream.download(output_path=task_dir, filename='video')
            audio_path = audio_stream.download(output_path=task_dir, filename='audio')
            
            output_path = os.path.join(task_dir, f"{yt.video_id}.mp4")
            subprocess.run(['ffmpeg', '-i', video_path, '-i', audio_path, '-c:v', 'copy', '-c:a', 'aac', '-strict', 'experimental', '-y', output_path], check=True, capture_output=True)
            if os.path.exists(video_path): os.remove(video_path)
            if os.path.exists(audio_path): os.remove(audio_path)
            return
            
        all_streams = list(yt.streams.filter(file_extension='mp4'))
        if all_streams:
            stream = max(all_streams, key=lambda s: int(s.resolution.replace('p', '')) if s.resolution and 'p' in s.resolution else 0)
            stream.download(output_path=task_dir, filename=f"{yt.video_id}.mp4")
            return
        raise Exception("No suitable streams found")

    def cleanup(self, task_dir):
        _safe_remove_directory(task_dir)

    def _run_ffmpeg_with_nice(self, cmd):
        if os.name != 'nt': cmd = ['nice', '-n', '10'] + cmd
        return subprocess.run(cmd, check=True, capture_output=True)
    
    def convert_to_mp3(self, input_path, output_dir):
        output_path = os.path.join(output_dir, "audio.mp3")
        cmd =['ffmpeg', '-y', '-i', input_path, '-q:a', '0', '-map', 'a', output_path]
        self._run_ffmpeg_with_nice(cmd)
        return output_path

    def convert_to_voice(self, input_path, output_dir):
        output_path = os.path.join(output_dir, "voice.ogg")
        cmd =['ffmpeg', '-y', '-i', input_path, '-vn', '-c:a', 'libopus', '-b:a', '32k', '-vbr', 'on', '-application', 'voip', output_path]
        self._run_ffmpeg_with_nice(cmd)
        return output_path

    def get_video_info(self, file_path):
        try:
            cmd =['ffprobe', '-v', 'error', '-select_streams', 'v:0', '-show_entries', 'stream=width,height,duration', '-of', 'json', file_path]
            result = subprocess.run(cmd, capture_output=True, text=True, check=True)
            info = json.loads(result.stdout)
            stream = info['streams'][0]
            return {'width': int(stream.get('width', 0)), 'height': int(stream.get('height', 0)), 'duration': int(float(stream.get('duration', 0)))}
        except: return None

    def fix_video_for_telegram(self, input_path, output_dir):
        """Полная перекодировка видео в гарантированно рабочий формат для iOS (Починить видео)"""
        base_name = os.path.splitext(os.path.basename(input_path))[0]
        output_path = os.path.join(output_dir, f"{base_name}_fixed.mp4")
        vf_filter = "scale=ceil(iw/2)*2:ceil(ih/2)*2,setsar=1"
        cmd =['ffmpeg', '-y', '-i', input_path, '-c:v', 'libx264', '-preset', 'superfast', '-crf', '24', '-profile:v', 'main', '-pix_fmt', 'yuv420p', '-vf', vf_filter, '-c:a', 'aac', '-b:a', '128k', '-ac', '2', '-movflags', '+faststart', output_path]
        if os.name != 'nt': cmd = ['nice', '-n', '15'] + cmd
        with HEAVY_ENCODE_SEM:
            logger.info(f"[ffmpeg] heavy transcode: {base_name}")
            subprocess.run(cmd, check=True, timeout=900)
        return output_path if os.path.exists(output_path) and os.path.getsize(output_path) > 0 else None

    def auto_fix_for_telegram(self, input_path, output_dir):
        """Быстрая автокоррекция видео для iPhone:
        1) если кодек уже совместимый (h264 + aac), делаем mgновенный remux с +faststart (стрим. через сек)
        2) если HEVC/AV1/прочее — полная перекодировка как в fix_video_for_telegram.
        Вызывается после каждого скачивания, чтобы пользователь сразу получал рабочее видео.
        """
        try:
            ext = os.path.splitext(input_path)[1].lower()
            if ext not in ('.mp4', '.mov', '.m4v', '.mkv', '.webm', '.avi'):
                return input_path
            if not os.path.exists(input_path) or os.path.getsize(input_path) < 1024:
                return input_path
            # Пробуем ffprobe чтобы понять кодек
            video_codec, audio_codec = None, None
            try:
                probe = subprocess.run(
                    ['ffprobe', '-v', 'error', '-show_entries', 'stream=codec_type,codec_name', '-of', 'json', input_path],
                    capture_output=True, text=True, timeout=10
                )
                if probe.returncode == 0:
                    info = json.loads(probe.stdout or '{}')
                    for s in info.get('streams', []):
                        if s.get('codec_type') == 'video' and not video_codec:
                            video_codec = (s.get('codec_name') or '').lower()
                        elif s.get('codec_type') == 'audio' and not audio_codec:
                            audio_codec = (s.get('codec_name') or '').lower()
                    logger.info(f"[autofix] {os.path.basename(input_path)} v={video_codec} a={audio_codec}")
            except Exception as e:
                logger.warning(f"[autofix] probe failed: {e}")
            base_name = os.path.splitext(os.path.basename(input_path))[0]
            # H.264 + AAC: можно просто remux (1-2 сек)
            if video_codec in ('h264', 'avc1') and audio_codec in ('aac', 'mp4a', None):
                output_path = os.path.join(output_dir, f"{base_name}_fast.mp4")
                if output_path == input_path:
                    output_path = os.path.join(output_dir, f"{base_name}_fast2.mp4")
                cmd = ['ffmpeg', '-y', '-i', input_path, '-c', 'copy', '-movflags', '+faststart', '-map_metadata', '-1', output_path]
                if os.name != 'nt':
                    cmd = ['nice', '-n', '10'] + cmd
                try:
                    r = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
                    if r.returncode == 0 and os.path.exists(output_path) and os.path.getsize(output_path) > 1024:
                        try:
                            if os.path.exists(input_path) and input_path != output_path:
                                os.remove(input_path)
                        except: pass
                        return output_path
                    else:
                        logger.warning(f"[autofix] remux returned {r.returncode}, falling back to transcode: {r.stderr[:200]}")
                except subprocess.TimeoutExpired:
                    logger.warning(f"[autofix] remux timeout, falling back to transcode")
                except Exception as e:
                    logger.warning(f"[autofix] remux exception: {e}")
            # Иначе полная перекодировка
            try:
                fixed = self.fix_video_for_telegram(input_path, output_dir)
                if fixed and os.path.exists(fixed):
                    try:
                        if os.path.exists(input_path) and input_path != fixed:
                            os.remove(input_path)
                    except: pass
                    return fixed
            except Exception as e:
                logger.warning(f"[autofix] transcode failed: {e}")
            return input_path
        except Exception as e:
            logger.warning(f"[autofix] outer exception: {e}")
            return input_path

    def convert_to_video_note(self, input_path, output_dir):
        output_path = os.path.join(output_dir, "videonote.mp4")
        is_audio = os.path.splitext(input_path)[1].lower() in['.mp3', '.wav', '.ogg', '.m4a', '.aac', '.flac', '.opus']
        if is_audio:
            bg_image = os.path.join(output_dir, "bg.png")
            self._run_ffmpeg_with_nice(['ffmpeg', '-y', '-f', 'lavfi', '-i', 'color=c=0x1a1a1a:s=640x640:d=1', '-frames:v', '1', bg_image])
            probe_cmd =['ffprobe', '-v', 'error', '-show_entries', 'format=duration', '-of', 'default=noprint_wrappers=1:nokey=1', input_path]
            probe_result = subprocess.run(probe_cmd, capture_output=True, text=True, check=True)
            duration = min(float(probe_result.stdout.strip()), 60.0)
            cmd =['ffmpeg', '-y', '-loop', '1', '-i', bg_image, '-i', input_path, '-vf', 'scale=640:640:force_original_aspect_ratio=decrease,pad=640:640:(ow-iw)/2:(oh-ih)/2', '-c:v', 'libx264', '-tune', 'stillimage', '-c:a', 'aac', '-b:a', '64k', '-pix_fmt', 'yuv420p', '-shortest', '-t', str(duration), output_path]
        else:
            cmd =['ffmpeg', '-y', '-i', input_path, '-vf', 'crop=min(iw\\,ih):min(iw\\,ih),scale=640:640', '-c:v', 'libx264', '-crf', '26', '-c:a', 'aac', '-b:a', '64k', '-t', '60', output_path]
        with HEAVY_ENCODE_SEM:
            self._run_ffmpeg_with_nice(cmd)
        return output_path

    def compress_video(self, input_path, output_dir, target_size_mb=COMPRESS_TARGET_MB):
        """Сжимает видео до заданного размера (по умолчанию чуть ниже лимита 50 МБ)."""
        try:
            cmd_probe =['ffprobe', '-v', 'error', '-show_entries', 'format=duration', '-of', 'default=noprint_wrappers=1:nokey=1', input_path]
            result = subprocess.run(cmd_probe, capture_output=True, text=True, check=True)
            duration = float(result.stdout.strip())
            
            target_bits = target_size_mb * 8 * 1024 * 1024
            audio_bits = 128 * 1024 * duration
            video_bits = target_bits - audio_bits
            video_bitrate_kbps = max(50, ((video_bits / duration) / 1024) * 0.9) if video_bits > 0 else 100
            
            base_name = os.path.splitext(os.path.basename(input_path))[0]
            output_path = os.path.join(output_dir, f"{base_name}_compressed.mp4")
            
            cmd =['ffmpeg', '-y', '-i', input_path, '-c:v', 'libx264', '-b:v', f'{int(video_bitrate_kbps)}k', '-maxrate', f'{int(video_bitrate_kbps * 1.5)}k', '-bufsize', f'{int(video_bitrate_kbps * 2)}k', '-preset', 'ultrafast', '-pix_fmt', 'yuv420p', '-c:a', 'aac', '-b:a', '128k', '-movflags', '+faststart', output_path]
            if os.name != 'nt': cmd =['nice', '-n', '15'] + cmd
            with HEAVY_ENCODE_SEM:
                subprocess.run(cmd, check=True, timeout=900)
            return output_path if os.path.exists(output_path) and os.path.getsize(output_path) > 0 else None
        except Exception as e:
            return None

    def generate_thumbnail(self, video_path, output_dir, time_offset=1.0):
        try:
            base_name = os.path.splitext(os.path.basename(video_path))[0]
            thumbnail_path = os.path.join(output_dir, f"{base_name}_thumb.jpg")
            cmd =['ffmpeg', '-y', '-ss', str(time_offset), '-i', video_path, '-vf', 'scale=320:320:force_original_aspect_ratio=decrease', '-frames:v', '1', '-q:v', '2', thumbnail_path]
            if os.name != 'nt': cmd = ['nice', '-n', '15'] + cmd
            subprocess.run(cmd, check=True, capture_output=True, timeout=10)
            
            if os.path.exists(thumbnail_path):
                if os.path.getsize(thumbnail_path) > 200 * 1024:
                    temp_path = os.path.join(output_dir, f"{base_name}_thumb_temp.jpg")
                    subprocess.run(['ffmpeg', '-y', '-i', thumbnail_path, '-vf', 'scale=320:320:force_original_aspect_ratio=decrease', '-q:v', '5', temp_path], check=True, capture_output=True, timeout=10)
                    if os.path.exists(temp_path): os.replace(temp_path, thumbnail_path)
                return thumbnail_path
            return None
        except: return None

# ==========================================
# МГНОВЕННАЯ ВЫДАЧА ИЗ TELEGRAM-КЭША (локальный Bot API на 127.0.0.1:8081)
# Файлы в file_cache вечные — это альтернатива повторному скачиванию с оригинала.
# ==========================================
_TG_LOCAL_API = "http://127.0.0.1:8081"

def _tg_fetch_cached_file(file_id, dest_dir):
    r = requests.post(f"{_TG_LOCAL_API}/bot{BOT_TOKEN}/getFile", json={"file_id": file_id}, timeout=(5, 15))
    r.raise_for_status()
    tg_path = (r.json().get("result") or {}).get("file_path")
    if not tg_path:
        raise Exception("getFile вернул пустой file_path")
    name = os.path.basename(tg_path) or "cached_file"
    out = os.path.join(dest_dir, name)
    # Локальный Bot API возвращает абсолютный путь на диске — бот живёт на той же
    # машине, поэтому просто копируем файл напрямую (мгновенно). HTTP — запасной путь.
    if os.path.isabs(tg_path) and os.path.exists(tg_path):
        shutil.copy2(tg_path, out)
        return out
    d = requests.get(f"{_TG_LOCAL_API}/file/bot{BOT_TOKEN}/{tg_path.lstrip('/')}", timeout=(5, 300))
    d.raise_for_status()
    with open(out, "wb") as fh:
        fh.write(d.content)
    return out

def _resolve_self_api_file(url):
    """Распознаёт ссылки на наши собственные файлы (/api/file/<task>/<name>) и
    возвращает локальный путь — чтобы API не «скачивал» их с самого себя."""
    try:
        path = unquote(urlparse(url).path or '')
        if not path.startswith('/api/file/'):
            return None
        parts = path[len('/api/file/'):].split('/', 1)
        if len(parts) != 2:
            return None
        task_name = os.path.basename(parts[0])
        file_name = os.path.basename(parts[1])
        if not task_name.startswith('api_') or not file_name:
            return None
        candidate = os.path.join('api_files', task_name, file_name)
        return candidate if os.path.isfile(candidate) else None
    except Exception:
        return None

# ==========================================
# FLASK API
# ==========================================
sessions_data = {}

def get_app():
    from flask import Flask
    from flask_cors import CORS
    app = Flask(__name__)
    app.secret_key = ADMIN_SECRET_KEY
    app.config['SESSION_COOKIE_HTTPONLY'] = True
    app.config['SESSION_COOKIE_SAMESITE'] = 'Lax'
    app.config['PERMANENT_SESSION_LIFETIME'] = timedelta(hours=12)
    CORS(app)
    return app

if ENABLE_API:
    app = get_app()
else:
    class DummyApp:
        def route(self, *args, **kwargs): return lambda f: f
    app = DummyApp()

@app.route('/health', methods=['GET'])
def health_check():
    from flask import jsonify
    return jsonify({"status": "ok", "service": "download-api"}), 200

# ==========================================
# SITE + REST API (Flask)
# ==========================================
from flask import request as _flask_request, jsonify as _jsonify, send_file as _send_file, Response as _flask_response
from flask import redirect as _flask_redirect, session as _flask_session
from urllib.parse import quote as _url_quote

_API_TASKS = {}
_API_TASKS_LOCK = threading.Lock()
_API_TASK_TTL = 7200

def _get_site_html():
    html_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'site.html')
    try:
        with open(html_path, 'r', encoding='utf-8') as f:
            return f.read()
    except Exception:
        return "<html><body><h1>dreamDownloader</h1><p>وب‌سایت موقتاً در دسترس نیست.</p></body></html>"

def _register_api_task(task_dir):
    task_id = os.path.basename(task_dir)
    with _API_TASKS_LOCK:
        _API_TASKS[task_id] = {'dir': task_dir, 'expires': time.time() + _API_TASK_TTL}
    return task_id

def _cleanup_api_tasks():
    now = time.time()
    with _API_TASKS_LOCK:
        expired = [(tid, task) for tid, task in _API_TASKS.items() if task['expires'] < now]
    for tid, task in expired:
        if _safe_remove_directory(task['dir']):
            with _API_TASKS_LOCK:
                if _API_TASKS.get(tid) is task:
                    _API_TASKS.pop(tid, None)

def _media_type_for_file(path):
    ext = os.path.splitext(path)[1].lower()
    if ext in ('.jpg', '.jpeg', '.png', '.webp', '.gif'): return 'photo'
    if ext in ('.mp3', '.m4a', '.aac', '.ogg', '.wav', '.opus', '.flac', '.oga'): return 'audio'
    return 'video'

def _instagram_album_media_type(path):
    """Return Telegram album media type for supported Instagram image/video files."""
    ext = os.path.splitext(path)[1].lower()
    if ext in ('.jpg', '.jpeg', '.png', '.webp'):
        return 'photo'
    if ext in ('.mp4', '.mov', '.m4v', '.mkv', '.webm', '.avi'):
        return 'video'
    return None

def _is_instagram_download_url(url):
    try:
        hostname = (urlsplit(url).hostname or '').lower().rstrip('.')
    except (TypeError, ValueError):
        return False
    return hostname == 'instagram.com' or hostname.endswith('.instagram.com')

def _natural_media_path_key(path):
    """Sort extractor sequence numbers numerically while keeping stable names."""
    pieces = re.split(r'(\d+)', os.path.basename(path).lower())
    natural_name = tuple((0, int(piece)) if piece.isdigit() else (1, piece) for piece in pieces)
    return natural_name, os.path.normcase(path)

def _chunk_telegram_media(items, max_size=10):
    """Split media groups into Telegram-valid chunks of two through ten items."""
    if max_size < 2:
        raise ValueError('Telegram media group chunks must allow at least two items')
    chunks = []
    offset = 0
    while len(items) - offset > max_size:
        remaining = len(items) - offset
        chunk_size = max_size - 1 if remaining - max_size == 1 else max_size
        chunks.append(items[offset:offset + chunk_size])
        offset += chunk_size
    if offset < len(items):
        chunks.append(items[offset:])
    return chunks

def _encode_carousel_media_types(media_types):
    """Store ordered photo/video kinds in the existing cache type column."""
    normalized = tuple(media_types)
    if len(normalized) < 2 or any(kind not in ('photo', 'video') for kind in normalized):
        return 'carousel'
    return 'carousel:' + ','.join(normalized)

def _cached_media_types(media_type, item_count):
    """Read new typed carousel records and preserve legacy homogeneous records."""
    if isinstance(media_type, str) and media_type.startswith('carousel:'):
        item_types = media_type.partition(':')[2].split(',')
        if len(item_types) == item_count and all(kind in ('photo', 'video') for kind in item_types):
            return item_types
    fallback = 'video' if media_type == 'video' else 'audio' if media_type == 'audio' else 'photo'
    return [fallback] * item_count

def _build_cached_inline_results(result_id, file_ids, media_type, caption, cache_id, bot_username):
    item_types = _cached_media_types(media_type, len(file_ids))
    results = []
    for index, file_id in enumerate(file_ids):
        result_id_for_item = result_id if len(file_ids) == 1 else f'{result_id}_{index}'
        item_caption = caption if index == 0 else None
        if item_types[index] == 'video':
            results.append(InlineQueryResultCachedVideo(
                id=result_id_for_item,
                video_file_id=file_id,
                title=f"ویدیو {index + 1}" if len(file_ids) > 1 else "ویدیو",
                description=item_caption,
                reply_markup=get_convert_keyboard(cache_id=cache_id, bot_username=bot_username)
                if cache_id and index == 0 else None,
            ))
        elif item_types[index] == 'audio':
            results.append(InlineQueryResultCachedAudio(
                id=result_id_for_item, audio_file_id=file_id, caption=item_caption,
            ))
        else:
            results.append(InlineQueryResultCachedPhoto(
                id=result_id_for_item,
                photo_file_id=file_id,
                title=f"تصویر {index + 1}" if len(file_ids) > 1 else "تصویر",
                description=item_caption,
            ))
    return results

def _copy_file_tracked(source, destination):
    operation = _begin_file_operation(source)
    try:
        shutil.copy2(source, destination)
    finally:
        _end_file_operation(operation)

def _extract_wav(input_path, output_dir):
    wav_path = os.path.join(output_dir, "audio_16k.wav")
    subprocess.run(['ffmpeg', '-y', '-i', input_path, '-vn', '-acodec', 'pcm_s16le', '-ar', '16000', '-ac', '1', wav_path], check=True, capture_output=True)
    return wav_path

@app.route('/favicon.ico')
def favicon():
    return _flask_response('', mimetype='image/x-icon')

@app.route('/', methods=['GET'])
def site_index():
    return _flask_response(_get_site_html(), mimetype='text/html')

@app.route('/api/download', methods=['POST'])
def api_download():
    data = _flask_request.get_json(silent=True) or {}
    if not _accepting_work:
        return _jsonify({'success': False, 'error': 'سرویس در حال خاموش‌شدن است.'}), 503
    url = (data.get('url') or '').strip()
    fmt = (data.get('format') or 'original').strip().lower()
    if not url:
        return _jsonify({'success': False, 'error': 'لطفاً پیوند را وارد کنید (url).'}), 400
    if not is_supported_url(url):
        return _jsonify({'success': False, 'error': 'این پیوند پشتیبانی نمی‌شود. سرویس از Instagram، TikTok، YouTube و SoundCloud پشتیبانی می‌کند.'}), 400
    if not url.startswith(('http://', 'https://')):
        url = 'https://' + url
    normalized_url = normalize_url(url)
    # API-файлы храним ОТДЕЛЬНО от downloads/ — ботский клинер её вычищает
    api_root = "api_files"
    try:
        os.makedirs(api_root, exist_ok=True)
    except: pass
    task_dir = os.path.join(api_root, "api_" + str(uuid.uuid4()))
    dl_task_dir = None
    api_operation = None
    download_operation = None
    saved_local_path = None
    downloaded_paths = []
    downloaded_source_dir = None
    registered_api_task_id = None
    api_success = False
    try:
        os.makedirs(task_dir, exist_ok=True)
        api_operation = _begin_file_operation(task_dir)
        cache_hit = False
        self_file = _resolve_self_api_file(url)
        cached = None if self_file else db.get_downloaded_file(normalized_url)
        if self_file:
            _copy_file_tracked(self_file, os.path.join(task_dir, os.path.basename(self_file)))
            cache_hit = True
            logger.info(f"API download SELF FILE: {redact_url(normalized_url)}")
        elif cached and os.path.exists(cached.get('file_path', '')):
            src = cached['file_path']
            _copy_file_tracked(src, os.path.join(task_dir, os.path.basename(src)))
            cache_hit = True
            logger.info(f"API download CACHE HIT: {redact_url(normalized_url)}")
        else:
            tg_src = None
            try:
                row = db.get_cached_file(normalized_url)
                if row and row[1] in ('video', 'audio') and len(row[0]) == 1:
                    tg_src = _tg_fetch_cached_file(row[0][0], task_dir)
                    logger.info(f"API download TG CACHE HIT: {redact_url(normalized_url)}")
            except Exception as e:
                # HTTP client errors may contain credential-bearing Telegram URLs.
                logger.warning(f"TG cache fetch failed ({type(e).__name__}), качаю с оригинала")
                tg_src = None
            if tg_src:
                cache_hit = True
            else:
                files, dl_task_dir = _download_via_lifecycle(normalized_url, url)
                if not files:
                    raise Exception("Не удалось скачать файл")
                downloaded_paths = list(files)
                download_operation = _begin_file_operation(dl_task_dir)
                downloaded_source_dir = dl_task_dir
                # API и бот используют одну локальную копию через downloaded_files.
                for f in files:
                    if not os.path.exists(f):
                        continue
                    base = os.path.basename(f)
                    dest = os.path.join(task_dir, base)
                    if os.path.exists(dest):
                        dest = os.path.join(task_dir, f"{uuid.uuid4().hex}_{base}")
                    _copy_file_tracked(f, dest)
                if dl_task_dir and os.path.abspath(dl_task_dir) != os.path.abspath(task_dir):
                    _end_file_operation(download_operation)
                    download_operation = None
        results = []
        for name in sorted(os.listdir(task_dir)):
            fp = os.path.join(task_dir, name)
            if not os.path.isfile(fp):
                continue
            if os.path.getsize(fp) < 1024:
                continue
            results.append({'name': name, 'type': _media_type_for_file(fp), 'size': os.path.getsize(fp), 'path': fp})
        if not results:
            raise Exception("Не удалось скачать файл")
        # Ключ совпадает с ключом бота. Храним оригинал, а не производный mp3/voice/note.
        if not cache_hit and len(results) == 1:
            original = results[0]
            db.save_downloaded_file(
                normalized_url,
                original['path'],
                original['size'],
                os.path.splitext(original['name'])[1].lower(),
                original['type'],
                task_dir,
                expires_hours=2,
            )
            saved_local_path = original['path']
        if downloaded_source_dir and downloaded_source_dir != task_dir:
            _safe_remove_directory(downloaded_source_dir)
        # Конвертация по запросу
        if fmt in ('mp3', 'voice', 'note'):
            src = next((r for r in results if r['type'] in ('video', 'audio')), None)
            if src:
                try:
                    if fmt == 'mp3':
                        new_path = get_downloader().convert_to_mp3(src['path'], task_dir)
                    elif fmt == 'voice':
                        new_path = get_downloader().convert_to_voice(src['path'], task_dir)
                    else:
                        new_path = get_downloader().convert_to_video_note(src['path'], task_dir)
                    if new_path and os.path.exists(new_path):
                        results = [{'name': os.path.basename(new_path), 'type': _media_type_for_file(new_path), 'size': os.path.getsize(new_path), 'path': new_path}]
                except Exception as e:
                    logger.warning(f"API convert to {fmt} failed: {e}")
        task_id = _register_api_task(task_dir)
        registered_api_task_id = task_id
        out = []
        for r in results:
            out.append({'name': r['name'], 'type': r['type'], 'size': r['size'],
                        'url': f"/api/file/{task_id}/{_url_quote(os.path.basename(r['path']))}"})
        api_success = True
        return _jsonify({'success': True, 'task_id': task_id, 'files': out, 'cached': cache_hit})
    except Exception as e:
        logger.error(f"API download error ({type(e).__name__})")
        return _jsonify({'success': False, 'error': 'دانلود انجام نشد.'}), 422
    finally:
        _end_file_operation(download_operation)
        _end_file_operation(api_operation)
        if not api_success:
            if registered_api_task_id:
                with _API_TASKS_LOCK:
                    _API_TASKS.pop(registered_api_task_id, None)
            if saved_local_path:
                db.delete_downloaded_file_path(saved_local_path)
            for downloaded_path in downloaded_paths:
                db.delete_downloaded_file_path(downloaded_path)
            _safe_remove_directory(task_dir)
            if dl_task_dir and os.path.exists(dl_task_dir):
                _safe_remove_directory(dl_task_dir)

@app.route('/api/file/<task_id>/<path:filename>')
def api_file(task_id, filename):
    filename = os.path.basename(filename)
    with _API_TASKS_LOCK:
        task = _API_TASKS.get(task_id)
    if not task:
        return _jsonify({'success': False, 'error': 'فایل پیدا نشد یا مهلت دسترسی به آن تمام شده است.'}), 404
    file_path = os.path.join(task['dir'], filename)
    if not os.path.exists(file_path):
        return _jsonify({'success': False, 'error': 'فایل پیدا نشد.'}), 404
    operation = _begin_file_operation(task['dir'])
    try:
        response = _send_file(file_path, as_attachment=True, download_name=filename)
        response.call_on_close(lambda: _end_file_operation(operation))
        return response
    except Exception:
        _end_file_operation(operation)
        raise

@app.route('/api/transcribe', methods=['POST'])
def api_transcribe():
    if not _accepting_work:
        return _jsonify({'success': False, 'error': 'سرویس در حال خاموش‌شدن است.'}), 503
    wav_path = None
    tmp_dir = os.path.join("downloads", "api_" + str(uuid.uuid4()))
    file_operation = None
    try:
        os.makedirs(tmp_dir, exist_ok=True)
        file_operation = _begin_file_operation(tmp_dir)
        text = ""
        upload = _flask_request.files.get('file')
        if upload and upload.filename:
            input_path = os.path.join(tmp_dir, "input" + os.path.splitext(upload.filename)[1].lower())
            upload.save(input_path)
            wav_path = None if _stt_api_enabled() else _extract_wav(input_path, tmp_dir)
            text = transcribe_audio_segments(wav_path or input_path)
        else:
            data = _flask_request.get_json(silent=True) or {}
            url = (data.get('url') or '').strip()
            if url:
                return _jsonify({'success': False, 'error': 'پیاده‌سازی گفتار از طریق پیوند غیرفعال است؛ لطفاً فایل رسانه‌ای بارگذاری کنید.'}), 400
            return _jsonify({'success': False, 'error': 'لطفاً یک فایل صوتی یا ویدیویی پیوست کنید.'}), 400
        if not text or not text.strip():
            return _jsonify({'success': False, 'error': 'تشخیص گفتار انجام نشد.'}), 422
        return _jsonify({'success': True, 'text': text})
    except Exception as e:
        logger.error(f"API transcribe error ({type(e).__name__})")
        return _jsonify({'success': False, 'error': 'پیاده‌سازی گفتار انجام نشد.'}), 422
    finally:
        if wav_path and os.path.exists(wav_path):
            try: os.remove(wav_path)
            except: pass
        _end_file_operation(file_operation)
        _safe_remove_directory(tmp_dir)

@app.route('/api/summarize', methods=['POST'])
def api_summarize():
    data = _flask_request.get_json(silent=True) or {}
    text = (data.get('text') or '').strip()
    if not text:
        return _jsonify({'success': False, 'error': 'لطفاً متن را وارد کنید (text).'}), 400
    try:
        summary = asyncio.run(generate_summary(text))
        if summary.startswith("❌"):
            return _jsonify({'success': False, 'error': summary}), 502
        return _jsonify({'success': True, 'summary': summary})
    except Exception as e:
        return _jsonify({'success': False, 'error': str(e)[:300]}), 500

@app.route('/api/clean', methods=['POST'])
def api_clean():
    data = _flask_request.get_json(silent=True) or {}
    text = (data.get('text') or '').strip()
    if not text:
        return _jsonify({'success': False, 'error': 'لطفاً متن را وارد کنید (text).'}), 400
    try:
        cleaned = asyncio.run(generate_clean_text(text))
        if cleaned.startswith("❌"):
            return _jsonify({'success': False, 'error': cleaned}), 502
        return _jsonify({'success': True, 'text': cleaned})
    except Exception as e:
        return _jsonify({'success': False, 'error': str(e)[:300]}), 500

@app.route('/api/qr', methods=['POST'])
def api_qr_make():
    data = _flask_request.get_json(silent=True) or {}
    text = (data.get('text') or '').strip()
    if not text:
        return _jsonify({'success': False, 'error': 'لطفاً متن را وارد کنید (text).'}), 400
    if len(text) > 2000:
        return _jsonify({'success': False, 'error': 'متن بیش از حد طولانی است (حداکثر ۲۰۰۰ نویسه).'}), 400
    try:
        buf = generate_qr_code(text)
        try: db.save_activity(0, 'qr-make', source='api', text=text[:2000])
        except: pass
        return _flask_response(buf.getvalue(), mimetype='image/png')
    except Exception as e:
        return _jsonify({'success': False, 'error': str(e)[:300]}), 500

@app.route('/api/qr/decode', methods=['POST'])
def api_qr_decode():
    upload = _flask_request.files.get('file')
    if not upload or not upload.filename:
        data = _flask_request.get_json(silent=True) or {}
        message = 'خواندن کد QR از طریق پیوند غیرفعال است؛ لطفاً تصویر را بارگذاری کنید.' if data.get('url') else 'لطفاً تصویر دارای کد QR را پیوست کنید.'
        return _jsonify({'success': False, 'error': message}), 400
    try:
        data = upload.read()
        text = decode_qr_code(data)
        if not text:
            return _jsonify({'success': False, 'error': 'کد QR شناسایی نشد.'}), 422
        try: db.save_activity(0, 'qr-decode', source='api', text=text[:2000])
        except: pass
        return _jsonify({'success': True, 'text': text})
    except Exception as e:
        return _jsonify({'success': False, 'error': str(e)[:300]}), 500

# ==========================================
# ADMIN PANEL (/admin)
# ==========================================
import hmac as _hmac_mod
import hashlib as _hashlib_mod

ADMIN_HTML = None
ADMIN_CACHE_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'admin_cache')
_TELEGRAM_FETCH_SEM = threading.Semaphore(4)

def _admin_ensure_cache_dir():
    try: os.makedirs(ADMIN_CACHE_DIR, exist_ok=True)
    except: pass

def _admin_verify_password(password):
    try:
        salt = bytes.fromhex(ADMIN_PASSWORD_SALT)
        h = _hashlib_mod.pbkdf2_hmac('sha256', (password or '').encode('utf-8'), salt, 200000).hex()
        return _hmac_mod.compare_digest(h, ADMIN_PASSWORD_HASH)
    except Exception:
        return False

def _admin_login_ok():
    return bool(_flask_session.get('admin_logged_in'))

def _admin_require(f):
    @functools.wraps(f)
    def wrapper(*args, **kwargs):
        if not _admin_login_ok():
            if _flask_request.path.startswith('/admin/api/'):
                return _jsonify({'success': False, 'error': 'نیاز به ورود دارید.'}), 401
            return _flask_redirect('/admin/login')
        return f(*args, **kwargs)
    return wrapper

def _load_admin_html():
    global ADMIN_HTML
    if ADMIN_HTML is None:
        path = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'admin.html')
        try:
            with open(path, 'r', encoding='utf-8') as fh:
                ADMIN_HTML = fh.read()
        except Exception as e:
            logger.error(f"admin.html not found: {e}")
            ADMIN_HTML = '<h1>admin.html not found</h1>'
    return ADMIN_HTML

def _render_admin_page():
    return _flask_response(_load_admin_html(), mimetype='text/html; charset=utf-8')

@app.route('/admin/login', methods=['GET', 'POST'])
def admin_login():
    if _admin_login_ok():
        return _flask_redirect('/admin')
    if _flask_request.method == 'POST':
        username = _flask_request.form.get('username', '')
        password = _flask_request.form.get('password', '')
        if username == ADMIN_USERNAME and _admin_verify_password(password):
            _flask_session.permanent = True
            _flask_session['admin_logged_in'] = True
            return _flask_redirect('/admin')
        return _flask_response('<h2 style="font-family:Inter,sans-serif">نام کاربری یا گذرواژه نادرست است. <a href="/admin/login">دوباره تلاش کنید</a></h2>', 401)
    return _flask_response('''
    <html lang="fa" dir="rtl"><head><meta charset="utf-8"><title>ورود · پنل مدیریت</title>
    <style>
      body{font-family:Tahoma,Arial,system-ui,sans-serif;direction:rtl;text-align:right;background:#fff;color:#212121;display:flex;align-items:center;justify-content:center;height:100vh;margin:0}
      .box{width:320px;border:1px solid #e0e0e0;padding:32px;border-radius:0}
      h1{font-size:20px;font-weight:600;margin:0 0 4px}
      p{color:#6b6b6b;font-size:13px;margin:0 0 20px}
      input{width:100%;box-sizing:border-box;padding:12px 14px;border:1px solid #e0e0e0;border-radius:0;font-size:14px;margin-bottom:12px;background:#f5f5f5}
      button{width:100%;padding:12px;background:#574cd5;color:#fff;border:none;border-radius:50px;font-size:14px;font-weight:600;cursor:pointer}
      button:hover{background:#4639c4}
      .err{color:#c62828;font-size:13px;margin-bottom:12px}
    </style></head><body>
    <form method="post" class="box">
      <h1>پنل مدیریت dreamDownloader</h1>
      <p>برای مدیریت سامانه وارد شوید.</p>
      <input type="text" name="username" placeholder="نام کاربری" autocomplete="username" required>
      <input type="password" name="password" placeholder="گذرواژه" autocomplete="current-password" required>
      <button type="submit">ورود</button>
    </form>
    </body></html>''', mimetype='text/html; charset=utf-8')

@app.route('/admin/logout', methods=['POST', 'GET'])
def admin_logout():
    _flask_session.pop('admin_logged_in', None)
    return _flask_redirect('/admin/login')

@app.route('/admin')
@_admin_require
def admin_index():
    return _render_admin_page()

@app.route('/admin/api/stats')
@_admin_require
def admin_api_stats():
    stats = db.admin_stats()
    recent = db.admin_all_downloads(limit=12, offset=0)
    return _jsonify({'success': True, 'stats': stats, 'recent': recent})

@app.route('/admin/api/users')
@_admin_require
def admin_api_users():
    users = db.admin_all_users()
    return _jsonify({'success': True, 'users': users})

@app.route('/admin/api/users/<int:tg_id>')
@_admin_require
def admin_api_user(tg_id):
    user = db.admin_user(tg_id)
    if not user:
        return _jsonify({'success': False, 'error': 'کاربر پیدا نشد.'}), 404
    downloads = db.admin_user_downloads(tg_id)
    return _jsonify({'success': True, 'user': user, 'downloads': downloads})

@app.route('/admin/api/downloads')
@_admin_require
def admin_api_downloads():
    platform = _flask_request.args.get('platform')
    tg_id = _flask_request.args.get('user')
    limit = min(int(_flask_request.args.get('limit', 100)), 500)
    offset = int(_flask_request.args.get('offset', 0))
    tg_id = int(tg_id) if tg_id else None
    downloads = db.admin_all_downloads(limit=limit, offset=offset, platform=platform, tg_id=tg_id)
    return _jsonify({'success': True, 'downloads': downloads})

@app.route('/admin/api/downloads/<int:cache_id>')
@_admin_require
def admin_api_download(cache_id):
    row = db.get_file_by_id(cache_id)
    if not row:
        return _jsonify({'success': False, 'error': 'موردی پیدا نشد.'}), 404
    file_ids, media_type = row
    return _jsonify({'success': True, 'cache_id': cache_id, 'media_type': media_type, 'count': len(file_ids)})

@app.route('/admin/api/transcriptions')
@_admin_require
def admin_api_transcriptions():
    tg_id = _flask_request.args.get('user')
    limit = min(int(_flask_request.args.get('limit', 100)), 500)
    offset = int(_flask_request.args.get('offset', 0))
    tg_id = int(tg_id) if tg_id else None
    rows = db.admin_transcriptions(limit=limit, offset=offset, tg_id=tg_id)
    total = db.admin_transcription_count()
    return _jsonify({'success': True, 'transcriptions': rows, 'total': total})

@app.route('/admin/api/users/<int:tg_id>/transcriptions')
@_admin_require
def admin_api_user_transcriptions(tg_id):
    rows = db.admin_transcriptions(limit=500, offset=0, tg_id=tg_id)
    return _jsonify({'success': True, 'transcriptions': rows})

@app.route('/admin/api/stt', methods=['GET'])
@_admin_require
def admin_api_stt_get():
    enabled = _stt_api_enabled()
    return _jsonify({
        'success': True,
        'enabled': enabled,
        'provider': ('dreamASR (auto)' if enabled else 'SpeechRecognition (Google)'),
        'url': DREAM_ASR_URL,
        'model': DREAM_ASR_MODEL,
        'language': DREAM_ASR_LANGUAGE,
    })

@app.route('/admin/api/stt', methods=['POST'])
@_admin_require
def admin_api_stt_post():
    try:
        data = _flask_request.get_json(force=True, silent=True) or {}
        _set_stt_api_enabled(bool(data.get('enabled')))
        logger.info(f"[admin] STT переключён на {'dreamASR API' if data.get('enabled') else 'локальную библиотеку (Google)'}")
        return _jsonify({'success': True, 'enabled': _stt_api_enabled()})
    except Exception as e:
        return _jsonify({'success': False, 'error': str(e)[:200]}), 500

@app.route('/admin/api/activities')
@_admin_require
def admin_api_activities():
    kind = _flask_request.args.get('kind')
    tg_id = _flask_request.args.get('user')
    today = _flask_request.args.get('today') == '1'
    limit = min(int(_flask_request.args.get('limit', 100)), 500)
    offset = int(_flask_request.args.get('offset', 0))
    tg_id = int(tg_id) if tg_id else None
    rows = db.admin_activities(kind=kind, tg_id=tg_id, limit=limit, offset=offset, today=today)
    total = db.admin_activity_count(kind=kind, tg_id=tg_id, today=today)
    return _jsonify({'success': True, 'activities': rows, 'total': total})

@app.route('/admin/api/activities/<int:act_id>')
@_admin_require
def admin_api_activity(act_id):
    rows = db.admin_activities(limit=500, offset=0)
    row = next((r for r in rows if r['id'] == act_id), None)
    if not row:
        return _jsonify({'success': False, 'error': 'موردی پیدا نشد.'}), 404
    return _jsonify({'success': True, 'activity': row})

@app.route('/admin/activity/<int:act_id>')
@_admin_require
def admin_activity_file(act_id):
    rows = db.admin_activities(limit=500, offset=0)
    row = next((r for r in rows if r['id'] == act_id), None)
    if not row or not row.get('file_id'):
        return _jsonify({'success': False, 'error': 'فایل در دسترس نیست.'}), 404
    return _admin_stream_telegram(row['file_id'], f'activity_{act_id}', as_attachment=False)

@app.route('/admin/voice/<int:trid>')
@_admin_require
def admin_voice(trid):
    row = db.admin_transcription_by_id(trid)
    if not row or not row.get('file_id'):
        return _jsonify({'success': False, 'error': 'فایل صوتی در دسترس نیست.'}), 404
    return _admin_stream_telegram(row['file_id'], f'voice_{trid}', as_attachment=False)

@app.route('/admin/avatar/<int:tg_id>')
@_admin_require
def admin_avatar(tg_id):
    _admin_ensure_cache_dir()
    sub = os.path.join(ADMIN_CACHE_DIR, 'avatars')
    try: os.makedirs(sub, exist_ok=True)
    except: pass
    path = os.path.join(sub, f'{tg_id}.jpg')
    if not os.path.exists(path):
        try:
            async def _fetch():
                ab = Bot(token=BOT_TOKEN, session=session)
                try:
                    photos = await ab.get_user_profile_photos(tg_id, limit=1)
                    if photos and photos.photos:
                        fid = photos.photos[0][-1].file_id
                        f = await ab.get_file(fid)
                        await ab.download_file(f.file_path, path)
                        return True
                except Exception as e:
                    logger.warning("avatar fetch failed (%s)", type(e).__name__)
                finally:
                    try: await ab.session.close()
                    except: pass
                return False
            ok = asyncio.run(_fetch())
            if not ok or not os.path.exists(path):
                return _flask_response(_admin_svg_avatar(tg_id), mimetype='image/svg+xml')
        except Exception as e:
            logger.warning("avatar error (%s)", type(e).__name__)
            return _flask_response(_admin_svg_avatar(tg_id), mimetype='image/svg+xml')
    return _flask_response(open(path, 'rb').read(), mimetype='image/jpeg')

def _admin_svg_avatar(tg_id):
    palette = ['#574cd5', '#0d9488', '#e85d75', '#f59e0b', '#3b82f6', '#8b5cf6']
    color = palette[tg_id % len(palette)]
    letter = chr(65 + (tg_id % 26))
    return f'<svg xmlns="http://www.w3.org/2000/svg" width="96" height="96"><rect width="96" height="96" fill="{color}"/><text x="48" y="62" font-family="Inter,Arial" font-size="40" fill="#fff" text-anchor="middle">{letter}</text></svg>'

def _admin_media_paths(cache_id):
    _admin_ensure_cache_dir()
    sub = os.path.join(ADMIN_CACHE_DIR, 'media')
    try: os.makedirs(sub, exist_ok=True)
    except: pass
    return sub

async def _admin_async_download_telegram(file_id, dest_path):
    ab = Bot(token=BOT_TOKEN, session=session)
    try:
        with _TELEGRAM_FETCH_SEM:
            f = await ab.get_file(file_id)
            if not f.file_path:
                return None
            ext = os.path.splitext(f.file_path or '')[-1]
            await ab.download_file(f.file_path, dest_path)
        return ext
    except Exception as e:
        logger.warning(f"telegram fetch failed ({type(e).__name__})")
        return None
    finally:
        try: await ab.session.close()
        except: pass

@app.route('/admin/thumb/<int:cache_id>')
@_admin_require
def admin_thumb(cache_id):
    row = db.get_file_by_id(cache_id)
    if not row:
        return _jsonify({'success': False, 'error': 'موردی پیدا نشد.'}), 404
    file_ids, media_type = row
    index = int(_flask_request.args.get('index', 0))
    if index >= len(file_ids):
        index = 0
    sub = _admin_media_paths(cache_id)
    if media_type == 'audio':
        return _flask_response(_admin_thumb_placeholder('صوت'), mimetype='image/svg+xml')
    if media_type in ('photo', 'carousel') or (isinstance(media_type, str) and media_type.startswith('carousel:')):
        thumb = os.path.join(sub, f'thumb_{cache_id}_{index}.jpg')
        if not os.path.exists(thumb):
            ext = _admin_fetch_telegram_to(file_ids[index], thumb, allow_image=True)
            if not ext:
                return _jsonify({'success': False, 'error': 'دریافت فایل انجام نشد.'}), 502
        return _flask_response(open(thumb, 'rb').read(), mimetype='image/jpeg')
    # video -> prefer local cached file, else extract frame via ffmpeg
    sub = _admin_media_paths(cache_id)
    thumb = os.path.join(sub, f'thumb_{cache_id}_{index}.jpg')
    if os.path.exists(thumb):
        return _flask_response(open(thumb, 'rb').read(), mimetype='image/jpeg')
    local = db.get_downloaded_file_by_cache_id(cache_id)
    if local and os.path.exists(local['file_path']):
        _admin_extract_thumb(local['file_path'], thumb)
        if os.path.exists(thumb):
            return _flask_response(open(thumb, 'rb').read(), mimetype='image/jpeg')
    # Без локального файла НЕ качаем целый mp4 из Telegram (nginx 502 на больших файлах).
    # Возвращаем SVG-заглушку с play-иконкой — медиа откроется по клику в лайтбоксе.
    return _flask_response(_admin_thumb_placeholder_video(), mimetype='image/svg+xml')
    return _flask_response(open(thumb, 'rb').read(), mimetype='image/jpeg')

@app.route('/admin/media/<int:cache_id>')
@_admin_require
def admin_media(cache_id):
    row = db.get_file_by_id(cache_id)
    if not row:
        return _jsonify({'success': False, 'error': 'موردی پیدا نشد.'}), 404
    file_ids, media_type = row
    index = int(_flask_request.args.get('index', 0))
    if index >= len(file_ids):
        index = 0
    open_inline = _flask_request.args.get('open', '0') == '1'
    local = db.get_downloaded_file_by_cache_id(cache_id)
    if local and os.path.exists(local['file_path']):
        return _send_file(local['file_path'], mimetype=_admin_mimetype(local['file_type'] or ''), as_attachment=not open_inline)
    # Стримим напрямую из Telegram (без записи на диск)
    return _admin_stream_telegram(file_ids[index], f'{cache_id}_{index}', as_attachment=not open_inline)

def _admin_fetch_telegram_to(file_id, dest_path, allow_image=False):
    try:
        ext = asyncio.run(_admin_async_download_telegram(file_id, dest_path))
        if not ext:
            return None
        if not allow_image and ext.lower() not in ('.mp4', '.mov', '.webm', '.mkv', '.avi', '.m4v', '.m4a', '.mp3', '.ogg', '.oga', '.opus', '.wav', '.flac', '.aac'):
            try: os.remove(dest_path)
            except: pass
            return None
        return ext
    except Exception as e:
        logger.warning(f"_admin_fetch_telegram_to failed ({type(e).__name__})")
        return None

def _admin_telegram_file_url(file_id):
    """Возвращает (url, file_path) для file_id или (None, None)."""
    try:
        with _TELEGRAM_FETCH_SEM:
            r = requests.get(f"https://api.telegram.org/bot{BOT_TOKEN}/getFile",
                             params={'file_id': file_id}, timeout=20)
            j = r.json()
            if not j.get('ok'):
                logger.warning("getFile failed")
                return None, None
            fp = (j.get('result') or {}).get('file_path')
            if not fp:
                return None, None
            return f"https://api.telegram.org/file/bot{BOT_TOKEN}/{fp}", fp
    except Exception as e:
        logger.warning(f"_admin_telegram_file_url failed ({type(e).__name__})")
        return None, None

def _admin_mimetype_from_magic(data):
    try:
        if data[:4] == b'\x1a\x45\xdf\xa3': return 'video/webm'
        if data[4:8] == b'ftyp': return 'video/mp4'
        if data[:3] == b'ID3': return 'audio/mpeg'
        if data[:4] == b'fLaC': return 'audio/flac'
        if data[:4] == b'OggS':
            if b'Opus' in data or b'\x4f\x70\x75\x73' in data: return 'audio/ogg'
            return 'audio/ogg'
        if data[:4] == b'RIFF' and data[8:12] == b'WAVE': return 'audio/wav'
        if data[:3] == b'\xff\xfb' or data[:2] == b'\xff\xfb': return 'audio/mpeg'
        if data[:3] == b'\xff\xf3': return 'audio/mpeg'
        if data[:2] == b'\xff\xfa': return 'audio/mpeg'
        if data[:3] == b'\xff\xd8': return 'image/jpeg'
        if data[:4] == b'\x89PNG': return 'image/png'
    except Exception:
        pass
    return 'application/octet-stream'

def _admin_stream_telegram(file_id, download_name, as_attachment):
    """Стримит файл из Telegram напрямую в ответ (без записи на диск), с поддержкой Range."""
    url, fp = _admin_telegram_file_url(file_id)
    if not url:
        return _jsonify({'success': False, 'error': 'دریافت فایل از تلگرام انجام نشد.'}), 502
    headers = {}
    rng = _flask_request.headers.get('Range')
    if rng:
        headers['Range'] = rng
    try:
        req = requests.get(url, headers=headers, stream=True, timeout=30)
    except Exception as e:
        logger.warning(f"stream failed ({type(e).__name__})")
        return _jsonify({'success': False, 'error': 'دریافت فایل از تلگرام انجام نشد.'}), 502
    if req.status_code not in (200, 206):
        return _jsonify({'success': False, 'error': 'هنگام دریافت فایل از تلگرام خطایی رخ داد.'}), 502
    # mime: сначала по расширению file_path, затем по магическим байтам
    mime = _admin_mimetype(os.path.splitext(fp or '')[-1])
    if mime == 'application/octet-stream':
        try:
            first = next(req.iter_content(chunk_size=16)) or b''
        except StopIteration:
            first = b''
        mime = _admin_mimetype_from_magic(first)
        def gen_with_first(first_chunk):
            if first_chunk:
                yield first_chunk
            for chunk in req.iter_content(chunk_size=65536):
                if chunk:
                    yield chunk
        resp = _flask_response(gen_with_first(first), mimetype=mime)
    else:
        resp = _flask_response(req.iter_content(chunk_size=65536), mimetype=mime)
    resp.status_code = req.status_code
    resp.headers['Accept-Ranges'] = 'bytes'
    if req.status_code == 206:
        cr = req.headers.get('Content-Range')
        if cr:
            resp.headers['Content-Range'] = cr
    cl = req.headers.get('Content-Length')
    if cl:
        resp.headers['Content-Length'] = cl
    resp.headers['Content-Disposition'] = ('inline' if not as_attachment else 'attachment') + f'; filename="{download_name}"'
    return resp

def _admin_extract_thumb(video_path, thumb_path):
    try:
        import subprocess as _sp
        r = _sp.run(['ffmpeg', '-y', '-i', video_path, '-ss', '1', '-vframes', '1', '-q:v', '3', thumb_path],
                    capture_output=True, timeout=40)
        return r.returncode == 0 and os.path.exists(thumb_path)
    except Exception:
        return False

def _admin_thumb_placeholder(label='ویدیو'):
    return f'<svg xmlns="http://www.w3.org/2000/svg" width="200" height="112"><rect width="200" height="112" fill="#efebe9"/><text x="100" y="60" font-family="Inter,Arial" font-size="15" fill="#8a837f" text-anchor="middle">{label}</text></svg>'

def _admin_thumb_placeholder_video():
    return ('<svg xmlns="http://www.w3.org/2000/svg" width="200" height="112">'
            '<rect width="200" height="112" fill="#efebe9"/>'
            '<path d="M86 40 L124 56 L86 72 Z" fill="#8a837f"/>'
            '</svg>')

def _admin_mimetype(ext):
    ext = (ext or '').lower()
    return {
        '.mp4': 'video/mp4', '.mov': 'video/quicktime', '.webm': 'video/webm',
        '.mkv': 'video/x-matroska', '.avi': 'video/x-msvideo', '.m4v': 'video/mp4',
        '.m4a': 'audio/mp4', '.mp3': 'audio/mpeg', '.ogg': 'audio/ogg', '.oga': 'audio/ogg',
        '.opus': 'audio/opus', '.wav': 'audio/wav', '.flac': 'audio/flac',
        '.aac': 'audio/aac', '.jpg': 'image/jpeg', '.jpeg': 'image/jpeg',
        '.png': 'image/png', '.webp': 'image/webp', '.gif': 'image/gif',
        '.zip': 'application/zip', '.pdf': 'application/pdf'
    }.get(ext, 'application/octet-stream')

def _run_api_cleanup_loop():
    while True:
        time.sleep(600)
        try: _cleanup_api_tasks()
        except: pass

def _cleanup_stale_api_dirs(max_age_hours=24):
    """Удаляет осиротевшие папки задач API из прошлых запусков (мусор на диске)."""
    api_root = "api_files"
    if not os.path.isdir(api_root):
        return
    now = time.time()
    for name in os.listdir(api_root):
        p = os.path.join(api_root, name)
        if not name.startswith("api_") or not os.path.isdir(p):
            continue
        try:
            if now - os.path.getmtime(p) > max_age_hours * 3600:
                if _safe_remove_directory(p):
                    logger.info(f"Stale api_files task removed: {name}")
        except Exception:
            pass

# ==========================================
# BOT & UTILS
# ==========================================
URL_PATTERN = r'(https?://\S+|(?:instagram\.com|tiktok\.com|vt\.tiktok\.com|youtube\.com|youtu\.be|soundcloud\.com)/\S+)'
SUPPORTED_PLATFORMS =['instagram.com', 'tiktok.com', 'vt.tiktok.com', 'youtube.com', 'youtu.be', 'soundcloud.com']

def is_supported_url(url: str) -> bool:
    if not isinstance(url, str):
        return False
    candidate = url.strip()
    if not candidate or any(ord(char) < 32 or char.isspace() for char in candidate) or "\\" in candidate:
        return False
    if candidate.startswith("//"):
        return False
    if "://" not in candidate:
        candidate = "https://" + candidate
    try:
        parsed = urlsplit(candidate)
        scheme = parsed.scheme.lower()
        if scheme not in ("http", "https") or not parsed.netloc or not parsed.hostname:
            return False
        if "@" in parsed.netloc or parsed.username is not None or parsed.password is not None:
            return False
        port = parsed.port
        if port is not None and port != (80 if scheme == "http" else 443):
            return False
        raw_host = parsed.hostname.lower()
        if raw_host.endswith(".."):
            return False
        raw_host = raw_host[:-1] if raw_host.endswith(".") else raw_host
        if not raw_host or "%" in raw_host:
            return False
        try:
            ipaddress.ip_address(raw_host)
            return False
        except ValueError:
            pass
        host = raw_host.encode("idna").decode("ascii").lower().rstrip(".")
        labels = host.split(".")
        if any(
            not label
            or len(label) > 63
            or label.startswith("-")
            or label.endswith("-")
            or not all(char.isalnum() or char == "-" for char in label)
            for label in labels
        ):
            return False
        return any(host == domain or host.endswith("." + domain) for domain in SUPPORTED_PLATFORMS)
    except (ValueError, UnicodeError):
        return False


def redact_url(url: str) -> str:
    """Return a log-safe URL with userinfo and query parameters removed."""
    try:
        candidate = (url or "").strip()
        if "://" not in candidate:
            candidate = "https://" + candidate
        parsed = urlsplit(candidate)
        host = parsed.hostname or "invalid-host"
        if ":" in host:
            host = f"[{host}]"
        if parsed.port is not None:
            host = f"{host}:{parsed.port}"
        return urlunsplit((parsed.scheme, host, parsed.path, "", ""))
    except Exception:
        return "[invalid URL]"

def normalize_url(url: str) -> str:
    if not url: return url
    url = url.strip()
    if not url.startswith(('http://', 'https://')): url = 'https://' + url
    try:
        parsed = urlparse(url)
        if 'instagram.com' in parsed.netloc or 'facebook.com' in parsed.netloc:
            query = parse_qs(parsed.query)
            filtered_query = {'img_index': query['img_index']} if 'img_index' in query else {}
            return urlunparse((parsed.scheme, parsed.netloc, parsed.path.rstrip('/'), parsed.params, urlencode(filtered_query, doseq=True), ''))
        elif 'tiktok.com' in parsed.netloc or 'soundcloud.com' in parsed.netloc:
            return urlunparse((parsed.scheme, parsed.netloc, parsed.path.rstrip('/'), parsed.params, '', ''))
        elif 'youtube.com' in parsed.netloc or 'youtu.be' in parsed.netloc:
            query = parse_qs(parsed.query)
            filtered_query = {k: v for k, v in query.items() if k in ['v', 't']}
            return urlunparse((parsed.scheme, parsed.netloc, parsed.path.rstrip('/'), parsed.params, urlencode(filtered_query, doseq=True), ''))
    except Exception as e:
        logger.error(f"Error normalizing URL {redact_url(url)}: {type(e).__name__}")
    return url.rstrip()

# ==========================================
# РАСПОЗНАВАНИЕ РЕЧИ: dreamASR API или локальная библиотека
# Тумблер хранится в bot_settings (ключ stt_dreamasr), переключается из админки.
# ==========================================
_stt_api_enabled_cache = None

def _stt_api_enabled():
    global _stt_api_enabled_cache
    if _stt_api_enabled_cache is None:
        try:
            # По умолчанию включено (dreamASR)
            _stt_api_enabled_cache = db.get_setting('stt_dreamasr', '1') != '0'
        except Exception as e:
            logger.warning(f"[transcribe] не удалось прочитать настройку STT ({e}), работает dreamASR по умолчанию")
            _stt_api_enabled_cache = True
    return _stt_api_enabled_cache

def _set_stt_api_enabled(flag):
    global _stt_api_enabled_cache
    db.set_setting('stt_dreamasr', '1' if flag else '0')
    _stt_api_enabled_cache = bool(flag)

def transcribe_via_dreamasr(audio_path):
    upload_path = audio_path
    compressed_tmp = None
    try:
        if not os.path.exists(audio_path) or os.path.getsize(audio_path) == 0: return ""
        size = os.path.getsize(audio_path)
        if size > DREAM_ASR_MAX_UPLOAD:
            # Файл больше лимита dreamASR (25МБ) — сжимаем только аудиодорожку
            # в opus 32к моно: для распознавания этого более чем достаточно,
            # а 3-часовое видео занимает считанные мегабайты.
            compressed_tmp = audio_path + '.asr.ogg'
            subprocess.run(
                ['ffmpeg', '-y', '-i', audio_path, '-vn', '-c:a', 'libopus',
                 '-b:a', '32k', '-ac', '1', '-ar', '16000', compressed_tmp],
                check=True, capture_output=True, timeout=600,
            )
            if not os.path.exists(compressed_tmp) or os.path.getsize(compressed_tmp) == 0:
                logger.warning(f"[transcribe] dreamASR: не удалось сжать файл {size} байт")
                return ""
            logger.info(f"[transcribe] dreamASR: сжал {size} байт -> {os.path.getsize(compressed_tmp)} байт")
            upload_path = compressed_tmp
        ext = os.path.splitext(upload_path)[1].lower()
        started = time.time()
        # dreamASR определяет формат по имени/MIME: кириллица в имени и
        # авто-MIME от requests (audio/x-wav) дают 415 UNSUPPORTED_FORMAT,
        # поэтому шлём безопасное ASCII-имя и явный MIME.
        _DREAM_ASR_MIME = {
            '.wav': 'audio/wav', '.mp3': 'audio/mpeg', '.oga': 'audio/ogg',
            '.ogg': 'audio/ogg', '.opus': 'audio/ogg', '.m4a': 'audio/mp4',
            '.flac': 'audio/flac', '.webm': 'audio/webm',
            '.mp4': 'video/mp4', '.mkv': 'video/x-matroska', '.mov': 'video/quicktime',
        }
        upload_name = 'audio' + (ext if ext else '.bin')
        upload_mime = _DREAM_ASR_MIME.get(ext, 'application/octet-stream')
        try:
            with open(upload_path, 'rb') as fh:
                response = requests.post(
                    DREAM_ASR_URL,
                    headers={"Authorization": f"Bearer {DREAM_ASR_TOKEN}"},
                    files={"file": (upload_name, fh, upload_mime)},
                    data={"model": DREAM_ASR_MODEL, "language": DREAM_ASR_LANGUAGE},
                    timeout=(5, 115),
                )
            if response.status_code != 200:
                logger.warning(f"[transcribe] dreamASR http {response.status_code}: {response.text[:200]}")
                return ""
            payload = response.json()
            text = (payload.get('text') or '').strip()
            logger.info(f"[transcribe] dreamASR ok за {time.time() - started:.1f}с: provider={payload.get('provider')} model={payload.get('model')} символов={len(text)}")
            return text
        finally:
            if compressed_tmp and os.path.exists(compressed_tmp):
                try: os.remove(compressed_tmp)
                except: pass
    except Exception as e:
        logger.warning(f"[transcribe] dreamASR failed: {type(e).__name__}: {e}")
        if compressed_tmp and os.path.exists(compressed_tmp):
            try: os.remove(compressed_tmp)
            except: pass
        return ""

_recognizer = None
def get_recognizer():
    global _recognizer
    if _recognizer is None:
        import speech_recognition as sr
        _recognizer = sr.Recognizer()
        _recognizer.energy_threshold = 200
        _recognizer.dynamic_energy_threshold = True
        _recognizer.dynamic_energy_adjustment_damping = 0.1
        _recognizer.dynamic_energy_ratio = 1.2
        _recognizer.non_speaking_duration = 0.2
        _recognizer.pause_threshold = 0.5
        _recognizer.operation_timeout = 10
    return _recognizer

def transcribe_single_segment(audio_path):
    import speech_recognition as sr
    try:
        if not os.path.exists(audio_path) or os.path.getsize(audio_path) == 0: return ""
        recognizer = get_recognizer()
        with sr.AudioFile(audio_path) as source:
            try: recognizer.adjust_for_ambient_noise(source, duration=0.5)
            except: pass
            audio_data = recognizer.record(source)
            try:
                text = ""
                for attempt in range(3):
                    try:
                        text = recognizer.recognize_google(audio_data, language='ru-RU', show_all=False) or ""
                        break
                    except sr.RequestError:
                        if attempt < 2:
                            time.sleep(1.5 * (attempt + 1))
                            continue
                        raise
                return text
            except Exception as e:
                logger.warning(f"[transcribe] segment recognition failed: {type(e).__name__}: {e}")
                return ""
    except Exception as e:
        logger.warning(f"[transcribe] segment processing failed: {type(e).__name__}: {e}")
        return ""

def transcribe_audio_segments(audio_path, max_segment_duration=30):
    # Тумблер из админки: dreamASR API или локальная библиотека (SpeechRecognition + Google)
    if _stt_api_enabled():
        return transcribe_via_dreamasr(audio_path)
    try:
        from pydub import AudioSegment
        audio = AudioSegment.from_wav(audio_path)
        if len(audio) / 1000.0 <= max_segment_duration: return transcribe_single_segment(audio_path)
        segments, segment_length =[], max_segment_duration * 1000
        for i in range(0, len(audio), segment_length):
            segment_path = audio_path.replace('.wav', f'_segment_{i//segment_length}.wav')
            audio[i:i + segment_length].export(segment_path, format="wav")
            segments.append(segment_path)
        transcribed_texts =[]
        for segment_path in segments:
            text = transcribe_single_segment(segment_path)
            if text: transcribed_texts.append(text.strip())
            if os.path.exists(segment_path): os.remove(segment_path)
        return ' '.join(transcribed_texts) if transcribed_texts else ""
    except Exception as e:
        logger.warning(f"[transcribe] audio segments failed: {type(e).__name__}: {e}")
        return ""
    except: return ""

async def _call_llm(system_prompt: str, text: str, temperature: float) -> str:
    """Вызов в наш dreamAI-шлюз. Пробует модели из DREAMAI_MODELS по очереди
    до первого успешного ответа — зависания и сбои одной модели не ломают результат."""
    headers = {"Content-Type": "application/json", "Authorization": f"Bearer {DREAMAI_API_KEY}"}
    last_err = ""
    for model in DREAMAI_MODELS:
        data = {
            "model": model,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": text}
            ],
            "temperature": temperature,
            "top_p": 0.95,
            "max_tokens": 8192,
            "stream": False
        }
        for attempt in range(2):
            try:
                async with aiohttp.ClientSession() as session:
                    async with session.post(DREAMAI_API_URL, headers=headers, json=data, timeout=aiohttp.ClientTimeout(total=90)) as response:
                        if response.status == 200:
                            response_data = await response.json()
                            bot_response = ""
                            choices = response_data.get('choices') or []
                            if choices:
                                bot_response = (choices[0].get('message') or {}).get('content') or ''
                            bot_response = re.sub(r'<think>.*?</think>', '', bot_response, flags=re.DOTALL)
                            bot_response = re.sub(r'<[^>]+>', '', bot_response).strip()
                            if len(bot_response) >= 10:
                                return bot_response
                            last_err = f"{model}: пустой ответ"
                            break
                        last_err = f"{model}: HTTP {response.status}: {(await response.text())[:150]}"
                        # 429/5xx — короткая пауза и повтор, прочее — сразу следующая модель
                        if response.status in (429, 502, 503, 504):
                            await asyncio.sleep(1 + attempt)
                            continue
                        break
            except Exception as e:
                last_err = f"{model}: {type(e).__name__}: {str(e)[:120]}"
                await asyncio.sleep(1)
        logger.warning(f"[llm] {last_err} — пробую следующую модель")
    return f"❌ خطای هوش مصنوعی: {last_err}"

async def generate_summary(text: str) -> str:
    return await _call_llm(PROMPT, text, temperature=0.7)

async def generate_clean_text(text: str) -> str:
    return await _call_llm(CLEAN_PROMPT, text, temperature=0.2)

def generate_qr_code(text: str) -> io.BytesIO:
    import qrcode
    qr = qrcode.QRCode(version=1, error_correction=qrcode.constants.ERROR_CORRECT_L, box_size=10, border=4)
    qr.add_data(text)
    qr.make(fit=True)
    img_buffer = io.BytesIO()
    qr.make_image(fill_color="black", back_color="white").save(img_buffer, format='PNG')
    img_buffer.seek(0)
    return img_buffer

def decode_qr_code(image_data: bytes) -> str:
    # pyzbar — самый надёжный для чистых QR; cv2 — запасной вариант
    try:
        from PIL import Image
        from pyzbar.pyzbar import decode as zbar_decode
        import io as _io
        results = zbar_decode(Image.open(_io.BytesIO(image_data)))
        if results:
            return results[0].data.decode('utf-8', errors='replace')
    except Exception:
        pass
    try:
        import cv2, numpy as np
        img = cv2.imdecode(np.frombuffer(image_data, np.uint8), cv2.IMREAD_COLOR)
        if img is not None:
            data, _, _ = cv2.QRCodeDetector().detectAndDecode(img)
            return data if data else None
    except: return None

# ==========================================
# БОТ ОРГАНИЗАЦИЯ И ХЭНДЛЕРЫ
# ==========================================
_db = None
def get_db():
    global _db
    if _db is None: _db = Database()
    return _db

class DatabaseProxy:
    def __getattr__(self, name): return getattr(get_db(), name)
db = DatabaseProxy()

_downloader = None
def get_downloader():
    global _downloader
    if _downloader is None: _downloader = Downloader()
    return _downloader

def _create_telegram_session(api_base_url="", proxy=""):
    """Build the Bot API session, using Aiogram's official API by default."""
    options = {}
    custom_api_base = (api_base_url or "").strip()
    if custom_api_base:
        if "\\" in custom_api_base or any(ord(char) <= 32 or ord(char) == 127 for char in custom_api_base):
            raise ValueError("BOT_API_BASE_URL must be a valid HTTP(S) URL")
        try:
            parsed = urlsplit(custom_api_base)
        except ValueError as exc:
            raise ValueError("BOT_API_BASE_URL must be a valid HTTP(S) URL") from exc
        try:
            port = parsed.port
        except ValueError as exc:
            raise ValueError("BOT_API_BASE_URL must be a valid HTTP(S) URL") from exc
        if (
            parsed.scheme.lower() not in {"http", "https"}
            or not parsed.hostname
            or parsed.username is not None
            or parsed.password is not None
            or parsed.query
            or parsed.fragment
            or (port is not None and not 1 <= port <= 65535)
        ):
            raise ValueError("BOT_API_BASE_URL must be a valid HTTP(S) URL")
        options["api"] = TelegramAPIServer.from_base(custom_api_base, is_local=True)

    configured_proxy = (proxy or "").strip()
    if configured_proxy:
        options["proxy"] = configured_proxy

    telegram_session = AiohttpSession(**options)
    telegram_session.timeout = 1800
    return telegram_session


session = _create_telegram_session(BOT_API_BASE_URL, BOT_PROXY)
bot = Bot(token=BOT_TOKEN, session=session)
dp = Dispatcher()

_main_loop = None
def set_main_loop(loop): global _main_loop; _main_loop = loop
def get_main_loop(): global _main_loop; return _main_loop or asyncio.get_running_loop()

BATCH_TIMEOUT, BATCH_MAX_SIZE = 0.5, 50
user_message_batches, batch_timers, batch_lock, user_last_message_time = {}, {}, threading.Lock(), {}

active_downloads = {}
_download_jobs = {}
_inline_download_tasks = set()
_background_tasks = set()
_cleanup_tasks = set()
_service_tasks = set()
_accepting_work = True
_shutdown_complete = False
_shutdown_lock = asyncio.Lock()
sent_links, MAX_SENT_LINKS = set(), 10000
_bot_username = None

def _track_background_task(task, kind="background"):
    _background_tasks.add(task)
    if kind == "cleanup":
        _cleanup_tasks.add(task)
    elif kind == "service":
        _service_tasks.add(task)

    def finished(completed):
        _background_tasks.discard(completed)
        _cleanup_tasks.discard(completed)
        _service_tasks.discard(completed)
        if completed.cancelled():
            return
        try:
            error = completed.exception()
        except asyncio.CancelledError:
            return
        if error is not None:
            logger.warning("Background task finished with error (%s)", type(error).__name__)

    task.add_done_callback(finished)
    return task

def _spawn_background_task(coro, *, kind="background", name=None):
    return _track_background_task(asyncio.create_task(coro, name=name), kind)

def _spawn_background_thread(func, *args, kind="cleanup", name=None):
    return _spawn_background_task(asyncio.to_thread(func, *args), kind=kind, name=name)

def _schedule_directory_cleanup(task_dir):
    if not task_dir:
        return None
    return _spawn_background_thread(get_downloader().cleanup, task_dir, kind="cleanup", name="download-directory-cleanup")

async def _await_background_thread(func, *args, kind="cleanup", name=None):
    task = _spawn_background_thread(func, *args, kind=kind, name=name)
    return await asyncio.shield(task)

async def _drain_active_work():
    while True:
        with _file_lifecycle_condition:
            file_work_active = bool(_active_file_operations)
        if not active_downloads and not _download_jobs and not _inline_download_tasks and not file_work_active and not _cleanup_tasks and not _background_tasks:
            return
        # Threads cannot be force-stopped. Continue draining rather than closing
        # Telegram/SQLite resources while a worker may still be using them.
        await asyncio.sleep(0.05)

async def _cleanup_periodically():
    while True:
        await asyncio.sleep(600)
        await _await_background_thread(_cleanup_api_tasks, kind="cleanup", name="api-task-cleanup")

def _cleanup_stale_download_directories(max_age_hours=24, downloads_root="downloads"):
    if not os.path.isdir(downloads_root):
        return 0
    owned = get_db().get_owned_task_dirs()
    owned = {_normalized_fs_path(path) for path in owned}
    owned_files = get_db().get_owned_file_paths()
    owned_files = {_normalized_fs_path(path) for path in owned_files}
    cutoff = time.time() - max_age_hours * 3600
    removed = 0
    for name in os.listdir(downloads_root):
        path = os.path.join(downloads_root, name)
        normalized = _normalized_fs_path(path)
        if normalized in owned or _path_is_in_use(path):
            continue
        try:
            if os.path.isdir(path) and os.path.getmtime(path) < cutoff and _safe_remove_directory(path):
                removed += 1
            elif os.path.isfile(path) and normalized not in owned_files and os.path.getmtime(path) < cutoff:
                if _safe_remove_file(path):
                    removed += 1
        except OSError:
            continue
    return removed

def cleanup_downloads_once(max_age_hours=24, downloads_root="downloads"):
    """Run one expiry-aware, ownership-aware cleanup pass."""
    expired = get_db().cleanup_expired_files()
    stale = 0
    with _file_lifecycle_condition:
        file_work_active = bool(_active_file_operations)
    if not active_downloads and not _download_jobs and not _inline_download_tasks and not file_work_active:
        stale = _cleanup_stale_download_directories(max_age_hours=max_age_hours, downloads_root=downloads_root)
    return expired, stale

async def graceful_shutdown():
    """Stop intake, cancel periodic services, and drain file/download work."""
    global _accepting_work, _shutdown_complete
    async with _shutdown_lock:
        if _shutdown_complete:
            return
        _accepting_work = False
        current = asyncio.current_task()
        services = [task for task in _service_tasks if task is not current and not task.done()]
        for task in services:
            task.cancel()
        if services:
            await asyncio.gather(*services, return_exceptions=True)
        await _drain_active_work()
        _shutdown_complete = True

async def get_bot_username():
    global _bot_username
    if _bot_username is None: _bot_username = (await bot.get_me()).username
    return _bot_username

def get_cache_id_for_url(url: str) -> int: return db.get_cache_id_by_url(url)

def get_convert_keyboard(cache_id: int = None, bot_username: str = None):
    if cache_id and bot_username:
        url = f"https://t.me/{bot_username}?start=file_{cache_id}"
        return InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="تبدیل", url=url)]])
    return InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="تبدیل", callback_data="convert_menu")]])


def _finish_active_download(key, future, result=(None, None)):
    """Resolve an orchestration result and remove only its own registry entry."""
    if not future.done():
        future.set_result(result)
    if active_downloads.get(key) is future:
        active_downloads.pop(key, None)


async def _wait_for_active_download(future, timeout=None):
    """Apply a caller timeout without cancelling the shared producer Future."""
    protected = asyncio.shield(future)
    if timeout is None:
        return await protected
    return await asyncio.wait_for(protected, timeout=timeout)


async def _run_download_job(url):
    """Own capacity and tracking until the synchronous worker actually exits."""
    async with download_semaphore:
        worker = asyncio.create_task(asyncio.to_thread(get_downloader().download, url))
        try:
            return await asyncio.shield(worker)
        except asyncio.CancelledError as cancellation:
            # Cancelling this wrapper cannot stop its executor thread. Keep this
            # task (and its semaphore slot) alive until that thread has finished.
            while not worker.done():
                try:
                    await asyncio.shield(worker)
                except asyncio.CancelledError:
                    continue
                except Exception:
                    break
            if worker.done():
                try:
                    worker.result()
                except Exception as error:
                    logger.warning("Cancelled download worker finished with error (%s)", type(error).__name__)
            raise cancellation


def _download_job_finished(key, task):
    """Drop completed worker tracking and consume detached worker exceptions."""
    if _download_jobs.get(key) is task:
        _download_jobs.pop(key, None)
    if task.cancelled():
        return
    try:
        error = task.exception()
    except asyncio.CancelledError:
        return
    if error is not None:
        logger.warning("Download worker finished with error (%s)", type(error).__name__)


def _get_or_start_download_job(key, url):
    task = _download_jobs.get(key)
    if task is None:
        task = asyncio.create_task(_run_download_job(url))
        _download_jobs[key] = task
        task.add_done_callback(lambda completed: _download_job_finished(key, completed))
    return task


async def _await_download_job(key, url, timeout=600.0):
    """Wait for a tracked job without allowing the caller to cancel its worker."""
    task = _get_or_start_download_job(key, url)
    return await asyncio.wait_for(asyncio.shield(task), timeout=timeout)

def _download_via_lifecycle(key, url, timeout=600.0):
    """Bridge a synchronous API request into the bot loop's shared semaphore."""
    loop = _main_loop
    if loop is None or not loop.is_running():
        raise RuntimeError("Download service is not accepting API jobs")

    async def start_api_job():
        if not _accepting_work:
            raise RuntimeError("سرویس در حال خاموش‌شدن است.")
        return await _await_download_job(key, url, timeout)

    future = asyncio.run_coroutine_threadsafe(start_api_job(), loop)
    try:
        return future.result(timeout=timeout + 5)
    except TimeoutError:
        future.cancel()
        raise


def _has_active_download_work():
    with _file_lifecycle_condition:
        file_work_active = bool(_active_file_operations)
    return bool(active_downloads or _download_jobs or _inline_download_tasks or _cleanup_tasks or file_work_active)


def _inline_download_task_finished(task):
    _inline_download_tasks.discard(task)
    if not task.cancelled():
        task.exception()

async def attach_convert_button(user_id: int, message_id: int, cache_id):
    """Надёжно вешаем кнопку 'конвертировать' на отправленное сообщение.
    Если не получилось — дублируем отдельным сообщением, чтобы кнопка всегда была."""
    if not user_id or not message_id or not cache_id:
        return False
    try:
        bot_username = await get_bot_username()
        kb = get_convert_keyboard(cache_id=cache_id, bot_username=bot_username)
        for attempt in range(3):
            try:
                await bot.edit_message_reply_markup(chat_id=user_id, message_id=message_id, reply_markup=kb)
                return True
            except Exception as e:
                if 'message is not modified' in str(e).lower():
                    return True
                if attempt < 2:
                    await asyncio.sleep(1 + attempt)
        # fallback: отдельное сообщение с кнопкой
        try:
            await bot.send_message(chat_id=user_id, text="🎛 تبدیل فایل:",
                                   reply_markup=get_convert_options_keyboard_with_cache_id(cache_id))
            return True
        except: pass
    except Exception as e:
        logger.warning(f"attach_convert_button failed: {e}")
    return False

def get_convert_options_keyboard():
    return InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="ویدیوی گرد", callback_data="convert_note"), InlineKeyboardButton(text="پیام صوتی", callback_data="convert_voice")],[InlineKeyboardButton(text="MP3", callback_data="convert_mp3"), InlineKeyboardButton(text="بازگشت", callback_data="convert_back")]
    ])

def get_convert_options_keyboard_with_cache_id(cache_id: int):
    # Добавили кнопку "починить" для перекодировки видео в идеальный формат для ТГ/iPhone
    return InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="ویدیوی گرد", callback_data=f"conv_note_{cache_id}"), InlineKeyboardButton(text="پیام صوتی", callback_data=f"conv_voice_{cache_id}")],[InlineKeyboardButton(text="MP3", callback_data=f"conv_mp3_{cache_id}"), InlineKeyboardButton(text="دریافت فایل", callback_data=f"conv_file_{cache_id}")],[InlineKeyboardButton(text="بهینه‌سازی ویدیو", callback_data=f"conv_fix_{cache_id}"), InlineKeyboardButton(text="پیاده‌سازی گفتار", callback_data=f"conv_transcription_{cache_id}")]
    ])

@dp.callback_query(F.data == "convert_menu")
async def on_convert_menu(callback: CallbackQuery):
    await callback.message.edit_reply_markup(reply_markup=get_convert_options_keyboard())
    await callback.answer()

@dp.callback_query(F.data == "convert_back")
async def on_convert_back(callback: CallbackQuery):
    await callback.message.edit_reply_markup(reply_markup=get_convert_keyboard())
    await callback.answer()

@dp.callback_query(F.data.startswith("convert_") | F.data.startswith("conv_"))
async def on_convert_action(callback: CallbackQuery):
    if not _accepting_work:
        return await callback.answer("سرویس در حال خاموش‌شدن است.", show_alert=True)
    parts = callback.data.split("_")
    if parts[0] == "conv" and len(parts) >= 3:
        action, cache_id = parts[1], int(parts[2])
        result = db.get_file_by_id(cache_id)
        if not result: return await callback.answer("❌ فایل پیدا نشد.", show_alert=True)
        file_ids_list, file_type = result
        file_id = file_ids_list[0] if file_ids_list else None
        if not file_id: return await callback.answer("❌ فایل پیدا نشد.", show_alert=True)
    else:
        action = parts[1]
        if not callback.message.video: return await callback.answer("خطا: ویدیویی در پیام پیدا نشد.", show_alert=True)
        file_id = callback.message.video.file_id
    
    action_names = {"video": "ویدیو", "file": "فایل", "voice": "پیام صوتی", "note": "ویدیوی گرد", "mp3": "فایل MP3", "summary": "خلاصه", "transcription": "پیاده‌سازی گفتار", "fix": "ویدیوی بهینه‌شده"}
    action_display = action_names.get(action, action)
    
    if action in ["video", "file"]:
        await callback.answer("📹 در حال ارسال فایل...", show_alert=False)
        try:
            bot_username = await get_bot_username()
            caption = f"@{bot_username}"
            if 'file_type' in locals():
                if file_type == 'video': await callback.message.answer_video(file_id, caption=caption, supports_streaming=True)
                elif file_type == 'audio': await callback.message.answer_audio(file_id, caption=caption)
                elif file_type == 'photo': await callback.message.answer_photo(file_id, caption=caption)
            return
        except Exception as e:
            return await callback.answer("❌ ارسال فایل انجام نشد.", show_alert=True)
    
    await callback.answer(f"در حال تبدیل به {'پیاده‌سازی گفتار' if action=='transcription' else action_display}...", show_alert=False)
    status_msg = await callback.message.answer(f"⏳ در حال تبدیل به {'پیاده‌سازی گفتار' if action=='transcription' else action_display}...")
    upload_status_state = {}
    
    file_operation = None
    task_dir = None
    try:
        task_dir = os.path.join("downloads", str(uuid.uuid4()))
        os.makedirs(task_dir, exist_ok=True)
        file_operation = _begin_file_operation(task_dir)
        local_input_path = None
        # БЫСТРЫЙ ПУТЬ: пробуем взять видео из локального кэша вместо медленного bot.download_file
        try:
            cached_local = db.get_downloaded_file_by_cache_id(cache_id) if 'cache_id' in locals() else None
        except Exception:
            cached_local = None
        if cached_local and cached_local.get('file_path') and os.path.exists(cached_local['file_path']):
            try:
                src_path = cached_local['file_path']
                src_ext = os.path.splitext(src_path)[1] or '.mp4'
                local_input_path = os.path.join(task_dir, f"input{src_ext}")
                # Копируем (быстрее чем shutil.move чтобы не убить кэш)
                _copy_file_tracked(src_path, local_input_path)
                logger.info(f"[convert] using local cache: {src_path} -> {local_input_path}")
            except Exception as e:
                logger.warning(f"[convert] local cache copy failed, falling back to bot.download_file: {e}")
                local_input_path = None
        
        if not local_input_path:
            file = await bot.get_file(file_id)
            file_ext = os.path.splitext(file.file_path)[1] if file.file_path else ('.mp3' if 'file_type' in locals() and file_type == 'audio' else '.mp4')
            local_input_path = os.path.join(task_dir, f"input{file_ext}")
            await status_msg.edit_text("⏳ در حال دریافت فایل...")
            await bot.download_file(file.file_path, local_input_path)
        
        bot_username = await get_bot_username()
        caption = f"@{bot_username}"
        output_file = None
        
        if action == "mp3":
            async with conversion_semaphore: output_file = await asyncio.to_thread(get_downloader().convert_to_mp3, local_input_path, task_dir)
            if output_file:
                await send_with_progress(
                    lambda files: callback.message.answer_audio(files[0], caption=caption),
                    [output_file], status_message=status_msg, status_state=upload_status_state,
                    label="📤 در حال ارسال فایل صوتی...", task_tracker=_track_background_task,
                )
                try: db.save_activity(callback.from_user.id, 'convert', source=callback.data, text='mp3', cache_id=cache_id if 'cache_id' in locals() else None)
                except: pass
        elif action == "voice":
            async with conversion_semaphore: output_file = await asyncio.to_thread(get_downloader().convert_to_voice, local_input_path, task_dir)
            if output_file:
                await send_with_progress(
                    lambda files: callback.message.answer_voice(files[0], caption=caption),
                    [output_file], status_message=status_msg, status_state=upload_status_state,
                    label="📤 در حال ارسال پیام صوتی...", task_tracker=_track_background_task,
                )
                try: db.save_activity(callback.from_user.id, 'convert', source=callback.data, text='voice', cache_id=cache_id if 'cache_id' in locals() else None)
                except: pass
        elif action == "note":
            async with conversion_semaphore: output_file = await asyncio.to_thread(get_downloader().convert_to_video_note, local_input_path, task_dir)
            if output_file:
                await send_with_progress(
                    lambda files: callback.message.answer_video_note(files[0]),
                    [output_file], status_message=status_msg, status_state=upload_status_state,
                    label="📤 در حال ارسال ویدیوی گرد...", task_tracker=_track_background_task,
                )
                try: db.save_activity(callback.from_user.id, 'convert', source=callback.data, text='note', cache_id=cache_id if 'cache_id' in locals() else None)
                except: pass
        elif action == "fix":
            async with conversion_semaphore: output_file = await asyncio.to_thread(get_downloader().fix_video_for_telegram, local_input_path, task_dir)
            if output_file:
                await send_with_progress(
                    lambda files: callback.message.answer_video(
                        files[0], caption=f"{caption}\n✨ ویدیو برای iPhone بهینه شد", supports_streaming=True,
                    ),
                    [output_file], status_message=status_msg, status_state=upload_status_state,
                    label="📤 در حال ارسال ویدیو...", task_tracker=_track_background_task,
                )
                try: db.save_activity(callback.from_user.id, 'convert', source=callback.data, text='fix', cache_id=cache_id if 'cache_id' in locals() else None)
                except: pass
        elif action == "transcription" or action == "summary":
            await status_msg.edit_text("⏳ در حال استخراج صدا...")
            temp_audio_path = os.path.join(task_dir, "audio.wav")
            async with conversion_semaphore:
                await asyncio.to_thread(subprocess.run,['ffmpeg', '-i', local_input_path, '-vn', '-acodec', 'pcm_s16le', '-ar', '16000', '-ac', '1', '-y', temp_audio_path], check=True, capture_output=True)
            await status_msg.edit_text("⏳ در حال پیاده‌سازی گفتار...")
            async with transcription_semaphore: transcribed_text = await asyncio.to_thread(transcribe_audio_segments, temp_audio_path)
            
            if not transcribed_text or not transcribed_text.strip():
                await status_msg.edit_text("❌ تشخیص گفتار انجام نشد.")
                return
                
            if action == "transcription":
                db.save_transcription(f"conv_{cache_id}", callback.from_user.id, transcribed_text, cache_id=cache_id)
                summary_button = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="خلاصه‌سازی", callback_data=f"summarize:conv_{cache_id}"), InlineKeyboardButton(text="پاک‌سازی متن", callback_data=f"clean:conv_{cache_id}")]])
                if len(transcribed_text) > MAX_MESSAGE_LENGTH:
                    words = transcribed_text.split()
                    current_message = ""
                    messages =[]
                    for word in words:
                        if len(current_message + " " + word) <= MAX_MESSAGE_LENGTH: current_message += (" " + word) if current_message else word
                        else:
                            if current_message: messages.append(current_message)
                            current_message = word
                    if current_message: messages.append(current_message)
                    for i, msg_text in enumerate(messages):
                        if i == 0: await status_msg.edit_text(f"<b>📝 متن پیاده‌سازی‌شده:</b>\n{msg_text}", parse_mode="HTML", reply_markup=summary_button if len(messages)==1 else None)
                        elif i == len(messages) - 1: await callback.message.answer(f"<b>📝 ادامهٔ متن پیاده‌سازی‌شده:</b>\n{msg_text}", parse_mode="HTML", reply_markup=summary_button)
                        else: await callback.message.answer(f"<b>📝 ادامهٔ متن پیاده‌سازی‌شده:</b>\n{msg_text}", parse_mode="HTML")
                else:
                    await status_msg.edit_text(f"<b>📝 متن پیاده‌سازی‌شده:</b>\n{transcribed_text}", parse_mode="HTML", reply_markup=summary_button)
            elif action == "summary":
                await status_msg.edit_text("⏳ در حال تهیهٔ خلاصه...")
                summary = await generate_summary(transcribed_text)
                await status_msg.edit_text(f"📝 <b>خلاصه:</b>\n\n{summary}", parse_mode="HTML")
                try: db.save_activity(callback.from_user.id, 'summary', source=callback.data, text=summary, cache_id=cache_id)
                except: pass
        
        if action != "transcription" and action != "summary" and not upload_status_state.get("preserve_upload_result"):
            await status_msg.delete()
    except Exception as e:
        logger.error(f"Conversion error: {e}", exc_info=True)
        try:
            if callback.from_user.id == ADMIN_ID:
                err_detail = html.escape(f"{type(e).__name__}: {e}")
                await status_msg.edit_text(f"❌ تبدیل انجام نشد.\n\n<code>{err_detail}</code>", parse_mode="HTML")
            else:
                await status_msg.edit_text(f"❌ تبدیل انجام نشد.")
                try:
                    who = f"@{callback.from_user.username}" if callback.from_user.username else callback.from_user.id
                    err_detail = html.escape(f"{type(e).__name__}: {e}")
                    await bot.send_message(ADMIN_ID, f"⚠️ هنگام تبدیل برای {who} خطایی رخ داد (cache={cache_id if 'cache_id' in locals() else '?'}):\n<code>{err_detail}</code>", parse_mode="HTML")
                except: pass
        except: pass
    finally:
        _end_file_operation(file_operation)
        if ENABLE_CLEANUP and task_dir:
            _schedule_directory_cleanup(task_dir)

async def expand_short_url(url: str) -> str:
    try:
        if not is_supported_url(url):
            return None
        candidate = url if url.strip().lower().startswith(('http://', 'https://')) else 'https://' + url.strip()
        parsed = urlsplit(candidate)
        if (parsed.hostname or '').lower().rstrip('.') != 'vt.tiktok.com':
            return candidate
        is_short_url = not any(pattern in parsed.path for pattern in ['/photo/', '/video/'])
        if not is_short_url: return candidate
        import yt_dlp
        ydl_opts = {'quiet': True, 'no_warnings': True, 'extract_flat': True, 'skip_download': True}
        ydl_opts.update(_downloader_proxy_options())
        def _extract_url():
            try:
                with yt_dlp.YoutubeDL(ydl_opts) as ydl:
                    info = ydl.extract_info(url, download=False)
                    if info:
                        if 'webpage_url' in info: return info['webpage_url']
                        elif 'url' in info: return info['url']
                        elif 'entries' in info and info['entries'] and isinstance(info['entries'][0], dict):
                            return info['entries'][0].get('webpage_url') or info['entries'][0].get('url')
            except: pass
            return None
        expanded_url = await asyncio.wait_for(asyncio.to_thread(_extract_url), timeout=2.0)
        if expanded_url:
            return expanded_url if is_supported_url(expanded_url) else None
        return candidate
    except: return url

@dp.message(CommandStart())
async def cmd_start(message: types.Message):
    db.add_user(message.from_user)
    bot_username = await get_bot_username()
    
    start_param = None
    if message.text:
        parts = message.text.split()
        if len(parts) > 1: start_param = parts[1]
        elif '?start=' in message.text or '&start=' in message.text:
            try:
                parsed = urlparse(message.text)
                query = parse_qs(parsed.query)
                if 'start' in query: start_param = query['start'][0]
            except: pass
    
    if start_param and start_param.startswith("file_"):
        try:
            cache_id = int(start_param[5:].split('/')[0].split('?')[0].split('&')[0].strip())
            result = db.get_file_by_id(cache_id)
            if not result: return await message.answer("❌ فایل پیدا نشد یا پیوند آن منقضی شده است.")
            file_ids, media_type = result
            if not isinstance(file_ids, list): file_ids =[file_ids]
            
            if len(file_ids) == 1:
                return await message.answer("🎬 نوع تبدیل را انتخاب کنید:", reply_markup=get_convert_options_keyboard_with_cache_id(cache_id))
            else:
                try:
                    db.cursor.execute("SELECT url FROM file_cache WHERE id = ?", (cache_id,))
                    url_result = db.cursor.fetchone()
                    file_url = url_result[0] if url_result else None
                except: file_url = None
                caption = f"⚡ @{bot_username}\n🔗 {file_url}" if file_url else f"⚡ @{bot_username}"
                
                media_group =[]
                cached_media_types = _cached_media_types(media_type, len(file_ids))
                for i, file_id in enumerate(file_ids):
                    media_caption = caption if i == 0 else None
                    item_type = cached_media_types[i]
                    if item_type == 'video': media_group.append(InputMediaVideo(media=file_id, caption=media_caption))
                    elif item_type == 'audio':
                        from aiogram.types import InputMediaAudio
                        media_group.append(InputMediaAudio(media=file_id, caption=media_caption))
                    else: media_group.append(InputMediaPhoto(media=file_id, caption=media_caption))
                
                for chunk in _chunk_telegram_media(media_group):
                    await message.answer_media_group(chunk)
                return
        except: pass
    
    await message.answer(
        "👋 سلام! پیوند پست‌ها و ریلزهای Instagram یا محتوای TikTok، YouTube و SoundCloud را بفرست تا دانلود کنم.\n"
        "می‌توانی چند پیوند را در یک پیام بفرستی.\n\n"
        "🎬 همچنین می‌توانم فایل‌ها را تبدیل کنم:\n"
        "   • ویدیو یا صدا به ویدیوی گرد\n"
        "   • ویدیو یا صدا به پیام صوتی\n"
        "   • ویدیو به MP3\n"
        "   • پیام صوتی یا ویدیوی گرد به متن\n"
        "   • ویدیو یا صدا به متن\n"
        "   • تهیهٔ خلاصهٔ کوتاه\n\n"
        "📱 برای ساخت کد QR از دستور /qr (متن) استفاده کن.\n"
        "📷 برای خواندن کد QR، تصویر آن را بفرست.\n\n"
        f"🔎 در هر گفت‌وگویی هم می‌توانی از این ربات استفاده کنی: @{bot_username} پیوند\n"
        f"🌐 نسخهٔ وب: https://download.dreampartners.online"
    )

@dp.message(Command("qr"))
async def cmd_qr(message: types.Message):
    try:
        command_text = message.text[4:].strip() if message.text else ""
        if not command_text: return await message.answer("❌ متن کد QR را وارد کنید\n\nنمونه: /qr https://example.com")
        if len(command_text) > 2000: return await message.answer("❌ متن کد QR بیش از حد طولانی است (حداکثر ۲۰۰۰ نویسه)")
        qr_buffer = generate_qr_code(command_text)
        await message.answer_photo(BufferedInputFile(qr_buffer.getvalue(), filename="qr_code.png"), caption=f"📱 کد QR برای: {command_text[:100]}{'...' if len(command_text) > 100 else ''}")
    except Exception as e:
        await message.answer(f"❌ هنگام ساخت کد QR خطایی رخ داد: {str(e)}")

async def send_link_to_user(user_id: int, url: str, normalized_url: str = None):
    global sent_links
    if normalized_url is None: normalized_url = normalize_url(url)
    if len(sent_links) > MAX_SENT_LINKS: sent_links.clear()
    link_key = (normalized_url, user_id)
    if link_key in sent_links: return
    try:
        await bot.send_message(chat_id=user_id, text=f"🔗 پیوند دانلود:\n{url}", disable_notification=True)
        sent_links.add(link_key)
    except: pass

async def download_and_cache_inline(url: str, user_id: int, expanded_url: str = None):
    if not _accepting_work:
        return None, None
    url_to_use = expanded_url if expanded_url else url
    if url_to_use: url_to_use = url_to_use.rstrip('\\')
    normalized_url = normalize_url(url_to_use)
    
    if normalized_url in active_downloads:
        try: return await _wait_for_active_download(active_downloads[normalized_url])
        except asyncio.CancelledError: raise
        except Exception: return None, None
    
    future = asyncio.Future()
    active_downloads[normalized_url] = future
    global _last_activity_time
    _last_activity_time = time.time()
    files, task_dir = None, None
    file_operation = None
    cleanup_requested = False
    
    try:
        files, task_dir = await _await_download_job(normalized_url, url_to_use, timeout=600.0)
        if task_dir:
            file_operation = _begin_file_operation(task_dir)
        if not files: raise Exception("No files")
        if _is_instagram_download_url(normalized_url):
            media_files = [path for path in files if _instagram_album_media_type(path)]
            files = sorted(media_files, key=_natural_media_path_key)
        else:
            files.sort()
        if not files:
            raise ValueError('No supported Instagram image or video files were extracted')
        
        media_files =[]
        is_soundcloud = 'soundcloud.com' in normalized_url
        for file_path in files:
            ext = os.path.splitext(file_path)[1].lower()
            if is_soundcloud and ext in['.jpg', '.jpeg', '.png', '.webp']: continue
            if ext in['.jpg', '.jpeg', '.png', '.webp', '.mp4', '.mov', '.m4v', '.avi', '.mkv', '.webm', '.mp3', '.m4a', '.aac', '.ogg', '.wav', '.opus', '.flac']:
                media_files.append(file_path)
        if _is_instagram_download_url(normalized_url):
            media_files = [path for path in media_files if _instagram_album_media_type(path)]
            media_files.sort(key=_natural_media_path_key)
        if not media_files: raise Exception("No media files")
        
        file_ids, file_type =[], None
        ext = os.path.splitext(media_files[0])[1].lower()
        if ext in ['.jpg', '.jpeg', '.png', '.webp']: file_type = 'photo'
        elif ext in['.mp3', '.m4a', '.aac', '.ogg', '.wav', '.opus', '.flac']: file_type = 'audio'
        else: file_type = 'video'
        if len(media_files) > 1:
            file_type = _encode_carousel_media_types([_media_type_for_file(path) for path in media_files])
        
        bot_username = await get_bot_username()
        caption = f"@{bot_username}\n🔗 {normalized_url}"
        video_sent_msg = None
        
        if len(media_files) == 1:
            file_path = media_files[0]
            if file_type == 'photo':
                sent_msg = await send_with_progress(
                    lambda files: bot.send_photo(chat_id=user_id, photo=files[0], caption=caption, disable_notification=True),
                    [file_path], label="📤 در حال ارسال تصویر...", task_tracker=_track_background_task,
                )
                if sent_msg and sent_msg.photo: file_ids.append(sent_msg.photo[-1].file_id)
            elif file_type == 'audio':
                metadata, thumbnail_path = None, None
                task_dir = os.path.dirname(file_path)
                metadata_file = os.path.join(task_dir, 'metadata.json')
                if os.path.exists(metadata_file):
                    try:
                        with open(metadata_file, 'r', encoding='utf-8') as f: metadata = json.load(f)
                        for thumb_file in os.listdir(task_dir):
                            if thumb_file.endswith(('.jpg', '.jpeg', '.png', '.webp')) and thumb_file != os.path.basename(file_path):
                                thumbnail_path = os.path.join(task_dir, thumb_file); break
                    except: pass
                if is_soundcloud and thumbnail_path:
                    try:
                        await send_with_progress(
                            lambda files: bot.send_photo(chat_id=user_id, photo=files[0], caption=caption, disable_notification=True),
                            [thumbnail_path], label="📤 در حال ارسال تصویر...", task_tracker=_track_background_task,
                        )
                    except: pass
                audio_kwargs = {'caption': caption, 'disable_notification': True}
                if metadata:
                    audio_kwargs['title'] = metadata.get('title', 'Track')
                    audio_kwargs['performer'] = metadata.get('uploader', 'Unknown')
                audio_paths = [file_path]
                if thumbnail_path and os.path.exists(thumbnail_path):
                    audio_paths.append(thumbnail_path)
                sent_msg = await send_with_progress(
                    lambda files: bot.send_audio(
                        chat_id=user_id, audio=files[0], **audio_kwargs,
                        **({'thumbnail': files[1]} if len(files) > 1 else {}),
                    ),
                    audio_paths, label="📤 در حال ارسال فایل صوتی...", task_tracker=_track_background_task,
                )
                if sent_msg and sent_msg.audio: file_ids.append(sent_msg.audio.file_id)
            else:
                file_size = os.path.getsize(file_path)
                if file_size > TELEGRAM_UPLOAD_LIMIT:
                    async with optimization_semaphore:
                        optimized_path = await asyncio.to_thread(get_downloader().compress_video, file_path, task_dir, target_size_mb=COMPRESS_TARGET_MB)
                    if optimized_path and os.path.exists(optimized_path): file_path = optimized_path
                
                thumbnail_path = await asyncio.to_thread(get_downloader().generate_thumbnail, file_path, task_dir, 1.0)
                video_info = await asyncio.to_thread(get_downloader().get_video_info, file_path)
                video_paths = [file_path]
                video_kwargs = {'caption': caption, 'disable_notification': True, 'supports_streaming': True}
                if video_info:
                    video_kwargs['width'] = video_info['width']
                    video_kwargs['height'] = video_info['height']
                    video_kwargs['duration'] = video_info['duration']
                if thumbnail_path and os.path.exists(thumbnail_path):
                    video_paths.append(thumbnail_path)
                sent_msg = await send_with_progress(
                    lambda files: bot.send_video(
                        chat_id=user_id, **video_kwargs, video=files[0],
                        **({'thumbnail': files[1]} if len(files) > 1 else {}),
                    ),
                    video_paths, label="📤 در حال ارسال ویدیو...", task_tracker=_track_background_task,
                )
                if sent_msg and sent_msg.video:
                    file_ids.append(sent_msg.video.file_id)
                    video_sent_msg = sent_msg
        else:
            media_group =[]
            for i, file_path in enumerate(media_files):
                ext = os.path.splitext(file_path)[1].lower()
                media_caption = caption if i == 0 else None
                if ext in['.jpg', '.jpeg', '.png', '.webp']: media_group.append(InputMediaPhoto(media=FSInputFile(file_path), caption=media_caption))
                elif ext in['.mp4', '.mov', '.m4v', '.avi', '.mkv', '.webm']: media_group.append(InputMediaVideo(media=FSInputFile(file_path), caption=media_caption))
            sent_messages_all =[]
            chunk_size = 10
            for chunk in _chunk_telegram_media(media_group, chunk_size):
                chunk_paths = [item.media.path for item in chunk]
                sent_messages_chunk = await send_with_progress(
                    lambda files: bot.send_media_group(
                        chat_id=user_id,
                        media=[item.model_copy(update={"media": upload_file}) for item, upload_file in zip(chunk, files)],
                        disable_notification=True,
                    ),
                    chunk_paths, label="📤 در حال ارسال آلبوم...", task_tracker=_track_background_task,
                )
                if sent_messages_chunk: sent_messages_all.extend(sent_messages_chunk)
            for sent_msg in sent_messages_all:
                if sent_msg.photo: file_ids.append(sent_msg.photo[-1].file_id)
                elif sent_msg.video: file_ids.append(sent_msg.video.file_id)

        if file_ids:
            cache_id = db.save_file_to_cache(normalized_url, file_ids, file_type, user_id)
            if cache_id and video_sent_msg and file_type in ['video', 'audio']:
                await attach_convert_button(user_id, video_sent_msg.message_id, cache_id)
            # Сохраняем локальный файл для быстрого convert/fix (2 часа)
            if cache_id and len(media_files) == 1 and file_type in ('video', 'audio'):
                try:
                    save_path = media_files[0]
                    if save_path and os.path.exists(save_path):
                        file_size_db = os.path.getsize(save_path)
                        ext_db = os.path.splitext(save_path)[1].lower()
                        media_type_db = file_type
                        db.save_downloaded_file(normalized_url, save_path, file_size_db, ext_db, media_type_db, task_dir, cache_id, expires_hours=2)
                except Exception as e:
                    logger.warning(f"inline save_downloaded_file failed: {e}")
        unload_heavy_modules()
        result = (file_ids, file_type)
        if not future.done(): future.set_result(result)
        
        # Не чистим task_dir сразу для video/audio — нужен для быстрого convert. Чистим только photo.
        if ENABLE_CLEANUP and file_type == 'photo':
            cleanup_requested = True
        return file_ids, file_type
    except Exception as e:
        if not future.done(): future.set_result((None, None))
        if task_dir:
            db.delete_downloaded_file_for_task(normalized_url, task_dir)
            cleanup_requested = True
        return None, None
    finally:
        _end_file_operation(file_operation)
        if ENABLE_CLEANUP and cleanup_requested and task_dir:
            _schedule_directory_cleanup(task_dir)
        _finish_active_download(normalized_url, future)

@dp.inline_query()
async def inline_handler(query: types.InlineQuery):
    if not _accepting_work:
        return await query.answer([], cache_time=1, is_personal=True)
    db.add_user(query.from_user)
    text = query.query.strip()
    
    if text.lower().startswith('qr '):
        qr_text = text[3:].strip()
        if qr_text and len(qr_text) <= 2000:
            try:
                qr_buffer = generate_qr_code(qr_text)
                qr_file = BufferedInputFile(qr_buffer.getvalue(), filename="qr_code.png")
                sent_photo = await bot.send_photo(query.from_user.id, qr_file)
                results =[InlineQueryResultCachedPhoto(id='qr_result', photo_file_id=sent_photo.photo[-1].file_id, title='📱 کد QR', description=f'کد QR برای: {qr_text[:50]}{"..." if len(qr_text) > 50 else ""}', caption=f'📱 کد QR برای: {qr_text}')]
                return await query.answer(results, cache_time=1, is_personal=True)
            except Exception as e:
                results =[InlineQueryResultArticle(id='qr_error', title='❌ خطای کد QR', description=f'ساخت کد QR انجام نشد: {str(e)}', input_message_content=InputTextMessageContent(message_text=f'❌ هنگام ساخت کد QR خطایی رخ داد: {str(e)}'))]
                return await query.answer(results, cache_time=1, is_personal=True)
        else:
            results =[InlineQueryResultArticle(id='qr_invalid', title='❌ درخواست کد QR نامعتبر است', description='پس از «qr » متن کد QR را وارد کنید', input_message_content=InputTextMessageContent(message_text='❌ متن کد QR را وارد کنید\nنمونه: @bot_username qr https://example.com'))]
            return await query.answer(results, cache_time=1, is_personal=True)
    
    if len(text) > 20 and (text.startswith('BAAC') or text.startswith('CAA') or text.startswith('AgAC') or text.startswith('BQAC') or text.startswith('AwAC') or '_' in text or '-' in text):
        try:
            file = await bot.get_file(text)
            if file:
                file_id = text
                results =[]
                result_id = str(uuid.uuid4())
                bot_username = await get_bot_username()
                caption = f"📥 فایل تلگرام\n⚡ @{bot_username}"
                file_path = (file.file_path or '').lower()
                if file_id.startswith('BAAC') or file_id.startswith('CAA') or file_path.startswith('videos/'):
                    results.append(InlineQueryResultCachedVideo(id=result_id, video_file_id=file_id, title="ویدیوی تلگرام", description=caption))
                elif file_id.startswith('AwAC') or file_path.startswith('voice/') or file_path.startswith('video_notes/'):
                    results.append(InlineQueryResultCachedVoice(id=result_id, voice_file_id=file_id, title="پیام صوتی تلگرام"))
                elif file_id.startswith('CQAC') or file_path.startswith('music/') or file_path.endswith(('.mp3', '.wav', '.m4a', '.aac', '.ogg', '.opus', '.flac')):
                    results.append(InlineQueryResultCachedAudio(id=result_id, audio_file_id=file_id, caption=caption))
                elif file_id.startswith('AgAC') or file_path.startswith('photos/') or file_path.endswith(('.jpg', '.jpeg', '.png', '.webp', '.gif')):
                    results.append(InlineQueryResultCachedPhoto(id=result_id, photo_file_id=file_id, title="تصویر تلگرام", description=caption))
                elif file_id.startswith('BQAC') or file_path.startswith('documents/'):
                    results.append(InlineQueryResultCachedDocument(id=result_id, document_file_id=file_id, title="فایل تلگرام"))
                else: results.append(InlineQueryResultArticle(id=result_id, title="فایل تلگرام", description=f"شناسهٔ فایل: {file_id[:50]}...", input_message_content=InputTextMessageContent(message_text=f"📥 فایل تلگرام\n\nشناسهٔ فایل: `{file_id}`\n\nبرای ارسال فایل از این شناسهٔ فایل استفاده کنید.", parse_mode="Markdown")))
                return await query.answer(results, cache_time=1)
        except: pass

    urls = re.findall(URL_PATTERN, text)
    if not urls: return
    url = urls[0]
    if not is_supported_url(url): return
    
    expanded_url = await expand_short_url(url)
    if not expanded_url or not is_supported_url(expanded_url):
        return await query.answer([], cache_time=1, is_personal=True)
    expanded_url = expanded_url.rstrip('\\')
    normalized_url = normalize_url(expanded_url)
    result_id = str(uuid.uuid4())
    bot_username = await get_bot_username()
    
    cached = db.get_cached_file(normalized_url)
    if not cached:
        original_normalized = normalize_url(url)
        if original_normalized != normalized_url:
            cached = db.get_cached_file(original_normalized)
            if cached:
                file_ids_str, media_type = cached
                db.save_file_to_cache(normalized_url, file_ids_str if isinstance(file_ids_str, list) else json.loads(file_ids_str) if file_ids_str.startswith('[') else[file_ids_str], media_type, query.from_user.id)
    
    if cached:
        file_ids_str, media_type = cached
        if isinstance(file_ids_str, list): file_ids = file_ids_str
        else: file_ids = json.loads(file_ids_str) if file_ids_str.startswith('[') else [file_ids_str]
        
        caption = f"⚡ @{bot_username}"
        cache_id = get_cache_id_for_url(normalized_url)
        results = _build_cached_inline_results(result_id, file_ids, media_type, caption, cache_id, bot_username)
        return await query.answer(results, cache_time=300, is_personal=False)

    if normalized_url in active_downloads:
        future = active_downloads[normalized_url]
        try:
            file_ids, file_type = await _wait_for_active_download(future, timeout=8.0)
        except asyncio.TimeoutError:
            return await query.answer([], cache_time=1, is_personal=True)
        except asyncio.CancelledError: raise
        except Exception: file_ids, file_type = None, None
        
        if file_ids:
            cached = db.get_cached_file(normalized_url)
            if cached:
                file_ids_str, media_type = cached
                if isinstance(file_ids_str, list): file_ids = file_ids_str
                else: file_ids = json.loads(file_ids_str) if file_ids_str.startswith('[') else [file_ids_str]
                
                caption = f"@{bot_username}"
                cache_id = get_cache_id_for_url(normalized_url)
                results = _build_cached_inline_results(result_id, file_ids, media_type, caption, cache_id, bot_username)
                return await query.answer(results, cache_time=300, is_personal=False)

    download_task = asyncio.create_task(download_and_cache_inline(expanded_url, query.from_user.id, expanded_url=expanded_url))
    _inline_download_tasks.add(download_task)
    download_task.add_done_callback(_inline_download_task_finished)
    
    try:
        file_ids, file_type = await asyncio.wait_for(asyncio.shield(download_task), timeout=10.0)
        if file_ids and file_type:
                media_type = file_type
                cached = db.get_cached_file(normalized_url)
                if cached:
                    file_ids_str, media_type = cached
                    if isinstance(file_ids_str, list): file_ids = file_ids_str
                    else: file_ids = json.loads(file_ids_str) if file_ids_str.startswith('[') else [file_ids_str]
                caption = f"@{bot_username}"
                cache_id = get_cache_id_for_url(normalized_url)
                results = _build_cached_inline_results(result_id, file_ids, media_type, caption, cache_id, bot_username)
                return await query.answer(results, cache_time=300, is_personal=False)
    except asyncio.TimeoutError:
        try: await query.answer([], cache_time=1, is_personal=True)
        except: pass
        return
    except:
        try: await query.answer([], cache_time=1, is_personal=True)
        except: pass
        return

MAX_CONCURRENT_DOWNLOADS = 10
MAX_CONCURRENT_CONVERSIONS = 8
MAX_CONCURRENT_OPTIMIZATIONS = 4
MAX_CONCURRENT_TRANSCRIPTIONS = 8

download_semaphore = asyncio.Semaphore(MAX_CONCURRENT_DOWNLOADS)
conversion_semaphore = asyncio.Semaphore(MAX_CONCURRENT_CONVERSIONS)
optimization_semaphore = asyncio.Semaphore(MAX_CONCURRENT_OPTIMIZATIONS)
transcription_semaphore = asyncio.Semaphore(MAX_CONCURRENT_TRANSCRIPTIONS)

async def delete_status_message_safe(status_message: types.Message, deleted_flag: dict):
    if status_message and not deleted_flag.get('deleted', False) and not deleted_flag.get('preserve_upload_result', False):
        try: await status_message.delete(); deleted_flag['deleted'] = True
        except: pass

async def send_file_with_retry(
    message: types.Message,
    file_path: str,
    file_type: str,
    caption: str,
    max_retries: int = 3,
    thumbnail_path: str = None,
    status_message: types.Message = None,
    status_state: dict = None,
):
    for attempt in range(max_retries):
        try:
            if file_type == 'photo':
                return await send_with_progress(
                    lambda files: message.answer_photo(files[0], caption=caption),
                    [file_path], status_message=status_message, status_state=status_state,
                    label="📤 در حال ارسال تصویر...", task_tracker=_track_background_task,
                )
            elif file_type == 'video':
                video_info = await asyncio.to_thread(get_downloader().get_video_info, file_path)
                video_paths = [file_path]
                video_kwargs = {'caption': caption, 'supports_streaming': True}
                if video_info:
                    video_kwargs['width'] = video_info['width']
                    video_kwargs['height'] = video_info['height']
                    video_kwargs['duration'] = video_info['duration']
                if thumbnail_path and os.path.exists(thumbnail_path):
                    video_paths.append(thumbnail_path)
                async def send_video(files):
                    video_kwargs['video'] = files[0]
                    if len(files) > 1:
                        video_kwargs['thumbnail'] = files[1]
                    return await message.answer_video(**video_kwargs)
                return await send_with_progress(
                    send_video, video_paths, status_message=status_message, status_state=status_state,
                    label="📤 در حال ارسال ویدیو...", task_tracker=_track_background_task,
                )
            elif file_type == 'audio':
                audio_paths = [file_path]
                if thumbnail_path and os.path.exists(thumbnail_path):
                    audio_paths.append(thumbnail_path)
                return await send_with_progress(
                    lambda files: message.answer_audio(
                        files[0], caption=caption,
                        **({'thumbnail': files[1]} if len(files) > 1 else {}),
                    ),
                    audio_paths, status_message=status_message, status_state=status_state,
                    label="📤 در حال ارسال فایل صوتی...", task_tracker=_track_background_task,
                )
            else:
                video_info = await asyncio.to_thread(get_downloader().get_video_info, file_path)
                video_paths = [file_path]
                video_kwargs = {'caption': caption, 'supports_streaming': True}
                if video_info:
                    video_kwargs['width'] = video_info['width']
                    video_kwargs['height'] = video_info['height']
                    video_kwargs['duration'] = video_info['duration']
                if thumbnail_path and os.path.exists(thumbnail_path):
                    video_paths.append(thumbnail_path)
                async def send_video(files):
                    video_kwargs['video'] = files[0]
                    if len(files) > 1:
                        video_kwargs['thumbnail'] = files[1]
                    return await message.answer_video(**video_kwargs)
                return await send_with_progress(
                    send_video, video_paths, status_message=status_message, status_state=status_state,
                    label="📤 در حال ارسال ویدیو...", task_tracker=_track_background_task,
                )
        except TelegramNetworkError as e:
            if ('timeout' in str(e).lower() or 'timed out' in str(e).lower()) and attempt < max_retries - 1: await asyncio.sleep((attempt + 1) * 5)
            else: raise
        except Exception as e: raise
    return None

async def process_single_url(message: types.Message, url: str, status_message: types.Message = None, status_deleted_flag: dict = None):
    if not _accepting_work:
        return
    if not is_supported_url(url):
        if status_deleted_flag is not None: await delete_status_message_safe(status_message, status_deleted_flag)
        return
    bot_username = await get_bot_username()
    
    expanded_url = await expand_short_url(url)
    if not expanded_url or not is_supported_url(expanded_url):
        if status_deleted_flag is not None: await delete_status_message_safe(status_message, status_deleted_flag)
        return
    expanded_url = expanded_url.rstrip('\\')
    url_to_use = expanded_url
    
    normalized_url = normalize_url(url_to_use)
    
    cached = db.get_cached_file(normalized_url)
    if cached:
        if isinstance(cached, tuple) and len(cached) == 2: file_ids, media_type = cached
        else:
            file_ids_str, media_type = cached
            if isinstance(file_ids_str, list): file_ids = file_ids_str
            else:
                try: file_ids = json.loads(file_ids_str) if file_ids_str.startswith('[') else[file_ids_str]
                except: file_ids = [file_ids_str]
        
        if not isinstance(file_ids, list): file_ids = [file_ids]
        caption = f"⚡ @{bot_username}\n🔗 {normalized_url}"
        cache_id = get_cache_id_for_url(normalized_url)
        
        if len(file_ids) == 1:
            file_id = file_ids[0]
            try:
                if media_type == 'video':
                    sent_msg = await message.answer_video(file_id, caption=caption, supports_streaming=True)
                    if sent_msg and cache_id: await bot.edit_message_reply_markup(chat_id=message.chat.id, message_id=sent_msg.message_id, reply_markup=get_convert_keyboard(cache_id=cache_id, bot_username=bot_username))
                elif media_type == 'audio': await message.answer_audio(file_id, caption=caption)
                else: await message.answer_photo(file_id, caption=caption)
                if status_deleted_flag is not None: await delete_status_message_safe(status_message, status_deleted_flag)
            except:
                if status_deleted_flag is not None: await delete_status_message_safe(status_message, status_deleted_flag)
        else:
            media_group =[]
            cached_media_types = _cached_media_types(media_type, len(file_ids))
            for i, file_id in enumerate(file_ids):
                media_caption = caption if i == 0 else None
                item_type = cached_media_types[i]
                if item_type == 'video': media_group.append(InputMediaVideo(media=file_id, caption=media_caption))
                elif item_type == 'audio':
                    from aiogram.types import InputMediaAudio
                    media_group.append(InputMediaAudio(media=file_id, caption=media_caption))
                else: media_group.append(InputMediaPhoto(media=file_id, caption=media_caption))
            
            for chunk in _chunk_telegram_media(media_group):
                try:
                    await message.answer_media_group(chunk)
                    if status_deleted_flag is not None: await delete_status_message_safe(status_message, status_deleted_flag)
                except:
                    if status_deleted_flag is not None: await delete_status_message_safe(status_message, status_deleted_flag)
        return

    if normalized_url in active_downloads:
        future = active_downloads[normalized_url]
        try:
            file_ids, file_type = await _wait_for_active_download(future, timeout=300.0)
            if file_ids:
                caption = f"@{bot_username}\n🔗 {normalized_url}"
                cache_id = get_cache_id_for_url(normalized_url)
                if len(file_ids) == 1:
                    file_id = file_ids[0]
                    if file_type == 'video':
                        sent_msg = await message.answer_video(file_id, caption=caption, supports_streaming=True)
                        if sent_msg and cache_id: await bot.edit_message_reply_markup(chat_id=message.chat.id, message_id=sent_msg.message_id, reply_markup=get_convert_keyboard(cache_id=cache_id, bot_username=bot_username))
                    elif file_type == 'audio': await message.answer_audio(file_id, caption=caption)
                    else: await message.answer_photo(file_id, caption=caption)
                    if status_deleted_flag is not None: await delete_status_message_safe(status_message, status_deleted_flag)
                else:
                    media_group =[]
                    cached_media_types = _cached_media_types(file_type, len(file_ids))
                    for i, file_id in enumerate(file_ids):
                        media_caption = caption if i == 0 else None
                        item_type = cached_media_types[i]
                        if item_type == 'video': media_group.append(InputMediaVideo(media=file_id, caption=media_caption))
                        elif item_type == 'audio':
                            from aiogram.types import InputMediaAudio
                            media_group.append(InputMediaAudio(media=file_id, caption=media_caption))
                        else: media_group.append(InputMediaPhoto(media=file_id, caption=media_caption))
                    
                    for chunk in _chunk_telegram_media(media_group):
                        await message.answer_media_group(chunk)
                        if status_deleted_flag is not None: await delete_status_message_safe(status_message, status_deleted_flag)
                if status_deleted_flag is not None: await delete_status_message_safe(status_message, status_deleted_flag)
                return
        except asyncio.CancelledError:
            raise
        except Exception:
            if status_deleted_flag is not None: await delete_status_message_safe(status_message, status_deleted_flag)

    downloaded_file_info = db.get_downloaded_file(normalized_url)
    if downloaded_file_info:
        file_path = downloaded_file_info['file_path']
        file_type = downloaded_file_info.get('file_type', 'video')
        media_type = downloaded_file_info.get('media_type', 'video')
        
        if os.path.exists(file_path):
            cached_operation = _begin_file_operation(downloaded_file_info.get('task_dir') or os.path.dirname(file_path))
            try:
                ext = os.path.splitext(file_path)[1].lower()
                uploaded_file_ids = []
                
                if ext in['.jpg', '.jpeg', '.png', '.webp']:
                    sent_msg = await send_file_with_retry(
                        message, file_path, 'photo', caption=f"@{bot_username}\n🔗 {normalized_url}",
                        status_message=status_message, status_state=status_deleted_flag,
                    )
                    if sent_msg and sent_msg.photo:
                        uploaded_file_ids.append(sent_msg.photo[-1].file_id)
                        file_type = 'photo'
                elif ext in['.mp3', '.m4a', '.aac', '.ogg', '.wav', '.opus', '.flac']:
                    sent_msg = await send_file_with_retry(
                        message, file_path, 'audio', caption=f"@{bot_username}\n🔗 {normalized_url}",
                        status_message=status_message, status_state=status_deleted_flag,
                    )
                    if sent_msg and sent_msg.audio:
                        uploaded_file_ids.append(sent_msg.audio.file_id)
                        file_type = 'audio'
                else:
                    file_size = os.path.getsize(file_path)
                    if file_size > TELEGRAM_UPLOAD_LIMIT:
                        async with optimization_semaphore:
                            optimized_path = await asyncio.to_thread(get_downloader().compress_video, file_path, os.path.dirname(file_path), target_size_mb=COMPRESS_TARGET_MB)
                        if optimized_path and os.path.exists(optimized_path): file_path = optimized_path
                    
                    thumbnail_path = await asyncio.to_thread(get_downloader().generate_thumbnail, file_path, os.path.dirname(file_path), 1.0)
                    sent_msg = await send_file_with_retry(
                        message, file_path, 'video', caption=f"@{bot_username}\n🔗 {normalized_url}",
                        thumbnail_path=thumbnail_path, status_message=status_message,
                        status_state=status_deleted_flag,
                    )
                    if sent_msg and sent_msg.video:
                        uploaded_file_ids.append(sent_msg.video.file_id)
                        file_type = 'video'
                
                if uploaded_file_ids:
                    cache_id = db.save_file_to_cache(normalized_url, uploaded_file_ids, file_type, message.from_user.id)
                    if cache_id and downloaded_file_info.get('cache_id') != cache_id:
                        db.cursor.execute("UPDATE downloaded_files SET cache_id = ? WHERE url = ?", (cache_id, normalized_url))
                        db.connection.commit()
                    if file_type == 'video' and sent_msg and cache_id:
                        await bot.edit_message_reply_markup(chat_id=message.chat.id, message_id=sent_msg.message_id, reply_markup=get_convert_keyboard(cache_id=cache_id, bot_username=bot_username))
                    if status_deleted_flag is not None: await delete_status_message_safe(status_message, status_deleted_flag)
                    return
            except Exception as e:
                if status_deleted_flag is not None: await delete_status_message_safe(status_message, status_deleted_flag)
                return
            finally:
                _end_file_operation(cached_operation)
        else:
            db.delete_downloaded_file(normalized_url)
    
    future = asyncio.Future()
    active_downloads[normalized_url] = future
    delivery_succeeded = False
    file_operation = None
    cleanup_requested = False
    global _last_activity_time
    _last_activity_time = time.time()
    
    try:
        try:
            files, task_dir = await _await_download_job(normalized_url, url_to_use, timeout=600.0)
            if task_dir:
                file_operation = _begin_file_operation(task_dir)
        except asyncio.TimeoutError:
            await message.answer("❌ مهلت دانلود تمام شد؛ دریافت فایل پس از ۶۰۰ ثانیه کامل نشد.")
            if not future.done(): future.set_result(([], None))
            if status_deleted_flag is not None: await delete_status_message_safe(status_message, status_deleted_flag)
            return
        except NameError as e:
            if '_ProgressState' in str(e): pass
            else: raise e
        
        if not files:
            await message.answer(f"❌ دانلود انجام نشد: {redact_url(url)}")
            future.set_result(([], None))
            if status_deleted_flag is not None: await delete_status_message_safe(status_message, status_deleted_flag)
            cleanup_requested = True
            return

        if _is_instagram_download_url(normalized_url):
            files = [path for path in files if _instagram_album_media_type(path)]
            files.sort(key=_natural_media_path_key)
        else:
            files.sort()
        if not files:
            await message.answer("❌ محتوای رسانه‌ای قابل پشتیبانی در این پست پیدا نشد.")
            future.set_result(([], None))
            if status_deleted_flag is not None: await delete_status_message_safe(status_message, status_deleted_flag)
            cleanup_requested = True
            return
        caption = f"@{bot_username}\n🔗 {normalized_url}"
        uploaded_file_ids =[]
        file_type = 'video'
        delivery_failed = False

        if len(files) == 1:
                file_path = files[0]
                ext = os.path.splitext(file_path)[1].lower()
                try:
                    sent_msg = None
                    if ext in['.jpg', '.jpeg', '.png', '.webp']:
                        sent_msg = await send_file_with_retry(
                            message, file_path, 'photo', caption, status_message=status_message,
                            status_state=status_deleted_flag,
                        )
                        if sent_msg and sent_msg.photo:
                            uploaded_file_ids.append(sent_msg.photo[-1].file_id)
                            file_type = 'photo'
                    elif ext in['.mp3', '.m4a', '.aac', '.ogg', '.wav', '.opus', '.flac']:
                        metadata, thumbnail_path = None, None
                        task_dir = os.path.dirname(file_path)
                        metadata_file = os.path.join(task_dir, 'metadata.json')
                        if os.path.exists(task_dir):
                            try:
                                for thumb_file in os.listdir(task_dir):
                                    if thumb_file.endswith(('.jpg', '.jpeg', '.png', '.webp')) and thumb_file != os.path.basename(file_path) and thumb_file != 'metadata.json':
                                        thumbnail_path = os.path.join(task_dir, thumb_file); break
                            except: pass
                        if os.path.exists(metadata_file):
                            try:
                                with open(metadata_file, 'r', encoding='utf-8') as f: metadata = json.load(f)
                            except: pass
                        if 'soundcloud.com' in normalized_url and thumbnail_path and os.path.exists(thumbnail_path):
                            try:
                                await send_with_progress(
                                    lambda upload_files: message.answer_photo(upload_files[0], caption=caption),
                                    [thumbnail_path], status_message=status_message,
                                    status_state=status_deleted_flag, label="📤 در حال ارسال تصویر...",
                                    task_tracker=_track_background_task,
                                )
                            except: pass
                        audio_kwargs = {'caption': caption}
                        if metadata:
                            audio_kwargs['title'] = metadata.get('title', 'Track')
                            audio_kwargs['performer'] = metadata.get('uploader', 'Unknown')
                        audio_paths = [file_path]
                        if thumbnail_path and os.path.exists(thumbnail_path):
                            audio_paths.append(thumbnail_path)
                        try:
                            sent_msg = await send_with_progress(
                                lambda upload_files: message.answer_audio(
                                    upload_files[0],
                                    **audio_kwargs,
                                    **({'thumbnail': upload_files[1]} if len(upload_files) > 1 else {}),
                                ),
                                audio_paths, status_message=status_message,
                                status_state=status_deleted_flag,
                                label="📤 در حال ارسال فایل صوتی...",
                                task_tracker=_track_background_task,
                            )
                        except TelegramNetworkError as e:
                            if 'timeout' in str(e).lower() or 'timed out' in str(e).lower():
                                await asyncio.sleep(5)
                                sent_msg = await send_with_progress(
                                    lambda upload_files: message.answer_audio(
                                        upload_files[0],
                                        **audio_kwargs,
                                        **({'thumbnail': upload_files[1]} if len(upload_files) > 1 else {}),
                                    ),
                                    audio_paths, status_message=status_message,
                                    status_state=status_deleted_flag,
                                    label="📤 در حال ارسال فایل صوتی...",
                                    task_tracker=_track_background_task,
                                )
                            else: raise
                        
                        if sent_msg and sent_msg.audio:
                            uploaded_file_ids.append(sent_msg.audio.file_id)
                            file_type = 'audio'
                            delivery_succeeded = True
                            if uploaded_file_ids:
                                cache_id_audio = db.save_file_to_cache(normalized_url, uploaded_file_ids, file_type, message.from_user.id)
                                if cache_id_audio and sent_msg:
                                    try: await bot.edit_message_reply_markup(chat_id=message.chat.id, message_id=sent_msg.message_id, reply_markup=get_convert_keyboard(cache_id=cache_id_audio, bot_username=bot_username))
                                    except: pass
                            # The local audio remains available until its SQLite expiry.
                    else:
                        file_size = os.path.getsize(file_path)
                        needs_compression = file_size > TELEGRAM_UPLOAD_LIMIT
                        optimized_path = file_path
                        
                        if needs_compression:
                            if status_message:
                                try: await status_message.edit_text(f"⏳ حجم ویدیو بیش از ۵۰ مگابایت است؛ در حال فشرده‌سازی...")
                                except: pass
                            async with optimization_semaphore:
                                optimized_path = await asyncio.to_thread(get_downloader().compress_video, file_path, task_dir, target_size_mb=COMPRESS_TARGET_MB)
                            if optimized_path and os.path.exists(optimized_path): file_path_to_send = optimized_path
                            else: file_path_to_send = file_path
                        else:
                            file_path_to_send = file_path
                        
                        thumbnail_path = await asyncio.to_thread(get_downloader().generate_thumbnail, file_path_to_send, task_dir, 1.0)
                        sent_msg = await send_file_with_retry(
                            message, file_path_to_send, 'video', caption, thumbnail_path=thumbnail_path,
                            status_message=status_message, status_state=status_deleted_flag,
                        )
                        if sent_msg and sent_msg.video:
                            uploaded_file_ids.append(sent_msg.video.file_id)
                            file_type = 'video'
                            # НЕ удаляем video сразу — храним 2 часа для быстрого convert/fix без bot.download_file

                    cache_id = None
                    if uploaded_file_ids:
                        cache_id = db.save_file_to_cache(normalized_url, uploaded_file_ids, file_type, message.from_user.id)
                        try: db.save_activity(message.from_user.id, 'download', source=normalized_url, text=f"{media_type if 'media_type' in locals() else file_type}", cache_id=cache_id)
                        except: pass
                        # Сохраняем локальный файл в БД для быстрого convert/fix (2 часа)
                        if 'task_dir' in locals() and task_dir and len(files) == 1:
                            try:
                                save_path = file_path_to_send if 'file_path_to_send' in locals() and file_path_to_send and os.path.exists(file_path_to_send) else file_path
                                if save_path and os.path.exists(save_path):
                                    file_size_db = os.path.getsize(save_path)
                                    ext_db = os.path.splitext(save_path)[1].lower()
                                    if ext_db in ['.jpg', '.jpeg', '.png', '.webp']: media_type_db = 'photo'
                                    elif ext_db in ['.mp3', '.m4a', '.aac', '.ogg', '.wav', '.opus', '.flac']: media_type_db = 'audio'
                                    else: media_type_db = 'video'
                                    db.save_downloaded_file(normalized_url, save_path, file_size_db, ext_db, media_type_db, task_dir, cache_id, expires_hours=2)
                            except Exception as e:
                                logger.warning(f"save_downloaded_file failed: {e}")
                        
                        if sent_msg and cache_id and file_type in ['video', 'audio']:
                            try: await bot.edit_message_reply_markup(chat_id=message.chat.id, message_id=sent_msg.message_id, reply_markup=get_convert_keyboard(cache_id=cache_id, bot_username=bot_username))
                            except: pass
                        if status_deleted_flag is not None: await delete_status_message_safe(status_message, status_deleted_flag)
                        # Не чистим task_dir сразу — храним 2 часа для быстрых convert/fix.
                        # cleanup_expired_files_periodically удалит после истечения срока.
                        # Очищаем только если это фото (для них convert не нужен)
                        if ENABLE_CLEANUP and file_type == 'photo' and 'task_dir' in locals() and task_dir:
                            cleanup_requested = True
                        unload_heavy_modules()
                        
                except TelegramEntityTooLarge as e:
                    db.delete_downloaded_file_for_task(normalized_url, task_dir)
                    await message.answer(f"❌ فایل برای ارسال در تلگرام بیش از حد بزرگ است.\n\nجزئیات: {str(e)}\n\nحجم فایل از محدودیت تلگرام بیشتر است (معمولاً ۵۰ مگابایت برای ویدیو).")
                    if status_deleted_flag is not None: await delete_status_message_safe(status_message, status_deleted_flag)
                    cleanup_requested = True
                except Exception as e:
                    db.delete_downloaded_file_for_task(normalized_url, task_dir)
                    await message.answer(f"❌ هنگام ارسال فایل خطایی رخ داد.\n\nجزئیات: {str(e)}")
                    if status_deleted_flag is not None: await delete_status_message_safe(status_message, status_deleted_flag)
                    cleanup_requested = True

        else:
                if 'soundcloud.com' in normalized_url:
                    audio_files = [f for f in files if os.path.splitext(f)[1].lower() in['.mp3', '.m4a', '.aac', '.ogg', '.wav', '.opus', '.flac']]
                    if audio_files:
                        file_path = audio_files[0]
                        metadata, thumbnail_path = None, None
                        task_dir = os.path.dirname(file_path)
                        metadata_file = os.path.join(task_dir, 'metadata.json')
                        if os.path.exists(metadata_file):
                            try:
                                with open(metadata_file, 'r', encoding='utf-8') as f: metadata = json.load(f)
                                for thumb_file in os.listdir(task_dir):
                                    if thumb_file.endswith(('.jpg', '.jpeg', '.png', '.webp')) and thumb_file != os.path.basename(file_path):
                                        thumbnail_path = os.path.join(task_dir, thumb_file); break
                            except: pass
                        audio_kwargs = {'caption': caption}
                        if metadata:
                            audio_kwargs['title'] = metadata.get('title', 'Track')
                            audio_kwargs['performer'] = metadata.get('uploader', 'Unknown')
                        audio_paths = [file_path]
                        if thumbnail_path and os.path.exists(thumbnail_path):
                            audio_paths.append(thumbnail_path)
                        try:
                            sent_msg = await send_with_progress(
                                lambda upload_files: message.answer_audio(
                                    upload_files[0],
                                    **audio_kwargs,
                                    **({'thumbnail': upload_files[1]} if len(upload_files) > 1 else {}),
                                ),
                                audio_paths, status_message=status_message,
                                status_state=status_deleted_flag,
                                label="📤 در حال ارسال فایل صوتی...",
                                task_tracker=_track_background_task,
                            )
                            if sent_msg and sent_msg.audio:
                                uploaded_file_ids.append(sent_msg.audio.file_id)
                                file_type = 'audio'
                                delivery_succeeded = True
                                if uploaded_file_ids: db.save_file_to_cache(normalized_url, uploaded_file_ids, file_type, message.from_user.id)
                                if status_deleted_flag is not None: await delete_status_message_safe(status_message, status_deleted_flag)
                                return
                        except Exception as e:
                            db.delete_downloaded_file_for_task(normalized_url, task_dir)
                            await message.answer(f"❌ هنگام ارسال فایل خطایی رخ داد.\n\nجزئیات: {str(e)}")
                            if status_deleted_flag is not None: await delete_status_message_safe(status_message, status_deleted_flag)
                            cleanup_requested = True
                            return
                
                carousel_media_types = []
                optimized_files_map = {}
                for i, file_path in enumerate(files):
                    ext = os.path.splitext(file_path)[1].lower()
                    if ext in['.mp4', '.mov', '.m4v', '.avi', '.mkv', '.webm']:
                        file_size = os.path.getsize(file_path)
                        if file_size > TELEGRAM_UPLOAD_LIMIT:
                            async with optimization_semaphore:
                                optimized_path = await asyncio.to_thread(get_downloader().compress_video, file_path, task_dir, target_size_mb=COMPRESS_TARGET_MB)
                            if optimized_path and os.path.exists(optimized_path): optimized_files_map[i] = optimized_path
                
                media_group =[]
                media_source_indices = []
                for i, file_path in enumerate(files):
                    ext = os.path.splitext(file_path)[1].lower()
                    media_caption = caption if i == 0 else None
                    if i in optimized_files_map: file_path = optimized_files_map[i]
                    if ext in ['.jpg', '.jpeg', '.png', '.webp']:
                        media_group.append(InputMediaPhoto(media=FSInputFile(file_path), caption=media_caption))
                        media_source_indices.append(i)
                        carousel_media_types.append('photo')
                    elif ext in['.mp4', '.mov', '.m4v', '.avi', '.mkv', '.webm']:
                        media_group.append(InputMediaVideo(media=FSInputFile(file_path), caption=media_caption))
                        media_source_indices.append(i)
                        carousel_media_types.append('video')
                
                all_media_paths = [item.media.path for item in media_group]
                upload_progress = UploadProgress(
                    all_media_paths,
                    status_message=status_message,
                    status_state=status_deleted_flag,
                    label="📤 در حال ارسال آلبوم...",
                    task_tracker=_track_background_task,
                )
                async with upload_progress:
                    media_offset = 0
                    for chunk in _chunk_telegram_media(media_group):
                        upload_chunk = [
                            item.model_copy(update={"media": upload_progress.input_file(item.media.path)})
                            for item in chunk
                        ]
                        try:
                            upload_progress.operation_started = True
                            sent_messages = await message.answer_media_group(upload_chunk)
                        except Exception as e:
                            delivery_failed = True
                            await upload_progress.fail(type(e).__name__)
                            await message.answer(f"❌ هنگام ارسال فایل خطایی رخ داد.\n\nجزئیات: {str(e)}")
                            if status_deleted_flag is not None: await delete_status_message_safe(status_message, status_deleted_flag)
                            cleanup_requested = True
                            break
                        for msg_idx, sent_msg in enumerate(sent_messages):
                            media_idx = media_offset + msg_idx
                            file_idx = media_source_indices[media_idx]
                            if sent_msg.photo:
                                uploaded_file_ids.append(sent_msg.photo[-1].file_id)
                                if ENABLE_CLEANUP and file_idx < len(files):
                                    try:
                                        if os.path.exists(files[file_idx]): os.remove(files[file_idx])
                                    except: pass
                            elif sent_msg.video:
                                uploaded_file_ids.append(sent_msg.video.file_id)
                                if ENABLE_CLEANUP and file_idx < len(files):
                                    if file_idx in optimized_files_map:
                                        try:
                                            if os.path.exists(optimized_files_map[file_idx]): os.remove(optimized_files_map[file_idx])
                                        except: pass
                                    try:
                                        if os.path.exists(files[file_idx]): os.remove(files[file_idx])
                                    except: pass
                        media_offset += len(chunk)
                
                if uploaded_file_ids and not delivery_failed:
                    delivery_succeeded = True
                    carousel_type = _encode_carousel_media_types(carousel_media_types)
                    db.save_file_to_cache(normalized_url, uploaded_file_ids, carousel_type, message.from_user.id)
                    file_type = carousel_type
                    if status_deleted_flag is not None: await delete_status_message_safe(status_message, status_deleted_flag)
                    if ENABLE_CLEANUP and 'task_dir' in locals() and task_dir:
                        await asyncio.sleep(1)
                        cleanup_requested = True
                elif delivery_failed:
                    db.delete_downloaded_file_for_task(normalized_url, task_dir)
        
        result = (None, None) if delivery_failed else (uploaded_file_ids, file_type)
        if not future.done(): future.set_result(result)
            
    except Exception as e:
        if 'task_dir' in locals() and task_dir:
            db.delete_downloaded_file_for_task(normalized_url, task_dir)
        if is_supported_url(url):
            friendly_error = "خطای داخلی سرویس. لطفاً دوباره تلاش کنید." if "partially initialized module" in str(e).lower() or "has no attribute" in str(e).lower() else "محتوا در دسترس نیست یا برای مشاهده به احراز هویت نیاز دارد؛ ممکن است ویدیو خصوصی باشد." if "requested content is not available" in str(e).lower() or "login required" in str(e).lower() or "private" in str(e).lower() else "به‌دلیل یک مشکل فنی دسترسی به فایل رسانه‌ای ممکن نشد." if "yt_dlp" in str(e).lower() or "pytubefix" in str(e).lower() else "دریافت فایل انجام نشد. لطفاً بعداً دوباره تلاش کنید."
            await message.answer(f"❌ هنگام پردازش خطایی رخ داد.\n\nدلیل: {friendly_error}\n\nURL: {redact_url(url)}")
        if not future.done(): future.set_result(([], None))
        if status_deleted_flag is not None: await delete_status_message_safe(status_message, status_deleted_flag)
        cleanup_requested = True
    finally:
        if not delivery_succeeded and 'task_dir' in locals() and task_dir:
            db.delete_downloaded_file_for_task(normalized_url, task_dir)
            cleanup_requested = True
        _end_file_operation(file_operation)
        if ENABLE_CLEANUP and cleanup_requested and 'task_dir' in locals() and task_dir:
            if delivery_succeeded:
                _schedule_directory_cleanup(task_dir)
            else:
                await _await_background_thread(get_downloader().cleanup, task_dir, kind="cleanup", name="failed-delivery-cleanup")
        _finish_active_download(normalized_url, future)
        if status_deleted_flag is not None: await delete_status_message_safe(status_message, status_deleted_flag)

@dp.message(F.video)
async def handle_video_file(message: types.Message):
    db.add_user(message.from_user)
    cache_id = db.save_file_to_cache(f"user_video_{message.from_user.id}_{message.message_id}",[message.video.file_id], 'video', message.from_user.id)
    bot_username = await get_bot_username()
    await message.answer("✅ فایل دریافت شد.", reply_markup=get_convert_keyboard(cache_id=cache_id, bot_username=bot_username))

@dp.message(F.audio | F.document)
async def handle_audio_file(message: types.Message):
    db.add_user(message.from_user)
    if message.audio: file_id = message.audio.file_id
    elif message.document:
        mime_type = message.document.mime_type or ""
        file_name = message.document.file_name or ""
        if not any(fmt in mime_type.lower() or fmt in file_name.lower() for fmt in['mp3', 'wav', 'ogg', 'm4a', 'aac', 'flac', 'opus']): return
        file_id = message.document.file_id
    else: return
    cache_id = db.save_file_to_cache(f"user_audio_{message.from_user.id}_{message.message_id}",[file_id], 'audio', message.from_user.id)
    bot_username = await get_bot_username()
    await message.answer("✅ فایل دریافت شد.", reply_markup=get_convert_keyboard(cache_id=cache_id, bot_username=bot_username))

def add_message_to_batch(user_id, message):
    current_time = time.time()
    with batch_lock:
        if user_id not in user_message_batches: user_message_batches[user_id] =[]
        is_rapid = (user_id in user_last_message_time and current_time - user_last_message_time[user_id] < 2.0)
        user_message_batches[user_id].append(message)
        user_last_message_time[user_id] = current_time
        if user_id in batch_timers: batch_timers[user_id].cancel()
        
        def run_process_batch():
            try:
                loop = get_main_loop()
                if loop and loop.is_running(): asyncio.run_coroutine_threadsafe(process_batch(user_id), loop).result()
                else:
                    new_loop = asyncio.new_event_loop()
                    asyncio.set_event_loop(new_loop)
                    new_loop.run_until_complete(process_batch(user_id))
                    new_loop.close()
            except: pass
            
        if message.content_type in['voice', 'video_note'] or not (is_rapid or len(user_message_batches[user_id]) >= BATCH_MAX_SIZE):
            timer = threading.Timer(BATCH_TIMEOUT, run_process_batch)
            batch_timers[user_id] = timer
            timer.start()
        else: run_process_batch()

async def process_batch(user_id):
    with batch_lock:
        if user_id not in user_message_batches or not user_message_batches[user_id]: return
        messages = user_message_batches[user_id].copy()
        user_message_batches[user_id] =[]
        if user_id in batch_timers:
            batch_timers[user_id].cancel()
            del batch_timers[user_id]
    if not messages: return
    user_last_message_time[user_id] = time.time()
    
    voice_messages, text_messages, other_messages = [], [],[]
    for msg in messages:
        if msg.content_type in ['voice', 'video_note']: voice_messages.append(msg)
        elif msg.content_type == 'text': text_messages.append(msg)
        else: other_messages.append(msg)
    
    if voice_messages:
        voice_messages.sort(key=lambda msg: msg.message_id)
        await process_voice_batch(voice_messages)

async def process_voice_batch(voice_messages):
    if not voice_messages: return
    first_message = voice_messages[0]
    status_msg = await first_message.answer(f"🎙️ در حال پردازش {len(voice_messages)} پیام...[░░░░░░░░░░] 0%")
    upload_status_state = {}
    try:
        await status_msg.edit_text(f"🎙️ در حال دریافت {len(voice_messages)} فایل... [██░░░░░░░░] 20%")
        downloaded_files, file_unique_ids, file_ids, voice_types = [],[],[],[]
        for i, message in enumerate(voice_messages):
            if message.content_type == 'voice': file_content, input_extension = message.voice, 'ogg'
            elif message.content_type == 'video_note': file_content, input_extension = message.video_note, 'mp4'
            else: continue
            file_info = await bot.get_file(file_content.file_id)
            temp_input_path = os.path.join(tempfile.gettempdir(), f"{file_content.file_unique_id}_{i}_{message.message_id}.{input_extension}")
            await bot.download_file(file_info.file_path, destination=temp_input_path)
            downloaded_files.append(temp_input_path)
            file_unique_ids.append(file_content.file_unique_id)
            file_ids.append(file_content.file_id)
            voice_types.append(message.content_type)
        
        if _stt_api_enabled():
            # dreamASR принимает ogg/mp4 напрямую и сам всё конвертирует —
            # локальная pydub-«оптимизация» на одноядерном сервере только жгла CPU.
            await status_msg.edit_text(f"🎙️ در حال ارسال به dreamASR... [████░░░░░░] 40%")
            audio_files = list(downloaded_files)
        else:
            await status_msg.edit_text(f"🎙️ در حال بهینه‌سازی صدا... [████░░░░░░] 40%")
            from pydub import AudioSegment
            audio_files =[]
            for temp_input_path in downloaded_files:
                audio = AudioSegment.from_file(temp_input_path, format=temp_input_path.split('.')[-1])
                audio = audio.normalize().high_pass_filter(80)
                temp_audio_path = temp_input_path.replace(f".{temp_input_path.split('.')[-1]}", ".wav")
                audio.set_frame_rate(16000).set_channels(1).set_sample_width(2).export(temp_audio_path, format="wav", parameters=["-ac", "1", "-ar", "16000", "-acodec", "pcm_s16le"])
                audio_files.append(temp_audio_path)
        unload_heavy_modules()
        
        await status_msg.edit_text(f"🎙️ در حال پیاده‌سازی گفتار در {len(voice_messages)} پیام... [██████░░░░] 60%")
        with ThreadPoolExecutor(max_workers=min(len(audio_files), 16)) as executor:
            future_to_index = {executor.submit(transcribe_audio_segments, af): i for i, af in enumerate(audio_files)}
            transcribed_texts = [None] * len(audio_files)
            for future in future_to_index:
                try: transcribed_texts[future_to_index[future]] = future.result()
                except: transcribed_texts[future_to_index[future]] = ""
        
        await status_msg.edit_text(f"📝 در حال ادغام نتیجه‌ها... [████████░░] 80%")
        combined_text, valid_transcriptions = "", 0
        for i, (text, message) in enumerate(zip(transcribed_texts, voice_messages)):
            if text and text.strip():
                message_type = "پیام صوتی" if message.content_type == 'voice' else "پیام ویدیویی"
                combined_text += f"\n\n--- {message_type} {i+1} ---\n{text}"
                valid_transcriptions += 1
        combined_text = combined_text.strip()
        
        if not combined_text or valid_transcriptions == 0:
            await status_msg.edit_text("❌ گفتار هیچ‌یک از پیام‌ها شناسایی نشد. لطفاً دوباره ضبط کنید.")
            return
        
        user_id = first_message.from_user.id
        for file_unique_id, text, file_id, voice_type in zip(file_unique_ids, transcribed_texts, file_ids, voice_types):
            if text and text.strip():
                db.save_transcription(file_unique_id, user_id, text, file_id=file_id, voice_type=voice_type)
                try: db.save_activity(user_id, 'transcription', source=file_unique_id, text=text, file_id=file_id, voice_type=voice_type)
                except: pass
        
        await status_msg.edit_text(f"✅ پردازش کامل شد![██████████] 100%")
        
        count = len(voice_messages)
        message_count_text = f"{count} پیام"
        
        markup = None
        if len(voice_messages) > 1 and file_unique_ids:
            ids_str = ','.join(file_unique_ids)
            callback_data = f"batch_summarize:{ids_str}"
            clean_cb = f"batch_clean:{ids_str}"
            if len(callback_data) <= 64 and len(clean_cb) <= 64:
                markup = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="خلاصهٔ کلی", callback_data=callback_data), InlineKeyboardButton(text="پاک‌سازی متن", callback_data=clean_cb)]])
            else:
                user_id_batch = first_message.from_user.id
                batch_id = db.save_batch_summary(user_id_batch, combined_text)
                if batch_id:
                    callback_data = f"batch_summarize:B{batch_id}"
                    clean_cb = f"batch_clean:B{batch_id}"
                    if len(callback_data) <= 64 and len(clean_cb) <= 64:
                        markup = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="خلاصهٔ کلی", callback_data=callback_data), InlineKeyboardButton(text="پاک‌سازی متن", callback_data=clean_cb)]])
        elif file_unique_ids:
            single_id = file_unique_ids[0]
            if len(f"summarize:{single_id}") <= 64:
                markup = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="خلاصه‌سازی", callback_data=f"summarize:{single_id}"), InlineKeyboardButton(text="پاک‌سازی متن", callback_data=f"clean:{single_id}")]])

        full_text = f"<b>📝 متن پیاده‌سازی‌شدهٔ {message_count_text}:</b>\n{combined_text}"
        if len(full_text) > MAX_MESSAGE_LENGTH:
            txt_filename = f"transcription_batch_{int(time.time())}.txt"
            txt_path = os.path.join("downloads", txt_filename)
            os.makedirs("downloads", exist_ok=True)
            with open(txt_path, 'w', encoding='utf-8') as f:
                f.write(f"متن پیاده‌سازی‌شدهٔ {message_count_text}\nتاریخ: {time.strftime('%Y-%m-%d %H:%M:%S')}\n" + "="*50 + "\n" + combined_text)
            with open(txt_path, 'rb') as f:
                await send_with_progress(
                    lambda files: first_message.answer_document(
                        files[0], caption=f"📝 متن پیاده‌سازی‌شدهٔ {message_count_text}\n\nاندازهٔ کل: {len(combined_text)} نویسه\nفایل به‌دلیل محدودیت‌های تلگرام ایجاد شد",
                        reply_to_message_id=first_message.message_id, reply_markup=markup,
                    ),
                    [txt_path], status_message=status_msg, status_state=upload_status_state,
                    label="📤 در حال ارسال متن پیاده‌سازی‌شده...", task_tracker=_track_background_task,
                )
            os.remove(txt_path)
        else:
            try: await first_message.answer(text=full_text, parse_mode="HTML", reply_to_message_id=first_message.message_id, reply_markup=markup)
            except Exception as e: await first_message.answer(f"📝 متن پیاده‌سازی‌شدهٔ {message_count_text}:\n{combined_text}", reply_to_message_id=first_message.message_id, reply_markup=markup)
            
        if not upload_status_state.get("preserve_upload_result"):
            try: await status_msg.delete()
            except: pass
        for file_path in downloaded_files + audio_files:
            if os.path.exists(file_path):
                try: os.remove(file_path)
                except: pass
    except Exception as e:
        await status_msg.edit_text(f"❌ هنگام پردازش دستهٔ پیام‌های صوتی خطایی رخ داد: {str(e)}")

@dp.message(F.photo)
async def handle_photo(message: types.Message):
    db.add_user(message.from_user)
    try:
        photo = message.photo[-1]
        file_info = await bot.get_file(photo.file_id)
        downloaded_file = await bot.download_file(file_info.file_path)
        photo_data = downloaded_file if isinstance(downloaded_file, bytes) else downloaded_file.read() if hasattr(downloaded_file, 'read') else bytes(downloaded_file)
        qr_text = decode_qr_code(photo_data)
        if qr_text:
            try: db.save_activity(message.from_user.id, 'qr-decode', source='photo', text=qr_text[:2000])
            except: pass
            return await message.answer(f"📱 **متن کد QR:**\n\n`{qr_text}`", parse_mode="Markdown")
        
        caption = message.caption
        if caption:
            urls = re.findall(URL_PATTERN, caption)
            if urls:
                urls =[u if u.startswith(('http://', 'https://')) else 'https://'+u for u in urls]
                bot_username = await get_bot_username()
                filtered_urls =[u for u in urls if is_supported_url(u) and f't.me/{bot_username}' not in u.lower() and f'telegram.me/{bot_username}' not in u.lower()]
                if filtered_urls:
                    status_msg = await message.answer("⏳ در حال دانلود...")
                    status_deleted_flag = {'deleted': False}
                    for url in filtered_urls: await process_single_url(message, url, status_msg, status_deleted_flag)
                    try: await delete_status_message_safe(status_msg, status_deleted_flag)
                    except: pass
    except: pass

@dp.message(F.voice | F.video_note)
async def handle_voice_or_video_note(message: types.Message):
    db.add_user(message.from_user)
    add_message_to_batch(message.from_user.id, message)

def _resolve_transcription_payload(payload: str, user_id: int):
    """Возвращает текст расшифровки по payload кнопки (одиночной или батч-кнопки)."""
    if not payload:
        return None
    if payload.startswith("B"):
        try:
            batch_id = int(payload[1:])
        except:
            return None
        return db.get_batch_summary(batch_id)
    if payload.startswith("conv_"):
        return db.get_transcription(payload, user_id)
    fids = [f.strip() for f in payload.split(",") if f.strip()]
    if not fids:
        return None
    texts = []
    for fid in fids:
        t = db.get_transcription(fid, user_id)
        if t and len(t.strip()) > 10:
            texts.append(t)
    if not texts:
        return None
    return "\n\n".join(f"--- پیام {i+1} ---\n{t}" for i, t in enumerate(texts))

@dp.callback_query(F.data.startswith("summarize:"))
async def handle_summarize_callback(callback: CallbackQuery):
    try:
        payload = callback.data.split(":", 1)[1] if ":" in callback.data else ""
        transcribed_text = _resolve_transcription_payload(payload, callback.from_user.id)
        if not transcribed_text: return await callback.answer("❌ متن موردنیاز برای خلاصه‌سازی پیدا نشد.", show_alert=True)
        await callback.answer("📝 در حال تهیهٔ خلاصه...")
        summary_msg = await callback.message.answer("📝 در حال تهیهٔ خلاصه...")
        summary = await generate_summary(transcribed_text)
        if summary.startswith("❌"): await summary_msg.edit_text(summary)
        else:
            await summary_msg.edit_text(f"<b>📝 خلاصه:</b>\n\n{summary}", parse_mode="HTML")
            try: db.save_activity(callback.from_user.id, 'summary', source=payload, text=summary)
            except: pass
    except Exception as e: await callback.answer(f"❌ هنگام تهیهٔ خلاصه خطایی رخ داد: {str(e)}", show_alert=True)

@dp.callback_query(F.data.startswith("batch_summarize:"))
async def handle_batch_summarize_callback(callback: CallbackQuery):
    try:
        payload = callback.data.split(":", 1)[1] if ":" in callback.data else ""
        combined_text = _resolve_transcription_payload(payload, callback.from_user.id)
        if not combined_text: return await callback.answer("❌ متنی برای خلاصه‌سازی پیدا نشد.", show_alert=True)
        await callback.answer("📝 در حال تهیهٔ خلاصهٔ کلی...")
        summary_msg = await callback.message.answer("📝 در حال تهیهٔ خلاصهٔ کلی...")
        summary = await generate_summary(combined_text)
        if summary.startswith("❌"): await summary_msg.edit_text(summary)
        else:
            await summary_msg.edit_text(f"<b>📝 خلاصهٔ کلی:</b>\n\n{summary}", parse_mode="HTML")
            try: db.save_activity(callback.from_user.id, 'summary', source=payload, text=summary)
            except: pass
    except Exception as e: await callback.answer(f"❌ هنگام تهیهٔ خلاصهٔ کلی خطایی رخ داد: {str(e)}", show_alert=True)

@dp.callback_query(F.data.startswith("clean:"))
async def handle_clean_callback(callback: CallbackQuery):
    try:
        payload = callback.data.split(":", 1)[1] if ":" in callback.data else ""
        text = _resolve_transcription_payload(payload, callback.from_user.id)
        if not text: return await callback.answer("❌ متن پیدا نشد.", show_alert=True)
        await callback.answer("🧹 در حال پاک‌سازی متن...")
        clean_msg = await callback.message.answer("🧹 در حال پاک‌سازی متن...")
        cleaned = await generate_clean_text(text)
        if cleaned.startswith("❌"): await clean_msg.edit_text(cleaned)
        else:
            await clean_msg.edit_text(f"<b>✨ متن پاک‌سازی شد:</b>\n\n{cleaned}", parse_mode="HTML")
            try: db.save_activity(callback.from_user.id, 'clean', source=payload, text=cleaned)
            except: pass
    except Exception as e: await callback.answer(f"❌ جزئیات: {str(e)}", show_alert=True)

@dp.callback_query(F.data.startswith("batch_clean:"))
async def handle_batch_clean_callback(callback: CallbackQuery):
    try:
        payload = callback.data.split(":", 1)[1] if ":" in callback.data else ""
        combined_text = _resolve_transcription_payload(payload, callback.from_user.id)
        if not combined_text: return await callback.answer("❌ متنی پیدا نشد.", show_alert=True)
        await callback.answer("🧹 در حال پاک‌سازی متن...")
        clean_msg = await callback.message.answer("🧹 در حال پاک‌سازی متن...")
        cleaned = await generate_clean_text(combined_text)
        if cleaned.startswith("❌"): await clean_msg.edit_text(cleaned)
        else:
            await clean_msg.edit_text(f"<b>✨ متن پاک‌سازی شد:</b>\n\n{cleaned}", parse_mode="HTML")
            try: db.save_activity(callback.from_user.id, 'clean', source=payload, text=cleaned)
            except: pass
    except Exception as e: await callback.answer(f"❌ جزئیات: {str(e)}", show_alert=True)

@dp.message(F.text)
async def handle_text(message: types.Message):
    if not _accepting_work:
        return
    db.add_user(message.from_user)
    text = message.text.strip()
    
    if len(text) > 20 and (text.startswith('BAAC') or text.startswith('CAA') or text.startswith('AgAC') or text.startswith('BQAC') or text.startswith('AwAC') or '_' in text or '-' in text):
        file_operation = None
        file_path = None
        try:
            file = await bot.get_file(text)
            if file:
                status_msg = await message.answer("📥 در حال دریافت فایل...")
                upload_status_state = {}
                file_path = f"downloads/temp_{uuid.uuid4()}/{file.file_path.split('/')[-1]}"
                os.makedirs(os.path.dirname(file_path), exist_ok=True)
                file_operation = _begin_file_operation(os.path.dirname(file_path))
                await bot.download_file(file.file_path, file_path)
                
                file_ext = os.path.splitext(file_path)[1].lower()
                is_voice = text.startswith('AwACAgI')
                if is_voice and not file_ext: file_ext = '.oga'
                file_size_mb = os.path.getsize(file_path) / (1024 * 1024)
                
                sent_msg, file_type, file_id_result, uploaded_file_ids, bot_username = None, None, None,[], await get_bot_username()
                
                if is_voice or file_ext in ['.oga']:
                    file_type = 'audio'
                    try:
                        sent_msg = await message.answer_voice(text, caption=f"🎤 پیام صوتی ({file_size_mb:.2f} مگابایت)")
                        if sent_msg and sent_msg.voice: uploaded_file_ids.append(sent_msg.voice.file_id)
                    except:
                        sent_msg = await send_with_progress(
                            lambda files: message.answer_audio(files[0], caption=f"🎤 پیام صوتی ({file_size_mb:.2f} مگابایت)"),
                            [file_path], status_message=status_msg, status_state=upload_status_state,
                            label="📤 در حال ارسال پیام صوتی...", task_tracker=_track_background_task,
                        )
                        if sent_msg and sent_msg.audio: uploaded_file_ids.append(sent_msg.audio.file_id)
                elif file_ext in ['.mp4', '.mov', '.avi', '.webm']:
                    file_type = 'video'
                    thumbnail_path = await asyncio.to_thread(get_downloader().generate_thumbnail, file_path, os.path.dirname(file_path), 1.0)
                    video_paths = [file_path]
                    if thumbnail_path and os.path.exists(thumbnail_path):
                        video_paths.append(thumbnail_path)
                    sent_msg = await send_with_progress(
                        lambda files: message.answer_video(
                            video=files[0], caption=f"📹 فایل ویدیویی ({file_size_mb:.2f} مگابایت)",
                            supports_streaming=True,
                            **({'thumbnail': files[1]} if len(files) > 1 else {}),
                        ),
                        video_paths, status_message=status_msg, status_state=upload_status_state,
                        label="📤 در حال ارسال ویدیو...", task_tracker=_track_background_task,
                    )
                    if sent_msg and sent_msg.video: uploaded_file_ids.append(sent_msg.video.file_id)
                elif file_ext in['.mp3', '.wav', '.ogg', '.oga', '.m4a', '.aac', '.opus', '.flac']:
                    file_type = 'audio'
                    sent_msg = await send_with_progress(
                        lambda files: message.answer_audio(files[0], caption=f"🎵 فایل صوتی ({file_size_mb:.2f} مگابایت)"),
                        [file_path], status_message=status_msg, status_state=upload_status_state,
                        label="📤 در حال ارسال فایل صوتی...", task_tracker=_track_background_task,
                    )
                    if sent_msg and sent_msg.audio: uploaded_file_ids.append(sent_msg.audio.file_id)
                elif file_ext in['.jpg', '.jpeg', '.png', '.webp', '.gif']:
                    file_type = 'photo'
                    sent_msg = await send_with_progress(
                        lambda files: message.answer_photo(files[0], caption=f"🖼️ تصویر ({file_size_mb * 1024:.2f} کیلوبایت)"),
                        [file_path], status_message=status_msg, status_state=upload_status_state,
                        label="📤 در حال ارسال تصویر...", task_tracker=_track_background_task,
                    )
                    if sent_msg and sent_msg.photo: uploaded_file_ids.append(sent_msg.photo[-1].file_id)
                else:
                    file_type = 'document'
                    sent_msg = await send_with_progress(
                        lambda files: message.answer_document(files[0], caption=f"📄 فایل ({file_size_mb:.2f} مگابایت)"),
                        [file_path], status_message=status_msg, status_state=upload_status_state,
                        label="📤 در حال ارسال فایل...", task_tracker=_track_background_task,
                    )
                    if sent_msg and sent_msg.document: uploaded_file_ids.append(sent_msg.document.file_id)
                
                if uploaded_file_ids and file_type in ['video', 'audio']:
                    cache_id = db.save_file_to_cache(f"file_id:{text}", uploaded_file_ids, file_type, message.from_user.id)
                    if cache_id and sent_msg:
                        try: await bot.edit_message_reply_markup(chat_id=message.chat.id, message_id=sent_msg.message_id, reply_markup=get_convert_keyboard(cache_id=cache_id, bot_username=bot_username))
                        except: pass
                
                if not upload_status_state.get("preserve_upload_result"):
                    try: await status_msg.delete()
                    except: pass
                try:
                    if os.path.exists(file_path): os.remove(file_path)
                    if os.path.exists(os.path.dirname(file_path)): os.rmdir(os.path.dirname(file_path))
                except: pass
                _end_file_operation(file_operation)
                file_operation = None
                return
        except: pass
        finally:
            if file_operation:
                _end_file_operation(file_operation)
                if file_path:
                    _schedule_directory_cleanup(os.path.dirname(file_path))

    urls = re.findall(URL_PATTERN, message.text)
    if not urls: return await message.answer("📎 پیوندی از پلتفرم‌های پشتیبانی‌شده یا شناسهٔ فایل تلگرام را بفرست.")
    
    urls =[u if u.startswith(('http://', 'https://')) else 'https://'+u for u in urls]
    bot_username = await get_bot_username()
    filtered_urls =[u for u in urls if is_supported_url(u) and f't.me/{bot_username}' not in u.lower() and f'telegram.me/{bot_username}' not in u.lower()]
    unsupported_urls =[u for u in urls if not is_supported_url(u)]
    
    if unsupported_urls: return await message.answer("📎 یکی از پیوندهای پلتفرم‌های پشتیبانی‌شده را بفرست:\n\n📱 Instagram (پست، ریلز و استوری)\n🎵 TikTok\n🎥 YouTube (ویدیو و Shorts)\n🎵 SoundCloud")
    if not filtered_urls: return
    
    unique_urls, seen_normalized =[], set()
    for url in filtered_urls:
        norm = normalize_url(url)
        if norm not in seen_normalized:
            seen_normalized.add(norm)
            unique_urls.append(url)
    
    status_message = await message.answer("⏳ در حال دانلود...") if message.chat.type == 'private' else None
    status_deleted_flag = {'deleted': False}
    # One Telegram message cannot display several concurrent byte counters
    # without the uploads overwriting one another, so keep batch status generic.
    progress_status_message = status_message if len(unique_urls) == 1 else None
    tasks =[asyncio.create_task(process_single_url(message, url, progress_status_message, status_deleted_flag)) for url in unique_urls]
    if tasks:
        try: await asyncio.gather(*tasks, return_exceptions=True)
        except: pass
    if len(unique_urls) > 1 and status_message:
        await delete_status_message_safe(status_message, status_deleted_flag)

async def cleanup_expired_files_periodically():
    while True:
        await asyncio.sleep(3600)
        await _await_background_thread(get_db().cleanup_expired_files, kind="cleanup", name="expired-file-cleanup")

_last_activity_time = None
_restart_cooldown = 0

async def cleanup_downloads_when_idle():
    while True:
        await asyncio.sleep(300)
        await _await_background_thread(cleanup_downloads_once, kind="cleanup", name="idle-download-cleanup")

async def smart_restart_monitor():
    global _last_activity_time, _restart_cooldown
    try: import psutil
    except: return
    while True:
        try:
            await asyncio.sleep(60)
            process = psutil.Process()
            memory_mb = process.memory_info().rss / (1024 * 1024)
            memory_percent = psutil.virtual_memory().percent
            should_restart = False
            
            time_since_last_activity = time.time() - _last_activity_time if _last_activity_time else float('inf')
            time_since_last_restart = time.time() - _restart_cooldown
            
            if not _has_active_download_work() and time_since_last_activity > 600: should_restart = True
            elif not _has_active_download_work() and memory_mb > 150: should_restart = True
            elif not _has_active_download_work() and memory_percent > 85: should_restart = True
            if should_restart and time_since_last_restart < 1800: should_restart = False
            
            if should_restart:
                if await _request_coordinated_restart():
                    return
        except asyncio.CancelledError:
            raise
        except Exception:
            await asyncio.sleep(60)

async def _request_coordinated_restart():
    global _accepting_work
    if _has_active_download_work():
        return False
    _accepting_work = False
    try:
        await dp.stop_polling()
    except Exception:
        pass
    return True

async def _on_dispatcher_shutdown(**_kwargs):
    await graceful_shutdown()

dp.shutdown.register(_on_dispatcher_shutdown)

async def main():
    set_main_loop(asyncio.get_event_loop())
    await get_bot_username()
    global _last_activity_time, _restart_cooldown
    _last_activity_time = time.time()
    _restart_cooldown = time.time()
    
    try: await _await_background_thread(_cleanup_stale_api_dirs, kind="cleanup", name="stale-api-cleanup")
    except Exception: pass
    
    async def delayed_background_tasks():
        await asyncio.sleep(300)
        _spawn_background_task(cleanup_expired_files_periodically(), kind="service", name="expired-file-cleanup-service")
        _spawn_background_task(cleanup_downloads_when_idle(), kind="service", name="idle-cleanup-service")
        _spawn_background_task(smart_restart_monitor(), kind="service", name="smart-restart-service")
        _spawn_background_task(_cleanup_periodically(), kind="service", name="api-cleanup-service")
        try: await _await_background_thread(get_db().cleanup_expired_files, kind="cleanup", name="startup-expiry-cleanup")
        except Exception: pass
    
    _spawn_background_task(delayed_background_tasks(), kind="service", name="delayed-background-services")
    await bot.delete_webhook(drop_pending_updates=True)
    try:
        await dp.start_polling(bot)
    finally:
        await graceful_shutdown()

def run_flask_api():
    time.sleep(2)
    try:
        try:
            from waitress import serve
            serve(app, host='127.0.0.1', port=5030, threads=8)
        except ImportError:
            app.run(host='127.0.0.1', port=5030, debug=False, use_reloader=False, threaded=True)
    except Exception as e:
        logger.error(f"Flask API failed to start: {e}", exc_info=True)

if __name__ == "__main__":
    if ENABLE_API:
        threading.Thread(target=run_flask_api, daemon=True).start()
    try: asyncio.run(main())
    except KeyboardInterrupt: pass
    except Exception as e: logger.error(f"Bot crashed ({type(e).__name__})")
