"""Registers the live view as an MCP Apps UI resource."""

from __future__ import annotations

from importlib.resources import files

from fastmcp import FastMCP
from fastmcp.apps import UI_MIME_TYPE, AppConfig, ResourceCSP

VIEW_URI = "ui://midflight/watch"


def view_html() -> str:
    """The live view's HTML, shipped inside the package."""
    return files("midflight.apps").joinpath("watch.html").read_text(encoding="utf-8")


def register_views(mcp: FastMCP, image_domains: tuple[str, ...] = ()) -> None:
    """Add the view resource to a server.

    Pictures normally travel as data: URLs through the view's own tool calls, so
    the view needs no outside origins. List `image_domains` to allow https pictures.
    """
    app = AppConfig(
        csp=ResourceCSP(resource_domains=list(image_domains)) if image_domains else None,
        prefers_border=True,
    )

    @mcp.resource(VIEW_URI, mime_type=UI_MIME_TYPE, name="midflight live view", app=app)
    def watch_view() -> str:
        """Live view of a running task: steps, pictures, tables, checks, questions and progress."""
        return view_html()
