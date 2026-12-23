"""Report progress from inside a long-running tool.

Example:

    @mcp.tool(task=True)
    async def crawl(url: str) -> str:
        async with report(log, title=f"Crawl {url}") as r:
            await r.step("Opening the page")
            await r.image(screenshot_data_url, caption="Home page")
            choice = await r.ask("Keep going?", ["Keep going", "Stop"], default="Stop")
        if r.cancelled:
            return r.stopped_summary
        ...

What the reporter takes care of:

- Each step is also the MCP task's status message, so hosts without the live
  view still show "Step 3 of 6" in their task list.
- A heartbeat runs while the tool runs, so a task whose server stopped reads as
  failed, not as working forever.
- Cancel in the view stops the tool at once, even mid-step, and the tool ends
  with a normal result that says where it stopped.
- A question works both ways: in a background task the view shows it; in a plain
  tool call it becomes an MCP elicitation, so the chat never hangs on it.
- Pictures are stored apart from the log, within a budget per task.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import re
import secrets
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any

from fastmcp.exceptions import ToolError
from fastmcp_tasks.context import get_task_context

from midflight.sdk.identity import current_owner
from midflight.tasks.log import TaskLog

logger = logging.getLogger("midflight")


class TaskCancelledByUser(Exception):
    """Raised by `TaskReporter.checkpoint` when someone pressed Cancel in the view."""


class NoAnswerError(TimeoutError):
    """Raised by `TaskReporter.ask` when nobody answered in time and there's no default."""


@dataclass
class Limits:
    """Server-wide limits for reporters. `configure` sets them from the settings."""

    heartbeat_seconds: float = 5.0
    cancel_poll_seconds: float = 0.5
    ask_timeout_seconds: float = 300.0
    max_running_per_owner: int = 3


LIMITS = Limits()


def configure(
    *,
    heartbeat_seconds: float | None = None,
    ask_timeout_seconds: float | None = None,
    max_running_per_owner: int | None = None,
    cancel_poll_seconds: float | None = None,
) -> None:
    """Set the reporter limits for this process."""
    if heartbeat_seconds is not None:
        LIMITS.heartbeat_seconds = heartbeat_seconds
    if ask_timeout_seconds is not None:
        LIMITS.ask_timeout_seconds = ask_timeout_seconds
    if max_running_per_owner is not None:
        LIMITS.max_running_per_owner = max_running_per_owner
    if cancel_poll_seconds is not None:
        LIMITS.cancel_poll_seconds = cancel_poll_seconds


def current_task_id() -> tuple[str, bool]:
    """The MCP task ID of the running call and True, or a local ID and False for a plain call."""
    info = get_task_context()
    if info is not None:
        return str(info.task_id), True
    return f"local-{secrets.token_urlsafe(16)}", False


def safe_reason(exc: BaseException) -> str:
    """A short failure reason a person can read, without paths or long internals."""
    text = str(exc).strip().splitlines()[0] if str(exc).strip() else ""
    text = re.sub(r"(/[\w.\-]+){2,}", "[path]", text)[:200]
    name = type(exc).__name__
    return f"{name}: {text}" if text else name


async def _set_task_status(message: str) -> None:
    """Mirror a line into the MCP task's statusMessage, when running as a task."""
    try:
        from docket.dependencies import current_execution

        await current_execution.get().progress.set_message(message[:500])
    except (LookupError, ImportError):
        return
    except Exception:
        logger.debug("could not set the task status message", exc_info=True)


