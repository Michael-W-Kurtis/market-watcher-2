#!/usr/bin/env python3
"""Market watcher.

Every POLL_SECONDS during the US cash session, checks each symbol in
watchlist.txt against its baseline (yesterday's close, or today's open)
and alerts on Telegram each time one reaches a new step further from the
baseline than it has been today, up or down. The three indices (S&P 500,
DJIA, Nasdaq Composite) step every INDEX_STEP_PCT. Bluechips step every
STOCK_STEP_PCT_BLUECHIPS, startups every STOCK_STEP_PCT_STARTUPS, ETFs
every ETF_STEP_PCT, and crypto every CRYPTO_STEP_PCT. Falling back and
re-crossing a step it already hit never re-alerts. An index also alerts
when it reverses by one step from the price of its last alert. All
alerts from one check go out in one message: INDICES first, then
GAINERS and LOSERS.

Crypto (the Crypto section: BTC-USD, ETH-USD, SOL-USD) trades 24/7.
It is checked on every run, including nights, weekends, and US holidays.
Its baseline is Yahoo's previous close on a 1-day chart, which for these
tickers is the prior UTC-day close, and its high-water mark resets at
00:00 UTC when that close rolls. A crypto session must not be treated as
the stock market being open: equities are scored only while the S&P 500
regular session contains now, so a closed-market run cannot repeat
Friday's stock move or burn today's pre-open step.

Mutual funds are not polled intraday. Their NAV is published once, after
the close. `market_watch.py --once --after-close` compares that NAV to
the previous NAV and alerts if the move reaches MUTUAL_FUND_STEP_PCT.
If today's NAV is not published yet, that run does not alert.
"""
import concurrent.futures as cf
import html
import json
import os
import sys
import time
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
# Secrets and config live in this directory (~/scripts/market-watcher),
# not in the retired ~/market-watcher copy.
WATCHLIST = os.path.join(HERE, "watchlist.txt")
CHAT_ID_FILE = os.path.join(HERE, ".telegram_chat_id")
ENV_FILE = os.path.join(HERE, ".env")
STATE_FILE = os.path.join(HERE, "state.json")


def load_env(path=ENV_FILE):
    """Load KEY=VALUE lines from the .env beside this script.
    Existing environment variables win."""
    if not os.path.exists(path):
        return
    for line in open(path):
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip("'\""))


load_env()

# Filled in by load_steps(). Defaults: indices 0.25%, bluechips 1%,
# startups 5%, ETFs 2% (the old single stock/ETF step), crypto 5%
# (same idea as startups: a 1% step is noise), mutual funds 1%.
INDEX_STEP_PCT = 0.25
BLUECHIP_STEP_PCT = 1.0
STARTUP_STEP_PCT = 5.0
ETF_STEP_PCT = 2.0
CRYPTO_STEP_PCT = 5.0
MUTUAL_FUND_STEP_PCT = 1.0
# Set only when the deprecated STOCK_STEP_PCT env var is present and numeric.
# Symbols left under a legacy "Stocks" heading still follow it.
LEGACY_STOCK_STEP = None
# symbol -> tier, filled by load_watchlist(). Tests set this directly.
SYMBOL_TIERS = {}

# Comment headings in watchlist.txt. The value is the tier name.
SECTION_NAMES = {
    "indices": "index",
    "index": "index",
    "bluechips": "bluechip",
    "bluechip": "bluechip",
    "blue chips": "bluechip",
    "blue-chips": "bluechip",
    "startups": "startup",
    "startup": "startup",
    "etfs": "etf",
    "etf": "etf",
    "mutual funds": "mutual",
    "mutual fund": "mutual",
    "mutualfunds": "mutual",
    "funds": "mutual",
    "crypto": "crypto",
    "cryptos": "crypto",
    "cryptocurrency": "crypto",
    "cryptocurrencies": "crypto",
    "stocks": "stock",  # old combined section
}
TIER_LABELS = {
    "index": "Indices",
    "bluechip": "Bluechips",
    "startup": "Startups",
    "etf": "ETFs",
    "crypto": "Crypto",
    "mutual": "Mutual Funds",
    "stock": "Stocks (legacy)",
}
# Order used when printing the tiers.
TIER_ORDER = ("index", "bluechip", "startup", "etf", "crypto", "mutual", "stock")


def _env_number(name):
    """Return a float from the environment, or None if missing, blank,
    or not a number. A bad STOCK_STEP_PCT must not crash the cron run."""
    raw = os.environ.get(name)
    if raw is None or not str(raw).strip():
        return None
    try:
        return float(raw)
    except ValueError:
        print(f"warning: {name}={raw!r} is not a number; ignoring it.",
              file=sys.stderr, flush=True)
        return None


