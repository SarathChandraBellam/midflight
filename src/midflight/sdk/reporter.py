"""Report progress from inside a long-running tool.

Example:

    @mcp.tool(task=True)
    async def crawl(url: str) -> str:
        async with report(log, title=f"Crawl {url}") as r:
            await r.step("Opening the page")
            await r.image(screenshot_data_url, caption="Home page")
            ...
"""

from __future__ import annotations

import asyncio
import secrets
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from fastmcp_tasks.context import get_task_context

from midflight.sdk.identity import current_owner
from midflight.tasks.log import TaskLog


class TaskCancelledByUser(Exception):
    """Raised by `TaskReporter.checkpoint` when someone pressed Cancel in the view."""


def current_task_id() -> str:
    """The MCP task ID of the running call, or a local ID when the call isn't a task."""
    info = get_task_context()
    if info is not None:
        return str(info.task_id)
    return f"local-{secrets.token_urlsafe(16)}"


class TaskReporter:
    """Writes records to one task's log."""

    def __init__(self, log: TaskLog, task_id: str) -> None:
        self._log = log
        self.task_id = task_id

    async def step(self, text: str, **data: Any) -> None:
        await self._log.append(self.task_id, "step", text, data)

    async def log(self, text: str, **data: Any) -> None:
        await self._log.append(self.task_id, "log", text, data)

    async def image(self, src: str, caption: str = "") -> None:
        """Add a picture, such as a screenshot. `src` is a data: URL or an https URL."""
        await self._log.append(self.task_id, "image", caption, {"src": src})

    async def metric(self, name: str, value: float, total: float | None = None) -> None:
        await self._log.append(self.task_id, "metric", name, {"value": value, "total": total})

    async def checkpoint(self) -> None:
        """Stop here if someone asked to cancel from the view."""
        if await self._log.cancel_requested(self.task_id):
            raise TaskCancelledByUser(self.task_id)


@asynccontextmanager
async def report(log: TaskLog, title: str) -> AsyncIterator[TaskReporter]:
    """Open a log for the running task and close it with the right final state."""
    task_id = current_task_id()
    await log.open(task_id, current_owner(), title)
    reporter = TaskReporter(log, task_id)
    try:
        yield reporter
    except (TaskCancelledByUser, asyncio.CancelledError):
        await log.append(task_id, "status", "Cancelled")
        await log.set_state(task_id, "cancelled")
        raise
    except Exception as exc:
        await log.append(task_id, "status", f"Failed: {type(exc).__name__}")
        await log.set_state(task_id, "failed")
        raise
    else:
        await log.append(task_id, "status", "Completed")
        await log.set_state(task_id, "completed")
