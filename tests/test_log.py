from __future__ import annotations

import pytest

from midflight.tasks.log import InMemoryTaskLog, UnknownTaskError


async def test_records_are_ordered_and_resumable() -> None:
    log = InMemoryTaskLog()
    await log.open("t1", "alice", "Job")
    for i in range(5):
        await log.append("t1", "step", f"step {i}")
    first = await log.read("t1", "alice", after_seq=0, limit=3)
    assert [r.seq for r in first.records] == [1, 2, 3]
    rest = await log.read("t1", "alice", after_seq=first.next_seq)
    assert [r.seq for r in rest.records] == [4, 5]
    empty = await log.read("t1", "alice", after_seq=rest.next_seq)
    assert empty.records == []
    assert empty.next_seq == 5


async def test_other_owner_cannot_read() -> None:
    log = InMemoryTaskLog()
    await log.open("t1", "alice", "Job")
    with pytest.raises(UnknownTaskError):
        await log.read("t1", "mallory")
    with pytest.raises(UnknownTaskError):
        await log.request_cancel("t1", "mallory")


async def test_oversized_record_is_left_out_not_cut() -> None:
    log = InMemoryTaskLog(max_record_bytes=100)
    await log.open("t1", "alice", "Job")
    record = await log.append("t1", "log", "x" * 500)
    assert record.text.startswith("[record left out")
    assert record.data == {"omitted_bytes": 502}


async def test_old_records_drop_past_the_cap() -> None:
    log = InMemoryTaskLog(max_records=3)
    await log.open("t1", "alice", "Job")
    for i in range(5):
        await log.append("t1", "log", str(i))
    page = await log.read("t1", "alice")
    assert [r.text for r in page.records] == ["2", "3", "4"]
    assert page.dropped == 2


async def test_latest_returns_newest_task_for_owner() -> None:
    log = InMemoryTaskLog()
    await log.open("a", "alice", "First")
    await log.open("b", "alice", "Second")
    await log.open("c", "bob", "Bob's")
    assert await log.latest("alice") == "b"
    assert await log.latest("nobody") is None
