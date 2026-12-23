from __future__ import annotations

import asyncio
from typing import Any

import pytest

from midflight.tasks.log import STOPPED_MESSAGE, InMemoryTaskLog, TaskLog, UnknownTaskError


async def test_records_are_ordered_and_resumable(log: TaskLog) -> None:
    await log.open("t1", "alice", "Job")
    for i in range(3):
        await log.append("t1", "step", f"step {i}")
    first = await log.read("t1", "alice", after_seq=0, limit=2)
    assert [r.seq for r in first.records] == [1, 2]
    rest = await log.read("t1", "alice", after_seq=first.next_seq)
    assert [r.seq for r in rest.records] == [3]
    empty = await log.read("t1", "alice", after_seq=rest.next_seq)
    assert empty.records == []
    assert empty.next_seq == 3


async def test_other_owner_cannot_read_cancel_or_answer(log: TaskLog) -> None:
    await log.open("t1", "alice", "Job")
    with pytest.raises(UnknownTaskError):
        await log.read("t1", "mallory")
    with pytest.raises(UnknownTaskError):
        await log.request_cancel("t1", "mallory")
    with pytest.raises(UnknownTaskError):
        await log.answer("t1", "mallory", "a1", "yes")


async def test_unknown_task_reads_like_someone_elses(log: TaskLog) -> None:
    with pytest.raises(UnknownTaskError):
        await log.read("nope", "alice")


async def test_oversized_record_is_left_out_not_cut(log: TaskLog) -> None:
    await log.open("t1", "alice", "Job")
    record = await log.append("t1", "log", "x" * 500)
    assert record.text.startswith("[record left out")
    assert record.data == {"omitted_bytes": 502}


async def test_old_records_drop_past_the_cap(log: TaskLog) -> None:
    await log.open("t1", "alice", "Job")
    for i in range(5):
        await log.append("t1", "log", str(i))
    page = await log.read("t1", "alice")
    assert [r.text for r in page.records] == ["2", "3", "4"]
    assert page.dropped == 2
    resumed = await log.read("t1", "alice", after_seq=3)
    assert [r.seq for r in resumed.records] == [4, 5]


async def test_latest_returns_newest_task_for_owner(log: TaskLog) -> None:
    await log.open("a", "alice", "First")
    await log.open("b", "alice", "Second")
    await log.open("c", "bob", "Bob's")
    assert await log.latest("alice") == "b"
    assert await log.latest("nobody") is None


async def test_cancel_only_before_the_task_ends(log: TaskLog) -> None:
    await log.open("t1", "alice", "Job")
    await log.request_cancel("t1", "alice")
    assert await log.cancel_requested("t1")
    await log.open("t2", "alice", "Done job")
    await log.set_state("t2", "completed")
    await log.request_cancel("t2", "alice")
    assert not await log.cancel_requested("t2")


async def test_first_answer_wins(log: TaskLog) -> None:
    await log.open("t1", "alice", "Job")
    await log.answer("t1", "alice", "a1", "yes")
    await log.answer("t1", "alice", "a1", "no")
    assert await log.get_answer("t1", "a1") == "yes"
    assert await log.get_answer("t1", "other") is None


async def test_memory_log_expires_old_tasks() -> None:
    log = InMemoryTaskLog(ttl_seconds=0)
    await log.open("old", "alice", "Old")
    await log.open("new", "alice", "New")
    with pytest.raises(UnknownTaskError):
        await log.read("old", "alice")


@pytest.fixture(params=["memory", "redis"])
async def roomy_log(request: pytest.FixtureRequest) -> Any:
    """A log with room for pictures and a short heartbeat window."""
    common: dict[str, Any] = {"max_task_image_bytes": 100, "stale_after_seconds": 0.2}
    if request.param == "memory":
        yield InMemoryTaskLog(**common)
        return
    from fakeredis import FakeAsyncRedis

    from midflight.tasks.redis_log import RedisTaskLog

    redis = FakeAsyncRedis(decode_responses=True)
    yield RedisTaskLog(redis, **common)
    await redis.aclose()


async def test_task_without_heartbeat_reads_as_failed(roomy_log: TaskLog) -> None:
    await roomy_log.open("t1", "alice", "Job")
    await roomy_log.beat("t1")
    assert (await roomy_log.read("t1", "alice")).state == "working"
    await asyncio.sleep(0.3)
    page = await roomy_log.read("t1", "alice")
    assert page.state == "failed"
    assert page.error == STOPPED_MESSAGE
    assert await roomy_log.running_count("alice") == 0


async def test_reopen_counts_attempts(roomy_log: TaskLog) -> None:
    assert await roomy_log.open("t1", "alice", "Job") == 1
    await roomy_log.set_state("t1", "failed", "boom")
    assert await roomy_log.open("t1", "alice", "Job") == 2
    page = await roomy_log.read("t1", "alice")
    assert page.attempt == 2
    assert page.state == "working"


async def test_each_owner_lists_only_their_tasks(roomy_log: TaskLog) -> None:
    await roomy_log.open("a1", "alice", "A one")
    await roomy_log.open("a2", "alice", "A two")
    await roomy_log.open("b1", "bob", "B one")
    await roomy_log.set_state("a1", "completed")
    titles = [t.title for t in await roomy_log.list_tasks("alice")]
    assert sorted(titles) == ["A one", "A two"]
    assert [t.title for t in await roomy_log.list_tasks("bob")] == ["B one"]
    for tid in ("a2", "b1"):
        await roomy_log.beat(tid)
    assert await roomy_log.running_count("alice") == 1


async def test_pictures_are_kept_apart_within_a_budget(roomy_log: TaskLog) -> None:
    await roomy_log.open("t1", "alice", "Job")
    image_id = await roomy_log.put_image("t1", "data:image/png;base64," + "A" * 40)
    assert image_id is not None
    assert (await roomy_log.get_image("t1", "alice", image_id)).endswith("A" * 40)
    assert await roomy_log.put_image("t1", "data:image/png;base64," + "B" * 60) is None
    with pytest.raises(UnknownTaskError):
        await roomy_log.get_image("t1", "bob", image_id)
