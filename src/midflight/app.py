"""Builds the midflight MCP server."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

from fastmcp import FastMCP
from fastmcp.skills.provider import SkillsDirectoryProvider
from fastmcp_tasks import TasksExtension
from starlette.requests import Request
from starlette.responses import JSONResponse, Response

from midflight.apps import register_views
from midflight.auth import make_auth
from midflight.config import Settings
from midflight.docs import register_documents
from midflight.sdk.reporter import configure
from midflight.tasks.browse import register_browse
from midflight.tasks.demo import register_demo
from midflight.tasks.log import InMemoryTaskLog, TaskLog
from midflight.tasks.redis_log import RedisTaskLog
from midflight.tools import register_watch_tools

SKILLS_DIR = Path(__file__).parent / "skills"

INSTRUCTIONS = (
    "midflight shows a live view of long-running background tasks. "
    "After starting a long-running tool, call watch_task to open the view. "
    "Results come back short, with an ID; fetch details by ID only when needed."
)

logger = logging.getLogger("midflight")


def make_log(settings: Settings) -> TaskLog:
    """Pick the task log store from the settings: Redis when a URL is set, else memory."""
    url = settings.effective_log_url
    common: dict[str, Any] = {
        "max_records": settings.max_records_per_task,
        "max_record_bytes": settings.max_record_bytes,
        "ttl_seconds": settings.log_ttl_seconds,
        "max_task_image_bytes": settings.max_task_image_bytes,
        "stale_after_seconds": settings.stale_after_seconds,
    }
    if url:
        return RedisTaskLog.from_url(url, **common)
    return InMemoryTaskLog(**common)


def build_server(settings: Settings | None = None, log: TaskLog | None = None) -> FastMCP:
    """Create the server with tasks, the live view, its tools, the skills and sign-in."""
    settings = settings or Settings.from_env()
    log = log or make_log(settings)
    configure(
        heartbeat_seconds=settings.heartbeat_seconds,
        ask_timeout_seconds=settings.ask_timeout_seconds,
        max_running_per_owner=settings.max_running_per_owner,
    )
    mcp = FastMCP("midflight", instructions=INSTRUCTIONS, auth=make_auth(settings))
    mcp.add_extension(TasksExtension(url=settings.tasks_url))
    register_views(mcp, settings.image_domains)
    register_watch_tools(mcp, log)
    register_demo(mcp, log)
    register_browse(mcp, log)
    register_documents(mcp, log, settings)
    mcp.add_provider(SkillsDirectoryProvider(SKILLS_DIR))

    @mcp.custom_route("/healthz", methods=["GET"])
    async def healthz(request: Request) -> Response:
        store = "memory"
        ping = getattr(log, "ping", None)
        if ping is not None:
            try:
                await ping()
                store = "redis"
            except Exception:
                return JSONResponse({"status": "degraded", "store": "redis unreachable"}, 503)
        return JSONResponse({"status": "ok", "store": store, "sign_in": settings.auth or "off"})

    return mcp


def main() -> None:
    """Run the server over Streamable HTTP."""
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    settings = Settings.from_env()
    if not settings.auth:
        logger.warning("Sign-in is off: every caller shares one task list. Set MIDFLIGHT_AUTH.")
    build_server(settings).run(transport="http", host=settings.host, port=settings.port)
