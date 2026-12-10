#!/usr/bin/env python3
"""Offline checks for market_watch.py. Sends nothing to Telegram.
Run: python3 test_watch.py   (add --live to also fetch real
index quotes from Yahoo and render them)."""
import io
import json
import os
import sys
import tempfile
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timezone

import market_watch as mw


def q(symbol, move, prev, name=None, asof=None, session=None):
    row = {"symbol": symbol, "name": name or symbol, "prev_close": prev,
           "open": prev, "last": prev * (1 + move / 100), "move": move,
           "asof": asof}
    if session is not None:
        row["session"] = session
    return row


def run(symbol, moves):
    reached, out = {}, []
    for m in moves:
        x = mw.update_step(q(symbol, m, 100), reached)
        out.append((m, x["level"], x["new_step"]))
    return out


def use_default_steps():
    mw.INDEX_STEP_PCT = 0.25
    mw.BLUECHIP_STEP_PCT = 1.0
    mw.STARTUP_STEP_PCT = 5.0
    mw.ETF_STEP_PCT = 2.0
    mw.CRYPTO_STEP_PCT = 5.0
    mw.MUTUAL_FUND_STEP_PCT = 1.0
    mw.LEGACY_STOCK_STEP = None


def utc_ts(year, month, day, hour, minute):
    return datetime(year, month, day, hour, minute, tzinfo=timezone.utc).timestamp()


def test_steps():
    use_default_steps()
    old_tiers = dict(mw.SYMBOL_TIERS)
    mw.INDEX_STEP_PCT = 0.25
    mw.SYMBOL_TIERS["NVDA"] = "bluechip"
    mw.SYMBOL_TIERS["PRME"] = "startup"
    mw.SYMBOL_TIERS["SPY"] = "etf"
    mw.SYMBOL_TIERS["BTC-USD"] = "crypto"
    idx = run("^GSPC", [0.3, 0.6, 0.4, 0.8])
    assert [n for _, _, n in idx] == [True, True, False, True], idx
    # Bluechip, 1% steps: 0.9 is below the line, 1.0 is the first step.
    blue = run("NVDA", [0.9, 1.0, 1.9, 2.0, -1.1])
    assert [n for _, _, n in blue] == [False, True, False, True, True], blue
    assert [l for _, l, _ in blue] == [0, 1, 1, 2, 1], blue
    # Startup, 5% steps. A 2% move is noise and must not alert.
    startup = run("PRME", [2.0, 4.9, 5.0, 9.9, 10.0])
    assert [n for _, _, n in startup] == [False, False, True, False, True], startup
    assert [l for _, l, _ in startup] == [0, 0, 1, 1, 2], startup
    # ETF keeps the old 2% schedule.
    etf = run("SPY", [1.5, 2.0, 3.9, 4.0, -2.5])
    assert [n for _, _, n in etf] == [False, True, False, True, True], etf
    assert [l for _, l, _ in run("SPY", [2.0, 4.0, 6.0])] == [1, 2, 3]
    # Crypto uses the same 5% ladder as a startup.
    crypto = run("BTC-USD", [2.0, 4.9, 5.0, 9.9, 10.0])
    assert [n for _, _, n in crypto] == [False, False, True, False, True], crypto
    assert [l for _, l, _ in crypto] == [0, 0, 1, 1, 2], crypto
    mw.SYMBOL_TIERS.clear()
    mw.SYMBOL_TIERS.update(old_tiers)
    for name, res in (("index ^GSPC", idx), ("bluechip NVDA", blue),
                      ("startup PRME", startup), ("etf SPY", etf),
                      ("crypto BTC-USD", crypto)):
        print(name + ": " + ", ".join(
            f"{m:+.1f}% -> step {l}{' NEW' if n else ''}" for m, l, n in res))


