#!/usr/bin/env python3
"""Explain queued big moves by asking the local OpenClaw gateway.

market_watch.py only appends logs/explain_queue.jsonl. It never calls an
AI. This script is the only piece that does. It runs `openclaw agent`
with no --model flag, so the reply comes from whatever model the gateway
is set to at that moment. Switching models in OpenClaw is enough.
"""
import hashlib
import html
import json
import os
import subprocess
import urllib.parse
import uuid
from datetime import datetime

import market_watch

HERE = market_watch.HERE
QUEUE = market_watch.EXPLAIN_QUEUE
STATE_FILE = os.path.join(HERE, "logs", "explain_state.json")
MAX_ATTEMPTS = 3
MAX_PER_RUN = 2
AGENT_TIMEOUT = 180


def load_state():
    if not os.path.exists(STATE_FILE):
        return {"sent": [], "attempts": {}}
    try:
        data = json.load(open(STATE_FILE))
    except (OSError, ValueError):
        return {"sent": [], "attempts": {}}
    data.setdefault("sent", [])
    data.setdefault("attempts", {})
    return data


def save_state(state):
    os.makedirs(os.path.dirname(STATE_FILE), exist_ok=True)
    tmp = STATE_FILE + ".tmp"
    with open(tmp, "w") as f:
        json.dump(state, f)
    os.replace(tmp, STATE_FILE)


def pending_events(state):
    if not os.path.exists(QUEUE):
        return []
    today = datetime.now().strftime("%Y-%m-%d")
    sent = set(state["sent"])
    found = []
    for line in open(QUEUE):
        line = line.strip()
        if not line:
            continue
        key = hashlib.sha256(line.encode()).hexdigest()
        if key in sent or state["attempts"].get(key, 0) >= MAX_ATTEMPTS:
            continue
        try:
            ev = json.loads(line)
        except ValueError:
            continue
        if not str(ev.get("time", "")).startswith(today):
            continue
        ev["_key"] = key
        found.append(ev)
    return found[:MAX_PER_RUN]


def news_url(symbol):
    return "https://finance.yahoo.com/quote/{}/news/".format(
        urllib.parse.quote(symbol, safe=""))


def ask_openclaw(ev):
    """One fresh gateway turn. No model flag: use the configured model."""
    prompt = (
        "A US market quote just made a large move. Look up why, starting "
        "from the news page below. Reply with 2 to 4 plain sentences only. "
        "Do not send any messages. Do not use markdown. Do not invent a "
        "cause. If you cannot find a reason, say that plainly.\n\n"
        "Symbol: {symbol}\n"
        "Name: {name}\n"
        "Move: {move:+.2f}% from the previous close\n"
        "Last: {last}\n"
        "Baseline: {baseline}\n"
        "Time: {time} America/New_York\n"
        "News page: {url}\n"
    ).format(url=news_url(ev["symbol"]), move=float(ev["move_pct"]), **{
        k: ev.get(k, "") for k in ("symbol", "name", "last", "baseline", "time")
    })
    cmd = [
        "openclaw", "agent",
        "--agent", "main",
        "--session-id", str(uuid.uuid4()),
        "--timeout", str(AGENT_TIMEOUT),
        "--json",
        "--message", prompt,
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True,
                          timeout=AGENT_TIMEOUT + 30)
    if proc.returncode != 0:
        err = (proc.stderr or proc.stdout or "openclaw failed").strip()
        raise RuntimeError(err.splitlines()[-1][:300])
    return reply_text(proc.stdout)


def reply_text(raw):
    raw = raw.strip()
    try:
        data = json.loads(raw)
    except ValueError:
        start = raw.find("{")
        end = raw.rfind("}")
        if start < 0 or end < start:
            raise RuntimeError("OpenClaw did not return JSON")
        data = json.loads(raw[start:end + 1])
    payloads = data.get("payloads") or []
    result = data.get("result") if isinstance(data.get("result"), dict) else {}
    payloads = payloads or result.get("payloads") or []
    texts = [p.get("text", "").strip() for p in payloads if isinstance(p, dict)]
    text = "\n".join(t for t in texts if t).strip()
    if not text:
        raise RuntimeError("OpenClaw returned no text")
    return text


def send_note(ev, text):
    sign = float(ev["move_pct"])
    title = "{} {:+.2f}%".format(ev["symbol"], sign)
    body = "<b>Why {}</b>\n\n{}".format(html.escape(title), html.escape(text))
    market_watch.send_telegram(body)


def main():
    # explain_pending.sh does not export .env. Load it here so
    # TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID reach send_telegram.
    # Importing market_watch already loaded it; this picks up a file
    # written after import.
    market_watch.load_env()
    state = load_state()
    events = pending_events(state)
    if not events:
        print("No explanations pending.", flush=True)
        return
    for ev in events:
        key = ev["_key"]
        try:
            text = ask_openclaw(ev)
            send_note(ev, text)
        except Exception as e:
            state["attempts"][key] = state["attempts"].get(key, 0) + 1
            save_state(state)
            print(f"{ev.get('symbol')}: explain failed "
                  f"({state['attempts'][key]}/{MAX_ATTEMPTS}): {e}", flush=True)
            continue
        state["sent"].append(key)
        state["attempts"].pop(key, None)
        save_state(state)
        print(f"Explained {ev.get('symbol')} {ev.get('move_pct')}%", flush=True)


if __name__ == "__main__":
    main()
