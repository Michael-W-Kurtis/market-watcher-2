# Market watcher

It checks the S&P 500, DJIA and Nasdaq Composite plus the symbols in
watchlist.txt, and sends a Telegram alert each time something crosses a
new step from its baseline. Equities are checked every 5 minutes during
the US cash session. Crypto is checked on every run, including nights,
weekends, and US holidays.

Steps, measured from the previous close (for crypto, the prior UTC-day
close):

- indices: INDEX_STEP_PCT (0.5%, 1.0%, 1.5%, ... on this machine; the
  code default is 0.25% when .env does not set it)
- bluechips: STOCK_STEP_PCT_BLUECHIPS (default 1%: 1%, 2%, 3%, ...)
- startups: STOCK_STEP_PCT_STARTUPS (default 5%: 5%, 10%, 15%, ...)
- ETFs: ETF_STEP_PCT (default 2%, the same steps the old single
  stock/ETF setting used)
- crypto: CRYPTO_STEP_PCT (default 5%: 5%, 10%, 15%, ...). Bitcoin,
  Ethereum, and Solana are volatile, so the default matches the
  startup step
- mutual funds: MUTUAL_FUND_STEP_PCT (default 1%), once after the close,
  not on the 5-minute run

An index also alerts if it reverses by one step from the price of its
last alert, even if that does not cross a new line versus the close.
Falling back across a step that already alerted does not alert again.
Each cash-session alert shows an INDICES box (all three), then GAINERS
and LOSERS. A mark on the right means that row just reached a new step:
B a bluechip, S a startup, E an ETF, C crypto, M a mutual fund.
Indices keep the star, since all three share one step and sit in their
own box. A row with no mark is past its line from earlier today and
did not just cross a new one.

watchlist.txt has a heading per group: Indices, Bluechips, Startups,
ETFs, Crypto, Mutual Funds. The 5-minute run skips Mutual Funds. Those
names get a price once a day, after the cash session, so an intraday check
has nothing new to see. The evening run compares the latest NAV to the
previous NAV. If that NAV is not published yet, the run says so and
does not alert, and it does not remember a step, so a later run the
same evening can still alert. US fund NAVs are usually out between
6pm and 8pm ET. On 2026-10-30 the Vanguard 500 and Fidelity 500 NAVs
were timestamped 8:08pm ET, so 9:00pm ET is a safe first look and
10:30pm ET catches a fund that was late. There are no mutual funds in
the watchlist today (every name under the old ETFs heading is a real
ETF). The evening cron lines exit immediately until you add one.

The old STOCK_STEP_PCT setting is deprecated. If it is still in .env
the script does not crash. It prints a warning and uses that number
for any of the bluechip, startup, and ETF steps you have not set
yourself. Delete it to pick up the new defaults. The warning repeats
on every run until the line is gone. It does not apply to crypto or
mutual funds.

## Crypto, nights, and weekends

BTC-USD, ETH-USD, and SOL-USD trade all week. Yahoo's 1-day chart for
those tickers uses a UTC session, 00:00 through 23:59 UTC, and
`chartPreviousClose` is the prior UTC-day close. That is the baseline,
the same field stocks use for the prior cash close. The high-water
mark for a crypto symbol is stored under `crypto_date` in state.json
and resets at 00:00 UTC, which is when that baseline rolls. Stock,
ETF, and index marks still reset on the machine's local date. Leave
the machine on America/New_York so those two clocks stay where this
file describes them. In winter, UTC midnight is 7:00pm ET; in summer
it is 8:00pm ET. A move that was already alerted against the old UTC
close can alert again after that, because it is a new day and a new
baseline. It is not re-alerted at local midnight if the UTC day has
not changed.

The US cash session is the S&P 500 regular session from Yahoo (9:30am
to 4:00pm ET, or the early close Yahoo publishes on a half day). Crypto
sessions do not count. If they did, Saturday would look like the market
was open and Friday's stock move would alert again against a fresh
local day. While that session does not contain now — before the open,
after the close, on a weekend, or on a holiday — the run fetches and
scores crypto only. It can send a crypto alert. It does not send a
stock, ETF, or index alert, it does not record an equity step, and it
does not queue an explanation. The 9:00am run therefore cannot use up
a step that the 9:30 open should report.

A crypto alert outside the cash session is the gainers and losers
only. The indices box is left off, same as the mutual-fund evening
message. A crypto row that just crossed a step is marked C. During the
cash session, crypto shares the normal message with everything else.

Explanations are still weekday-afternoon only. A crypto move of 5% or
more during the cash session is queued the same way as a stock. An
overnight or weekend crypto alert is not queued, because
explain_pending.sh would drop it the next morning.