def load_steps():
    """Read step sizes. New variables win. If STOCK_STEP_PCT is still
    set, use it for any of the old categories (bluechips, startups, ETFs)
    that do not have their own variable, and say so. Mutual funds and
    crypto are new, so the old variable does not apply to them."""
    global INDEX_STEP_PCT, BLUECHIP_STEP_PCT, STARTUP_STEP_PCT
    global ETF_STEP_PCT, CRYPTO_STEP_PCT, MUTUAL_FUND_STEP_PCT, LEGACY_STOCK_STEP
    index = _env_number("INDEX_STEP_PCT")
    INDEX_STEP_PCT = 0.25 if index is None else index
    legacy = _env_number("STOCK_STEP_PCT")
    LEGACY_STOCK_STEP = legacy
    specs = (
        ("STOCK_STEP_PCT_BLUECHIPS", 1.0, True),
        ("STOCK_STEP_PCT_STARTUPS", 5.0, True),
        ("ETF_STEP_PCT", 2.0, True),
        ("CRYPTO_STEP_PCT", 5.0, False),
        ("MUTUAL_FUND_STEP_PCT", 1.0, False),
    )
    values = {}
    fell_back = []
    for name, default, use_legacy in specs:
        chosen = _env_number(name)
        if chosen is not None:
            values[name] = chosen
        elif use_legacy and legacy is not None:
            values[name] = legacy
            fell_back.append(name)
        else:
            values[name] = default
    BLUECHIP_STEP_PCT = values["STOCK_STEP_PCT_BLUECHIPS"]
    STARTUP_STEP_PCT = values["STOCK_STEP_PCT_STARTUPS"]
    ETF_STEP_PCT = values["ETF_STEP_PCT"]
    CRYPTO_STEP_PCT = values["CRYPTO_STEP_PCT"]
    MUTUAL_FUND_STEP_PCT = values["MUTUAL_FUND_STEP_PCT"]
    if legacy is None:
        return
    if fell_back:
        print("warning: STOCK_STEP_PCT=%s is deprecated. Using it for %s "
              "because those are unset, so the new defaults (bluechips 1%%, "
              "startups 5%%, ETFs 2%%) are not fully in effect. Set those "
              "variables and remove STOCK_STEP_PCT from .env."
              % (legacy, ", ".join(fell_back)),
              file=sys.stderr, flush=True)
    else:
        print("warning: STOCK_STEP_PCT=%s is deprecated and ignored because "
              "STOCK_STEP_PCT_BLUECHIPS, STOCK_STEP_PCT_STARTUPS, and "
              "ETF_STEP_PCT are set. Remove STOCK_STEP_PCT from .env."
              % legacy, file=sys.stderr, flush=True)


load_steps()
BASELINE = "close"   # "open" = today's open, "close" = yesterday's close
INDEX = "^GSPC"     # S&P 500: drives the big-move explanation
# Shown in the INDICES box of every alert, in this order:
# symbol -> (label in the symbol column, 6-char description)
INDICES = {"^GSPC": ("SPX", "S&P500"),
           "^DJI": ("DJI", "DJIA"),
           "^IXIC": ("IXIC", "Nasdaq")}
POLL_SECONDS = 300
UA = {"User-Agent": "Mozilla/5.0"}


def parse_watchlist(text):
    """Split watchlist text into (symbols, tiers, warnings).

    A '#' line is a comment. If the comment text is a known section name
    (Bluechips, Startups, ETFs, Crypto, Mutual Funds, Indices, or the old
    Stocks heading), later symbols belong to that section. A line starting
    with '^' is always an index; only its first word is the symbol. The
    first time a symbol appears wins."""
    symbols, tiers, warnings = [], {}, []
    section = None
    warned_legacy = False
    warned_loose = False
    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            continue
        if line.startswith("#"):
            title = line.lstrip("#").strip().lower()
            if title in SECTION_NAMES:
                section = SECTION_NAMES[title]
            continue
        words = line.split()
        if line.startswith("^"):
            picked = [words[0]]
            assigned = "index"
        else:
            picked = words
            assigned = section
            if assigned is None:
                assigned = "startup"
                if not warned_loose:
                    warnings.append(
                        "symbols before the first section are treated as "
                        "startups; put a # Bluechips or # Startups heading "
                        "above them")
                    warned_loose = True
            elif assigned == "stock" and not warned_legacy:
                warnings.append(
                    "'Stocks' is no longer a watchlist section. Those "
                    "symbols use STOCK_STEP_PCT if it is set, otherwise "
                    "the startup step. Split them into Bluechips and "
                    "Startups.")
                warned_legacy = True
        for sym in picked:
            if sym in tiers:
                continue
            symbols.append(sym)
            tiers[sym] = assigned
    return symbols, tiers, warnings


