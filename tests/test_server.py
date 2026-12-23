from __future__ import annotations

import asyncio
from typing import Any

import pytest
from fastmcp import Client
from fastmcp_tasks import call_tool_task

from midflight.app import build_server
from midflight.apps.resources import VIEW_URI
from midflight.config import Settings
from midflight.tasks.log import InMemoryTaskLog


def _server(log: InMemoryTaskLog) -> Any:
    return build_server(Settings(), log=log)


async def test_lists_tools_view_and_skill() -> None:
    async with Client(_server(InMemoryTaskLog())) as client:
        names = {t.name for t in await client.list_tools()}
        assert {"watch_task", "demo_run"} <= names
        resources = {str(r.uri) for r in await client.list_resources()}
        assert VIEW_URI in resources
        assert any("watch-running-tasks" in uri for uri in resources)


async def test_demo_runs_as_task_and_view_reads_its_log() -> None:
    log = InMemoryTaskLog()
    async with Client(_server(log)) as client:
        task = await call_tool_task(client, "demo_run", {"steps": 3, "seconds_per_step": 0.01})
        result = await task.result()
        assert "3 steps" in str(result.data)

        watched = await client.call_tool("watch_task", {"task_id": task.task_id})
        assert watched.structured_content is not None
        assert watched.structured_content["task_id"] == task.task_id

        page = await client.call_tool("read_task_log", {"task_id": task.task_id})
        data = page.structured_content
        assert data is not None
        assert data["state"] == "completed"
        kinds = [r["kind"] for r in data["records"]]
        assert kinds.count("step") == 3
        assert kinds.count("image") == 3
        assert kinds[-1] == "status"


async def test_cancel_from_view_stops_the_task() -> None:
    log = InMemoryTaskLog()
    async with Client(_server(log)) as client:
        task = await call_tool_task(client, "demo_run", {"steps": 50, "seconds_per_step": 0.05})
        for _ in range(100):
            if await log.latest("anonymous"):
                break
            await asyncio.sleep(0.02)
        await client.call_tool("request_cancel", {"task_id": task.task_id})
        for _ in range(200):
            page = await log.read(task.task_id, "anonymous")
            if page.state == "cancelled":
                break
            await asyncio.sleep(0.02)
        assert page.state == "cancelled"


async def test_task_asks_and_view_answers() -> None:
    log = InMemoryTaskLog()
    async with Client(_server(log)) as client:
        task = await call_tool_task(
            client, "demo_run", {"steps": 4, "seconds_per_step": 0.01, "ask": True}
        )
        ask_id = None
        for _ in range(200):
            await asyncio.sleep(0.02)
            if await log.latest("anonymous") != task.task_id:
                continue
            page = await log.read(task.task_id, "anonymous")
            asks = [r for r in page.records if r.kind == "ask"]
            if asks and page.state == "input_required":
                ask_id = asks[-1].data["ask_id"]
                break
        assert ask_id is not None

        bad = await client.call_tool(
            "answer_task",
            {"task_id": task.task_id, "ask_id": ask_id, "answer": "Maybe"},
            raise_on_error=False,
        )
        assert bad.is_error

        await client.call_tool(
            "answer_task", {"task_id": task.task_id, "ask_id": ask_id, "answer": "Stop here"}
        )
        result = await task.result()
        assert "stopped after 2 of 4" in str(result.data)
        final = await log.read(task.task_id, "anonymous")
        assert final.state == "completed"
        assert any(r.text == "Answered: Stop here" for r in final.records)


async def test_health_check_answers_ok() -> None:
    import httpx

    app = _server(InMemoryTaskLog()).http_app()
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as http:
        response = await http.get("/healthz")
    assert response.status_code == 200
    assert response.json()["status"] == "ok"


async def test_cancel_mid_step_ends_with_a_clean_result() -> None:
    log = InMemoryTaskLog()
    async with Client(_server(log)) as client:
        task = await call_tool_task(client, "demo_run", {"steps": 3, "seconds_per_step": 20})
        for _ in range(200):
            if await log.latest("anonymous") == task.task_id:
                break
            await asyncio.sleep(0.02)
        started = asyncio.get_running_loop().time()
        await client.call_tool("request_cancel", {"task_id": task.task_id})
        result = await asyncio.wait_for(task.result(), timeout=10)
        assert asyncio.get_running_loop().time() - started < 5
        assert "Stopped by you after step 1" in str(result.data)
        assert (await log.read(task.task_id, "anonymous")).state == "cancelled"


async def test_unanswered_question_goes_with_the_default() -> None:
    from midflight.sdk.reporter import LIMITS

    log = InMemoryTaskLog()
    before = LIMITS.ask_timeout_seconds
    async with Client(_server(log)) as client:
        LIMITS.ask_timeout_seconds = 0.3
        try:
            task = await call_tool_task(
                client, "demo_run", {"steps": 2, "seconds_per_step": 0.01, "ask": True}
            )
            result = await asyncio.wait_for(task.result(), timeout=10)
        finally:
            LIMITS.ask_timeout_seconds = before
    assert "finished 2 steps" in str(result.data)
    page = await log.read(task.task_id, "anonymous")
    assert any("No answer in time" in r.text for r in page.records)


async def test_plain_call_question_never_hangs() -> None:
    from midflight.sdk.reporter import LIMITS

    log = InMemoryTaskLog()
    before = LIMITS.ask_timeout_seconds
    async with Client(_server(log)) as client:
        LIMITS.ask_timeout_seconds = 0.3
        try:
            result = await asyncio.wait_for(
                client.call_tool("demo_run", {"steps": 2, "seconds_per_step": 0.01, "ask": True}),
                timeout=10,
            )
        finally:
            LIMITS.ask_timeout_seconds = before
    assert "finished 2 steps" in str(result.data)


async def test_too_many_running_tasks_is_refused() -> None:
    log = InMemoryTaskLog()
    server = build_server(Settings(max_running_per_owner=1), log=log)
    async with Client(server) as client:
        first = await call_tool_task(client, "demo_run", {"steps": 3, "seconds_per_step": 1})
        for _ in range(200):
            if await log.latest("anonymous") == first.task_id:
                break
            await asyncio.sleep(0.02)
        second = await call_tool_task(client, "demo_run", {"steps": 1, "seconds_per_step": 0})
        with pytest.raises(Exception):  # noqa: B017 - the error type depends on the client
            await asyncio.wait_for(second.result(), timeout=10)
        await client.call_tool("request_cancel", {"task_id": first.task_id})


async def test_long_poll_waits_for_a_new_record() -> None:
    log = InMemoryTaskLog()
    await log.open("t1", "anonymous", "Job")
    await log.beat("t1")
    async with Client(_server(log)) as client:

        async def later() -> None:
            await asyncio.sleep(0.4)
            await log.append("t1", "log", "hello")

        writer = asyncio.create_task(later())
        page = await client.call_tool(
            "read_task_log", {"task_id": "t1", "after_seq": 0, "wait_seconds": 5}
        )
        await writer
    assert page.structured_content is not None
    assert [r["text"] for r in page.structured_content["records"]] == ["hello"]


def test_sign_in_needs_its_settings() -> None:
    from midflight.auth import AuthConfigError, make_auth

    assert make_auth(Settings()) is None
    with pytest.raises(AuthConfigError):
        make_auth(Settings(auth="github"))
    with pytest.raises(AuthConfigError):
        make_auth(
            Settings(auth="okta", auth_client_id="x", auth_client_secret="y", base_url="https://x")
        )
