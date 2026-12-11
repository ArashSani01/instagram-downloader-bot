"""Instagram-specific extractor selection and download configuration."""

import logging
import os
import subprocess
import sys
from collections.abc import Callable


class InstagramDownloader:
    """Instagram extractor adapter; filesystem ownership stays with Downloader."""

    def __init__(
        self,
        *,
        cookies_base_dir: str,
        progress_hook: Callable,
        ytdlp_lock,
        url_validator: Callable[[str], bool],
        proxy: str = "",
        logger_instance: logging.Logger | None = None,
    ) -> None:
        self.cookies_base_dir = cookies_base_dir
        self.progress_hook = progress_hook
        self.ytdlp_lock = ytdlp_lock
        self.url_validator = url_validator
        self.proxy = proxy.strip()
        self.logger = logger_instance or logging.getLogger(__name__)

    def get_cookies_file(self) -> str | None:
        """Select the existing Instagram cookie filename, then generic fallback."""
        for filename in ("ig_cookies.txt", "cookies.txt"):
            path = os.path.join(self.cookies_base_dir, filename)
            if os.path.exists(path):
                return path
        return None

    def download(self, url: str, task_dir: str, content_type: str) -> None:
        """Run the existing Instagram extractor selection policy."""
        self._validate_url(url)
        if content_type == "photo":
            # yt-dlp's Instagram extractor is video-only for photo posts.
            # gallery-dl handles images, videos, and post carousels.
            self._download_gallery_dl(url, task_dir)
        elif content_type == "video" and "/reel/" in url:
            try:
                self._download_reel_no_cookies(url, task_dir)
            except Exception as exc:
                self.logger.warning(
                    "Instagram reel without cookies failed (%s), trying with cookies...",
                    type(exc).__name__,
                )
                self._download_reel_with_cookies(url, task_dir)
        else:
            self._download_ytdlp(url, task_dir)

    def download_gallery_fallback(self, url: str, task_dir: str) -> None:
        """Apply Instagram's gallery-dl fallback after shared partial recovery."""
        self._validate_url(url)
        self._download_gallery_dl(url, task_dir)

    def _validate_url(self, url: str) -> None:
        if not self.url_validator(url):
            raise ValueError("Unsupported or invalid Instagram URL")

    def _download_gallery_dl(self, url: str, task_dir: str) -> None:
        self.logger.info("Using gallery-dl for supported Instagram URL")
        cookies_file = self.get_cookies_file()
        cmd = [
            sys.executable, "-m", "gallery_dl", "--dest", task_dir, "--directory", ".", "--filename",
            "{category}_{id}_{num}.{extension}",
        ]
        if self.proxy:
            cmd.extend(["--proxy", self.proxy])
        if cookies_file:
            cmd.extend(["--cookies", cookies_file])
        cmd.append(url)
        try:
            subprocess.run(cmd, capture_output=True, text=True, check=True)
        except FileNotFoundError:
            self.logger.error("Unable to start gallery-dl with the current Python interpreter")
            raise
        except subprocess.CalledProcessError as exc:
            category = self._gallery_dl_failure_category(exc)
            self.logger.warning(
                "gallery-dl failed (returncode=%s, category=%s)",
                exc.returncode,
                category,
            )
            raise

    @staticmethod
    def _gallery_dl_failure_category(exc: subprocess.CalledProcessError) -> str:
        """Classify gallery-dl diagnostics without logging raw output or URLs."""
        diagnostic = exc.stderr or exc.output or ""
        if isinstance(diagnostic, bytes):
            diagnostic = diagnostic.decode("utf-8", errors="replace")
        diagnostic = str(diagnostic).lower()
        if "missing dependencies for socks support" in diagnostic:
            return "SOCKS proxy support dependency is missing"
        if "429" in diagnostic or "rate limit" in diagnostic or "too many requests" in diagnostic:
            return "remote rate limit response"
        if "403" in diagnostic or "forbidden" in diagnostic or "challenge" in diagnostic or "checkpoint" in diagnostic:
            return "remote access restriction or challenge"
        if "401" in diagnostic or "unauthorized" in diagnostic or "login required" in diagnostic:
            return "authentication required"
        if "proxy" in diagnostic or "connection refused" in diagnostic or "timed out" in diagnostic:
            return "proxy or network transport failure"
        if "unsupported url" in diagnostic or "no results" in diagnostic:
            return "no supported media result"
        return "extractor reported a download error"

    def _download_reel_no_cookies(self, url: str, task_dir: str) -> None:
        import yt_dlp

        options = self._reel_options(task_dir)
        with self.ytdlp_lock:
            with yt_dlp.YoutubeDL(options) as ydl:
                ydl.download([url])

    def _download_reel_with_cookies(self, url: str, task_dir: str) -> None:
        import yt_dlp

        options = self._reel_options(task_dir)
        cookies_file = self.get_cookies_file()
        if cookies_file and os.path.exists(cookies_file) and os.path.getsize(cookies_file) > 0:
            options["cookiefile"] = cookies_file
        with self.ytdlp_lock:
            with yt_dlp.YoutubeDL(options) as ydl:
                ydl.download([url])

    def _reel_options(self, task_dir: str) -> dict:
        options = {
            "outtmpl": os.path.join(task_dir, "%(id)s.%(ext)s"),
            "quiet": True,
            "no_warnings": True,
            "restrictfilenames": True,
            "progress_hooks": [self.progress_hook],
            "format": "bestvideo+bestaudio/bestvideo/bestaudio/best",
            "concurrent_fragment_downloads": 5,
            "user_agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36",
            "extractor_args": {"instagram": {"include_carousel": True}},
            "writethumbnail": False,
            "writeinfojson": False,
        }
        if self.proxy:
            options["proxy"] = self.proxy
        return options

    def _download_ytdlp(self, url: str, task_dir: str) -> None:
        import yt_dlp

        options = {
            "outtmpl": os.path.join(task_dir, "%(id)s.%(ext)s"),
            "quiet": True,
            "no_warnings": True,
            "restrictfilenames": True,
            "progress_hooks": [self.progress_hook],
            "continue_dl": True,
            "concurrent_fragment_downloads": 5,
            "nopart": False,
            "socket_timeout": 120,
            "retries": 10,
            "fragment_retries": 10,
            "file_access_retries": 5,
            "extractor_retries": 5,
            "format": "bestvideo+bestaudio/best",
            "user_agent": "Mozilla/5.0 (iPhone; CPU iPhone OS 17_4_1 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.4.1 Mobile/15E148 Safari/604.1",
        }
        if self.proxy:
            options["proxy"] = self.proxy
        cookies_file = self.get_cookies_file()
        if cookies_file and os.path.exists(cookies_file) and os.path.getsize(cookies_file) > 0:
            options["cookiefile"] = cookies_file
        with self.ytdlp_lock:
            with yt_dlp.YoutubeDL(options) as ydl:
                ydl.download([url])
