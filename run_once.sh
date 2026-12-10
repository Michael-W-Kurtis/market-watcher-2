#!/bin/bash
# One market check, then exit. Linux cron should run this every 5
# minutes, all week. Stocks and indices are scored only while the US
# cash session is open; crypto (BTC-USD, ETH-USD, SOL-USD) is scored
# every run, including nights and weekends. The evening NAV check is
# the same script with --after-close. No AI. Secrets are in .env
# (TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID).
cd "$(dirname "$0")"
if [ ! -f .env ]; then
  echo "Missing .env in $(pwd)" >&2
  exit 1
fi
set -a
. ./.env
set +a
mkdir -p logs
exec python3 market_watch.py --once "$@"
