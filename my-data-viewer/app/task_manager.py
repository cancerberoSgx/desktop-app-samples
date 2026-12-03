from collections import OrderedDict
from enum import Enum
from typing import Any, Callable, List, Optional

import wx
import wx.lib.delayedresult as delayedresult

"""App-wide coordinator for any action that talks to a datasource - listing
tables/columns/indexes, testing a connection, inferring csv/json column
types, running a SQL script, exporting to Parquet, .... One MainFrame-owned
TaskManager backs the whole app, so "only one task at a time, visible
everywhere (the status bar's 'Running: <label>' + Cancel button), cancelable
from anywhere" holds globally rather than per-page. AsyncTaskRunner (app/
async_task.py) is still available for a future background load that
genuinely doesn't need a visible status or cancel button, but nothing in
this app currently qualifies - every datasource operation is user-visible
and worth letting the user cancel.

Cancellation is best-effort, not a guarantee: cancel() flips this task to
CANCELING and invokes whatever `on_cancel_requested` was registered at
start() - typically a CancelToken's `.cancel()` (see drivers.py), which
fires every driver-level interrupt it collected (DuckDB/SQLite/Postgres all
abort an in-flight statement almost immediately this way). Whatever `work()`
does afterwards - raise, or return a partial/full result - is reported to
the caller as CANCELED rather than success or failure, since cancel() was
requested first; this keeps drivers from needing their own cancelled-vs-
finished signaling.
"""


class TaskStatus(Enum):
    IDLE = "idle"
    RUNNING = "running"
    CANCELING = "canceling"


class TaskManager:
    """Bound to the app for its whole lifetime (MainFrame creates one).
    `subscribe` lets any widget - typically just the status bar - react to
    state changes; nothing else needs to poll it."""

    def __init__(self) -> None:
        self._status = TaskStatus.IDLE
        self._label: Optional[str] = None
        self._on_cancel_requested: Optional[Callable[[], None]] = None
        self._listeners: List[Callable[[TaskStatus, Optional[str]], None]] = []
        # key -> start() kwargs, run in insertion order once idle - see run_when_idle.
        self._queued: "OrderedDict[str, dict]" = OrderedDict()

    def subscribe(self, callback: Callable[[TaskStatus, Optional[str]], None]) -> None:
        """`callback(status, label)` fires on every state change - `label`
        is the running task's name while RUNNING/CANCELING, None once IDLE
        again."""
        self._listeners.append(callback)

    @property
    def status(self) -> TaskStatus:
        return self._status

    def is_busy(self) -> bool:
        return self._status != TaskStatus.IDLE

    def start(
        self,
        label: str,
        work: Callable[[], Any],
        on_success: Optional[Callable[[Any], None]] = None,
        on_error: Optional[Callable[[Exception], None]] = None,
        on_cancelled: Optional[Callable[[], None]] = None,
        on_cancel_requested: Optional[Callable[[], None]] = None,
    ) -> bool:
        """Run `work` on a background thread if nothing else is running app-
        wide - returns False (and starts nothing) if a task is already in
        flight, so the caller can tell the user to wait or cancel it first.

        - on_success(result) / on_error(exc) fire if `work()` finished
          normally, UNLESS cancel() was called first - then on_cancelled()
          fires instead, regardless of what `work()` actually did.
        - `on_cancel_requested` is what cancel() invokes - pass a
          CancelToken's `.cancel()` so the in-flight driver call actually
          gets interrupted, not just abandoned.
        """
        if self.is_busy():
            return False
        self._status = TaskStatus.RUNNING
        self._label = label
        self._on_cancel_requested = on_cancel_requested
        self._notify()

        def _consumer(delayed_result: "delayedresult.DelayedResult") -> None:
            was_cancelling = self._status == TaskStatus.CANCELING
            try:
                try:
                    result = delayed_result.get()
                except Exception as exc:  # noqa: BLE001 - re-raised job exception
                    if was_cancelling:
                        if on_cancelled:
                            on_cancelled()
                    elif on_error:
                        on_error(exc)
                else:
                    if was_cancelling:
                        if on_cancelled:
                            on_cancelled()
                    elif on_success:
                        on_success(result)
            except RuntimeError:
                # A widget any callback touches was destroyed while the
                # task was in flight - nothing left to update.
                pass
            finally:
                self._status = TaskStatus.IDLE
                self._label = None
                self._on_cancel_requested = None
                self._notify()
                if self._queued:
                    # Deferred so every listener/callback chained via
                    # CallAfter from the task that just ended gets its turn
                    # first, exactly like a direct start() would.
                    wx.CallAfter(self._drain_queue)

        delayedresult.startWorker(_consumer, work)
        return True

    def run_when_idle(self, key: str, **start_kwargs: Any) -> None:
        """Like start(), but if another task is running, queue this one and
        start it as soon as the app is idle instead of refusing it - for
        loads the user implicitly asked for by navigating (expanding a tree
        node, switching to a details tab) while e.g. a table's data is
        still loading. A later call with the same `key` replaces a still-
        queued one (only the latest request for that slot matters); a
        dropped request is simply never started, so its callbacks must
        not be relied on to clean up."""
        self._queued.pop(key, None)
        if not self.is_busy() and not self._queued:
            self.start(**start_kwargs)
            return
        self._queued[key] = start_kwargs
        if not self.is_busy():
            wx.CallAfter(self._drain_queue)

    def discard_queued(self, prefix: str = "") -> None:
        """Forget queued run_when_idle requests whose key starts with `prefix`
        (all of them by default) - e.g. when the datasource they were for
        is no longer shown."""
        for key in [k for k in self._queued if k.startswith(prefix)]:
            del self._queued[key]

    def _drain_queue(self) -> None:
        if self.is_busy() or not self._queued:
            return
        _, start_kwargs = self._queued.popitem(last=False)
        self.start(**start_kwargs)

    def cancel(self) -> None:
        if self._status != TaskStatus.RUNNING:
            return
        self._status = TaskStatus.CANCELING
        self._notify()
        if self._on_cancel_requested:
            self._on_cancel_requested()

    def _notify(self) -> None:
        for callback in self._listeners:
            callback(self._status, self._label)
