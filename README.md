# Trading Agent

Backtests the two strategies from `hello.ipynb` across a **range of profit targets
(5.0 %, 5.1 % … 10.0 %)** for every stock list, writes a detailed **Excel report with
charts**, and shows everything in a **Streamlit app** — including a **live market page**
that works on any computer through the Upstox links (no Excel/xlwings needed).

| Strategy | Buy | Sell |
|---|---|---|
| **DMA Trend** (`process_nifty_segment`) | Close > 50 DMA > 100 DMA > 200 DMA and Close < 1.10 × 200 DMA | at the profit target, or when Close < 50 < 100 < 200 DMA |
| **CAR** (`process_nifty_car_final`) | the average price since the 10-year high has risen 10, 20, 30… days in a row | at the profit target only |

The fixed **6.28 %** target from the notebook is replaced by the sweep.

## 1. Set up (once)

```bash
python3 -m venv .venv && source .venv/bin/activate      # Windows: .venv\Scripts\activate
pip install -r requirements.txt
cp .env.example .env                                     # then open .env and fill in your keys
```

`.env` holds your Upstox key/secret, the daily access token, Google Sheet settings and the
backtest defaults. It is in `.gitignore`, so it never goes to GitHub.

Check everything (Upstox key, secret, token, live quote, NSE and Yahoo data):

```bash
python check_setup.py            # shows [OK] / [FAIL] for each piece
python check_setup.py --login    # once a day: log in to Upstox and save today's token
```

| Part | Data source | Needs Upstox login? |
|---|---|---|
| Backtest (`run_backtest.py`, app Backtest page) | Yahoo Finance | no |
| Screener (`screener.py`) | NSE end-of-day files | no (yes for `--live`) |
| App Live market page, notebooks | Upstox | yes, once a day |

## 2. Open the app

```bash
streamlit run app.py
```

**Backtest page** (sidebar → *Run backtest*)
- **Start year** — any year up to today; the test always runs to the latest price.
- **Capital** — default `BACKTEST_CAPITAL=100000` (₹1 lakh) from `.env`; type another amount to override.
- **Money per trade** — capital is split into equal chunks of ₹5,000–₹9,000 (auto picks one chunk per
  stock while it fits: ₹1 lakh ÷ 50 stocks → 20 chunks of ₹5,000). Every stock gets the same chunk.
- **Profit targets** — from 5.0 % to 10.0 % in 0.1 % steps (51 tests per category).
- Views: **Overview** (best target per category, 5/6/7/8/9/10 % checkpoints, a chart per category),
  **Category deep-dive** (net total amount vs target chart, which trades hit, year-wise + rolling
  profit, every trade, hits per stock) and **Excel & data** (download the full report).

**Live market page** — log in to Upstox once a day:
1. Click *Open Upstox login*, sign in.
2. The browser lands on `https://127.0.0.1:5000/?code=…` (the page won't load — that's fine). Copy that address.
3. Paste it into the app → *Save token*. The token is written to `.env` (the notebooks use it too).

Then pick a watchlist: live LTP, 5-minute high/low, day high/low and today's DMA/CAR signals,
auto-refreshing. *Download this table* gives an Excel file on any OS.

**Google Sheet (optional)** — either
- **A. Link only (no JSON file):** paste `apps_script/LivePush.gs` into your sheet's Apps Script,
  deploy it as a web app, and put its link in `GOOGLE_SHEETS_WEBAPP_URL` (+ the shared word in
  `GOOGLE_SHEETS_WEBAPP_TOKEN`), or
- **B. Service account:** keep `service_account.json` next to `app.py` and set `GOOGLE_SHEET_ID`.

## 3. Or run the backtest from the terminal

```bash
python run_backtest.py                                    # .env defaults, DMA strategy
python run_backtest.py --strategy both --start-year 2015 --capital 200000
python run_backtest.py --strategy car --categories "Nifty 50" "My Portfolio" --fill high
```

The Excel report lands in `reports/`. Sheets: **Summary**, **All Targets**, and for each category
**Sweep** (all 51 targets, checkpoints, charts), **Yearly** (year-wise and rolling profit,
account value, year × target heat-map) and **Trades** (every trade coloured by result, per-stock
summary, hits per stock per target).

## 4. Stock screener (separate script)

Finds shares that **move more than ₹30 between the day's high and low on each of the last 20
trading days**, **cost no more than ₹2,500**, and have **good volume** (average ≥ 1,00,000 shares a
day over those 20 days, traded every day). It scans all ~2,800 NSE stocks from NSE's official daily
bhavcopy files (no login needed; cached in `data_cache/bhavcopy/`).

```bash
python screener.py                              # every NSE stock, default rules
python screener.py --min-days 18                # "around" 20 days: range rule on 18 of 20 days
python screener.py --min-range 40 --max-price 2000 --min-avg-volume 500000
python screener.py --universe "Nifty 50" "Nifty Next 50"
python screener.py --live                       # + today's live price / high-low / volume from Upstox
```

The 20-day rule always uses **completed** trading days. `--live` (after `python check_setup.py --login`)
adds Upstox's live price, today's high − low so far and today's volume for the candidate stocks, and
checks the ₹2,500 price rule on the live price.

It prints the list and writes `reports/Screener_<date>.xlsx`: **Passed**, **Near misses** (missed the
range rule by 1–3 days), **Daily High-Low** (every day's range, green above ₹30 / red below),
**Daily Volume** and **All scanned** (every stock with each rule's result). Defaults live in `.env`
(`SCREENER_*`).

## How the test works (read before trusting numbers)

- Signals use daily closes (Yahoo Finance, split/dividend adjusted) and are acted on at that close,
  exactly like the notebook. A sold stock can be bought again the next day.
- One position per stock; whole shares only. While one share costs more than a chunk, that stock's
  signals are skipped (listed in the app and the Excel).
- If more stocks signal than there are free chunks, the earlier stocks in the list get them.
- Charges default to 0.1 % per side + ₹16 per sell (`BACKTEST_CHARGES_*`).
- *Net total amount* = cash + open positions at the last close.
- The stock lists are **today's** index members, so stocks that dropped out of the index are
  missing (survivorship bias) — real results would likely be lower. Not investment advice.
- Renamed NSE symbols are mapped automatically (e.g. ZOMATO → ETERNAL, LTIM → LTM); edit the lists
  and renames in `trading_agent/universe.py`.

## Project layout

```
app.py                     Streamlit app (Backtest + Live market pages)
run_backtest.py            command-line backtest → Excel
screener.py                daily-range / price / volume stock screener → Excel
check_setup.py             checks .env, Upstox key/secret/token, live quotes, NSE + Yahoo
trading_agent/
  strategies.py            DMA + CAR signals (same rules as hello.ipynb)
  engine.py                portfolio simulator (chunks, whole shares, charges)
  backtest.py              5 %→10 % sweep, yearly / rolling tables
  excel_report.py          Excel workbook with native charts
  charts.py                Plotly charts for the app
  data.py                  Yahoo Finance download + cache (data_cache/)
  upstox.py                Upstox login link, token, quotes, instrument list
  gsheets.py               Google Sheets push (web-app link or service account)
  universe.py              stock lists + symbol renames
  screener.py              screener rules + NSE bhavcopy download
apps_script/LivePush.gs    Google Sheets web-app receiver (no service account needed)
tests/                     python -m pytest -q
hello*.ipynb               original notebooks (keys now read from .env)
```
