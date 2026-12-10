#!/usr/bin/env python3
"""S&P 500 watcher (MVP).

Every minute during market hours, compares the S&P 500 (^GSPC) to today's
opening price and alerts when it moves 0.25% or more away from the open.
An alert fires once when the move crosses the threshold, and re-arms after
the index comes back inside it.
"""
import json
import os
import time
import urllib.parse
import urllib.request
from datetime import datetime

SYMBOL = "^GSPC"
THRESHOLD_PCT = 0.25      # alert when |move from open| >= this
POLL_SECONDS = 60
URL = ("https://query1.finance.yahoo.com/v8/finance/chart/"
       "%5EGSPC?interval=1m&range=1d")


def fetch():
    """Return (open_price, last_price, market_open_now) for today."""
    req = urllib.request.Request(URL, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=15) as r:
        data = json.load(r)["chart"]["result"][0]
    meta = data["meta"]
    opens = [o for o in data["indicators"]["quote"][0]["open"] if o]
    day_open = opens[0] if opens else None
    last = meta["regularMarketPrice"]
    session = meta["currentTradingPeriod"]["regular"]
    now = time.time()
    market_open = session["start"] <= now <= session["end"]
    return day_open, last, market_open


def wait_for_open():
    """If started before the opening bell, sleep until it rings."""
    req = urllib.request.Request(URL, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=15) as r:
        session = json.load(r)["chart"]["result"][0]["meta"][
            "currentTradingPeriod"]["regular"]
    wait = session["start"] - time.time()
    if 0 < wait < 3 * 3600:
        print(f"Waiting {wait/60:.0f} min for the open.", flush=True)
        time.sleep(wait + 90)   # give the first minute bar time to post


CHAT_ID_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                            ".telegram_chat_id")


def send_telegram(message):
    """Send a message to your Telegram chat through your bot.
    Token and chat id live next to this script, not in ~/market-watcher."""
    import market_watch
    market_watch.load_env()
    token = os.environ.get("TELEGRAM_BOT_TOKEN")
    if not token or not os.path.exists(CHAT_ID_FILE):
        print("Telegram not set up, skipping.", flush=True)
        return
    chat_id = open(CHAT_ID_FILE).read().strip()
    body = urllib.parse.urlencode({"chat_id": chat_id, "text": message}).encode()
    url = f"https://api.telegram.org/bot{token}/sendMessage"
    with urllib.request.urlopen(url, data=body, timeout=15) as r:
        json.load(r)


def alert(message):
    """Print the alert and send it to Telegram."""
    print(f"\n*** ALERT *** {message}\n", flush=True)
    try:
        send_telegram("📈 " + message)
    except Exception as e:
        print(f"Telegram send failed: {e}", flush=True)


def check_once(state):
    day_open, last, market_open = fetch()
    if day_open is None:
        print("No opening price yet.", flush=True)
        return market_open
    move = (last - day_open) / day_open * 100
    stamp = datetime.now().strftime("%H:%M:%S")
    print(f"{stamp}  S&P 500 {last:,.2f}  open {day_open:,.2f}  "
          f"move {move:+.2f}%", flush=True)
    outside = abs(move) >= THRESHOLD_PCT
    if outside and not state["alerted"]:
        direction = "up" if move > 0 else "down"
        alert(f"S&P 500 is {direction} {abs(move):.2f}% from the open "
              f"({day_open:,.2f} -> {last:,.2f})")
        state["alerted"] = True
    elif not outside:
        state["alerted"] = False   # back inside the band, re-arm
    return market_open


def main(once=False):
    state = {"alerted": False}
    if not once:
        wait_for_open()
    while True:
        try:
            market_open = check_once(state)
        except Exception as e:  # network hiccup: keep going
            print(f"Fetch failed: {e}", flush=True)
            market_open = True
        if once or not market_open:
            if not market_open:
                print("Market is closed. Stopping.")
            break
        time.sleep(POLL_SECONDS)


if __name__ == "__main__":
    import sys
    main(once="--once" in sys.argv)
