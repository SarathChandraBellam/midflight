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

### What keeps it from getting stuck

- **Questions never hang.** A question waits 5 minutes by default (`MIDFLIGHT_ASK_TIMEOUT`), then goes with its `default`, or fails with a clear message when there is none. Outside a background task it's asked through MCP elicitation instead.
- **Cancel is instant.** A watcher stops the tool within half a second, even in the middle of a step, and the tool returns a normal result that says where it stopped. A cancel from the host (`tasks/cancel`) still ends the task as cancelled.
- **A stopped server shows as stopped.** Each running task writes a heartbeat. One that goes quiet for 30 seconds reads as failed, with "The server stopped while this task was running." When the task backend runs it again, the log says "Started again (try 2)".
- **Hosts without the view still see progress.** Every step is also the MCP task's status message.
- **Each person sees only their own tasks.** Turn on sign-in with GitHub, Google or Microsoft Entra ID (below). `list_my_tasks` lists your tasks, and the view has a switcher. One person can run 3 tasks at once by default (`MIDFLIGHT_MAX_RUNNING`).
- **The chat stays small.** Pictures, tables and log lines go to the view only. Pictures are stored apart from the log, within a budget per task, and the view loads them one at a time. A tool hands the model one short line and an ID, and the model fetches details by ID when it needs them.
- **The view reconnects.** It long-polls (`read_task_log` with `wait_seconds`), backs off on errors, and shows a Reconnect button after five failures.

## The demo: scanned annual reports into checked numbers

`extract_financials` reads a scanned annual report (a US Form 10-K) the way a financial data team would: it straightens each page, reads it with Tesseract OCR, finds the income statement, balance sheet, net sales by region and by product, and facts such as the ticker, employees, holders and auditor. Then it checks that the totals add up.

While it runs, the view shows each page with every word boxed, the values as tables, and the checks turning green or red. When a total doesn't add up, it stops and asks, with a cut-out of that line of the page: "Total current assets (FY2025, page 7): I read 7, but the lines above it add up to 147,957. Use 147,957?"

Two samples ship with it, made from pages of Apple's public FY2025 10-K, printed and scanned:

- `sample:apple-fy2025`: 116 values and 17 facts, 30 of 30 checks pass, in about 16 seconds.
- `sample:apple-fy2025-smudged`: the same with an ink blot on one total, so it asks.

It also takes a public https link to a PDF or picture (up to 25 MB and 40 pages). The model gets back one line, such as "Apple Inc. FY2025 (in millions): 116 values and 17 facts read, 30 of 30 checks pass. Report rpt_…". `get_report` returns one section at a time (summary, income_statement, balance_sheet, segments, products, facts, checks, review), and each value carries its page and box, so it can be traced back to the scan. Reports are kept in SQLite under `MIDFLIGHT_DATA_DIR` and are private to their owner.

It needs the documents extra and Tesseract:

```bash
sudo apt-get install tesseract-ocr     # or: brew install tesseract
uv sync --extra documents
```

## Layout

```
server.py                    entry point
src/midflight/
  app.py                     builds the server
  config.py                  settings from MIDFLIGHT_* environment variables
  auth/                      sign-in with GitHub, Google or Entra ID
  tasks/                     task log stores (memory, Redis), the demo and browse tasks, URL checks
  tools/                     watch_task and list_my_tasks, plus read_task_log, read_task_image,
                             request_cancel and answer_task for the view, and the task-log:// resource
  docs/                      the document pipeline: OCR, table and fact extraction, checks,
                             the report store, and the bundled samples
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

Try it: call `demo_run` (it runs as a background task, and `ask: true` makes it stop halfway for a question), then `watch_task`. With the documents extra, try `extract_financials` with `sample:apple-fy2025-smudged`.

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
| `MIDFLIGHT_MAX_TASK_IMAGE_BYTES` | `20000000` | Picture budget per task |
| `MIDFLIGHT_ASK_TIMEOUT` | `300` | Seconds a question waits before its default |
| `MIDFLIGHT_HEARTBEAT` | `5` | Seconds between heartbeats |
| `MIDFLIGHT_STALE_AFTER` | `30` | Seconds without a heartbeat before a task reads as failed |
| `MIDFLIGHT_MAX_RUNNING` | `3` | Tasks one person can run at once |
| `MIDFLIGHT_AUTH` | none | `github`, `google` or `entra` |
| `MIDFLIGHT_AUTH_CLIENT_ID`, `MIDFLIGHT_AUTH_CLIENT_SECRET` | | The OAuth app's ID and secret |
| `MIDFLIGHT_AUTH_TENANT_ID` | | Entra ID tenant |
| `MIDFLIGHT_BASE_URL` | | The server's public https address, for sign-in |
| `MIDFLIGHT_IMAGE_DOMAINS` | none | Comma-separated origins the view may load pictures from |
| `MIDFLIGHT_DATA_DIR` | `.midflight` | Where document reports are kept |

### Sign-in

Without sign-in, every caller shares one task list, and the server says so in its log at startup. For anything public, register an OAuth app and set, for example:

```bash
MIDFLIGHT_AUTH=entra
MIDFLIGHT_AUTH_CLIENT_ID=...
MIDFLIGHT_AUTH_CLIENT_SECRET=...
MIDFLIGHT_AUTH_TENANT_ID=...
MIDFLIGHT_BASE_URL=https://midflight.example.com
```

The redirect address to register is `MIDFLIGHT_BASE_URL` followed by `/auth/callback`. Tasks then belong to the signed-in person (the token's `sub`, `oid`, `login`, `preferred_username` or `email`).

## Develop

```bash
uv run ruff check .
uv run black .
uv run mypy
uv run pytest
```

## Status

Works end to end against FastMCP 4.2 over HTTP, in memory and on Redis: a task runs in the background, writes its log, asks questions, and the view's tools read, answer and cancel it. The document pipeline reads both samples in the test suite, including the question on the smudged one.

Not checked yet:
- whether Claude on the web draws the view while a task runs, which needs a public deploy
- the `browse` task and the Docker image, which haven't been run yet
- sign-in against a real GitHub, Google or Entra app
- the document pipeline on Fly's 256 MB machine; 512 MB is the safer size
- push through MCP Events (`mcp.task.output.updated`, ext-tasks PR #38); the view polls for now

Built on [FastMCP](https://gofastmcp.com) 4.2 (Tasks extension, MCP Apps, skills over MCP).