class TaskReporter:
    """Writes records to one task's log."""

    def __init__(self, log: TaskLog, task_id: str, *, is_task: bool = True) -> None:
        self._log = log
        self.task_id = task_id
        self.is_task = is_task
        self.cancelled = False
        self.started = time.time()
        self.steps = 0
        self.last_step = ""

    @property
    def stopped_summary(self) -> str:
        where = f" after step {self.steps}" if self.steps else ""
        return f"Stopped by you{where}" + (f" ({self.last_step})." if self.last_step else ".")

    async def step(self, text: str, **data: Any) -> None:
        self.steps += 1
        self.last_step = text
        await self._log.append(self.task_id, "step", text, data)
        await _set_task_status(text)

    async def log(self, text: str, **data: Any) -> None:
        await self._log.append(self.task_id, "log", text, data)

    async def image(self, src: str, caption: str = "", **data: Any) -> None:
        """Add a picture, such as a screenshot. `src` is a data: URL or an https URL.

        The picture is stored apart from the log; the record holds its ID.
        """
        image_id = await self._log.put_image(self.task_id, src)
        if image_id is None:
            await self.log(f"Picture left out: this task's picture budget is spent ({caption})")
            return
        await self._log.append(self.task_id, "image", caption, {"image_id": image_id, **data})

    async def metric(
        self, name: str, value: float, total: float | None = None, unit: str | None = None
    ) -> None:
        await self._log.append(
            self.task_id, "metric", name, {"value": value, "total": total, "unit": unit}
        )

    async def table(
        self, title: str, columns: list[str], rows: list[list[Any]], **data: Any
    ) -> None:
        """Add a small table, such as values read from a page. Each row may end in a status."""
        await self._log.append(
            self.task_id, "table", title, {"columns": columns, "rows": rows, **data}
        )

    async def check(self, name: str, ok: bool, detail: str = "") -> None:
        await self._log.append(self.task_id, "check", name, {"ok": ok, "detail": detail})

    async def checkpoint(self) -> None:
        """Stop here if someone asked to cancel from the view."""
        if self.cancelled or await self._log.cancel_requested(self.task_id):
            raise TaskCancelledByUser(self.task_id)

    async def ask(
        self,
        question: str,
        options: list[str] | None = None,
        *,
        default: str | None = None,
        wait_seconds: float | None = None,
        image: str | None = None,
        poll_every: float = 0.5,
    ) -> str:
        """Pause and ask a person.

        In a background task the live view shows the question and the task reads as
        waiting. In a plain tool call it's asked through MCP elicitation instead, so
        a host that can't show the view still gets the question and nothing hangs.
        With no answer in time, `default` is used when given, else `NoAnswerError`.
        """
        if not self.is_task:
            return await self._ask_inline(question, options, default)
        wait = LIMITS.ask_timeout_seconds if wait_seconds is None else wait_seconds
        ask_id = secrets.token_urlsafe(8)
        data: dict[str, Any] = {"ask_id": ask_id, "options": options or [], "default": default}
        if image:
            image_id = await self._log.put_image(self.task_id, image)
            if image_id:
                data["image_id"] = image_id
        await self._log.append(self.task_id, "ask", question, data)
        await self._log.set_state(self.task_id, "input_required")
        await _set_task_status(f"Waiting for your answer: {question}")
        loop = asyncio.get_running_loop()
        deadline = loop.time() + wait
        try:
            while True:
                answer = await self._log.get_answer(self.task_id, ask_id)
                if answer is not None:
                    await self._log.append(self.task_id, "status", f"Answered: {answer}")
                    return answer
                await self.checkpoint()
                if loop.time() >= deadline:
                    if default is not None:
                        await self._log.append(
                            self.task_id, "status", f"No answer in time, went with: {default}"
                        )
                        return default
                    raise NoAnswerError(question)
                await asyncio.sleep(poll_every)
        finally:
            await self._log.set_state(self.task_id, "working")
            await _set_task_status(self.last_step or "Working")

    async def _ask_inline(
        self, question: str, options: list[str] | None, default: str | None
    ) -> str:
        from fastmcp.server.dependencies import get_context

        try:
            ctx = get_context()
            result = await ctx.elicit(question, response_type=options if options else str)
        except Exception as exc:
            if default is not None:
                await self.log(f"Couldn't ask '{question}' here, went with: {default}")
                return default
            raise ToolError(
                "This step needs an answer, and this host can't ask questions during a "
                "plain tool call. Start the tool as a background task and open the live view."
            ) from exc
        if getattr(result, "action", "") == "accept":
            answer = str(getattr(result, "data", "")).strip()
            await self._log.append(self.task_id, "status", f"Answered: {answer}")
            return answer
        if default is not None:
            return default
        raise ToolError("The question was declined, so the tool stopped.")


async def _watch(log: TaskLog, reporter: TaskReporter, main: asyncio.Task[Any]) -> None:
    """Beat while the tool runs, and stop the tool at once when Cancel is pressed."""
    loop = asyncio.get_running_loop()
    next_beat = 0.0
    while True:
        now = loop.time()
        if now >= next_beat:
            await log.beat(reporter.task_id)
            next_beat = now + LIMITS.heartbeat_seconds
        if await log.cancel_requested(reporter.task_id):
            reporter.cancelled = True
            main.cancel()
            return
        await asyncio.sleep(LIMITS.cancel_poll_seconds)


@asynccontextmanager
async def report(log: TaskLog, title: str) -> AsyncIterator[TaskReporter]:
    """Open a log for the running task and close it with the right final state.

    Cancel from the view ends the block quietly: check `reporter.cancelled` after it
    and return `reporter.stopped_summary`. Cancel from the host (tasks/cancel) still
    propagates, so the task ends as cancelled.
    """
    task_id, is_task = current_task_id()
    owner = current_owner()
    limit = LIMITS.max_running_per_owner
    if limit > 0 and await log.running_count(owner) >= limit:
        raise ToolError(
            f"You already have {limit} tasks running. Wait for one to finish or cancel one."
        )
    attempt = await log.open(task_id, owner, title)
    if attempt > 1:
        await log.append(
            task_id, "status", f"Started again after the server stopped (try {attempt})"
        )
    reporter = TaskReporter(log, task_id, is_task=is_task)
    main = asyncio.current_task()
    watcher = asyncio.create_task(_watch(log, reporter, main)) if main else None

    async def stop_watcher() -> None:
        if watcher is not None and not watcher.done():
            watcher.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await watcher

    try:
        yield reporter
    except (TaskCancelledByUser, asyncio.CancelledError) as exc:
        by_view = isinstance(exc, TaskCancelledByUser) or reporter.cancelled
        if by_view and isinstance(exc, asyncio.CancelledError) and main is not None:
            main.uncancel()  # our own cancel: the tool goes on to return a normal result
        await stop_watcher()
        await log.append(task_id, "status", "Cancelled")
        await log.set_state(task_id, "cancelled")
        if not by_view:
            raise
        reporter.cancelled = True
    except Exception as exc:
        await stop_watcher()
        reason = safe_reason(exc)
        await log.append(task_id, "status", f"Failed: {reason}")
        await log.set_state(task_id, "failed", reason)
        raise
    else:
        await stop_watcher()
        if reporter.cancelled:  # Cancel landed just as the block finished
            await log.append(task_id, "status", "Cancelled")
            await log.set_state(task_id, "cancelled")
        else:
            await log.append(task_id, "status", "Completed")
            await log.set_state(task_id, "completed")
    finally:
        await stop_watcher()
