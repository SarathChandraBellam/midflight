"""Entry point: `uv run server.py`, or `uv run fastmcp run server.py:mcp`."""

from midflight.app import build_server, main

mcp = build_server()

if __name__ == "__main__":
    main()
