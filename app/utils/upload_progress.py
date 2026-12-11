"""Streaming Telegram upload progress support for Aiogram 3.x."""

import asyncio
import logging
import os
import time
from collections.abc import Callable, Sequence
from datetime import datetime, timezone

from aiogram.types import FSInputFile


logger = logging.getLogger(__name__)


class ProgressInputFile(FSInputFile):
    """Filesystem input that counts the bytes yielded to Aiogram's uploader."""

    def __init__(self, path, progress: "UploadProgress", filename=None):
        super().__init__(path, filename=filename)
        self.progress = progress

    async def read(self, bot):
        stream = super().read(bot)
        try:
            async for chunk in stream:
                yield chunk
                # The multipart writer has consumed the preceding chunk by
                # the time it requests the next one, avoiding a one-chunk lead.
                self.progress.record_bytes(len(chunk))
        finally:
            await stream.aclose()


class UploadProgress:
    """Per-request byte counter, throttled status editor, and upload metrics."""

    def __init__(
        self,
        file_paths: Sequence[str],
        *,
        status_message=None,
        label="📤 در حال ارسال فایل...",
        throttle_seconds=1.0,
        clock: Callable[[], float] = time.monotonic,
        task_tracker: Callable[[asyncio.Task], object] | None = None,
        status_state: dict | None = None,
    ):
        self.file_paths = tuple(file_paths)
        self.status_message = status_message
        self.label = label
        self.throttle_seconds = throttle_seconds
        self.clock = clock
        self.task_tracker = task_tracker
        self.status_state = status_state
        self.started_at = clock()
        self.started_at_utc = datetime.now(timezone.utc).isoformat(timespec="milliseconds")
        self.completed_at = None
        self.completed_at_utc = None
        self.uploaded_bytes = 0
        self.operation_started = False
        self.total_bytes = self._get_total_size(self.file_paths)
        self._last_edit_at = None
        self._edit_tasks = set()
        self._finalized = False
        self._metrics_logged = False
        if self.status_state is not None:
            self.status_state.pop("preserve_upload_result", None)

    @staticmethod
    def _get_total_size(file_paths):
        total = 0
        try:
            for path in file_paths:
                total += os.path.getsize(path)
        except (OSError, TypeError, ValueError):
            return None
        return total

    def input_file(self, path, filename=None):
        return ProgressInputFile(path, self, filename=filename)

    @staticmethod
    def _format_size(byte_count):
        if byte_count < 1024 * 1024:
            return f"{byte_count / 1024:.1f} کیلوبایت"
        return f"{byte_count / (1024 * 1024):.1f} مگابایت"

    def _progress_text(self):
        uploaded = self._format_size(self.uploaded_bytes)
        if self.total_bytes is None:
            return f"{self.label}\n{uploaded} ارسال‌شده (حجم کل نامشخص)"
        total = self._format_size(self.total_bytes)
        percentage = 0 if self.total_bytes <= 0 else min(99, self.uploaded_bytes * 100 // self.total_bytes)
        return f"{self.label}\n{percentage}%\n{uploaded} / {total}"

    def record_bytes(self, byte_count):
        if self._finalized or byte_count <= 0:
            return
        self.operation_started = True
        self.uploaded_bytes += byte_count
        if self.status_message is None:
            return
        if any(not task.done() for task in self._edit_tasks):
            return
        now = self.clock()
        if self._last_edit_at is not None and now - self._last_edit_at < self.throttle_seconds:
            return
        self._last_edit_at = now
        task = asyncio.create_task(self._edit_safely(self._progress_text()))
        self._edit_tasks.add(task)
        task.add_done_callback(self._edit_task_finished)
        if self.task_tracker is not None:
            self.task_tracker(task)

    async def _edit_safely(self, text):
        try:
            await self.status_message.edit_text(text)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.debug("Telegram upload progress edit failed (%s)", type(exc).__name__)

    def _edit_task_finished(self, task):
        self._edit_tasks.discard(task)
        if not task.cancelled():
            try:
                task.exception()
            except asyncio.CancelledError:
                pass

    async def _wait_for_edits(self):
        while self._edit_tasks:
            pending = tuple(self._edit_tasks)
            await asyncio.gather(*pending, return_exceptions=True)
            self._edit_tasks.difference_update(pending)

    async def _edit_final_safely(self, text):
        if self.status_message is None:
            return
        try:
            await self.status_message.edit_text(text)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.debug("Telegram upload final status edit failed (%s)", type(exc).__name__)

    def _log_metrics(self, outcome, category=None):
        if self._metrics_logged:
            return
        self._metrics_logged = True
        self.completed_at = self.clock()
        self.completed_at_utc = datetime.now(timezone.utc).isoformat(timespec="milliseconds")
        elapsed = max(self.completed_at - self.started_at, 0.000001)
        total = self.total_bytes if self.total_bytes is not None else "unknown"
        speed_mib = self.uploaded_bytes / elapsed / (1024 * 1024)
        if outcome == "success":
            logger.info(
                "Telegram upload completed: bytes=%s uploaded_bytes=%d started_at_utc=%s completed_at_utc=%s elapsed_seconds=%.3f average_mib_per_second=%.3f",
                total,
                self.uploaded_bytes,
                self.started_at_utc,
                self.completed_at_utc,
                elapsed,
                speed_mib,
            )
        else:
            logger.warning(
                "Telegram upload failed: bytes=%s uploaded_bytes=%d started_at_utc=%s completed_at_utc=%s elapsed_seconds=%.3f average_mib_per_second=%.3f category=%s",
                total,
                self.uploaded_bytes,
                self.started_at_utc,
                self.completed_at_utc,
                elapsed,
                speed_mib,
                category or "unknown",
            )

    async def complete(self):
        if self._finalized:
            return
        self._finalized = True
        if not self.operation_started:
            return
        await self._wait_for_edits()
        self._log_metrics("success")
        if self.status_state is not None and self.status_message is not None:
            self.status_state["preserve_upload_result"] = True
        uploaded = self._format_size(self.total_bytes if self.total_bytes is not None else self.uploaded_bytes)
        final_text = f"✅ ارسال کامل شد.\n100%\n{uploaded} / {uploaded}"
        await self._edit_final_safely(final_text)

    async def fail(self, category):
        if self._finalized:
            return
        self._finalized = True
        if category == "CancelledError":
            for task in tuple(self._edit_tasks):
                task.cancel()
            if self._edit_tasks:
                await asyncio.gather(*tuple(self._edit_tasks), return_exceptions=True)
        else:
            await self._wait_for_edits()
        self._log_metrics("failure", category=category)
        if self.status_state is not None:
            self.status_state.pop("preserve_upload_result", None)
        if category != "CancelledError":
            await self._edit_final_safely("❌ ارسال فایل ناموفق بود. لطفاً دوباره تلاش کنید.")

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, _traceback):
        if self._finalized:
            return False
        if exc_type is None:
            try:
                await self.complete()
            except asyncio.CancelledError:
                self._finalized = False
                await self.fail("CancelledError")
                raise
        else:
            category = "CancelledError" if issubclass(exc_type, asyncio.CancelledError) else exc_type.__name__
            await self.fail(category)
        return False


async def send_with_progress(
    send_operation,
    file_paths,
    *,
    status_message=None,
    status_state=None,
    label="📤 در حال ارسال فایل...",
    task_tracker=None,
):
    """Run one Telegram send operation with streamed files and isolated progress."""
    async with UploadProgress(
        file_paths,
        status_message=status_message,
        status_state=status_state,
        label=label,
        task_tracker=task_tracker,
    ) as progress:
        progress.operation_started = True
        return await send_operation([progress.input_file(path) for path in progress.file_paths])
