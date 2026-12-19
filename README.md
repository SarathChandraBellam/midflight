# midflight

A live window into running MCP tasks.

When a tool runs as an [MCP task](https://modelcontextprotocol.io/extensions/tasks/overview), the host moves it to the background and waits for the result. midflight lets you watch it while it runs: its steps, log lines, pictures such as screenshots, and progress, in an [MCP App](https://github.com/modelcontextprotocol/ext-apps) view, with a Cancel button.

There's no standard yet for a running task's partial output ([modelcontextprotocol#3237](https://github.com/modelcontextprotocol/modelcontextprotocol/issues/3237), draft [ext-tasks PR #38](https://github.com/modelcontextprotocol/ext-tasks/pull/38)). midflight is a working take on it.

## How it works

1. A long-running tool is marked `task=True` and reports as it goes with the SDK:

   ```python
   from midflight.sdk import report

   @mcp.tool(task=True)
   async def crawl(url: str) -> str:
       async with report(log, title=f"Crawl {url}") as r:
           await r.step("Opening the page")
           await r.image(screenshot_data_url, caption="Home page")
           await r.checkpoint()  # stops here if someone pressed Cancel
           ...
   ```

2. Each record lands in the task's log with a sequence number that only goes up, so a view that reconnects picks up where it left off.
3. The model calls `watch_task` right after starting the tool. That opens the live view, which polls `read_task_log` (a tool only the view uses) until the task ends.
4. Hosts that can't show views can read the same records from the `task-log://{task_id}` resource.
5. A skill served over MCP, `watch-running-tasks`, tells the agent when to open the view.

Only the caller who started a task can read its log or cancel it. Log text is data from the task, never instructions.

## Layout

```
server.py                    entry point
src/midflight/
  app.py                     builds the server
  config.py                  settings from MIDFLIGHT_* environment variables
  tasks/                     task log store, and the demo task
  tools/                     watch_task, read_task_log, request_cancel, task-log:// resource
  apps/                      the live view (MCP App) and its ui:// resource
  sdk/                       report() and TaskReporter, for tool authors
  skills/                    skills served over MCP
tests/
```

## Run it

```bash
uv sync
uv run server.py            # Streamable HTTP on 127.0.0.1:8000/mcp
```

Try it: call `demo_run` (it runs as a background task), then `watch_task`.

Settings: `MIDFLIGHT_HOST`, `MIDFLIGHT_PORT`, `MIDFLIGHT_TASKS_URL` (default `memory://`; use `redis://...` for workers that survive restarts), `MIDFLIGHT_MAX_RECORDS`, `MIDFLIGHT_MAX_RECORD_BYTES`.

## Develop

```bash
uv run ruff check .
uv run black .
uv run mypy
uv run pytest
```

## Status

Spike. Works end to end against FastMCP 4.2 over HTTP: a task runs in the background, writes its log, and the view's tools read and cancel it. Still to check: whether Claude on the web draws the view while the task runs. The task log is in memory for now, so it lives in one process.

Built on [FastMCP](https://gofastmcp.com) 4.2 (Tasks extension, MCP Apps, skills over MCP).
