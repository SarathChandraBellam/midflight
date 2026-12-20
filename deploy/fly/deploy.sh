#!/usr/bin/env bash
# Creates midflight's two Fly apps on the first run, then deploys both.
# Needs FLY_API_TOKEN and flyctl. Safe to run again.
set -euo pipefail

APP="${FLY_APP:?set FLY_APP to the app name}"
REDIS_APP="${APP}-redis"
REGION="${FLY_REGION:-bom}"
ORG="${FLY_ORG:-personal}"

app_exists() {
  flyctl apps list --json | jq -e --arg n "$1" 'map(.Name // .name) | index($n) != null' >/dev/null
}

new_password=""
if ! app_exists "$REDIS_APP"; then
  echo "Creating $REDIS_APP"
  flyctl apps create "$REDIS_APP" --org "$ORG"
  new_password="$(openssl rand -hex 24)"
  echo "::add-mask::$new_password"
  flyctl secrets set REDIS_PASSWORD="$new_password" -a "$REDIS_APP" --stage
  flyctl volumes create redis_data --size 1 --region "$REGION" -a "$REDIS_APP" --yes
fi
flyctl deploy deploy/fly-redis -c deploy/fly-redis/fly.toml -a "$REDIS_APP" \
  --primary-region "$REGION" --ha=false --yes

if ! app_exists "$APP"; then
  echo "Creating $APP"
  flyctl apps create "$APP" --org "$ORG"
fi
if [ -n "$new_password" ]; then
  flyctl secrets set \
    MIDFLIGHT_TASKS_URL="redis://:${new_password}@${REDIS_APP}.internal:6379/0" \
    -a "$APP" --stage
fi
flyctl deploy . -c fly.toml -a "$APP" --primary-region "$REGION" --ha=false --yes

echo "midflight is at https://${APP}.fly.dev/mcp"