def test_index_reversal():
    """0.5% steps from the close, plus a 0.5% turn from the last alert.
    A bluechip uses its own step and does not reversal-alert."""
    use_default_steps()
    old_index = mw.INDEX_STEP_PCT
    old_tiers = dict(mw.SYMBOL_TIERS)
    mw.INDEX_STEP_PCT = 0.5
    mw.BLUECHIP_STEP_PCT = 1.0
    mw.SYMBOL_TIERS["NVDA"] = "bluechip"
    reached, anchors = {}, {}

    def one(symbol, move, prev=1000):
        return mw.update_step(q(symbol, move, prev), reached, anchors)

    assert not one("^GSPC", 0.49)["new_step"]
    first = one("^GSPC", 0.6)          # close 1000, last 1006
    assert first["new_step"] and first["alert_why"] == "step"
    assert anchors["^GSPC"]["price"] == 1006
    assert not one("^GSPC", 0.3)["new_step"]          # only -0.3% from 1006
    turned = one("^GSPC", 0.05)                       # about -0.55% from 1006
    assert turned["new_step"] and turned["alert_why"] == "reversal"
    assert not one("^GSPC", -0.2)["new_step"]         # same way, not a new close step
    bounce = one("^GSPC", 0.56)                       # +0.5% off the turn
    assert bounce["new_step"] and bounce["alert_why"] == "reversal"
    nxt = one("^GSPC", 1.0)                           # next close step
    assert nxt["new_step"] and nxt["alert_why"] == "step"
    assert not one("^GSPC", 0.55)["new_step"]         # not a full step back from 1010
    back = one("^GSPC", 0.49)
    assert back["new_step"] and back["alert_why"] == "reversal"

    stock = one("NVDA", 2.1, 100)
    assert stock["new_step"]
    assert not one("NVDA", 0.4, 100)["new_step"]      # stocks do not reversal-alert
    assert "NVDA" not in anchors
    mw.INDEX_STEP_PCT = old_index
    mw.SYMBOL_TIERS.clear()
    mw.SYMBOL_TIERS.update(old_tiers)
    print("index reversal: close steps and a 0.5% turn from the last alert")


def test_legacy_env():
    """STOCK_STEP_PCT must not crash, and it fills only the unset tiers."""
    keys = ["STOCK_STEP_PCT", "STOCK_STEP_PCT_BLUECHIPS",
            "STOCK_STEP_PCT_STARTUPS", "ETF_STEP_PCT",
            "CRYPTO_STEP_PCT", "MUTUAL_FUND_STEP_PCT", "INDEX_STEP_PCT"]
    saved = {k: os.environ.get(k) for k in keys}

    def clear():
        for k in keys:
            os.environ.pop(k, None)

    try:
        clear()
        os.environ["STOCK_STEP_PCT"] = "3"
        mw.load_steps()
        assert mw.BLUECHIP_STEP_PCT == 3
        assert mw.STARTUP_STEP_PCT == 3
        assert mw.ETF_STEP_PCT == 3
        assert mw.MUTUAL_FUND_STEP_PCT == 1.0
        assert mw.CRYPTO_STEP_PCT == 5.0
        assert mw.LEGACY_STOCK_STEP == 3
        os.environ["CRYPTO_STEP_PCT"] = "4"
        mw.load_steps()
        assert mw.CRYPTO_STEP_PCT == 4.0
        assert mw.BLUECHIP_STEP_PCT == 3
        os.environ["STOCK_STEP_PCT_BLUECHIPS"] = "1.5"
        mw.load_steps()
        assert (mw.BLUECHIP_STEP_PCT, mw.STARTUP_STEP_PCT,
                mw.ETF_STEP_PCT) == (1.5, 3, 3)
        os.environ["STOCK_STEP_PCT_STARTUPS"] = "5"
        os.environ["ETF_STEP_PCT"] = "2"
        mw.load_steps()
        assert (mw.BLUECHIP_STEP_PCT, mw.STARTUP_STEP_PCT,
                mw.ETF_STEP_PCT) == (1.5, 5, 2)
        clear()
        os.environ["STOCK_STEP_PCT"] = "nope"
        mw.load_steps()
        assert mw.LEGACY_STOCK_STEP is None
        assert (mw.BLUECHIP_STEP_PCT, mw.STARTUP_STEP_PCT,
                mw.ETF_STEP_PCT) == (1.0, 5.0, 2.0)
        assert mw.CRYPTO_STEP_PCT == 5.0
    finally:
        clear()
        for k, v in saved.items():
            if v is not None:
                os.environ[k] = v
        mw.load_steps()
    print("legacy STOCK_STEP_PCT: fallback when unset, ignored when bad")


