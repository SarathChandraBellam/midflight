"""A task log in Redis, so tasks and their logs survive restarts and span workers.

Each task has a hash for its details, a list of records, and an entry in its
owner's index. Every key expires after the TTL. One task writes its own log,
so records stay in order without a script.
"""

from __future__ import annotations

import time
from typing import Any, cast

from redis.asyncio import Redis

from midflight.tasks.log import (
    TERMINAL_STATES,
    LogPage,
    Record,
    RecordKind,
    TaskState,
    UnknownTaskError,
    bound_record,
)


class RedisTaskLog:
    """Task log stored in Redis."""

    def __init__(
        self,
        redis: Redis,
        *,
        prefix: str = "midflight",
        max_records: int = 2000,
        max_record_bytes: int = 256_000,
        ttl_seconds: int = 86_400,
    ) -> None:
        self._r = redis
        self._p = prefix
        self._max_records = max_records
        self._max_record_bytes = max_record_bytes
        self._ttl = ttl_seconds

    @classmethod
    def from_url(cls, url: str, **kwargs: Any) -> RedisTaskLog:
        return cls(Redis.from_url(url, decode_responses=True), **kwargs)

    def _meta(self, task_id: str) -> str:
        return f"{self._p}:task:{task_id}"

    def _records(self, task_id: str) -> str:
        return f"{self._p}:log:{task_id}"

    def _answers(self, task_id: str) -> str:
        return f"{self._p}:answers:{task_id}"

    def _owner_index(self, owner: str) -> str:
        return f"{self._p}:owner:{owner}"

    async def _touch(self, task_id: str) -> None:
        async with self._r.pipeline(transaction=False) as pipe:
            for key in (self._meta(task_id), self._records(task_id), self._answers(task_id)):
                pipe.expire(key, self._ttl)
            await pipe.execute()

    async def open(self, task_id: str, owner: str, title: str) -> None:
        now = time.time()
        created = await self._r.hsetnx(self._meta(task_id), "owner", owner)
        if created:
            await self._r.hset(
                self._meta(task_id),
                mapping={
                    "title": title,
                    "state": "working",
                    "next_seq": 1,
                    "dropped": 0,
                    "cancel": 0,
                    "opened_at": now,
                },
            )
            index = self._owner_index(owner)
            await self._r.zadd(index, {task_id: now})
            await self._r.zremrangebyscore(index, 0, now - self._ttl)
            await self._r.expire(index, self._ttl)
        await self._touch(task_id)

    async def append(
        self, task_id: str, kind: RecordKind, text: str = "", data: dict[str, Any] | None = None
    ) -> Record:
        if not await self._r.exists(self._meta(task_id)):
            raise UnknownTaskError(task_id)
        text, payload = bound_record(text, data, self._max_record_bytes)
        seq = int(await self._r.hincrby(self._meta(task_id), "next_seq", 1)) - 1
        record = Record(seq=seq, ts=time.time(), kind=kind, text=text, data=payload)
        length = int(await self._r.rpush(self._records(task_id), record.model_dump_json()))
        overflow = length - self._max_records
        if overflow > 0:
            await self._r.ltrim(self._records(task_id), overflow, -1)
            await self._r.hincrby(self._meta(task_id), "dropped", overflow)
        await self._touch(task_id)
        return record

    async def set_state(self, task_id: str, state: TaskState) -> None:
        if not await self._r.exists(self._meta(task_id)):
            raise UnknownTaskError(task_id)
        await self._r.hset(self._meta(task_id), "state", state)

    async def _owned(self, task_id: str, owner: str) -> dict[str, str]:
        meta = cast(dict[str, str], await self._r.hgetall(self._meta(task_id)))
        # The same error for "missing" and "not yours", so IDs can't be probed.
        if not meta or meta.get("owner") != owner:
            raise UnknownTaskError(task_id)
        return meta

    async def read(self, task_id: str, owner: str, after_seq: int = 0, limit: int = 200) -> LogPage:
        limit = max(1, min(limit, 500))
        meta = await self._owned(task_id, owner)
        key = self._records(task_id)
        first_raw = await self._r.lindex(key, 0)
        records: list[Record] = []
        if first_raw is not None:
            first_seq = Record.model_validate_json(first_raw).seq
            start = max(0, after_seq - first_seq + 1)
            raw = cast(list[str], await self._r.lrange(key, start, start + limit - 1))
            records = [Record.model_validate_json(r) for r in raw]
            records = [r for r in records if r.seq > after_seq]
        last_written = int(meta["next_seq"]) - 1
        next_seq = records[-1].seq if records else max(after_seq, last_written)
        return LogPage(
            task_id=task_id,
            state=cast(TaskState, meta["state"]),
            title=meta["title"],
            records=records,
            next_seq=next_seq,
            dropped=int(meta.get("dropped", 0)),
            cancel_requested=meta.get("cancel") == "1",
        )

    async def latest(self, owner: str) -> str | None:
        newest = cast(list[str], await self._r.zrevrange(self._owner_index(owner), 0, 0))
        for task_id in newest:
            if await self._r.exists(self._meta(task_id)):
                return task_id
        return None

    async def request_cancel(self, task_id: str, owner: str) -> None:
        meta = await self._owned(task_id, owner)
        if meta["state"] not in TERMINAL_STATES:
            await self._r.hset(self._meta(task_id), "cancel", 1)

    async def cancel_requested(self, task_id: str) -> bool:
        return await self._r.hget(self._meta(task_id), "cancel") == "1"

    async def answer(self, task_id: str, owner: str, ask_id: str, answer: str) -> None:
        await self._owned(task_id, owner)
        await self._r.hsetnx(self._answers(task_id), ask_id, answer)
        await self._r.expire(self._answers(task_id), self._ttl)

    async def get_answer(self, task_id: str, ask_id: str) -> str | None:
        value = await self._r.hget(self._answers(task_id), ask_id)
        return None if value is None else str(value)
