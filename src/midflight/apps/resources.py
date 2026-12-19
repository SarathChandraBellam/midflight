"""Registers the live view as an MCP Apps UI resource."""

from __future__ import annotations

from importlib.resources import files

from fastmcp import FastMCP
from fastmcp.apps import UI_MIME_TYPE

VIEW_URI = "ui://midflight/watch"


def view_html() -> str:
    """The live view's HTML, shipped inside the package."""
    return files("midflight.apps").joinpath("watch.html").read_text(encoding="utf-8")


def register_views(mcp: FastMCP) -> None:
    """Add the view resource to a server."""

    @mcp.resource(VIEW_URI, mime_type=UI_MIME_TYPE, name="midflight live view")
    def watch_view() -> str:
        """Live view of a running task: steps, log, pictures and progress."""
        return view_html()
