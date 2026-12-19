"""A real workload: open pages in a headless browser and stream screenshots.

Needs the `browser` extra and a Chromium build:

    uv sync --extra browser
    uv run playwright install --with-deps chromium
"""

from __future__ import annotations

import importlib.util
from base64 import b64encode
from typing import TYPE_CHECKING

from fastmcp import FastMCP
from fastmcp.exceptions import ToolError

from midflight.sdk.reporter import report
from midflight.tasks.log import TaskLog
from midflight.tasks.urls import BlockedURLError, check_public_url

if TYPE_CHECKING:
    from playwright.async_api import Route

MAX_PAGES = 10
VIEWPORT = {"width": 960, "height": 600}


def browser_available() -> bool:
    """True when the Playwright package is installed."""
    return importlib.util.find_spec("playwright") is not None


def register_browse(mcp: FastMCP, log: TaskLog) -> None:
    """Add the browse task to a server, when Playwright is installed."""
    if not browser_available():
        return

    @mcp.tool(task=True)
    async def browse(urls: list[str], ask_before_each: bool = False) -> str:
        """Open each web page in a headless browser and stream a screenshot of each.

        Starts as a background task. Call watch_task afterwards to watch it.
        With ask_before_each=True it asks in the view before opening each page.
        Only public http and https addresses are opened, at most 10 pages.
        """
        from playwright.async_api import async_playwright

        if not urls:
            raise ToolError("Give at least one address.")
        urls = urls[:MAX_PAGES]
        visited = 0
        async with report(log, title=f"Browse {len(urls)} page(s)") as r:

            async def guard(route: Route) -> None:
                # Every request the page makes, redirects included, must stay public.
                try:
                    await check_public_url(route.request.url)
                except BlockedURLError:
                    await route.abort("blockedbyclient")
                    return
                await route.continue_()

            async with async_playwright() as pw:
                browser = await pw.chromium.launch()
                try:
                    page = await browser.new_page(viewport=VIEWPORT)  # type: ignore[arg-type]
                    await page.route("**/*", guard)
                    for i, url in enumerate(urls, start=1):
                        await r.checkpoint()
                        try:
                            await check_public_url(url)
                        except BlockedURLError as exc:
                            await r.log(f"Skipped: {exc}")
                            continue
                        if ask_before_each:
                            choice = await r.ask(f"Open {url}?", ["Open", "Skip"])
                            if choice == "Skip":
                                continue
                        await r.step(f"Opening page {i} of {len(urls)}")
                        await r.log(url)
                        try:
                            await page.goto(url, wait_until="load", timeout=30_000)
                        except Exception as exc:
                            await r.log(f"Couldn't load page {i}: {type(exc).__name__}")
                            continue
                        shot = await page.screenshot(type="jpeg", quality=55)
                        src = "data:image/jpeg;base64," + b64encode(shot).decode()
                        await r.image(src, caption=f"Page {i}")
                        await r.metric("pages", i, total=len(urls))
                        visited += 1
                finally:
                    await browser.close()
        return f"Opened {visited} of {len(urls)} page(s)."
