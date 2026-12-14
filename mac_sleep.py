"""Keep macOS awake only while the owning service has pending work."""

from __future__ import annotations

import logging
import os
import subprocess
import sys
import threading
from typing import Callable


LOG = logging.getLogger(__name__)


class SleepGuard:
    """Own one idle-sleep assertion, also bounded by the service process lifetime."""

    def __init__(self, *, interval: float = 5.0) -> None:
        if interval <= 0:
            raise ValueError("Sleep guard interval must be positive")
        self._interval = interval
        self._supported = sys.platform == "darwin"
        self._lock = threading.RLock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._process: subprocess.Popen | None = None
        self._required = False
        self._closed = False
        self._observation_error = ""
        self._process_error = ""

    def start(self, callback: Callable[[], bool]) -> None:
        """Start an immediate observation followed by five-second refreshes."""
        with self._lock:
            if self._closed or not self._supported or self._thread is not None:
                return
            self._thread = threading.Thread(
                target=self._observe, args=(callback,), name="mac-sleep-guard", daemon=True,
            )
            self._thread.start()

    def _observe(self, callback: Callable[[], bool]) -> None:
        while not self._stop.is_set():
            try:
                required = bool(callback())
            except Exception as exc:
                # A failed observation must not release an existing assertion or
                # kill the observer. Keep its last demand, including crash repair.
                with self._lock:
                    error = "Unable to read pending work for sleep protection"
                    if self._observation_error != error:
                        LOG.warning("%s (%s)", error, type(exc).__name__)
                    self._observation_error = error
                    required = self._required
            else:
                with self._lock:
                    self._observation_error = ""
            self.update(required)
            if self._stop.wait(self._interval):
                break

    def update(self, required: bool) -> None:
        """Reconcile the assertion without creating duplicate child processes."""
        with self._lock:
            if self._closed:
                return
            self._required = bool(required)
            if not self._supported:
                return
            if not self._required:
                self._release_locked()
                return
            if self._process is not None:
                if self._process.poll() is None:
                    return
                self._process = None
            try:
                self._process = subprocess.Popen(
                    ["/usr/bin/caffeinate", "-i", "-w", str(os.getpid())],
                    stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL, close_fds=True,
                )
            except OSError as exc:
                error = "Unable to start macOS sleep protection"
                if self._process_error != error:
                    LOG.warning("%s (%s)", error, type(exc).__name__)
                self._process_error = error
            else:
                self._process_error = ""

    def _release_locked(self) -> None:
        process = self._process
        if process is None:
            self._process_error = ""
            return
        try:
            if process.poll() is None:
                process.terminate()
            try:
                process.wait(timeout=1)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=1)
        except (OSError, subprocess.SubprocessError) as exc:
            self._process_error = "Unable to release macOS sleep protection"
            LOG.warning("%s (%s)", self._process_error, type(exc).__name__)
            # Keep the handle so a subsequent close/update can retry cleanup.
            return
        self._process = None
        self._process_error = ""

    def status(self) -> dict:
        """Expose actual process state without task contents or exception details."""
        with self._lock:
            exit_code = self._process.poll() if self._process is not None else None
            active = self._process is not None and exit_code is None
            error = self._observation_error or self._process_error
            if self._required and self._process is not None and not active:
                error = error or f"macOS sleep protection exited ({exit_code})"
            return {
                "supported": self._supported, "required": self._required,
                "active": active, "error": error, "closed": self._closed,
            }

    def close(self) -> None:
        """Release the assertion and prevent delayed callbacks from reacquiring it."""
        with self._lock:
            self._closed = True
            self._required = False
            self._stop.set()
            self._release_locked()
            thread = self._thread
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=2)
