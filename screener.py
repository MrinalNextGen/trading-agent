"""Stock screener — shares that move more than ₹30 a day, cost ≤ ₹2,500 and trade in good volume.

Rules (defaults; change with the flags below or SCREENER_* in .env):
  1. Day's High − Low is more than ₹30 on every one of the last 20 trading days
  2. Latest close is not above ₹2,500
  3. Average volume over those 20 days is at least 1,00,000 shares, and it traded every day

Examples
  python screener.py                                  # all ~2,800 NSE stocks
  python screener.py --min-days 18                    # range rule on 18 of the 20 days
  python screener.py --min-range 40 --max-price 2000 --min-avg-volume 500000
  python screener.py --universe "Nifty 50" "Nifty Next 50"
  python screener.py --source yahoo --universe "My Portfolio"
  python screener.py --live                           # + today's live price/range/volume from Upstox

The 20-day rule uses completed trading days from NSE's end-of-day files (no login needed).
--live adds Upstox's live numbers for today (log in first: python check_setup.py --login).
"""
from __future__ import annotations

import argparse
import sys
from datetime import datetime
from pathlib import Path

from trading_agent.screener import (ScreenParams, add_live, load_nse_sessions, load_upstox_live,
                                    load_yahoo_sessions, screen, write_excel)
from trading_agent.settings import REPORTS_DIR, safe_console
from trading_agent.upstox import nse_symbol
from trading_agent.universe import CATEGORIES


def main(argv: list[str] | None = None) -> int:
    safe_console()
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--days", type=int, help="trading days to look back (default 20)")
    ap.add_argument("--min-range", type=float, help="₹ the day's High − Low must exceed (default 30)")
    ap.add_argument("--min-days", type=int, help="how many of those days must pass (default: all of them)")
    ap.add_argument("--max-price", type=float, help="highest allowed closing price in ₹ (default 2500)")
    ap.add_argument("--min-avg-volume", type=float, help="minimum average daily volume in shares (default 100000)")
    ap.add_argument("--universe", nargs="+", metavar="NAME", default=["nse"],
                    help=f"'nse' = every NSE stock (default), or list names: {', '.join(CATEGORIES)}")
    ap.add_argument("--source", choices=["nse", "yahoo"], default="nse",
                    help="nse = official NSE bhavcopy (default), yahoo = Yahoo Finance")
    ap.add_argument("--live", action="store_true",
                    help="add today's live price/high-low/volume from Upstox (needs today's login token)")
    ap.add_argument("--out", help="Excel file to write (default: reports/Screener_<date>.xlsx)")
    a = ap.parse_args(argv)

    p = ScreenParams.from_env(days=a.days, min_range=a.min_range, min_days=a.min_days, max_price=a.max_price,
                              min_avg_volume=a.min_avg_volume)
    if p.days < 1 or p.required_days < 1:
        ap.error("--days and --min-days must be at least 1")

    symbols = None
    if a.universe != ["nse"]:
        bad = [u for u in a.universe if u not in CATEGORIES]
        if bad:
            ap.error(f"unknown list(s): {bad}. Use 'nse' or: {', '.join(CATEGORIES)}")
        symbols = sorted({nse_symbol(t) for u in a.universe for t in CATEGORIES[u]})
    if a.source == "yahoo" and symbols is None:
        ap.error("--source yahoo needs --universe <list name> (scanning every NSE stock needs the NSE source)")

    print(f"Rules: High − Low > ₹{p.min_range:g} on {p.required_days}/{p.days} days · close ≤ ₹{p.max_price:,.0f} · "
          f"avg volume ≥ {p.min_avg_volume:,.0f}")
    if a.source == "nse":
        daily = load_nse_sessions(p.days, progress=lambda m: print(f"\r{m:<60}", end="", flush=True))
        print()
        if symbols is not None:
            daily = daily[daily["Symbol"].isin(symbols)]
    else:
        print("Downloading from Yahoo Finance…")
        daily = load_yahoo_sessions(symbols, p.days)

    res, rng, vol = screen(daily, p)
    if a.live:
        wanted = res.loc[(res["Range OK"] & res["Volume OK"]) | res["Near Miss"], "Symbol"].tolist()
        try:
            live = load_upstox_live(wanted)
            res = add_live(res, live, p)
            print(f"Live: Upstox prices for {live['Live LTP'].notna().sum()} candidate stocks at "
                  f"{datetime.now():%H:%M} (price rule now uses the live price)")
        except Exception as e:
            print(f"Live data skipped — {e}")
    sessions = sorted(daily["Date"].unique())[-p.days:]
    first, last = sessions[0], sessions[-1]
    passed, near = res[res["PASS"]], res[res["Near Miss"]]

    print(f"\nWindow: {first:%d %b %Y} → {last:%d %b %Y} ({len(sessions)} sessions) · scanned {len(res)} stocks")
    if len(passed):
        cols = ["Symbol", "Close", "Avg Range (₹)", "Min Range (₹)", "Avg Range %", "Avg Volume", "Avg Turnover (₹ Cr)"]
        cols += [c for c in ("Live LTP", "Today Range (₹)") if c in passed.columns]
        print(f"\n✅ {len(passed)} stocks pass all three rules:\n")
        print(passed[cols].round(2).to_string(index=False))
        print("\nSymbols:", ", ".join(passed["Symbol"]))
    else:
        print("\nNo stock passes all three rules — see the near misses below or relax --min-days / --min-range.")
    if len(near):
        print(f"\n~ {len(near)} near misses (range rule on {p.required_days - p.near_miss}–{p.required_days - 1} "
              f"of {p.days} days): " + ", ".join(f"{s} ({int(d)})" for s, d in zip(near["Symbol"], near["Days Range > ₹"])))

    out = Path(a.out) if a.out else REPORTS_DIR / f"Screener_{datetime.now():%Y-%m-%d_%H%M}.xlsx"
    source = "NSE bhavcopy" if a.source == "nse" else "Yahoo Finance"
    try:
        saved = write_excel(res, rng, vol, p, first, last, source, out)
    except PermissionError:  # Windows: the file is open in Excel
        saved = write_excel(res, rng, vol, p, first, last, source,
                            out.with_name(f"{out.stem}_{datetime.now():%H%M%S}{out.suffix}"))
        print(f"\n{out.name} is open in another program, so a new file was written instead.")
    print("\nExcel:", saved)
    return 0


if __name__ == "__main__":
    sys.exit(main())
