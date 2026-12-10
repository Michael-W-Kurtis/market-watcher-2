#!/bin/bash
# Starts the intraday watcher in the background for today's cash session.
# It waits for the open and stops at the close. Overnight and weekend
# crypto checks are cron runs of run_once.sh, not this loop. Mutual funds
# are not part of this loop; cron runs run_once.sh --after-close for those.
# Secrets are .env and .telegram_chat_id in this directory.
cd "$(dirname "$0")"
if [ ! -f .env ] || [ ! -f .telegram_chat_id ]; then
  echo "Missing .env or .telegram_chat_id in $(pwd)" >&2
  exit 1
fi
set -a
. ./.env
set +a
pgrep -f "market_watch.py" >/dev/null && { echo "already running"; exit 0; }
mkdir -p logs
nohup python3 market_watch.py --quiet-start >> "logs/$(date +%F).log" 2>&1 &
echo "started pid $!"
