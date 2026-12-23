"""A demo long-running task that writes steps, logs, pictures and progress."""

from __future__ import annotations

import asyncio
from base64 import b64encode

from fastmcp import FastMCP

from midflight.sdk.reporter import report
from midflight.tasks.log import TaskLog

_COLORS = ["#4f7cff", "#22a06b", "#e2a03f", "#d14d72", "#7b61ff", "#1a9fb5"]


def _frame(step: int, total: int) -> str:
    """A small SVG standing in for a screenshot."""
    color = _COLORS[step % len(_COLORS)]
    width = int(280 * step / total)
    svg = (
        "<svg xmlns='http://www.w3.org/2000/svg' width='320' height='180'>"
        "<rect width='320' height='180' fill='#f4f5f7'/>"
        f"<rect x='20' y='120' width='{width}' height='16' rx='8' fill='{color}'/>"
        f"<text x='20' y='80' font-family='sans-serif' font-size='28' fill='#333'>"
        f"Step {step} of {total}</text></svg>"
    )
    return "data:image/svg+xml;base64," + b64encode(svg.encode()).decode()


def register_demo(mcp: FastMCP, log: TaskLog) -> None:
    """Add the demo task to a server."""

    @mcp.tool(task=True)
    async def demo_run(steps: int = 8, seconds_per_step: float = 1.5, ask: bool = False) -> str:
        """Run a demo job that takes a while, reporting each step to the live view.

        Starts as a background task. Call watch_task afterwards to watch it.
        With ask=True it stops halfway and asks a question in the view (or, in a
        plain call, through the host's own question prompt).
        """
        steps = max(1, min(steps, 50))
        seconds_per_step = max(0.0, min(seconds_per_step, 30.0))
        async with report(log, title=f"Demo job, {steps} steps") as r:
            for i in range(1, steps + 1):
                await r.checkpoint()
                await r.step(f"Step {i} of {steps}: working")
                await r.log(f"step {i} started")
                await asyncio.sleep(seconds_per_step)
                await r.image(_frame(i, steps), caption=f"After step {i}")
                await r.metric("progress", i, total=steps)
                if ask and i == (steps + 1) // 2:
                    choice = await r.ask(
                        "Halfway there. Keep going?",
                        ["Keep going", "Stop here"],
                        default="Keep going",
                    )
                    if choice == "Stop here":
                        return f"Demo job stopped after {i} of {steps} steps, as asked."
        if r.cancelled:
            return f"Demo job: {r.stopped_summary}"
        return f"Demo job finished {steps} steps."
