#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
MCP-сервер «Download API» для ИИ-агентов.

Даёт ИИ-агентам доступ к нашему сервису скачивания контента
(download.ebalo.lol / download.dreampartners.online) как к набору инструментов
в стандарте Model Context Protocol (MCP, https://modelcontextprotocol.io).

Инструменты:
  * download_content    — скачать контент по ссылке (Instagram/TikTok/YouTube/SoundCloud),
                          опционально сконвертировать в MP3 / голосовое / «кружок»
  * transcribe_media    — распознать речь из аудио/видео в текст (по ссылке или файлу)
  * summarize_text      — ИИ-саммари текста
  * clean_text          — привести «грязный» текст распознавания в порядок
  * generate_qr         — создать QR-код (возвращает картинку PNG)
  * decode_qr           — распознать QR-код с картинки (по файлу или ссылке)
  * get_status          — проверка здоровья сервиса
  * supported_platforms — какие площадки и форматы поддерживаются

Транспорт:
  * streamable-http (по умолчанию) — удалённый доступ для агентов.
    Слушает 127.0.0.1:5031, наружу отдаётся через nginx:
    https://download.ebalo.lol/mcp
  * stdio — для локальных агентов (Claude Desktop, Cursor и т.п.):
    python mcp_server.py stdio

Переменные окружения:
  DOWNLOAD_API_BASE     — базовый URL нашего API (по умолчанию http://127.0.0.1:5030)
  DOWNLOAD_PUBLIC_BASE  — публичный базовый URL для прямых ссылок на файлы
                          (по умолчанию https://download.ebalo.lol)
  DOWNLOAD_MCP_PORT     — порт HTTP-транспорта (по умолчанию 5031)
  DOWNLOAD_HTTP_TIMEOUT — таймаут вызова API в секундах (по умолчанию 280)
"""
import io
import mimetypes
import os
import sys
import urllib.parse

import requests

from mcp.server.fastmcp import FastMCP, Image
from mcp.server.transport_security import TransportSecuritySettings

API_BASE = os.environ.get("DOWNLOAD_API_BASE", "http://127.0.0.1:5030")
PUBLIC_BASE = os.environ.get("DOWNLOAD_PUBLIC_BASE", "https://download.ebalo.lol")
HTTP_TIMEOUT = int(os.environ.get("DOWNLOAD_HTTP_TIMEOUT", "280"))

SUPPORTED_FORMATS = ("original", "mp3", "voice", "note")
SUPPORTED_PLATFORMS = (
    "Instagram (پست‌ها، ریلزها، استوری‌ها و IGTV)",
    "TikTok (ویدیو و مجموعه‌عکس)",
    "YouTube (ویدیو، Shorts و صدا)",
    "SoundCloud (قطعه‌های صوتی)",
)

mcp = FastMCP(
    "Download API",
    host=os.environ.get("DOWNLOAD_MCP_HOST", "127.0.0.1"),
    port=int(os.environ.get("DOWNLOAD_MCP_PORT", "5031")),
    transport_security=TransportSecuritySettings(
        enable_dns_rebinding_protection=True,
        allowed_hosts=[
            "127.0.0.1", "127.0.0.1:*",
            "localhost", "localhost:*",
            "[::1]", "[::1]:*",
            "download.ebalo.lol", "download.ebalo.lol:*",
            "download.dreampartners.online", "download.dreampartners.online:*",
        ],
        allowed_origins=[
            "https://download.ebalo.lol",
            "https://download.dreampartners.online",
            "http://localhost:*",
        ],
    ),
)


def _http_json(resp):
    try:
        return resp.json()
    except Exception:
        return {}


def _api_json(path, payload):
    return requests.post(API_BASE + path, json=payload, timeout=HTTP_TIMEOUT)


def _api_form(path, fields, files):
    return requests.post(API_BASE + path, data=fields, files=files, timeout=HTTP_TIMEOUT)


def _raise_api_error(resp, data):
    raise ValueError(data.get("error") or f"HTTP {resp.status_code} ({resp.reason})")


@mcp.tool(description="وضعیت و در دسترس بودن سرویس دانلود را بررسی می‌کند.")
def get_status() -> dict:
    try:
        resp = requests.get(API_BASE + "/health", timeout=10)
    except Exception as e:
        raise ValueError(f"سرویس در دسترس نیست: {e}") from None
    return {"success": True, "http_status": resp.status_code, "data": _http_json(resp)}


@mcp.tool(description="پلتفرم‌ها و قالب‌های پشتیبانی‌شدهٔ سرویس دانلود را نمایش می‌دهد.")
def supported_platforms() -> dict:
    return {
        "success": True,
        "platforms": list(SUPPORTED_PLATFORMS),
        "formats": list(SUPPORTED_FORMATS),
        "formats_help": {
            "original": "فایل اصلی بدون تبدیل",
            "mp3": "تبدیل صدا به MP3",
            "voice": "پیام صوتی (ogg/opus)",
            "note": "ویدیوی گرد (mp4)",
        },
    }


@mcp.tool(
    description=(
        "محتوا را از طریق پیوند دانلود می‌کند. Instagram، TikTok، YouTube و SoundCloud پشتیبانی می‌شوند. "
        "فهرست فایل‌ها را همراه با پیوند مستقیم دانلود برمی‌گرداند."
    )
)
def download_content(url: str, format: str = "original") -> dict:
    url = (url or "").strip()
    if not url:
        raise ValueError("لطفاً پیوند را وارد کنید (url). نمونه: https://www.instagram.com/reel/...")
    if format not in SUPPORTED_FORMATS:
        raise ValueError(
            f"قالب «{format}» پشتیبانی نمی‌شود. قالب‌های در دسترس: {', '.join(SUPPORTED_FORMATS)}"
        )
    try:
        resp = _api_json("/api/download", {"url": url, "format": format})
    except requests.exceptions.Timeout:
        raise ValueError(
            "پاسخ سرویس دانلود به‌موقع نرسید. شاید محتوا بیش از حد بزرگ است؛ دوباره تلاش کنید یا قالب دیگری را انتخاب کنید."
        ) from None
    except Exception as e:
        raise ValueError(f"ارتباط با سرویس دانلود برقرار نشد: {e}") from None
    data = _http_json(resp)
    if resp.status_code >= 400 or not data.get("success"):
        _raise_api_error(resp, data)
    files = data.get("files", [])
    for f in files:
        if f.get("url", "").startswith("/"):
            f["url"] = PUBLIC_BASE + f["url"]
    return {
        "success": True,
        "task_id": data.get("task_id"),
        "files": files,
        "hint": "فیلد files[].url پیوند مستقیم فایل است؛ می‌توانید آن را به کاربر بدهید یا فایل را دانلود کنید.",
    }


@mcp.tool(
    description=(
        "گفتار را از فایل صوتی یا ویدیویی پیاده‌سازی می‌کند. file_path فایل محلی را وارد کنید."
    )
)
def transcribe_media(url: str = "", file_path: str = "") -> dict:
    url = (url or "").strip()
    file_path = (file_path or "").strip()
    if url:
        raise ValueError("پیاده‌سازی گفتار از طریق پیوند غیرفعال است؛ file_path فایل محلی را وارد کنید.")
    if not url and not file_path:
        raise ValueError("لطفاً file_path فایل محلی را وارد کنید.")
    try:
        if file_path:
            if not os.path.exists(file_path):
                raise ValueError(f"فایل پیدا نشد: {file_path}")
            mime, _ = mimetypes.guess_type(file_path)
            name = os.path.basename(file_path)
            with open(file_path, "rb") as f:
                resp = _api_form(
                    "/api/transcribe", {}, {"file": (name, f, mime or "application/octet-stream")}
                )
        else:
            resp = _api_json("/api/transcribe", {"url": url})
    except requests.exceptions.Timeout:
        raise ValueError("پاسخ سرویس به‌موقع نرسید؛ شاید فایل رسانه‌ای طولانی است.") from None
    except ValueError:
        raise
    except Exception as e:
        raise ValueError(f"ارتباط با سرویس برقرار نشد: {e}") from None
    data = _http_json(resp)
    if resp.status_code >= 400 or not data.get("success"):
        _raise_api_error(resp, data)
    return {"success": True, "text": data.get("text", "")}


@mcp.tool(description="از متن، خلاصه‌ای کوتاه به زبان فارسی تهیه می‌کند.")
def summarize_text(text: str) -> dict:
    text = (text or "").strip()
    if not text:
        raise ValueError("لطفاً متن را وارد کنید (text).")
    try:
        resp = _api_json("/api/summarize", {"text": text})
    except requests.exceptions.Timeout:
        raise ValueError("هنگام تهیهٔ خلاصه، پاسخ API به‌موقع نرسید.") from None
    except Exception as e:
        raise ValueError(f"ارتباط با API برقرار نشد: {e}") from None
    data = _http_json(resp)
    if resp.status_code >= 400 or not data.get("success"):
        _raise_api_error(resp, data)
    return {"success": True, "summary": data.get("summary", "")}


@mcp.tool(
    description=(
        "متن را پاک‌سازی می‌کند: خطاهای تشخیص گفتار را برطرف و نشانه‌گذاری را اصلاح می‌کند. "
        "متن ویرایش‌شده را برمی‌گرداند."
    )
)
def clean_text(text: str) -> dict:
    text = (text or "").strip()
    if not text:
        raise ValueError("لطفاً متن را وارد کنید (text).")
    try:
        resp = _api_json("/api/clean", {"text": text})
    except requests.exceptions.Timeout:
        raise ValueError("هنگام پاک‌سازی متن، پاسخ API به‌موقع نرسید.") from None
    except Exception as e:
        raise ValueError(f"ارتباط با API برقرار نشد: {e}") from None
    data = _http_json(resp)
    if resp.status_code >= 400 or not data.get("success"):
        _raise_api_error(resp, data)
    return {"success": True, "text": data.get("text", "")}


@mcp.tool(description="از متن یا پیوند کد QR می‌سازد و تصویر PNG را برمی‌گرداند.")
def generate_qr(text: str) -> Image:
    text = (text or "").strip()
    if not text:
        raise ValueError("لطفاً متن یا پیوند کد QR را وارد کنید.")
    try:
        resp = _api_json("/api/qr", {"text": text})
    except requests.exceptions.Timeout:
        raise ValueError("هنگام ساخت کد QR مهلت پاسخ به پایان رسید.") from None
    except Exception as e:
        raise ValueError(f"ارتباط با سرویس برقرار نشد: {e}") from None
    if resp.status_code != 200 or not resp.headers.get("content-type", "").startswith("image/"):
        data = _http_json(resp)
        _raise_api_error(resp, data)
    return Image(data=resp.content, format="png")


@mcp.tool(
    description=(
        "کد QR را از تصویر می‌خواند. file_path تصویر محلی را وارد کنید."
    )
)
def decode_qr(file_path: str = "", url: str = "") -> dict:
    file_path = (file_path or "").strip()
    url = (url or "").strip()
    if url:
        raise ValueError("خواندن کد QR از طریق پیوند غیرفعال است؛ file_path تصویر محلی را وارد کنید.")
    if not file_path and not url:
        raise ValueError("لطفاً file_path تصویر دارای کد QR را وارد کنید.")
    try:
        if file_path:
            if not os.path.exists(file_path):
                raise ValueError(f"فایل پیدا نشد: {file_path}")
            mime, _ = mimetypes.guess_type(file_path)
            name = os.path.basename(file_path)
            with open(file_path, "rb") as f:
                resp = _api_form(
                    "/api/qr/decode", {}, {"file": (name, f, mime or "application/octet-stream")}
                )
        else:
            r = requests.get(url, timeout=60)
            r.raise_for_status()
            resp = _api_form(
                "/api/qr/decode",
                {},
                {"file": ("qr.png", io.BytesIO(r.content), "image/png")},
            )
    except requests.exceptions.Timeout:
        raise ValueError("هنگام خواندن کد QR مهلت پاسخ به پایان رسید.") from None
    except ValueError:
        raise
    except Exception as e:
        raise ValueError(f"دریافت تصویر یا ارتباط با سرویس انجام نشد: {e}") from None
    data = _http_json(resp)
    if resp.status_code >= 400 or not data.get("success"):
        _raise_api_error(resp, data)
    return {"success": True, "text": data.get("text", "")}


if __name__ == "__main__":
    transport = sys.argv[1] if len(sys.argv) > 1 else "streamable-http"
    if transport == "stdio":
        mcp.run(transport="stdio")
    else:
        mcp.run(transport="streamable-http")
