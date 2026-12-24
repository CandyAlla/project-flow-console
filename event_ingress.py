"""Transport read-ahead and bounded, per-event read-only work.

Readers cannot mutate task state, apply receipts or release a runner. The
controller consumes the original stream in order and is the sole writer.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import contextlib
import contextvars
import json
import queue
import subprocess
import threading
import time

import run_observation


_END = object()
_READ_SLOTS = threading.BoundedSemaphore(4)


class CliInput:
    """One stdout reader. On saturation backpressure the pipe, never drop a row."""

    def __init__(self, process, activity, stop, *, capacity=256):
        self.process = process
        self.activity = activity
        self.finished = threading.Event()
        self.stop = stop
        self.queue = run_observation.Notifications(maxsize=capacity)
        self.aborted = threading.Event()
        self.thread = threading.Thread(target=self._read, name="project-flow-stdout", daemon=True)
        self.closed_ns = self.exited_ns = self.code = self.error = None

    def _send(self, event, received_ns):
        while not self.aborted.is_set():
            try:
                self.queue.put_received(event, received_ns, timeout=.1)
                return
            except queue.Full:
                continue

    def _read(self):
        try:
            for line in self.process.stdout:
                at = time.monotonic_ns()
                if self.aborted.is_set():
                    break
                self.activity()
                try:
                    event = json.loads(line)
                except json.JSONDecodeError:
                    continue
                self._send(event, at)
            self.closed_ns = time.monotonic_ns()
            self.code = self.process.wait()
            self.exited_ns = time.monotonic_ns()
            self.finished.set()
        except BaseException as exc:
            self.error = exc
        finally:
            self._send(_END, time.monotonic_ns())

    def __iter__(self):
        while True:
            event = self.queue.get()
            if event is _END:
                if self.error is not None:
                    raise self.error
                return
            yield event, self.queue.received, self.queue.queued, self.queue.depth

    def __enter__(self):
        try:
            self.thread.start()
        except BaseException:
            self._abort()
            raise
        return self

    def _abort(self):
        self.aborted.set()
        if self.exited_ns is None:
            self.stop(self.process, force=True)
        if self.thread.ident is not None:
            self.thread.join(timeout=5)
        if self.exited_ns is None and not self.thread.is_alive():
            with contextlib.suppress(OSError, subprocess.TimeoutExpired):
                self.process.wait(timeout=5)

    def __exit__(self, *_):
        if self.exited_ns is None:
            self._abort()
        else:
            self.aborted.set()
            self.thread.join()


@contextlib.contextmanager
def alongside(read, *, enabled):
    """Overlap one independent read with this edge only, with no pooled backlog.

    Always join before the next edge. If all extra readers are busy, perform
    the original serial read at the point where its value is required.
    """
    if not enabled or not _READ_SLOTS.acquire(blocking=False):
        yield read
        return
    try:
        with ThreadPoolExecutor(max_workers=1, thread_name_prefix="project-flow-checkpoint") as pool:
            try:
                future = pool.submit(contextvars.copy_context().run, read)
            except RuntimeError:
                yield read
            else:
                yield future.result
    finally:
        _READ_SLOTS.release()
