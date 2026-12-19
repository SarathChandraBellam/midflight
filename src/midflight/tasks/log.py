"""The task log: ordered, size-bounded records for each running task.

Every record carries a sequence number that only goes up, so a view that
reconnects asks for records after the last one it saw and misses nothing.
This follows the shape proposed in modelcontextprotocol#3237.
"""

from __future__ import annotations

import asyncio
import json
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Any, Literal, Protocol

from pydantic import BaseModel, Field

RecordKind = Literal["step", "log", "image", "metric", "ask", "status"]
TaskState = Literal["working", "input_required", "completed", "failed", "cancelled"]
TERMINAL_STATES: frozenset[str] = frozenset({"completed", "failed", "cancelled"})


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


class UnknownTaskError(KeyError):
    """Raised when a task ID is unknown or belongs to another owner."""


class TaskLog(Protocol):
    """Storage for task logs. The in-memory store suits one process."""

    async def open(self, task_id: str, owner: str, title: str) -> None: ...

    async def append(
        self, task_id: str, kind: RecordKind, text: str = "", data: dict[str, Any] | None = None
    ) -> Record: ...

    async def set_state(self, task_id: str, state: TaskState) -> None: ...

    async def read(
        self, task_id: str, owner: str, after_seq: int = 0, limit: int = 200
    ) -> LogPage: ...

    async def latest(self, owner: str) -> str | None: ...

    async def request_cancel(self, task_id: str, owner: str) -> None: ...

    async def cancel_requested(self, task_id: str) -> bool: ...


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


class InMemoryTaskLog:
    """A task log kept in this process's memory.

    Works with FastMCP's default `memory://` task backend, where tasks run in
    the same process. Use a shared store such as Redis once workers run apart.
    """

    def __init__(self, max_records: int = 2000, max_record_bytes: int = 64_000) -> None:
        self._max_records = max_records
        self._max_record_bytes = max_record_bytes
        self._tasks: dict[str, _TaskEntry] = {}
        self._lock = asyncio.Lock()

    async def open(self, task_id: str, owner: str, title: str) -> None:
        async with self._lock:
            if task_id not in self._tasks:
                self._tasks[task_id] = _TaskEntry(owner=owner, title=title)

    async def append(
        self, task_id: str, kind: RecordKind, text: str = "", data: dict[str, Any] | None = None
    ) -> Record:
        payload = data or {}
        size = len(text.encode()) + len(json.dumps(payload, default=str).encode())
        if size > self._max_record_bytes:
            # Over the limit means left out, never cut, as in ext-tasks PR #38.
            text = f"[record left out: {size} bytes is over the {self._max_record_bytes} limit]"
            payload = {"omitted_bytes": size}
        async with self._lock:
            entry = self._entry(task_id)
            record = Record(seq=entry.next_seq, ts=time.time(), kind=kind, text=text, data=payload)
            entry.next_seq += 1
            entry.records.append(record)
            while len(entry.records) > self._max_records:
                entry.records.popleft()
                entry.dropped += 1
            return record

    async def set_state(self, task_id: str, state: TaskState) -> None:
        async with self._lock:
            self._entry(task_id).state = state

    async def read(self, task_id: str, owner: str, after_seq: int = 0, limit: int = 200) -> LogPage:
        limit = max(1, min(limit, 500))
        async with self._lock:
            entry = self._owned(task_id, owner)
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
            )

    async def latest(self, owner: str) -> str | None:
        async with self._lock:
            owned = [(e.opened_at, tid) for tid, e in self._tasks.items() if e.owner == owner]
            return max(owned)[1] if owned else None

    async def request_cancel(self, task_id: str, owner: str) -> None:
        async with self._lock:
            entry = self._owned(task_id, owner)
            if entry.state not in TERMINAL_STATES:
                entry.cancel_requested = True

    async def cancel_requested(self, task_id: str) -> bool:
        async with self._lock:
            entry = self._tasks.get(task_id)
            return bool(entry and entry.cancel_requested)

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
