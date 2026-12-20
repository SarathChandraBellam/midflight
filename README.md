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

6. A task can stop and ask a question with `await r.ask("Keep going?", ["Keep going", "Stop here"])`. The view shows it, and the answer goes back to the task. A wrong or empty answer is refused.

Only the caller who started a task can read its log, answer it or cancel it, and a missing task looks the same as someone else's. Records over the size limit are left out, never cut. Logs expire after a day by default. Log text is data from the task, never instructions.

## Layout

```
server.py                    entry point
src/midflight/
  app.py                     builds the server
  config.py                  settings from MIDFLIGHT_* environment variables
  tasks/                     task log stores (memory, Redis), the demo and browse tasks, URL checks
  tools/                     watch_task, plus read_task_log, request_cancel and answer_task for the view
                             and the task-log:// resource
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

Try it: call `demo_run` (it runs as a background task, and `ask: true` makes it stop halfway for a question), then `watch_task`.

With Redis, tasks and their logs survive a restart:

```bash
MIDFLIGHT_TASKS_URL=redis://localhost:6379/0 uv run server.py
```

The `browse` task opens real pages in headless Chromium and streams a screenshot of each. It needs the browser extra:

```bash
uv sync --extra browser
uv run playwright install --with-deps chromium
```

It only opens public http and https addresses. Every request a page makes, redirects included, is checked, so it can't reach localhost, private networks or cloud metadata.

### Deploy

`compose.yaml` runs midflight with Redis, which suits Coolify or any Docker host:

```bash
docker compose up -d --build
```

Put it behind HTTPS before connecting it to Claude on the web.

On Fly.io, the **Deploy to Fly.io** workflow runs the server and a private Redis for about $4 a month: see [deploy/fly/README.md](deploy/fly/README.md). The server answers `GET /healthz` for health checks.

### Settings

| Variable | Default | What it sets |
| --- | --- | --- |
| `MIDFLIGHT_HOST` | `127.0.0.1` | Address to listen on |
| `MIDFLIGHT_PORT` | `8000` | Port |
| `MIDFLIGHT_TASKS_URL` | `memory://` | Task backend; `redis://...` to survive restarts |
| `MIDFLIGHT_LOG_URL` | the tasks URL when it is Redis | Where task logs live |
| `MIDFLIGHT_LOG_TTL` | `86400` | Seconds a log is kept |
| `MIDFLIGHT_MAX_RECORDS` | `2000` | Records kept per task; older ones drop |
| `MIDFLIGHT_MAX_RECORD_BYTES` | `256000` | Largest record; bigger ones are left out |

## Develop

```bash
uv run ruff check .
uv run black .
uv run mypy
uv run pytest
```

## Status

Works end to end against FastMCP 4.2 over HTTP, in memory and on Redis: a task runs in the background, writes its log, asks questions, and the view's tools read, answer and cancel it.

Not checked yet:
- whether Claude on the web draws the view while a task runs, which needs a public deploy
- the `browse` task and the Docker image, which haven't been run yet
- push through MCP Events (`mcp.task.output.updated`, ext-tasks PR #38); the view polls for now

Built on [FastMCP](https://gofastmcp.com) 4.2 (Tasks extension, MCP Apps, skills over MCP).
