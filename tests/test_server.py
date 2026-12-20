from __future__ import annotations

import asyncio
from typing import Any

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
    assert response.text == "ok"
