# Deploying midflight on Fly.io

Two small Fly apps in one region, named by `app` and `primary_region` in `fly.toml` (now `midflight-g-ieha` in `iad`):

| App | What it runs | Size | Monthly price at Fly's list rates |
| --- | --- | --- | --- |
| `midflight-g-ieha` | the MCP server, public at `https://midflight-g-ieha.fly.dev/mcp` | shared-cpu-1x, 256 MB | $1.94 |
| `midflight-g-ieha-redis` | Redis for tasks and logs, private only | shared-cpu-1x, 256 MB, 1 GB volume | $1.94 + $0.15 |

That's about $4 a month, inside the free plan's $5 of monthly usage. Anything past $5 is billed. The `browse` task is left out here because Chromium needs about 1 GB of memory.

## One-time setup

1. Sign up at fly.io and add a card. Without a card, Fly stops a trial machine after 5 minutes.
2. Make a deploy token for your organization: `fly tokens create org` (or in the dashboard under Tokens).
3. In this repo on GitHub, open Settings > Secrets and variables > Actions, and add a secret named `FLY_API_TOKEN` with that token.

## Deploy

Run the **Deploy to Fly.io** workflow from the Actions tab. The first run creates whatever is missing (the apps, the Redis volume and a Redis password), then deploys. Later runs only deploy.

To deploy from your own machine instead (needs `flyctl`, `jq` and `openssl`):

```bash
fly auth login
./deploy/fly/deploy.sh
```

To deploy only the server, with no Redis (tasks kept in memory):

```bash
fly deploy --ha=false
```

The server listens on port 8080 on Fly, matching `internal_port`, which Fly's dashboard launch also uses.

## Connect it

Add `https://midflight-g-ieha.fly.dev/mcp` as a custom connector in Claude. Then ask Claude to run `demo_run` with `ask` set to true and to call `watch_task`.

The server has no sign-in yet, so anyone with the address can run the demo task and open the newest task's view. Add sign-in before you share it.