def test_telegram_chat_id():
    """TELEGRAM_CHAT_ID wins. The old file is a warned fallback.
    Neither source is an error that names TELEGRAM_CHAT_ID."""
    saved_id = os.environ.get("TELEGRAM_CHAT_ID")
    saved_token = os.environ.get("TELEGRAM_BOT_TOKEN")
    old_path = mw.CHAT_ID_FILE
    chat_path = None
    env_path = None

    def restore_env():
        if saved_id is None:
            os.environ.pop("TELEGRAM_CHAT_ID", None)
        else:
            os.environ["TELEGRAM_CHAT_ID"] = saved_id
        if saved_token is None:
            os.environ.pop("TELEGRAM_BOT_TOKEN", None)
        else:
            os.environ["TELEGRAM_BOT_TOKEN"] = saved_token

    try:
        fd, chat_path = tempfile.mkstemp(prefix="telegram-chat-id-")
        os.close(fd)
        os.unlink(chat_path)
        mw.CHAT_ID_FILE = chat_path

        os.environ["TELEGRAM_CHAT_ID"] = " 111 "
        err = io.StringIO()
        with redirect_stderr(err):
            assert mw.telegram_chat_id() == "111"
        assert err.getvalue() == ""

        with open(chat_path, "w") as f:
            f.write("222\n")
        err = io.StringIO()
        with redirect_stderr(err):
            assert mw.telegram_chat_id() == "111"
        assert "deprecated" not in err.getvalue()

        os.environ.pop("TELEGRAM_CHAT_ID", None)
        err = io.StringIO()
        with redirect_stderr(err):
            assert mw.telegram_chat_id() == "222"
        warning = err.getvalue()
        assert "deprecated" in warning
        assert "TELEGRAM_CHAT_ID" in warning
        assert ".telegram_chat_id" in warning

        # A blank variable is unset, so the file is still the fallback.
        os.environ["TELEGRAM_CHAT_ID"] = "   "
        err = io.StringIO()
        with redirect_stderr(err):
            assert mw.telegram_chat_id() == "222"
        assert "deprecated" in err.getvalue()

        os.environ.pop("TELEGRAM_CHAT_ID", None)
        os.unlink(chat_path)
        try:
            mw.telegram_chat_id()
            raised = False
        except SystemExit as e:
            raised = True
            assert e.code != 0
            assert "TELEGRAM_CHAT_ID" in str(e)
        assert raised

        with open(chat_path, "w") as f:
            f.write("  \n")
        try:
            mw.telegram_chat_id()
            raised = False
        except SystemExit as e:
            raised = True
            assert "TELEGRAM_CHAT_ID" in str(e)
        assert raised

        # Missing chat id fails before any network call, even with a token.
        os.unlink(chat_path)
        os.environ["TELEGRAM_BOT_TOKEN"] = "test-token"
        try:
            mw.send_telegram("hi")
            raised = False
        except SystemExit as e:
            raised = True
            assert "TELEGRAM_CHAT_ID" in str(e)
        assert raised

        # Token missing, chat id present: do not send, and do not fail.
        os.environ.pop("TELEGRAM_BOT_TOKEN", None)
        os.environ["TELEGRAM_CHAT_ID"] = "333"
        out = io.StringIO()
        with redirect_stdout(out):
            mw.send_telegram("hi")
        assert "skipping" in out.getvalue()

        # The same resolution works when only .env has the id, which is
        # how explain_pending.py sees it (the shell does not export .env).
        os.environ.pop("TELEGRAM_CHAT_ID", None)
        fd, env_path = tempfile.mkstemp(prefix="market-watch-env-", suffix=".env")
        os.close(fd)
        with open(env_path, "w") as f:
            f.write("# comment on its own line\n"
                    "TELEGRAM_BOT_TOKEN='bot-token'\n"
                    "TELEGRAM_CHAT_ID='444'\n")
        mw.load_env(env_path)
        assert os.environ.get("TELEGRAM_CHAT_ID") == "444"
        assert os.environ.get("TELEGRAM_BOT_TOKEN") == "bot-token"
        err = io.StringIO()
        with redirect_stderr(err):
            assert mw.telegram_chat_id() == "444"
        assert err.getvalue() == ""
        # The file is still there and ignored once the variable is set.
        with open(chat_path, "w") as f:
            f.write("222\n")
        err = io.StringIO()
        with redirect_stderr(err):
            assert mw.telegram_chat_id() == "444"
        assert "deprecated" not in err.getvalue()
    finally:
        mw.CHAT_ID_FILE = old_path
        restore_env()
        for path in (chat_path, env_path):
            if path and os.path.exists(path):
                os.remove(path)
    print("telegram chat id: TELEGRAM_CHAT_ID wins, old file warns, "
          "neither fails")


