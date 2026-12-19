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


class NoAnswerError(TimeoutError):
    """Raised by `TaskReporter.ask` when nobody answered in time."""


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

    async def ask(
        self,
        question: str,
        options: list[str] | None = None,
        *,
        wait_seconds: float = 600.0,
        poll_every: float = 0.5,
    ) -> str:
        """Pause and wait for an answer given in the live view.

        The task shows as waiting for input until someone answers. With
        `options`, the answer is one of them. Raises `NoAnswerError` after
        `wait_seconds`, and stops early if someone presses Cancel.
        """
        ask_id = secrets.token_urlsafe(8)
        await self._log.append(
            self.task_id, "ask", question, {"ask_id": ask_id, "options": options or []}
        )
        await self._log.set_state(self.task_id, "input_required")
        loop = asyncio.get_running_loop()
        deadline = loop.time() + wait_seconds
        try:
            while True:
                answer = await self._log.get_answer(self.task_id, ask_id)
                if answer is not None:
                    await self._log.append(self.task_id, "status", f"Answered: {answer}")
                    return answer
                await self.checkpoint()
                if loop.time() >= deadline:
                    raise NoAnswerError(question)
                await asyncio.sleep(poll_every)
        finally:
            await self._log.set_state(self.task_id, "working")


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
