from __future__ import annotations

from collections.abc import AsyncIterator

import pytest
from fakeredis import FakeAsyncRedis

from midflight.tasks.log import InMemoryTaskLog, TaskLog
from midflight.tasks.redis_log import RedisTaskLog


@pytest.fixture(params=["memory", "redis"])
async def log(request: pytest.FixtureRequest) -> AsyncIterator[TaskLog]:
    """Run each log test against both stores."""
    if request.param == "memory":
        yield InMemoryTaskLog(max_records=3, max_record_bytes=100)
        return
    redis = FakeAsyncRedis(decode_responses=True)
    yield RedisTaskLog(redis, max_records=3, max_record_bytes=100)
    await redis.aclose()