def test_legacy_section():
    text = "# Stocks\nPRME NVDA\n"
    symbols, tiers, warnings = mw.parse_watchlist(text)
    assert symbols == ["PRME", "NVDA"]
    assert tiers == {"PRME": "stock", "NVDA": "stock"}
    assert any("Stocks" in w for w in warnings)
    old_legacy = mw.LEGACY_STOCK_STEP
    old_startup = mw.STARTUP_STEP_PCT
    old_tiers = dict(mw.SYMBOL_TIERS)
    mw.SYMBOL_TIERS["PRME"] = "stock"
    mw.LEGACY_STOCK_STEP = 2.5
    mw.STARTUP_STEP_PCT = 5
    assert mw.step_pct("PRME") == 2.5
    mw.LEGACY_STOCK_STEP = None
    assert mw.step_pct("PRME") == 5
    mw.LEGACY_STOCK_STEP = old_legacy
    mw.STARTUP_STEP_PCT = old_startup
    mw.SYMBOL_TIERS.clear()
    mw.SYMBOL_TIERS.update(old_tiers)
    print("legacy Stocks section: old step if set, otherwise the startup step")


def test_eastern_and_nav():
    # 2026-03-08 is the second Sunday. DST starts 07:00 UTC.
    assert mw.eastern_offset_hours(datetime(2026, 3, 8, 6, 30)) == 5
    assert mw.eastern_offset_hours(datetime(2026, 3, 8, 7, 30)) == 4
    # 2026-11-01 is the first Sunday. DST ends 06:00 UTC.
    assert mw.eastern_offset_hours(datetime(2026, 11, 1, 5, 30)) == 4
    assert mw.eastern_offset_hours(datetime(2026, 11, 1, 6, 30)) == 5
    # 00:08 UTC on Oct 31 is 20:08 EDT on Oct 30. 01:00 UTC is 21:00 EDT.
    fresh = utc_ts(2026, 10, 31, 0, 8)
    now = utc_ts(2026, 10, 31, 1, 0)
    stale = utc_ts(2026, 10, 30, 0, 8)
    assert mw.nav_is_current(fresh, now)
    assert not mw.nav_is_current(stale, now)
    assert not mw.nav_is_current(None, now)
    # Winter: 01:00 UTC Jan 16 is 20:00 EST Jan 15. 02:00 UTC is 21:00 EST.
    assert mw.nav_is_current(utc_ts(2026, 1, 16, 1, 0), utc_ts(2026, 1, 16, 2, 0))
    assert not mw.nav_is_current(utc_ts(2026, 1, 15, 1, 0), utc_ts(2026, 1, 16, 2, 0))
    print("NAV date: US Eastern, stale yesterday is not today")


