#!/bin/bash
# Explain queued big moves. Separate from the price watcher.
# Calls OpenClaw with no model flag, so it uses whatever model is configured.
cd "$(dirname "$0")"
if [ ! -f .env ] || [ ! -f .telegram_chat_id ]; then
  echo "Missing .env or .telegram_chat_id in $(pwd)" >&2
  exit 1
fi
mkdir -p logs
exec flock -n logs/explain.lock python3 explain_pending.py
