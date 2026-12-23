"""The task log: ordered, size-bounded records for each running task.

Every record carries a sequence number that only goes up, so a view that
reconnects asks for records after the last one it saw and misses nothing.
This follows the shape proposed in modelcontextprotocol#3237.

A running task also writes a heartbeat. When the heartbeat stops (the server
restarted or the worker died), readers see the task as failed instead of
"working" forever.
"""

from __future__ import annotations

import asyncio
import json
import secrets
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Any, Literal, Protocol

from pydantic import BaseModel, Field

RecordKind = Literal["step", "log", "image", "metric", "ask", "status", "table", "check"]
TaskState = Literal["working", "input_required", "completed", "failed", "cancelled"]
TERMINAL_STATES: frozenset[str] = frozenset({"completed", "failed", "cancelled"})
STOPPED_MESSAGE = "The server stopped while this task was running."


class Record(BaseModel):
    """One entry in a task's log."""

    seq: int = Field(description="Position in the task's log, starting at 1.")
    ts: float = Field(description="Unix time the record was written.")
    kind: RecordKind
    text: str = ""
    data: dict[str, Any] = Field(default_factory=dict)


class LogPage(BaseModel):
    """A slice of a task's log, as returned to a view."""

    task_id: str
    state: TaskState
    title: str
    records: list[Record]
    next_seq: int = Field(description="Pass as after_seq on the next read.")
    dropped: int = Field(0, description="Older records dropped to stay under the size limit.")
    cancel_requested: bool = False
    opened_at: float = 0.0
    attempt: int = Field(1, description="Goes up when the task was started again after a restart.")
    error: str | None = Field(None, description="Why the task failed, in plain words.")


class TaskSummary(BaseModel):
    """One line of a person's task list."""

    task_id: str
    title: str
    state: TaskState
    opened_at: float
    updated_at: float


class UnknownTaskError(KeyError):
    """Raised when a task ID is unknown or belongs to another owner."""


def bound_record(
    text: str, data: dict[str, Any] | None, max_bytes: int
) -> tuple[str, dict[str, Any]]:
    """Leave a record out if it's over the size limit. Never cut it, as in ext-tasks PR #38."""
    payload = data or {}
    size = len(text.encode()) + len(json.dumps(payload, default=str).encode())
    if size > max_bytes:
        return f"[record left out: {size} bytes is over the {max_bytes} limit]", {
            "omitted_bytes": size
        }
    return text, payload


def new_image_id() -> str:
    return "img_" + secrets.token_urlsafe(9)


def is_stale(state: str, last_beat: float, stale_after: float) -> bool:
    """A task that isn't finished and hasn't beaten in a while has stopped."""
    return state not in TERMINAL_STATES and time.time() - last_beat > stale_after


class TaskLog(Protocol):
    """Storage for task logs. The in-memory store suits one process."""

    async def open(self, task_id: str, owner: str, title: str) -> int:
        """Start or resume a task's log. Returns the attempt number, 1 on first start."""
        ...

    async def append(
        self, task_id: str, kind: RecordKind, text: str = "", data: dict[str, Any] | None = None
    ) -> Record: ...

    async def set_state(self, task_id: str, state: TaskState, error: str | None = None) -> None: ...

    async def beat(self, task_id: str) -> None: ...

    async def read(
        self, task_id: str, owner: str, after_seq: int = 0, limit: int = 200
    ) -> LogPage: ...

    async def latest(self, owner: str) -> str | None: ...

    async def list_tasks(self, owner: str, limit: int = 20) -> list[TaskSummary]: ...

    async def running_count(self, owner: str) -> int: ...

    async def request_cancel(self, task_id: str, owner: str) -> None: ...

    async def cancel_requested(self, task_id: str) -> bool: ...

    async def answer(self, task_id: str, owner: str, ask_id: str, answer: str) -> None: ...

    async def get_answer(self, task_id: str, ask_id: str) -> str | None: ...

    async def put_image(self, task_id: str, src: str) -> str | None:
        """Keep a picture apart from the log. None when the task's picture budget is spent."""
        ...

    async def get_image(self, task_id: str, owner: str, image_id: str) -> str: ...