def test_mutual_mode():
    use_default_steps()
    old_tiers = dict(mw.SYMBOL_TIERS)
    mw.SYMBOL_TIERS["VFIAX"] = "mutual"
    mw.SYMBOL_TIERS["SPY"] = "etf"
    now = utc_ts(2026, 10, 31, 1, 0)
    fresh = utc_ts(2026, 10, 31, 0, 8)
    stale_ts = utc_ts(2026, 10, 30, 0, 8)

    def fund(move, asof, symbol="VFIAX"):
        row = q(symbol, move, 100, asof=asof)
        return row

    reached = {}
    stale_q = fund(8.0, stale_ts)
    assert mw.evaluate_quote(stale_q, reached, {}, now, True) == "stale"
    assert reached == {}
    small = mw.evaluate_quote(fund(0.4, fresh), reached, {}, now, True)
    assert small["level"] == 0 and not small["new_step"]
    hit = mw.evaluate_quote(fund(1.2, fresh), reached, {}, now, True)
    assert hit["new_step"] and hit["level"] == 1
    again = mw.evaluate_quote(fund(1.5, fresh), reached, {}, now, True)
    assert not again["new_step"]
    # The 5-minute run never measures a mutual fund, even on a huge move.
    assert mw.evaluate_quote(fund(9.0, fresh), {}, {}, now, False) is None
    # The evening run does not measure an ETF or a crypto name.
    assert mw.evaluate_quote(fund(3.0, fresh, "SPY"), {}, {}, now, True) is None
    mw.SYMBOL_TIERS["BTC-USD"] = "crypto"
    assert mw.evaluate_quote(fund(8.0, fresh, "BTC-USD"), {}, {}, now, True) is None
    # The 5-minute run does measure crypto. The evening run is the one that skips it.
    hit_btc = mw.evaluate_quote(fund(5.0, fresh, "BTC-USD"), {}, {}, now, False)
    assert hit_btc["new_step"] and hit_btc["level"] == 1
    mw.SYMBOL_TIERS.clear()
    mw.SYMBOL_TIERS.update(old_tiers)
    print("mutual funds: stale NAV skipped, 1% step, ignored intraday")


def test_repo_watchlist():
    text = open(mw.WATCHLIST).read()
    symbols, tiers, warnings = mw.parse_watchlist(text)
    assert warnings == [], warnings
    blue = {"AZN", "BG", "BMY", "BRK-B", "CRWD", "FTNT", "JNJ", "LLY",
            "MRK", "NET", "NVDA", "PANW", "PLTR", "TSLA", "ZS"}
    startup = {"ABUS", "ADUS", "ALNY", "AMGN", "ARVN", "ARWR", "ATEN", "AVGO",
               "BB", "BE", "BEAM", "BNTX", "BSX", "CHKP", "CLBT", "CLS",
               "CORT", "CRSP", "CTRE", "DNA", "DNLI", "DYN", "EDIT", "ESI",
               "GEN", "GRDN", "ILMN", "INTC", "IONS", "LNTH", "LTC", "LWLG",
               "MDT", "MGTX", "MRNA", "MYGN", "NHC", "NTCT", "NTLA", "NTR",
               "OHI", "OKTA", "OSPN", "OTEX", "PACS", "PNTG", "PRME", "PRTA",
               "PSN", "PSNL", "QLYS", "QURE", "RARE", "RBRK", "RCKT", "RDWR",
               "REGN", "RGNX", "RPD", "S", "SAIL", "SBRA", "SNDA", "SNDK",
               "SPCX", "SRPT", "STOK", "TENB", "TLS", "TXG", "VOR", "VRNS",
               "VRTX", "XYZ"}
    etf = {"BND", "QDIV", "SCHA", "SCHB", "SCHD", "SCHF", "SCHH", "SCHM",
           "SCHR", "SGOV", "SPY", "VDC", "VDE", "VIG", "VOO", "VTI", "XLE",
           "ZROZ"}
    crypto = {"BTC-USD", "ETH-USD", "SOL-USD"}
    got = {}
    for tier in ("bluechip", "startup", "etf", "crypto", "mutual", "stock"):
        got[tier] = {s for s, t in tiers.items() if t == tier}
    assert got["bluechip"] == blue
    assert got["startup"] == startup
    assert got["etf"] == etf
    assert got["crypto"] == crypto
    assert got["mutual"] == set()
    assert got["stock"] == set()
    assert tiers["BRK-B"] == "bluechip"
    assert tiers["LLY"] == "bluechip"
    assert tiers["CRWD"] == "bluechip"
    assert tiers["PRME"] == "startup"
    assert tiers["INTC"] == "startup"
    assert tiers["MRNA"] == "startup"
    assert tiers["AVGO"] == "startup"
    assert tiers["EDIT"] == "startup"
    assert tiers["BND"] == "etf" and tiers["QDIV"] == "etf" and tiers["SCHA"] == "etf"
    for sym in mw.INDICES:
        assert tiers[sym] == "index"
    assert tiers["BTC-USD"] == "crypto"
    assert tiers["ETH-USD"] == "crypto"
    assert tiers["SOL-USD"] == "crypto"
    assert set(symbols) == blue | startup | etf | crypto | set(mw.INDICES)
    # Nothing was dropped or listed twice.
    # 3 indices, 15 bluechips, 74 startups, 18 ETFs, 3 crypto.
    assert len(symbols) == len(set(symbols)) == 3 + 15 + 74 + 18 + 3
    print(f"watchlist: {len(blue)} bluechips, {len(startup)} startups, "
          f"{len(etf)} ETFs, {len(crypto)} crypto, 0 mutual funds")


