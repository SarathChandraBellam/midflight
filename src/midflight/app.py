"""Builds the midflight MCP server."""

from __future__ import annotations

from pathlib import Path

from fastmcp import FastMCP
from fastmcp.skills.provider import SkillsDirectoryProvider
from fastmcp_tasks import TasksExtension
from starlette.requests import Request
from starlette.responses import PlainTextResponse, Response

from midflight.apps import register_views
from midflight.config import Settings
from midflight.tasks.browse import register_browse
from midflight.tasks.demo import register_demo
from midflight.tasks.log import InMemoryTaskLog, TaskLog
from midflight.tasks.redis_log import RedisTaskLog
from midflight.tools import register_watch_tools

SKILLS_DIR = Path(__file__).parent / "skills"

INSTRUCTIONS = (
    "midflight shows a live view of long-running background tasks. "
    "After starting a long-running tool, call watch_task to open the view."
)


def make_log(settings: Settings) -> TaskLog:
    """Pick the task log store from the settings: Redis when a URL is set, else memory."""
    url = settings.effective_log_url
    if url:
        return RedisTaskLog.from_url(
            url,
            max_records=settings.max_records_per_task,
            max_record_bytes=settings.max_record_bytes,
            ttl_seconds=settings.log_ttl_seconds,
        )
    return InMemoryTaskLog(
        max_records=settings.max_records_per_task,
        max_record_bytes=settings.max_record_bytes,
        ttl_seconds=settings.log_ttl_seconds,
    )


def build_server(settings: Settings | None = None, log: TaskLog | None = None) -> FastMCP:
    """Create the server with tasks, the live view, its tools and the skills."""
    settings = settings or Settings.from_env()
    log = log or make_log(settings)
    mcp = FastMCP("midflight", instructions=INSTRUCTIONS)
    mcp.add_extension(TasksExtension(url=settings.tasks_url))
    register_views(mcp)
    register_watch_tools(mcp, log)
    register_demo(mcp, log)
    register_browse(mcp, log)
    mcp.add_provider(SkillsDirectoryProvider(SKILLS_DIR))

    @mcp.custom_route("/healthz", methods=["GET"])
    async def healthz(request: Request) -> Response:
        return PlainTextResponse("ok")

    return mcp


def main() -> None:
    """Run the server over Streamable HTTP."""
    settings = Settings.from_env()
    build_server(settings).run(transport="http", host=settings.host, port=settings.port)