@dataclass
class _TaskEntry:
    owner: str
    title: str
    state: TaskState = "working"
    records: deque[Record] = field(default_factory=deque)
    next_seq: int = 1
    dropped: int = 0
    cancel_requested: bool = False
    opened_at: float = field(default_factory=time.time)
    updated_at: float = field(default_factory=time.time)
    last_beat: float = field(default_factory=time.time)
    attempt: int = 1
    error: str | None = None
    answers: dict[str, str] = field(default_factory=dict)
    images: dict[str, str] = field(default_factory=dict)
    image_bytes: int = 0


class InMemoryTaskLog:
    """A task log kept in this process's memory.

    Works with FastMCP's default `memory://` task backend, where tasks run in
    the same process. Use a shared store such as Redis once workers run apart.
    """

    def __init__(
        self,
        max_records: int = 2000,
        max_record_bytes: int = 256_000,
        ttl_seconds: int = 86_400,
        max_task_image_bytes: int = 20_000_000,
        stale_after_seconds: float = 30.0,
        max_tasks: int = 500,
    ) -> None:
        self._max_records = max_records
        self._max_record_bytes = max_record_bytes
        self._ttl = ttl_seconds
        self._max_image_bytes = max_task_image_bytes
        self._stale_after = stale_after_seconds
        self._max_tasks = max_tasks
        self._tasks: dict[str, _TaskEntry] = {}
        self._lock = asyncio.Lock()

    async def open(self, task_id: str, owner: str, title: str) -> int:
        async with self._lock:
            self._expire()
            entry = self._tasks.get(task_id)
            if entry is None:
                self._tasks[task_id] = _TaskEntry(owner=owner, title=title)
                return 1
            # The same task started again, as after a worker restart.
            entry.attempt += 1
            entry.state = "working"
            entry.error = None
            entry.last_beat = entry.updated_at = time.time()
            return entry.attempt

    async def append(
        self, task_id: str, kind: RecordKind, text: str = "", data: dict[str, Any] | None = None
    ) -> Record:
        text, payload = bound_record(text, data, self._max_record_bytes)
        async with self._lock:
            entry = self._entry(task_id)
            return self._add(entry, kind, text, payload)

    async def set_state(self, task_id: str, state: TaskState, error: str | None = None) -> None:
        async with self._lock:
            entry = self._entry(task_id)
            entry.state = state
            entry.error = error
            entry.updated_at = time.time()

    async def beat(self, task_id: str) -> None:
        async with self._lock:
            entry = self._tasks.get(task_id)
            if entry is not None:
                entry.last_beat = time.time()

    async def read(self, task_id: str, owner: str, after_seq: int = 0, limit: int = 200) -> LogPage:
        limit = max(1, min(limit, 500))
        async with self._lock:
            entry = self._owned(task_id, owner)
            self._mark_if_stopped(entry)
            records = [r for r in entry.records if r.seq > after_seq][:limit]
            next_seq = records[-1].seq if records else max(after_seq, entry.next_seq - 1)
            return LogPage(
                task_id=task_id,
                state=entry.state,
                title=entry.title,
                records=records,
                next_seq=next_seq,
                dropped=entry.dropped,
                cancel_requested=entry.cancel_requested,
                opened_at=entry.opened_at,
                attempt=entry.attempt,
                error=entry.error,
            )

    async def latest(self, owner: str) -> str | None:
        async with self._lock:
            owned = [(e.opened_at, tid) for tid, e in self._tasks.items() if e.owner == owner]
            return max(owned)[1] if owned else None

    async def list_tasks(self, owner: str, limit: int = 20) -> list[TaskSummary]:
        async with self._lock:
            owned = [(tid, e) for tid, e in self._tasks.items() if e.owner == owner]
            for _, e in owned:
                self._mark_if_stopped(e)
            owned.sort(key=lambda p: p[1].opened_at, reverse=True)
            return [
                TaskSummary(
                    task_id=tid,
                    title=e.title,
                    state=e.state,
                    opened_at=e.opened_at,
                    updated_at=e.updated_at,
                )
                for tid, e in owned[: max(1, min(limit, 100))]
            ]

    async def running_count(self, owner: str) -> int:
        async with self._lock:
            n = 0
            for e in self._tasks.values():
                if e.owner == owner:
                    self._mark_if_stopped(e)
                    n += e.state not in TERMINAL_STATES
            return n

    async def request_cancel(self, task_id: str, owner: str) -> None:
        async with self._lock:
            entry = self._owned(task_id, owner)
            if entry.state not in TERMINAL_STATES:
                entry.cancel_requested = True

    async def cancel_requested(self, task_id: str) -> bool:
        async with self._lock:
            entry = self._tasks.get(task_id)
            return bool(entry and entry.cancel_requested)

    async def answer(self, task_id: str, owner: str, ask_id: str, answer: str) -> None:
        async with self._lock:
            entry = self._owned(task_id, owner)
            entry.answers.setdefault(ask_id, answer)

    async def get_answer(self, task_id: str, ask_id: str) -> str | None:
        async with self._lock:
            entry = self._tasks.get(task_id)
            return entry.answers.get(ask_id) if entry else None

    async def put_image(self, task_id: str, src: str) -> str | None:
        async with self._lock:
            entry = self._entry(task_id)
            size = len(src.encode())
            if entry.image_bytes + size > self._max_image_bytes:
                return None
            image_id = new_image_id()
            entry.images[image_id] = src
            entry.image_bytes += size
            return image_id

    async def get_image(self, task_id: str, owner: str, image_id: str) -> str:
        async with self._lock:
            entry = self._owned(task_id, owner)
            if image_id not in entry.images:
                raise UnknownTaskError(image_id)
            return entry.images[image_id]

    def _add(self, entry: _TaskEntry, kind: RecordKind, text: str, data: dict[str, Any]) -> Record:
        record = Record(seq=entry.next_seq, ts=time.time(), kind=kind, text=text, data=data)
        entry.next_seq += 1
        entry.records.append(record)
        entry.updated_at = record.ts
        while len(entry.records) > self._max_records:
            entry.records.popleft()
            entry.dropped += 1
        return record

    def _mark_if_stopped(self, entry: _TaskEntry) -> None:
        if is_stale(entry.state, entry.last_beat, self._stale_after):
            entry.state = "failed"
            entry.error = STOPPED_MESSAGE
            self._add(entry, "status", f"Failed: {STOPPED_MESSAGE}", {})

    def _expire(self) -> None:
        cutoff = time.time() - self._ttl
        for tid in [t for t, e in self._tasks.items() if e.opened_at < cutoff]:
            del self._tasks[tid]
        # Past the cap, drop the oldest finished tasks first.
        if len(self._tasks) >= self._max_tasks:
            done = sorted(
                (e.opened_at, t) for t, e in self._tasks.items() if e.state in TERMINAL_STATES
            )
            for _, tid in done[: len(self._tasks) - self._max_tasks + 1]:
                del self._tasks[tid]

    def _entry(self, task_id: str) -> _TaskEntry:
        entry = self._tasks.get(task_id)
        if entry is None:
            raise UnknownTaskError(task_id)
        return entry

    def _owned(self, task_id: str, owner: str) -> _TaskEntry:
        entry = self._tasks.get(task_id)
        # The same error for "missing" and "not yours", so IDs can't be probed.
        if entry is None or entry.owner != owner:
            raise UnknownTaskError(task_id)
        return entry
