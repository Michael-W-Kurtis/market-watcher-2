#!/usr/bin/env python3
"""Send a Telegram message (HTML) read from stdin to the alert chat.
Usage: python3 tg_send.py < note.html"""
import sys
import market_watch

market_watch.send_telegram(sys.stdin.read())
print("sent")
