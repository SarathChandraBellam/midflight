"""A task log in Redis, so tasks and their logs survive restarts and span workers.

Each task has a hash for its details, a list of records, a hash of answers, a
hash of pictures and an entry in its owner's index. Every key expires after
the TTL. One task writes its own log, so records stay in order without a script.
"""

from __future__ import annotations

import time
from typing import Any, cast

from redis.asyncio import Redis

from midflight.tasks.log import (
    STOPPED_MESSAGE,
    TERMINAL_STATES,
    LogPage,
    Record,
    RecordKind,
    TaskState,
    TaskSummary,
    UnknownTaskError,
    bound_record,
    is_stale,
    new_image_id,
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
        max_task_image_bytes: int = 20_000_000,
        stale_after_seconds: float = 30.0,
    ) -> None:
        self._r = redis
        self._p = prefix
        self._max_records = max_records
        self._max_record_bytes = max_record_bytes
        self._ttl = ttl_seconds
        self._max_image_bytes = max_task_image_bytes
        self._stale_after = stale_after_seconds

    @classmethod
    def from_url(cls, url: str, **kwargs: Any) -> RedisTaskLog:
        return cls(Redis.from_url(url, decode_responses=True), **kwargs)

    async def ping(self) -> bool:
        return bool(await self._r.ping())

    def _meta(self, task_id: str) -> str:
        return f"{self._p}:task:{task_id}"

    def _records(self, task_id: str) -> str:
        return f"{self._p}:log:{task_id}"

    def _answers(self, task_id: str) -> str:
        return f"{self._p}:answers:{task_id}"

    def _images(self, task_id: str) -> str:
        return f"{self._p}:images:{task_id}"

    def _owner_index(self, owner: str) -> str:
        return f"{self._p}:owner:{owner}"

    async def _touch(self, task_id: str) -> None:
        async with self._r.pipeline(transaction=False) as pipe:
            for key in (
                self._meta(task_id),
                self._records(task_id),
                self._answers(task_id),
                self._images(task_id),
            ):
                pipe.expire(key, self._ttl)
            await pipe.execute()

    async def open(self, task_id: str, owner: str, title: str) -> int:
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
                    "updated_at": now,
                    "last_beat": now,
                    "attempt": 1,
                    "image_bytes": 0,
                    "error": "",
                },
            )
            index = self._owner_index(owner)
            await self._r.zadd(index, {task_id: now})
            await self._r.zremrangebyscore(index, 0, now - self._ttl)
            await self._r.expire(index, self._ttl)
            attempt = 1
        else:
            # The same task started again, as after a worker restart.
            attempt = int(await self._r.hincrby(self._meta(task_id), "attempt", 1))
            await self._r.hset(
                self._meta(task_id),
                mapping={"state": "working", "error": "", "last_beat": now, "updated_at": now},
            )
        await self._touch(task_id)
        return attempt

    async def append(
        self, task_id: str, kind: RecordKind, text: str = "", data: dict[str, Any] | None = None
    ) -> Record:
        if not await self._r.exists(self._meta(task_id)):
            raise UnknownTaskError(task_id)
        text, payload = bound_record(text, data, self._max_record_bytes)
        record = await self._add(task_id, kind, text, payload)
        await self._touch(task_id)
        return record

    async def _add(self, task_id: str, kind: RecordKind, text: str, data: dict[str, Any]) -> Record:
        seq = int(await self._r.hincrby(self._meta(task_id), "next_seq", 1)) - 1
        record = Record(seq=seq, ts=time.time(), kind=kind, text=text, data=data)
        length = int(await self._r.rpush(self._records(task_id), record.model_dump_json()))
        await self._r.hset(self._meta(task_id), "updated_at", record.ts)
        overflow = length - self._max_records
        if overflow > 0:
            await self._r.ltrim(self._records(task_id), overflow, -1)
            await self._r.hincrby(self._meta(task_id), "dropped", overflow)
        return record

    async def set_state(self, task_id: str, state: TaskState, error: str | None = None) -> None:
        if not await self._r.exists(self._meta(task_id)):
            raise UnknownTaskError(task_id)
        await self._r.hset(
            self._meta(task_id),
            mapping={"state": state, "error": error or "", "updated_at": time.time()},
        )

    async def beat(self, task_id: str) -> None:
        if await self._r.exists(self._meta(task_id)):
            await self._r.hset(self._meta(task_id), "last_beat", time.time())

    async def _owned(self, task_id: str, owner: str) -> dict[str, str]:
        meta = cast(dict[str, str], await self._r.hgetall(self._meta(task_id)))
        # The same error for "missing" and "not yours", so IDs can't be probed.
        if not meta or meta.get("owner") != owner:
            raise UnknownTaskError(task_id)
        return await self._mark_if_stopped(task_id, meta)

    async def _mark_if_stopped(self, task_id: str, meta: dict[str, str]) -> dict[str, str]:
        last_beat = float(meta.get("last_beat") or meta.get("opened_at") or 0)
        if is_stale(meta.get("state", ""), last_beat, self._stale_after):
            # Only one reader writes the final record: whoever flips the state first.
            flipped = await self._r.hset(self._meta(task_id), "stopped", 1) == 1
            if flipped:
                await self.set_state(task_id, "failed", STOPPED_MESSAGE)
                await self._add(task_id, "status", f"Failed: {STOPPED_MESSAGE}", {})
            meta = cast(dict[str, str], await self._r.hgetall(self._meta(task_id)))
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
            opened_at=float(meta.get("opened_at", 0)),
            attempt=int(meta.get("attempt", 1)),
            error=meta.get("error") or None,
        )

    async def latest(self, owner: str) -> str | None:
        newest = cast(list[str], await self._r.zrevrange(self._owner_index(owner), 0, 0))
        for task_id in newest:
            if await self._r.exists(self._meta(task_id)):
                return task_id
        return None

    async def list_tasks(self, owner: str, limit: int = 20) -> list[TaskSummary]:
        limit = max(1, min(limit, 100))
        ids = cast(list[str], await self._r.zrevrange(self._owner_index(owner), 0, limit - 1))
        out: list[TaskSummary] = []
        for task_id in ids:
            try:
                meta = await self._owned(task_id, owner)
            except UnknownTaskError:
                continue
            out.append(
                TaskSummary(
                    task_id=task_id,
                    title=meta["title"],
                    state=cast(TaskState, meta["state"]),
                    opened_at=float(meta.get("opened_at", 0)),
                    updated_at=float(meta.get("updated_at", meta.get("opened_at", 0))),
                )
            )
        return out

    async def running_count(self, owner: str) -> int:
        return sum(t.state not in TERMINAL_STATES for t in await self.list_tasks(owner, 100))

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

    async def put_image(self, task_id: str, src: str) -> str | None:
        if not await self._r.exists(self._meta(task_id)):
            raise UnknownTaskError(task_id)
        size = len(src.encode())
        total = int(await self._r.hincrby(self._meta(task_id), "image_bytes", size))
        if total > self._max_image_bytes:
            await self._r.hincrby(self._meta(task_id), "image_bytes", -size)
            return None
        image_id = new_image_id()
        await self._r.hset(self._images(task_id), image_id, src)
        await self._r.expire(self._images(task_id), self._ttl)
        return image_id

    async def get_image(self, task_id: str, owner: str, image_id: str) -> str:
        await self._owned(task_id, owner)
        value = await self._r.hget(self._images(task_id), image_id)
        if value is None:
            raise UnknownTaskError(image_id)
        return str(value)