def load_watchlist(path=None):
    """Read the watchlist, record each symbol's tier, and return every
    symbol, including mutual funds and the three indices."""
    global SYMBOL_TIERS
    path = path or WATCHLIST
    with open(path) as f:
        symbols, tiers, warnings = parse_watchlist(f.read())
    for sym in INDICES:
        if sym not in tiers:
            symbols.append(sym)
            tiers[sym] = "index"
    for warning in warnings:
        print("warning: " + warning, file=sys.stderr, flush=True)
    SYMBOL_TIERS = tiers
    return symbols


def fetch(symbol):
    """Return dict with open, last, previous close, session, and the
    timestamp of the price (asof). range=1d so prev_close is the previous
    session, not the close from before a longer chart window.

    For a US stock or index that previous session is the prior cash
    close. For BTC-USD, ETH-USD, and SOL-USD, Yahoo's session is the UTC
    day (00:00 through 23:59 UTC) and chartPreviousClose is that day's
    prior UTC close. The same field is the baseline either way."""
    url = ("https://query1.finance.yahoo.com/v8/finance/chart/"
           f"{urllib.parse.quote(symbol)}?interval=1m&range=1d")
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=15) as r:
        data = json.load(r)["chart"]["result"][0]
    meta = data["meta"]
    opens = [o for o in data["indicators"]["quote"][0].get("open", []) if o]
    session = {}
    period = meta.get("currentTradingPeriod") or {}
    if isinstance(period, dict):
        session = period.get("regular") or {}
    return {
        "symbol": symbol,
        "name": meta.get("shortName") or symbol,
        "open": opens[0] if opens else None,
        "prev_close": meta.get("chartPreviousClose"),
        "last": meta["regularMarketPrice"],
        "asof": meta.get("regularMarketTime"),
        "session": session,
    }


def telegram_chat_id():
    """Chat id for alerts.

    TELEGRAM_CHAT_ID from the environment (filled from .env by load_env)
    wins. If it is unset or blank and the old .telegram_chat_id file has
    a value, use the file and warn. If neither is present, exit with an
    error that names TELEGRAM_CHAT_ID."""
    raw = os.environ.get("TELEGRAM_CHAT_ID")
    if raw is not None and str(raw).strip():
        return str(raw).strip()
    chat_id = ""
    if os.path.exists(CHAT_ID_FILE):
        with open(CHAT_ID_FILE) as f:
            chat_id = f.read().strip()
    if chat_id:
        print("warning: .telegram_chat_id is deprecated. Using it because "
              "TELEGRAM_CHAT_ID is unset. Set TELEGRAM_CHAT_ID in .env and "
              "remove .telegram_chat_id.",
              file=sys.stderr, flush=True)
        return chat_id
    raise SystemExit(
        "error: TELEGRAM_CHAT_ID is not set and .telegram_chat_id was "
        "not found. Set TELEGRAM_CHAT_ID in .env.")


def send_telegram(message, buttons=None):
    """Send HTML text to the alert chat. buttons is an optional list of
    rows, each a list of (label, url) pairs shown as tap-through links."""
    token = os.environ.get("TELEGRAM_BOT_TOKEN")
    chat_id = telegram_chat_id()
    if not token:
        print("Telegram not set up, skipping.", flush=True)
        return
    fields = {"chat_id": chat_id, "text": message, "parse_mode": "HTML",
              "disable_web_page_preview": "true"}
    if buttons:
        fields["reply_markup"] = json.dumps({"inline_keyboard": [
            [{"text": t, "url": u} for t, u in row] for row in buttons]})
    body = urllib.parse.urlencode(fields).encode()
    url = f"https://api.telegram.org/bot{token}/sendMessage"
    with urllib.request.urlopen(url, data=body, timeout=15) as r:
        json.load(r)


NEWS_URL = "https://finance.yahoo.com/quote/{}/news/"
MARKETS_URL = "https://finance.yahoo.com/markets/"
TOP_BUTTONS = 6


def alert_buttons(hits):
    """News links for the biggest new movers (then other movers), three
    per row, plus Yahoo's markets page and S&P 500 news."""
    ranked = sorted(hits, key=lambda q: (not q["new_step"], -abs(q["move"])))
    picks = [(f"{q['symbol']} {q['move']:+.1f}%",
              NEWS_URL.format(urllib.parse.quote(q["symbol"])))
             for q in ranked[:TOP_BUTTONS]]
    rows = [picks[i:i + 3] for i in range(0, len(picks), 3)]
    rows.append([("Markets", MARKETS_URL),
                 ("S&P 500 news", NEWS_URL.format("%5EGSPC"))])
    return rows


# Big moves that get a written explanation of why (see explain_big_moves).
EXPLAIN_INDEX_PCT = 1.0   # S&P 500: at 1%, and again at each further 1%
EXPLAIN_STOCK_PCT = 5.0   # a stock: once a day, when it first passes 5%
EXPLAIN_DAILY_CAP = 4
EXPLAIN_QUEUE = os.path.join(HERE, "logs", "explain_queue.jsonl")