def test_alert_marks():
    """The mark on a new row names the tier. A row already reported has none."""
    use_default_steps()
    old = dict(mw.SYMBOL_TIERS)
    try:
        hits = sample_hits()
        by = {row["symbol"]: row for row in hits}
        assert mw.alert_mark(by["NVDA"]) == " B"
        assert mw.alert_mark(by["BEAM"]) == ""
        assert mw.alert_mark(by["RCKT"]) == " S"
        assert mw.alert_mark(by["SCHA"]) == " E"
        assert mw.alert_mark(by["BTC-USD"]) == " C"
        mw.SYMBOL_TIERS["VFIAX"] = "mutual"
        fund = q("VFIAX", 1.2, 100)
        fund["new_step"] = True
        assert mw.alert_mark(fund) == " M"
        indices = sample_indices()
        gspc = next(row for row in indices if row["symbol"] == "^GSPC")
        dji = next(row for row in indices if row["symbol"] == "^DJI")
        assert mw.alert_mark(gspc) == " \u2605"
        assert mw.alert_mark(dji) == ""
        msg = mw.format_alert(hits, indices)

        def line_for(symbol):
            raw = next(line for line in msg.splitlines() if symbol in line)
            return raw.replace("<pre>", "").replace("</pre>", "")

        assert line_for("NVDA").rstrip().endswith("B")
        assert line_for("RCKT").rstrip().endswith("S")
        assert line_for("SCHA").rstrip().endswith("E")
        assert line_for("BTC-USD").rstrip().endswith("C")
        assert "Bitcoin" in line_for("BTC-USD")
        assert not line_for("BEAM").rstrip().endswith(("B", "S", "E", "C", "M"))
        assert line_for("SPX").rstrip().endswith("\u2605")
    finally:
        mw.SYMBOL_TIERS.clear()
        mw.SYMBOL_TIERS.update(old)
    print("alert marks: B bluechip, S startup, E ETF, C crypto, M fund, star on a new index")


def sample_indices():
    mw.INDEX_STEP_PCT = 0.25
    reached = {"^GSPC": [1, 0], "^DJI": [0, 1], "^IXIC": [2, 0]}
    rows = [q("^GSPC", 0.52, 6791.69), q("^DJI", -0.31, 47207.12),
            q("^IXIC", 0.61, 23204.87)]
    return [mw.update_step(r, reached) for r in rows]


def sample_hits():
    use_default_steps()
    mw.SYMBOL_TIERS["NVDA"] = "bluechip"
    mw.SYMBOL_TIERS["BEAM"] = "startup"
    mw.SYMBOL_TIERS["RCKT"] = "startup"
    mw.SYMBOL_TIERS["SCHA"] = "etf"
    mw.SYMBOL_TIERS["BTC-USD"] = "crypto"
    reached = {"BEAM": [1, 0], "RCKT": [0, 0]}
    rows = [q("NVDA", 2.34, 186.26, "NVIDIA Corporation"),
            q("BEAM", 6.10, 24.55, "Beam Therapeutics Inc."),
            q("RCKT", -5.12, 7.42, "Rocket Pharmaceuticals, Inc."),
            q("SCHA", -2.05, 27.81, "Schwab U.S. Small-Cap ETF"),
            q("BTC-USD", 6.40, 64000.0, "Bitcoin USD")]
    return [mw.update_step(r, reached) for r in rows]