The price check uses only the Python standard library. It does not call
any AI. Big moves (the S&P past 1%, or a stock, ETF, or crypto name
past 5% during the cash session) are appended to logs/explain_queue.jsonl.
A separate script,
explain_pending.py, asks the local OpenClaw gateway for a short "why
it's moving" note and sends that to the same Telegram chat. It does
not pass a model, so it uses whatever model OpenClaw is set to at that
moment. The evening NAV check does not queue explanations. The explain
job stops at 5pm and would drop an evening note the next morning.

You need Python 3.8 or newer. The watcher itself has nothing to pip install.

## Setup
1. Keep the files in ~/scripts/market-watcher
2. cp env.example .env   then edit .env and fill in TELEGRAM_BOT_TOKEN
   and TELEGRAM_CHAT_ID (the chat the bot should message; one id, no
   spaces).
   If .env still has STOCK_STEP_PCT, delete that line (or set the new
   step variables and leave the warning until you do).
   If this install already has the chat id in .telegram_chat_id, copy
   that line into TELEGRAM_CHAT_ID. The old file still works until you
   delete it: when TELEGRAM_CHAT_ID is unset the script reads the file
   and prints a one-line deprecation warning. After TELEGRAM_CHAT_ID is
   set, delete .telegram_chat_id.
3. Test once without sending to Telegram:
       python3 market_watch.py --tiers
       python3 market_watch.py --once --no-telegram
       python3 market_watch.py --once --after-close --no-telegram
   `--tiers` only prints each section and its step. It does not fetch prices.
4. Schedule cron (`crontab -e`). The price line runs all week so crypto
   is seen overnight and on weekends. Stocks, ETFs, and indices are
   still scored only while the cash session is open, so the wider
   schedule does not alert equities on Saturday. The two evening lines
   are the mutual-fund NAV check: 9:00pm ET is after the usual 6-8pm
   publication window, and 10:30pm ET retries if the 9pm run found the
   NAV not out yet. They exit immediately while the Mutual Funds
   section is empty. The explain line is unchanged.
       CRON_TZ=America/New_York
       */5 * * * *  /home/mjk/scripts/market-watcher/run_once.sh
       0 21 * * 1-5  /home/mjk/scripts/market-watcher/run_once.sh --after-close
       30 22 * * 1-5  /home/mjk/scripts/market-watcher/run_once.sh --after-close
       */10 9-17 * * 1-5  /home/mjk/scripts/market-watcher/explain_pending.sh
   Each run checks once and exits. Outside the cash session it scores
   crypto only and exits. If nothing crypto crossed a new step, it
   sends nothing. Today's alert steps are saved in state.json so the
   next run does not repeat them. Equity steps and crypto steps expire
   on different dates, as described above. The explain job exits
   immediately unless the queue has a new big move from today.

## Notes
- Logs go to logs/YYYY-MM-DD.log when you use run_watcher.sh. Cron captures
  the output of run_once.sh itself. Explanation runs go to logs/explain.log
  only if you redirect them; explain_pending.sh does not do that.
- Edit watchlist.txt to change symbols. Put each name under the heading
  that should set its step. The three indices are always watched even if
  their lines are removed. Crypto tickers belong under Crypto. The first
  time a symbol appears is the one that counts, so do not also list
  BTC-USD under Startups.
- Step sizes live in .env: INDEX_STEP_PCT, STOCK_STEP_PCT_BLUECHIPS,
  STOCK_STEP_PCT_STARTUPS, ETF_STEP_PCT, CRYPTO_STEP_PCT,
  MUTUAL_FUND_STEP_PCT. This machine uses INDEX_STEP_PCT=0.5. The last
  index alert price is kept in state.json so a reversal is not forgotten
  between cron runs.
- NAV dates are US Eastern, so a late print still counts as today even
  if the server clock is UTC. state.json's equity day is the server's
  local date, same as before. Crypto uses `crypto_date` in UTC. Leave
  the machine on America/New_York.
- python3 test_watch.py checks the step logic, the section split, the
  NAV freshness rule, the crypto weekend rules, and whether the Telegram
  chat id comes from TELEGRAM_CHAT_ID or the old file, and prints a sample
  message without sending anything (add --live to fetch real index and
  crypto quotes).
- --quiet-start (used by run_watcher.sh) means a mid-day restart of the
  old long-running loop won't re-send alerts for moves that already happened.
  Cron uses run_once.sh, not that loop.
- Run only ONE copy at a time, or you'll get double alerts.
- Make sure the machine doesn't sleep during market hours, overnight
  if you want crypto alerts, or at 9:00pm and 10:30pm ET if you added
  mutual funds. run_watcher.sh is still the daytime loop only. It waits
  for the open and stops when the cash session ends. Overnight crypto
  comes from the every-5-minutes cron line.
- .env lives in this directory and is not in git. It holds
  TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID. An old .telegram_chat_id
  file in this directory is still read when TELEGRAM_CHAT_ID is unset,
  with a deprecation warning. That file is not in git either. Delete
  it once the id is in .env.
