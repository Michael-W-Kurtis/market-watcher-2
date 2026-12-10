#!/bin/bash
# Explain queued big moves. Separate from the price watcher.
# Calls OpenClaw with no model flag, so it uses whatever model is configured.
# This script does not export .env. explain_pending.py loads it, which
# is how TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID reach the sender.
cd "$(dirname "$0")"
if [ ! -f .env ]; then
  echo "Missing .env in $(pwd)" >&2
  exit 1
fi
mkdir -p logs
exec flock -n logs/explain.lock python3 explain_pending.py