def test_crypto_section():
    """The heading is exact, aliases work, and the first listing wins."""
    text = "\n".join([
        "# Startups",
        "BTC-USD PRME",
        "# Crypto",
        "BTC-USD ETH-USD",
        "# notes about the UTC close stay comments",
        "SOL-USD",
        "# Cryptocurrency",
        "SOL-USD DOGE-USD",
    ])
    symbols, tiers, warnings = mw.parse_watchlist(text)
    assert warnings == []
    assert symbols == ["BTC-USD", "PRME", "ETH-USD", "SOL-USD", "DOGE-USD"]
    assert tiers["BTC-USD"] == "startup"
    assert tiers["PRME"] == "startup"
    assert tiers["ETH-USD"] == "crypto"
    assert tiers["SOL-USD"] == "crypto"
    assert tiers["DOGE-USD"] == "crypto"
    print("crypto section: heading accepted, first listing wins")


def test_crypto_hours():
    """A 24/7 crypto session must not open the equity market.

    Saturday-style quotes: the stock session is still in the future, the
    crypto session covers now. The stock's 2% move would alert if it were
    scored. It must not be, and it must not take a high-water mark."""
    use_default_steps()
    old = dict(mw.SYMBOL_TIERS)
    try:
        mw.SYMBOL_TIERS["NVDA"] = "bluechip"
        mw.SYMBOL_TIERS["BTC-USD"] = "crypto"
        mw.SYMBOL_TIERS["^GSPC"] = "index"
        now = 1_800_000_000
        later = {"start": now + 3600, "end": now + 10_000}
        always = {"start": now - 10, "end": now + 86_000}
        nvda = q("NVDA", 2.0, 100, session=later)
        btc = q("BTC-USD", 6.0, 100, session=always)
        gspc = q("^GSPC", 1.0, 100, session=later)
        assert mw.equity_market_open([nvda, btc, gspc], now) is False
        assert mw.cash_session_status(gspc, now) == "closed"
        assert mw.cash_session_status(gspc, now + 4000) == "open"
        assert mw.cash_session_status(None, now) == "unknown"
        assert mw.cash_session_status(q("NVDA", 1, 100), now) == "unknown"
        assert mw.session_open(btc, now) is True
        assert mw.equity_market_open([btc], now) is False
        assert mw.equity_market_open([nvda, btc], now + 4000) is True
        reached = {}
        hits, indices, market_open = mw.measure_quotes(
            [nvda, btc, gspc], reached, {}, now)
        assert market_open is False
        assert indices == []
        assert [h["symbol"] for h in hits] == ["BTC-USD"]
        assert hits[0]["new_step"] and abs(hits[0]["move"] - 6.0) < 1e-9
        assert "NVDA" not in reached and "^GSPC" not in reached
        assert reached["BTC-USD"] == [1, 0]
        # Explicitly closed, even if a stock session happens to cover now.
        reached = {}
        open_stock = q("NVDA", 2.0, 100, session=always)
        hits, _, market_open = mw.measure_quotes(
            [open_stock, btc], reached, {}, now, market_open=False)
        assert market_open is False
        assert [h["symbol"] for h in hits] == ["BTC-USD"]
        assert "NVDA" not in reached
        # Cash session open: the bluechip 2% move alerts, a 4% crypto move does not.
        reached = {}
        small = q("BTC-USD", 4.0, 100, session=always)
        hits, indices, market_open = mw.measure_quotes(
            [nvda, small, gspc], reached, {}, now + 4000)
        assert market_open is True
        assert {h["symbol"] for h in hits} == {"NVDA"}
        assert any(row["symbol"] == "^GSPC" for row in indices)
        assert reached["NVDA"][0] == 2
        assert reached["BTC-USD"] == [0, 0]
    finally:
        mw.SYMBOL_TIERS.clear()
        mw.SYMBOL_TIERS.update(old)
    print("crypto hours: weekend scores BTC, leaves the stock step alone")