def explain_big_moves(hits, indices, explained):
    """Append big moves to logs/explain_queue.jsonl. This script does not
    call any AI. explain_pending.sh reads that file later. explained maps
    a key to True for moves already queued today; returns the new events."""
    events = []
    index_q = sp500(indices)
    if index_q and index_q["new_step"]:
        tier = int(abs(index_q["move"]) // EXPLAIN_INDEX_PCT)
        key = f"{INDEX}:{tier}:{index_q['move'] > 0}"
        if tier >= 1 and key not in explained:
            events.append((key, index_q))
    for q in hits:
        if q["new_step"] and abs(q["move"]) >= EXPLAIN_STOCK_PCT \
                and q["symbol"] not in explained:
            events.append((q["symbol"], q))
    out = []
    for key, q in events:
        if len(explained) >= EXPLAIN_DAILY_CAP:
            break
        explained[key] = True
        ev = {"symbol": q["symbol"], "name": q["name"],
              "move_pct": round(q["move"], 2), "last": q["last"],
              "baseline": q["open"] if BASELINE == "open" else q["prev_close"],
              "time": datetime.now().strftime("%Y-%m-%d %H:%M")}
        out.append(ev)
        os.makedirs(os.path.dirname(EXPLAIN_QUEUE), exist_ok=True)
        with open(EXPLAIN_QUEUE, "a") as f:
            f.write(json.dumps(ev) + "\n")
    return out


def tier_of(symbol):
    """Which step schedule a symbol uses. Indices always win, even if a
    watchlist section says otherwise."""
    if symbol in INDICES:
        return "index"
    return SYMBOL_TIERS.get(symbol, "startup")


def step_pct(symbol):
    tier = tier_of(symbol)
    if tier == "index":
        return INDEX_STEP_PCT
    if tier == "bluechip":
        return BLUECHIP_STEP_PCT
    if tier == "etf":
        return ETF_STEP_PCT
    if tier == "mutual":
        return MUTUAL_FUND_STEP_PCT
    if tier == "crypto":
        return CRYPTO_STEP_PCT
    if tier == "stock":
        if LEGACY_STOCK_STEP is not None:
            return LEGACY_STOCK_STEP
        return STARTUP_STEP_PCT
    return STARTUP_STEP_PCT


def _utc_naive(ts):
    return datetime.fromtimestamp(ts, timezone.utc).replace(tzinfo=None)


def _nth_sunday(year, month, n):
    """Day-of-month of the nth Sunday (n starts at 1)."""
    first = datetime(year, month, 1)
    shift = (6 - first.weekday()) % 7
    return 1 + shift + (n - 1) * 7


def eastern_offset_hours(utc_naive):
    """Hours behind UTC. 4 during US daylight time, 5 during standard time.
    utc_naive is a naive datetime on the UTC clock. DST starts the second
    Sunday in March at 07:00 UTC and ends the first Sunday in November
    at 06:00 UTC."""
    year = utc_naive.year
    start = datetime(year, 3, _nth_sunday(year, 3, 2), 7)
    end = datetime(year, 11, _nth_sunday(year, 11, 1), 6)
    if start <= utc_naive < end:
        return 4
    return 5


def eastern_date(ts):
    """Calendar date in America/New_York for a unix timestamp."""
    utc = _utc_naive(ts)
    return (utc - timedelta(hours=eastern_offset_hours(utc))).date()


def format_eastern(ts):
    """'2026-10-30 20:08 ET', or 'unknown time' when ts is missing."""
    if not ts:
        return "unknown time"
    utc = _utc_naive(ts)
    local = utc - timedelta(hours=eastern_offset_hours(utc))
    return local.strftime("%Y-%m-%d %H:%M ET")


def nav_is_current(asof, now):
    """True when a mutual-fund price is dated today in US Eastern time.

    NAVs publish in the evening, often around 6-8pm ET. Until then Yahoo
    still serves the previous NAV, and alerting on it would repeat
    yesterday's move. A missing timestamp is treated as not current."""
    if not asof:
        return False
    return eastern_date(asof) == eastern_date(now)


def quote_action(q, now, after_close):
    """What to do with one quote. 'check' measures the step. 'stale'
    means a mutual fund whose NAV is not today's yet. 'skip' means this
    run does not cover that tier."""
    tier = tier_of(q["symbol"])
    if after_close:
        if tier != "mutual":
            return "skip"
        if not nav_is_current(q.get("asof"), now):
            return "stale"
        return "check"
    if tier == "mutual":
        return "skip"
    return "check"


def evaluate_quote(q, reached, anchors, now, after_close):
    """Apply the step rules to one quote.

    Returns the quote (with move, level, new_step) when it should be
    measured, the string 'stale' when a mutual-fund NAV is not out yet,
    or None when this run ignores the symbol or it has no baseline.
    A stale quote does not move the high-water mark."""
    action = quote_action(q, now, after_close)
    if action == "stale":
        return "stale"
    if action != "check":
        return None
    base = q["open"] if BASELINE == "open" else q["prev_close"]
    if not base:
        return None
    q["move"] = (q["last"] - base) / base * 100
    return update_step(q, reached, anchors)


def level_of(move, step):
    """How many whole steps a move is from the baseline. With a 0.25%
    step: 0.24% -> 0, 0.25% -> 1, 0.49% -> 1, 0.50% -> 2, ...
    With a 2% step: 1.9% -> 0, 2.1% -> 1, 4.0% -> 2, ..."""
    return int(round(abs(move) / step, 6))


def index_reversal(q, anchor, step):
    """True when an index has moved one full step back from the price at
    its last alert. Same-direction continuation is not checked here; that
    still comes from the steps measured against the previous close."""
    price = anchor.get("price") if anchor else None
    if not price:
        return False
    change = round((q["last"] - price) / price * 100, 6)
    if anchor.get("side", 0) == 0:
        return change <= -step
    return change >= step


def update_step(q, reached, anchors=None):
    """Set q["level"] and q["new_step"] from q["move"], updating the
    per-direction high-water mark in reached[symbol] = [up, down].
    For an index, anchors[symbol] = {"price", "side"} is the last alert.
    A reversal of one step from that price also sets new_step."""
    side = 0 if q["move"] > 0 else 1
    step = step_pct(q["symbol"])
    level = level_of(q["move"], step)
    best = reached.setdefault(q["symbol"], [0, 0])
    if not isinstance(best, list) or len(best) < 2:
        best = [0, 0]
        reached[q["symbol"]] = best
    new_level = level > best[side]
    reversal = False
    if anchors is not None and q["symbol"] in INDICES:
        reversal = index_reversal(q, anchors.get(q["symbol"]), step)
    q["new_step"] = new_level or reversal
    if new_level and reversal:
        q["alert_why"] = "step+reversal"
    elif reversal:
        q["alert_why"] = "reversal"
    elif new_level:
        q["alert_why"] = "step"
    else:
        q["alert_why"] = ""
    if new_level:
        best[side] = level
    if q["new_step"] and anchors is not None and q["symbol"] in INDICES:
        alert_side = side if new_level else 1 - anchors[q["symbol"]].get("side", 0)
        anchors[q["symbol"]] = {"price": q["last"], "side": alert_side}
    q["level"] = level
    return q


def session_bounds(q):
    """(start, end) of the regular session, or None when Yahoo omitted it."""
    session = (q or {}).get("session") or {}
    start, end = session.get("start"), session.get("end")
    if start is None or end is None:
        return None
    return start, end


def session_open(q, now):
    """True when `now` sits inside this quote's regular session."""
    bounds = session_bounds(q)
    if bounds is None:
        return False
    start, end = bounds
    return start <= now <= end


def cash_session_status(q, now):
    """'open', 'closed', or 'unknown' for one equity quote.

    unknown means the fetch failed or Yahoo did not send a session.
    The caller should ask the other equity quotes instead of treating
    that as a closed market and skipping stocks."""
    if session_bounds(q) is None:
        return "unknown"
    if session_open(q, now):
        return "open"
    return "closed"


def equity_market_open(quotes, now):
    """True when the US cash session is open.

    A crypto session runs from 00:00 to 23:59 UTC every day, including
    weekends, so it must not count. Otherwise a Saturday check would
    treat the equity market as open and repeat Friday's stock move."""
    for q in quotes:
        if not q or tier_of(q["symbol"]) == "crypto":
            continue
        if session_open(q, now):
            return True
    return False


def _fetch_many(symbols):
    if not symbols:
        return []
    workers = min(10, len(symbols))
    with cf.ThreadPoolExecutor(workers) as ex:
        return list(ex.map(safe_fetch, symbols))


def measure_quotes(results, reached, anchors, now, market_open=None):
    """Score already-fetched quotes. Returns (hits, indices, market_open).

    Crypto is always scored. Equity quotes are scored only while the US
    cash session is open, and their high-water marks are left untouched
    when it is not, so a pre-open run cannot burn the step the open
    should report. Pass market_open when the caller already knows (it
    asked the S&P and did not fetch equities). Otherwise it is inferred
    from the quotes, ignoring crypto sessions."""
    if market_open is None:
        market_open = equity_market_open(results, now)
    hits, idx = [], {}
    for q in results:
        if not q:
            continue
        if tier_of(q["symbol"]) != "crypto" and not market_open:
            continue
        assessed = evaluate_quote(q, reached, anchors, now, after_close=False)
        if assessed is None or assessed == "stale":
            continue
        if q["symbol"] in INDICES:
            idx[q["symbol"]] = q
        elif q["level"] >= 1:
            hits.append(q)
    indices = [idx[s] for s in INDICES if s in idx]
    return hits, indices, market_open


def check_once(symbols, reached, anchors=None):
    """Check every intraday symbol. Returns (hits, indices, market_open),
    where hits is every bluechip, startup, legacy stock, ETF, or crypto
    name at least one step from its baseline, and indices lists the
    INDICES quotes in display order; q["new_step"] marks the ones that
    just reached a new step. Mutual funds are skipped here.

    reached[symbol] = [highest step alerted going up, going down] today.
    A symbol alerts only when it reaches a step further out than any it
    has already alerted on in that direction, so drifting back and forth
    across a line never repeats an alert. The S&P 500 follows the same
    rule, with INDEX_STEP_PCT steps.

    Crypto is measured on nights, weekends, and holidays. When the S&P
    regular session does not contain now, only the crypto names are
    fetched, so a closed session does not pull every stock just to
    ignore it. If the S&P fetch fails, or Yahoo omits its session, the
    other equity sessions decide, same as when every symbol was fetched
    together."""
    now = time.time()
    crypto_syms = [s for s in symbols if tier_of(s) == "crypto"]
    equity_syms = [s for s in symbols if tier_of(s) != "crypto"]
    probe = safe_fetch(INDEX) if equity_syms else None
    status = cash_session_status(probe, now)
    if status == "closed":
        return measure_quotes(_fetch_many(crypto_syms), reached, anchors,
                              now, market_open=False)
    if status == "open":
        rest = [s for s in symbols if s != INDEX]
        results = _fetch_many(rest)
        results.append(probe)
        return measure_quotes(results, reached, anchors, now, market_open=True)
    # Fetch failed, or the session field was missing. Score whatever
    # came back, and let the other equity sessions decide.
    return measure_quotes(_fetch_many(symbols), reached, anchors, now)


def sp500(indices):
    return next((q for q in indices if q["symbol"] == INDEX), None)


NAME_WIDTH = 6
# Words dropped from descriptions before shortening them.
NAME_FILLER = {"SCHWAB", "VANGUARD", "ISHARES", "STATE", "STREET", "SPDR",
               "PIMCO", "ETF", "FUND", "TRUST", "INC", "CORP", "CORPORATION",
               "CO", "COMPANY", "LTD", "PLC", "NV", "SE", "AND", "THE"}


def short_name(name):
    """'Schwab U.S. Mid Cap ETF' -> 'US Mid'."""
    words = name.replace(".", "").replace(",", "").split()
    kept = [w for w in words if w.upper() not in NAME_FILLER] or words
    return " ".join(kept)[:NAME_WIDTH].rstrip()


# Yahoo's shortName is "Bitcoin USD", which short_name cuts to "Bitcoi".
# The ticker is already in the symbol column; these are the names to show.
CRYPTO_DISPLAY = {
    "BTC-USD": "Bitcoin",
    "ETH-USD": "Ether",
    "SOL-USD": "Solana",
}


def display_name(q):
    if tier_of(q["symbol"]) == "crypto":
        named = CRYPTO_DISPLAY.get(q["symbol"])
        if named:
            return named
    return short_name(q["name"])


def money(x):
    """Whole numbers, no $ or commas; cents only under 10."""
    return f"{x:.2f}" if x < 10 else f"{x:.0f}"


def pre_block(title, rows, signed=False):
    """A bold title and a fixed-width <pre> block. rows are
    (move, symbol, name, prev, last, star); columns only as wide as needed."""
    cells = [(f"{m:+.2f}%" if signed else f"{abs(m):.2f}%", sym, name,
              money(b), money(l), star) for m, sym, name, b, l, star in rows]
    w = [max(len(c[i]) for c in cells) for i in range(5)]
    body = "\n".join(f"{p:>{w[0]}} {sym:<{w[1]}} {name:<{w[2]}} "
                     f"{b:>{w[3]}} {l:>{w[4]}}{star}"
                     for p, sym, name, b, l, star in cells)
    return f"<b>{title}</b>\n<pre>{html.escape(body)}</pre>"


# Suffix on a row that just reached a new step. The letter is the tier,
# so a bluechip that alerted at 1% does not look like a startup that
# alerted at 5%, or a crypto name that alerted at 5%. Indices share one
# step and have their own box, so they keep the star. "stock" is the old
# combined heading.
ALERT_MARK = {
    "bluechip": "B",
    "startup": "S",
    "etf": "E",
    "crypto": "C",
    "mutual": "M",
    "index": "\u2605",
    "stock": "*",
}


def alert_mark(q):
    """' B' when this row just alerted, or '' if it is only still past
    a line it already reported today."""
    if not q.get("new_step"):
        return ""
    return " " + ALERT_MARK.get(tier_of(q["symbol"]), "*")


def format_alert(hits, indices):
    """Telegram message as HTML: INDICES (always all three, fixed order,
    signed change), then GAINERS and LOSERS (names at least one step from
    the baseline, biggest first). A mark on the right means that row just
    reached a new step: B bluechip, S startup, E ETF, C crypto,
    M mutual fund, star for an index. The after-close run passes an
    empty indices list. A crypto-only run outside the cash session does
    the same, so the indices box is not repeated overnight."""
    base_of = lambda q: q["open"] if BASELINE == "open" else q["prev_close"]
    blocks = []
    if indices:
        rows = [(q["move"], INDICES[q["symbol"]][0], INDICES[q["symbol"]][1],
                 base_of(q), q["last"], alert_mark(q)) for q in indices]
        blocks.append(pre_block("\U0001F4CA INDICES", rows, signed=True))
    rows = [(q["move"], q["symbol"], display_name(q), base_of(q),
             q["last"], alert_mark(q)) for q in hits]
    for title, picked in (("\U0001F7E2 GAINERS", [r for r in rows if r[0] > 0]),
                          ("\U0001F534 LOSERS", [r for r in rows if r[0] < 0])):
        if picked:
            picked.sort(key=lambda r: abs(r[0]), reverse=True)
            blocks.append(pre_block(title, picked))
    return "\n\n".join(blocks)


def safe_fetch(symbol):
    try:
        return fetch(symbol)
    except Exception as e:
        print(f"{symbol}: fetch failed: {e}", flush=True)
        return None


def carry_reached(saved, saved_date, saved_crypto_date, today, crypto_today):
    """High-water marks that still apply on a new run.

    Equity marks (and index anchors, handled by the caller) follow the
    machine's local date, which should be America/New_York. Crypto marks
    follow the UTC date, because that is when Yahoo rolls BTC-USD,
    ETH-USD, and SOL-USD onto a new previous close. Keeping those clocks
    apart means a 5% move measured from Monday's UTC close is not still
    "already alerted" after the next UTC midnight, and a Saturday run
    does not keep Friday's stock steps."""
    equity, crypto = {}, {}
    for sym, marks in (saved or {}).items():
        if tier_of(sym) == "crypto":
            crypto[sym] = marks
        else:
            equity[sym] = marks
    if saved_date != today:
        equity = {}
    if saved_crypto_date != crypto_today:
        crypto = {}
    equity.update(crypto)
    return equity


def load_day_state():
    """High-water marks for today, so a fresh cron run does not re-alert."""
    today = datetime.now().strftime("%Y-%m-%d")
    crypto_today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    if not os.path.exists(STATE_FILE):
        return {}, {}, {}
    try:
        data = json.load(open(STATE_FILE))
    except (OSError, ValueError):
        return {}, {}, {}
    if data.get("date") != today:
        explained, anchors = {}, {}
    else:
        explained = data.get("explained") or {}
        anchors = data.get("anchors") or {}
    reached = carry_reached(data.get("reached") or {}, data.get("date"),
                            data.get("crypto_date"), today, crypto_today)
    return reached, explained, anchors


def save_day_state(reached, explained, anchors):
    tmp = STATE_FILE + ".tmp"
    with open(tmp, "w") as f:
        json.dump({"date": datetime.now().strftime("%Y-%m-%d"),
                   "crypto_date": datetime.now(timezone.utc).strftime("%Y-%m-%d"),
                   "reached": reached, "explained": explained,
                   "anchors": anchors}, f)
    os.replace(tmp, STATE_FILE)


def wait_for_open():
    s = fetch("^GSPC")["session"]
    wait = s["start"] - time.time()
    if 0 < wait < 3 * 3600:
        print(f"Waiting {wait/60:.0f} min for the open.", flush=True)
        time.sleep(wait + 90)


def step_summary():
    return (f"indices {INDEX_STEP_PCT}%, bluechips {BLUECHIP_STEP_PCT}%, "
            f"startups {STARTUP_STEP_PCT}%, ETFs {ETF_STEP_PCT}%, "
            f"crypto {CRYPTO_STEP_PCT}%, "
            f"mutual funds {MUTUAL_FUND_STEP_PCT}%")


def print_tiers(symbols):
    """Print each section and the step it uses. No network, no alerts."""
    print(f"Steps: {step_summary()}", flush=True)
    for tier in TIER_ORDER:
        names = [s for s in symbols if tier_of(s) == tier]
        if not names:
            if tier == "mutual":
                print("Mutual Funds: (none — add a ticker under that "
                      "heading to check its NAV after the close)",
                      flush=True)
            continue
        print(f"{TIER_LABELS[tier]} ({step_pct(names[0])}%): "
              + " ".join(names), flush=True)


def send_alert(hits, indices):
    msg = format_alert(hits, indices)
    print(msg, flush=True)
    if "--no-telegram" in sys.argv:
        return
    try:
        send_telegram(msg, alert_buttons(hits))
    except Exception as e:
        print(f"Telegram send failed: {e}", flush=True)


def run_after_close(symbols):
    """Compare each mutual fund's latest NAV to the previous NAV.

    Runs once and exits. A fund whose price timestamp is not today in
    US Eastern time is skipped, so an early cron run cannot alert on
    yesterday's NAV. Explanations are not queued: explain_pending.sh
    stops in the late afternoon and drops events from a previous day."""
    funds = [s for s in symbols if tier_of(s) == "mutual"]
    print(f"After-close NAV check, {len(funds)} mutual funds, "
          f"step {MUTUAL_FUND_STEP_PCT}%.", flush=True)
    if not funds:
        print("No mutual funds in the watchlist. Nothing to check.",
              flush=True)
        return
    reached, explained, anchors = load_day_state()
    now = time.time()
    workers = min(10, len(funds))
    with cf.ThreadPoolExecutor(workers) as ex:
        results = list(ex.map(safe_fetch, funds))
    hits = []
    for q in results:
        if not q:
            continue
        status = evaluate_quote(q, reached, anchors, now, after_close=True)
        if status == "stale":
            print(f"  {q['symbol']}: NAV not published yet "
                  f"(last {format_eastern(q.get('asof'))}). Not alerting.",
                  flush=True)
            continue
        if not status:
            print(f"  {q['symbol']}: no previous NAV, skipping.", flush=True)
            continue
        mark = " NEW" if q["new_step"] else ""
        print(f"  {q['symbol']} {q['move']:+.2f}%{mark}", flush=True)
        if q["level"] >= 1:
            hits.append(q)
    new = [q for q in hits if q["new_step"]]
    if new:
        send_alert(hits, [])
    else:
        print("No mutual fund crossed a new step.", flush=True)
    save_day_state(reached, explained, anchors)


def main(once=False, after_close=False):
    symbols = load_watchlist()
    if "--tiers" in sys.argv:
        print_tiers(symbols)
        return
    if after_close:
        run_after_close(symbols)
        return
    intraday = [s for s in symbols if tier_of(s) != "mutual"]
    n_mutual = sum(1 for s in symbols if tier_of(s) == "mutual")
    n_crypto = sum(1 for s in symbols if tier_of(s) == "crypto")
    print(f"Watching {len(intraday)} symbols "
          f"({step_summary()}). {n_crypto} crypto names are checked "
          f"every run, including when the US market is closed. "
          f"{n_mutual} mutual funds wait for --after-close.", flush=True)
    if once:
        reached, explained, anchors = load_day_state()
    else:
        reached, explained, anchors = {}, {}, {}
        wait_for_open()
    if not once and "--quiet-start" in sys.argv:
        # Restarting mid-session: note what is already past the line
        # without re-sending it.
        hits, indices, _ = check_once(intraday, reached, anchors)
        index_q = sp500(indices)
        if index_q and abs(index_q["move"]) >= EXPLAIN_INDEX_PCT:
            tier = int(abs(index_q["move"]) // EXPLAIN_INDEX_PCT)
            explained[f"{INDEX}:{tier}:{index_q['move'] > 0}"] = True
        for q in hits:
            if abs(q["move"]) >= EXPLAIN_STOCK_PCT:
                explained[q["symbol"]] = True
        print("Primed without alerting.", flush=True)
        time.sleep(POLL_SECONDS)
    while True:
        hits, indices, market_open = check_once(intraday, reached, anchors)
        stamp = datetime.now().strftime("%H:%M")
        fresh = [q for q in indices if q["new_step"]]
        print(f"{stamp} checked, {sum(q['new_step'] for q in hits)} new, "
              f"{len(hits)} past the line", flush=True)
        for q in fresh:
            print(f"  {q['symbol']} {q['move']:+.2f}% {q['alert_why']}",
                  flush=True)
        for q in hits:
            if q["new_step"] and tier_of(q["symbol"]) == "crypto":
                print(f"  {q['symbol']} {q['move']:+.2f}% {q['alert_why']}",
                      flush=True)
        if not market_open:
            # Equities were not scored. Crypto still alerts, then the
            # run exits. Explanations are not queued: explain_pending.sh
            # only runs on weekday afternoons and would drop an overnight
            # note. Saving here records the crypto step without writing
            # equity marks this pass did not touch.
            if any(q["new_step"] for q in hits):
                send_alert(hits, [])
                save_day_state(reached, explained, anchors)
            print("Market is closed. Stopping.", flush=True)
            break
        new = [q for q in hits if q["new_step"]]
        if new or any(q["new_step"] for q in indices):
            send_alert(hits, indices)
        if "--no-telegram" not in sys.argv:
            for ev in explain_big_moves(hits, indices, explained):
                print(f"Queued explanation: {ev}", flush=True)
        save_day_state(reached, explained, anchors)
        if once:
            break
        time.sleep(POLL_SECONDS)


if __name__ == "__main__":
    main(once="--once" in sys.argv,
         after_close="--after-close" in sys.argv)