def test_crypto_state_dates():
    """Equity marks follow the local date. Crypto marks follow the UTC date."""
    old = dict(mw.SYMBOL_TIERS)
    try:
        mw.SYMBOL_TIERS["NVDA"] = "bluechip"
        mw.SYMBOL_TIERS["BTC-USD"] = "crypto"
        saved = {"NVDA": [1, 0], "BTC-USD": [2, 0], "^GSPC": [1, 0]}
        # 7pm ET in winter is the new UTC day and still the same local day.
        got = mw.carry_reached(saved, "2026-11-17", "2026-11-17",
                               "2026-11-17", "2026-11-18")
        assert got == {"NVDA": [1, 0], "^GSPC": [1, 0]}
        # Local midnight, UTC day already underway: stocks reset, crypto stays.
        got = mw.carry_reached(saved, "2026-11-17", "2026-11-18",
                               "2026-11-18", "2026-11-18")
        assert got == {"BTC-USD": [2, 0]}
        assert mw.carry_reached(saved, "2026-11-17", "2026-11-17",
                                "2026-11-18", "2026-11-18") == {}
        # An old state file has no crypto_date, so crypto marks do not carry.
        got = mw.carry_reached(saved, "2026-11-17", None,
                               "2026-11-17", "2026-11-17")
        assert got == {"NVDA": [1, 0], "^GSPC": [1, 0]}
        fd, path = tempfile.mkstemp(prefix="market-watch-state-", suffix=".json")
        os.close(fd)
        os.unlink(path)
        old_state = mw.STATE_FILE
        try:
            mw.STATE_FILE = path
            mw.save_day_state({"BTC-USD": [1, 0], "NVDA": [2, 0]}, {}, {})
            loaded, explained, anchors = mw.load_day_state()
            assert loaded["BTC-USD"] == [1, 0]
            assert loaded["NVDA"] == [2, 0]
            assert explained == {} and anchors == {}
            data = json.load(open(path))
            assert data["date"] == datetime.now().strftime("%Y-%m-%d")
            assert data["crypto_date"] == datetime.now(timezone.utc).strftime("%Y-%m-%d")
        finally:
            mw.STATE_FILE = old_state
            if os.path.exists(path):
                os.remove(path)
    finally:
        mw.SYMBOL_TIERS.clear()
        mw.SYMBOL_TIERS.update(old)
    print("crypto state: UTC date resets BTC, local date resets stocks")


def live_crypto_quotes():
    """The fetch path used for stocks also returns a UTC-day baseline."""
    for sym in ("BTC-USD", "ETH-USD", "SOL-USD"):
        x = mw.fetch(sym)
        assert x["last"] and x["last"] > 0, x
        assert x["prev_close"] and x["prev_close"] > 0, x
        start, end = x["session"]["start"], x["session"]["end"]
        span = end - start
        assert 23 * 3600 <= span <= 24 * 3600, (sym, span)
        opened = datetime.fromtimestamp(start, timezone.utc)
        assert (opened.hour, opened.minute) == (0, 0), (sym, opened.isoformat())
        move = (x["last"] - x["prev_close"]) / x["prev_close"] * 100
        print(f"  {sym} last {x['last']} prev {x['prev_close']} {move:+.2f}% "
              f"utc session {opened:%Y-%m-%d} + {span / 3600:.2f}h")
    print("live crypto: BTC-USD, ETH-USD, SOL-USD vs the prior UTC close")


if __name__ == "__main__":
    test_steps()
    test_index_reversal()
    test_legacy_env()
    test_telegram_chat_id()
    test_legacy_section()
    test_eastern_and_nav()
    test_mutual_mode()
    test_repo_watchlist()
    test_crypto_section()
    test_crypto_hours()
    test_crypto_state_dates()
    test_alert_marks()
    print("\n--- sample message (mocked) ---")
    print(mw.format_alert(sample_hits(), sample_indices()))
    print("\n--- indices only, nothing new on stocks ---")
    print(mw.format_alert([], sample_indices()))
    if "--live" in sys.argv:
        reached = {}
        live = []
        for s in mw.INDICES:
            x = mw.fetch(s)
            base = x["prev_close"]
            x["move"] = (x["last"] - base) / base * 100
            live.append(mw.update_step(x, reached))
        print("\n--- live index quotes ---")
        print(mw.format_alert([], live))
        print("\n--- live crypto quotes ---")
        live_crypto_quotes()
    print("\n--- tiers from watchlist.txt ---")
    mw.load_steps()
    mw.print_tiers(mw.load_watchlist())
    print("\nAll checks passed.")
