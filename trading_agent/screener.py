"""Daily-range screener: stocks that move more than ₹X a day, below a price cap, with good volume.

Data: NSE's official daily "bhavcopy" (one CSV per trading day with open/high/low/close/volume
for every listed stock), cached in data_cache/bhavcopy/. Yahoo Finance is a fallback.
"""
from __future__ import annotations

import time
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from io import StringIO
from pathlib import Path
from typing import Callable

import numpy as np
import pandas as pd
import requests

from .settings import CACHE_DIR, atomic_write, env_float, load_env

BHAV_URL = "https://nsearchives.nseindia.com/products/content/sec_bhavdata_full_{d:%d%m%Y}.csv"
BHAV_DIR = CACHE_DIR / "bhavcopy"
HEADERS = {"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
                         "(KHTML, like Gecko) Chrome/124.0 Safari/537.36",
           "Accept": "text/csv,text/plain,*/*"}
HOLIDAY = "HOLIDAY"  # cached marker for dates with no bhavcopy

Progress = Callable[[str], None]


@dataclass(frozen=True)
class ScreenParams:
    days: int = 20                 # trading days to look back
    min_range: float = 30.0        # ₹: day's High − Low must be MORE than this…
    min_days: int | None = None    # …on at least this many of those days (None = every day)
    max_price: float = 2500.0      # ₹: latest close must not be above this
    min_avg_volume: float = 100_000  # shares: average daily volume over the window
    near_miss: int = 3             # also report stocks that miss the range rule by ≤ this many days

    @classmethod
    def from_env(cls, **overrides) -> "ScreenParams":
        load_env()
        base = cls(days=int(env_float("SCREENER_DAYS", cls.days)),
                   min_range=env_float("SCREENER_MIN_RANGE", cls.min_range),
                   max_price=env_float("SCREENER_MAX_PRICE", cls.max_price),
                   min_avg_volume=env_float("SCREENER_MIN_AVG_VOLUME", cls.min_avg_volume))
        clean = {k: v for k, v in overrides.items() if v is not None}
        return cls(**{**base.__dict__, **clean})

    @property
    def required_days(self) -> int:
        return self.days if self.min_days is None else min(self.min_days, self.days)


# ───────────────────────────── data ─────────────────────────────

def _parse_bhavcopy(text: str) -> pd.DataFrame:
    df = pd.read_csv(StringIO(text), skipinitialspace=True)
    df.columns = df.columns.str.strip()
    for col in ("SYMBOL", "SERIES", "DATE1"):
        df[col] = df[col].astype(str).str.strip()
    df = df[df["SERIES"] == "EQ"]  # regular equities (no SME / trade-to-trade / bonds)
    out = pd.DataFrame({
        "Date": pd.to_datetime(df["DATE1"], format="%d-%b-%Y"),
        "Symbol": df["SYMBOL"],
        "Open": pd.to_numeric(df["OPEN_PRICE"], errors="coerce"),
        "High": pd.to_numeric(df["HIGH_PRICE"], errors="coerce"),
        "Low": pd.to_numeric(df["LOW_PRICE"], errors="coerce"),
        "Close": pd.to_numeric(df["CLOSE_PRICE"], errors="coerce"),
        "Volume": pd.to_numeric(df["TTL_TRD_QNTY"], errors="coerce"),
        "Turnover Cr": pd.to_numeric(df["TURNOVER_LACS"], errors="coerce") / 100.0,
        "Delivery %": pd.to_numeric(df["DELIV_PER"], errors="coerce"),
    })
    return out.dropna(subset=["High", "Low", "Close"])


def _for_day(df: pd.DataFrame, day: date, path: Path) -> pd.DataFrame | None:
    """On holidays NSE serves the previous session's file under the holiday's name — reject it."""
    if len(df) and (df["Date"].dt.date != day).all():
        atomic_write(path, HOLIDAY.encode())
        return None
    return df[df["Date"].dt.date == day]


def _cached(path: Path, day: date) -> tuple[bool, pd.DataFrame | None]:
    """(found, data). An empty or broken cache file (e.g. from an interrupted run) is deleted."""
    if not path.exists():
        return False, None
    text = path.read_bytes().decode("utf-8", errors="replace")
    if text.startswith(HOLIDAY):
        return True, None
    if text.lstrip().startswith("SYMBOL"):
        try:
            return True, _for_day(_parse_bhavcopy(text), day, path)
        except (pd.errors.EmptyDataError, pd.errors.ParserError, KeyError, ValueError):
            pass
    path.unlink(missing_ok=True)
    return False, None


def fetch_bhavcopy(day: date, session: requests.Session | None = None) -> pd.DataFrame | None:
    """One trading day for every NSE stock, or None for holidays / not yet published."""
    BHAV_DIR.mkdir(parents=True, exist_ok=True)
    path = BHAV_DIR / f"sec_bhavdata_full_{day:%d%m%Y}.csv"
    found, df = _cached(path, day)
    if found:
        return df
    http = session or requests
    resp = http.get(BHAV_URL.format(d=day), headers=HEADERS, timeout=30)
    if resp.status_code == 200 and resp.content.lstrip().startswith(b"SYMBOL"):
        atomic_write(path, resp.content)
        return _for_day(_parse_bhavcopy(resp.content.decode("utf-8", errors="replace")), day, path)
    if resp.status_code == 404:
        if day < date.today() - timedelta(days=3):  # old date with no file = market holiday
            atomic_write(path, HOLIDAY.encode())
        return None
    raise RuntimeError(f"NSE replied {resp.status_code} for {day:%d %b %Y}")


def load_nse_sessions(n: int, end: date | None = None, progress: Progress | None = None,
                      max_calendar_days: int = 120) -> pd.DataFrame:
    """The last `n` trading sessions (all NSE equities), newest last."""
    end = end or date.today()
    frames, day, looked, seen = [], end, 0, set()
    with requests.Session() as s:
        while len(frames) < n and looked < max_calendar_days:
            if day.weekday() < 5:
                df = fetch_bhavcopy(day, s)
                if df is not None and len(df) and day not in seen:
                    seen.add(day)
                    frames.append(df)
                    if progress:
                        progress(f"NSE bhavcopy {day:%d %b %Y} ✓ ({len(frames)}/{n})")
                    time.sleep(0.15)
            day -= timedelta(days=1)
            looked += 1
    if not frames:
        raise RuntimeError("Could not download any NSE bhavcopy — try --source yahoo")
    return pd.concat(frames, ignore_index=True).sort_values(["Symbol", "Date"])


def load_yahoo_sessions(symbols: list[str], n: int) -> pd.DataFrame:
    """Fallback: Yahoo daily bars (actual traded prices) for the given NSE symbols."""
    import yfinance as yf

    raw = yf.download([f"{s}.NS" for s in symbols], period=f"{max(n * 2, 60)}d", interval="1d",
                      auto_adjust=False, group_by="ticker", threads=True, progress=False)
    rows = []
    for s in symbols:
        try:
            d = raw[f"{s}.NS"] if isinstance(raw.columns, pd.MultiIndex) else raw
        except KeyError:
            continue
        d = d.dropna(subset=["High", "Low", "Close"])
        if d.index.tz is not None:
            d.index = d.index.tz_localize(None)
        rows.append(pd.DataFrame({"Date": d.index.normalize(), "Symbol": s, "Open": d["Open"].values,
                                  "High": d["High"].values, "Low": d["Low"].values, "Close": d["Close"].values,
                                  "Volume": d["Volume"].values,
                                  "Turnover Cr": d["Close"].values * d["Volume"].values / 1e7,
                                  "Delivery %": np.nan}))
    if not rows:
        raise RuntimeError("Yahoo returned no data")
    df = pd.concat(rows, ignore_index=True)
    today = pd.Timestamp(date.today())
    if datetime.now().hour < 16:  # drop today's unfinished bar during market hours
        df = df[df["Date"] < today]
    return df.sort_values(["Symbol", "Date"])


def load_upstox_live(symbols: list[str]) -> pd.DataFrame:
    """Today's live LTP / high / low / volume from Upstox for NSE symbols (needs today's login token)."""
    from . import upstox

    token = upstox.credentials()["access_token"]
    if not upstox.token_is_valid(token):
        raise upstox.UpstoxError("No valid Upstox token for today — run:  python check_setup.py --login")
    inst = upstox.load_instruments()
    lookup = dict(zip(inst["trading_symbol"], inst["instrument_key"]))
    keys = {s: lookup[s] for s in symbols if s in lookup}
    q = upstox.fetch_quotes(token, keys)
    return pd.DataFrame({"Symbol": q["Ticker"], "Live LTP": q["LTP"],
                         "Today Range (₹)": q["Day High"] - q["Day Low"], "Today Volume": q["Volume"]})


def add_live(res: pd.DataFrame, live: pd.DataFrame, p: ScreenParams) -> pd.DataFrame:
    """Put today's live numbers next to the 20-day result. The price rule then uses the live price;
    the 20-day range rule keeps using completed days (today's range is still growing)."""
    out = res.drop(columns=[c for c in live.columns if c != "Symbol" and c in res.columns]).merge(
        live, on="Symbol", how="left")
    have = out["Live LTP"].notna()
    out.loc[have, "Price OK"] = out.loc[have, "Live LTP"] <= p.max_price
    out["PASS"] = out["Range OK"] & out["Price OK"] & out["Volume OK"]
    out["Near Miss"] = out["Near Miss"] & out["Price OK"] & ~out["PASS"]
    out[f"Today > ₹{p.min_range:g}"] = np.where(out["Today Range (₹)"] > p.min_range, "yes",
                                                np.where(out["Today Range (₹)"].notna(), "not yet", ""))
    out.loc[have & ~out["Price OK"] & out["Range OK"] & out["Volume OK"], "Result"] = (
        "live price ₹" + out["Live LTP"].round(0).astype("Int64").astype(str) + f" > ₹{p.max_price:,.0f}")
    return out.sort_values(["PASS", "Near Miss", "Avg Range (₹)"], ascending=[False, False, False]).reset_index(
        drop=True)


# ───────────────────────────── screening ─────────────────────────────

def screen(daily: pd.DataFrame, p: ScreenParams) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    """Returns (one row per stock with every metric + pass flags, wide High−Low table, wide volume table)."""
    sessions = sorted(daily["Date"].unique())[-p.days:]
    win = daily[daily["Date"].isin(sessions)].copy()
    win["Range"] = win["High"] - win["Low"]
    rng = win.pivot_table(index="Symbol", columns="Date", values="Range", aggfunc="last")
    vol = win.pivot_table(index="Symbol", columns="Date", values="Volume", aggfunc="last")
    g = win.sort_values("Date").groupby("Symbol")

    first_close = g["Close"].first()
    res = pd.DataFrame({
        "Close": g["Close"].last(),
        "Sessions": g.size(),
        "Days Range > ₹": (rng > p.min_range).sum(axis=1),
        "Avg Range (₹)": rng.mean(axis=1),
        "Min Range (₹)": rng.min(axis=1),
        "Max Range (₹)": rng.max(axis=1),
        "Avg Volume": vol.mean(axis=1),
        "Min Volume": vol.min(axis=1),
        "Last Volume": g["Volume"].last(),
        "Avg Turnover (₹ Cr)": g["Turnover Cr"].mean(),
        "Avg Delivery %": g["Delivery %"].mean(),
        "Change %": (g["Close"].last() / first_close - 1) * 100,
    })
    res["Avg Range %"] = res["Avg Range (₹)"] / res["Close"] * 100
    res["Volume vs Avg"] = res["Last Volume"] / res["Avg Volume"]

    full = res["Sessions"] >= p.days
    res["Range OK"] = full & (res["Days Range > ₹"] >= p.required_days)
    res["Price OK"] = res["Close"] <= p.max_price
    res["Volume OK"] = (res["Avg Volume"] >= p.min_avg_volume) & (res["Min Volume"] > 0)
    res["PASS"] = res["Range OK"] & res["Price OK"] & res["Volume OK"]
    res["Near Miss"] = (~res["PASS"] & full & res["Price OK"] & res["Volume OK"] &
                        (res["Days Range > ₹"] >= p.required_days - p.near_miss))

    def why(r) -> str:
        if r["PASS"]:
            return "PASS"
        bits = []
        if r["Sessions"] < p.days:
            bits.append(f"only {int(r['Sessions'])} sessions")
        elif not r["Range OK"]:
            bits.append(f"range > ₹{p.min_range:g} on {int(r['Days Range > ₹'])}/{p.days} days")
        if not r["Price OK"]:
            bits.append(f"price ₹{r['Close']:,.0f} > ₹{p.max_price:,.0f}")
        if not r["Volume OK"]:
            bits.append("low volume" if r["Min Volume"] > 0 else "no trades on some days")
        return "; ".join(bits)

    res["Result"] = res.apply(why, axis=1)
    res = res.sort_values(["PASS", "Near Miss", "Avg Range (₹)"], ascending=[False, False, False])
    rng.columns = [pd.Timestamp(c).strftime("%d %b") for c in rng.columns]
    vol.columns = [pd.Timestamp(c).strftime("%d %b") for c in vol.columns]
    return res.reset_index(), rng, vol


# ───────────────────────────── Excel ─────────────────────────────

SHOW_COLS = ["Symbol", "Close", "Days Range > ₹", "Avg Range (₹)", "Min Range (₹)", "Max Range (₹)", "Avg Range %",
             "Avg Volume", "Last Volume", "Volume vs Avg", "Avg Turnover (₹ Cr)", "Avg Delivery %", "Change %",
             "Result"]


def write_excel(res: pd.DataFrame, rng: pd.DataFrame, vol: pd.DataFrame, p: ScreenParams, first: pd.Timestamp,
                last: pd.Timestamp, source: str, path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    passed = res[res["PASS"]]
    near = res[res["Near Miss"]]
    live_cols = [c for c in ("Live LTP", "Today Range (₹)", "Today Volume", f"Today > ₹{p.min_range:g}")
                 if c in res.columns]
    show = SHOW_COLS[:-1] + live_cols + ["Result"]
    with pd.ExcelWriter(path, engine="xlsxwriter") as xw:
        wb = xw.book
        title = wb.add_format({"bold": True, "font_size": 15})
        sub = wb.add_format({"italic": True, "font_color": "#666666"})
        head = wb.add_format({"bold": True, "font_color": "#ffffff", "bg_color": "#1b64be", "text_wrap": True,
                              "valign": "vcenter", "align": "center", "border": 1, "border_color": "#ffffff"})
        money = wb.add_format({"num_format": "#,##0.00"})
        whole = wb.add_format({"num_format": "#,##0"})
        pct = wb.add_format({"num_format": '0.00"%"'})
        ratio = wb.add_format({"num_format": '0.00"x"'})
        good = wb.add_format({"bg_color": "#C6EFCE"})
        bad = wb.add_format({"bg_color": "#FFC7CE"})
        fmts = {"Close": money, "Avg Range (₹)": money, "Min Range (₹)": money, "Max Range (₹)": money,
                "Avg Range %": pct, "Avg Volume": whole, "Last Volume": whole, "Volume vs Avg": ratio,
                "Avg Turnover (₹ Cr)": money, "Avg Delivery %": pct, "Change %": pct, "Days Range > ₹": whole,
                "Live LTP": money, "Today Range (₹)": money, "Today Volume": whole}
        rule = (f"High − Low > ₹{p.min_range:g} on {p.required_days} of the last {p.days} trading days · "
                f"{'live price' if live_cols else 'close'} ≤ ₹{p.max_price:,.0f} · average volume ≥ "
                f"{p.min_avg_volume:,.0f} shares (and traded every day)"
                + (" · Live columns = Upstox right now (today's range is still growing during market hours)"
                   if live_cols else ""))

        def table(sheet: str, df: pd.DataFrame, heading: str):
            ws = wb.add_worksheet(sheet)
            ws.write(0, 0, heading, title)
            ws.write(1, 0, rule, sub)
            ws.write(2, 0, f"{first:%d %b %Y} → {last:%d %b %Y} · source: {source} · {len(df)} stocks", sub)
            cols = [c if c != "Days Range > ₹" else f"Days Range > ₹{p.min_range:g}" for c in show]
            ws.set_row(4, 32)
            for j, c in enumerate(cols):
                ws.write(4, j, c, head)
            for i, row in enumerate(df[show].itertuples(index=False), start=5):
                for j, v in enumerate(row):
                    f = fmts.get(show[j])
                    if isinstance(v, (float, np.floating)) and (np.isnan(v) or np.isinf(v)):
                        ws.write_blank(i, j, None)
                    elif isinstance(v, (int, float, np.integer, np.floating)) and not isinstance(v, bool):
                        ws.write_number(i, j, float(v), f)
                    else:
                        ws.write(i, j, v)
            ws.set_column(0, 0, 14)
            ws.set_column(1, len(cols) - 2, 12)
            ws.set_column(len(cols) - 1, len(cols) - 1, 40)
            if len(df):
                ws.autofilter(4, 0, 4 + len(df), len(cols) - 1)
            ws.freeze_panes(5, 1)

        table("Passed", passed, f"{len(passed)} stocks pass all three rules")
        table("Near misses", near, f"Near misses — range rule met on {p.required_days - p.near_miss}–"
                                   f"{p.required_days - 1} of {p.days} days (price + volume OK)")

        def grid(sheet: str, df: pd.DataFrame, heading: str, num, colour: bool):
            ws = wb.add_worksheet(sheet)
            ws.write(0, 0, heading, title)
            ws.write(1, 0, "Green = High − Low above the limit, red = below" if colour else
                     "Shares traded each day", sub)
            ws.write(3, 0, "Symbol", head)
            for j, c in enumerate(df.columns, start=1):
                ws.write(3, j, c, head)
            for i, (sym, vals) in enumerate(df.iterrows(), start=4):
                ws.write(i, 0, sym)
                for j, v in enumerate(vals, start=1):
                    if pd.isna(v):
                        ws.write_blank(i, j, None)
                    else:
                        ws.write_number(i, j, float(v), num)
            if colour and len(df):
                ws.conditional_format(4, 1, 3 + len(df), len(df.columns), {
                    "type": "cell", "criteria": ">", "value": p.min_range, "format": good})
                ws.conditional_format(4, 1, 3 + len(df), len(df.columns), {
                    "type": "cell", "criteria": "<=", "value": p.min_range, "format": bad})
            ws.set_column(0, 0, 14)
            ws.set_column(1, len(df.columns), 9 if colour else 11)
            ws.freeze_panes(4, 1)

        picked = list(passed["Symbol"]) + list(near["Symbol"])
        grid("Daily High-Low", rng.loc[[s for s in picked if s in rng.index]],
             "Daily High − Low (₹) for the passed and near-miss stocks", money, True)
        grid("Daily Volume", vol.loc[[s for s in picked if s in vol.index]],
             "Daily volume for the passed and near-miss stocks", whole, False)

        allc = res[show + ["Range OK", "Price OK", "Volume OK"]]
        allc.to_excel(xw, sheet_name="All scanned", index=False)
        ws = xw.sheets["All scanned"]
        ws.autofilter(0, 0, len(allc), len(allc.columns) - 1)
        ws.freeze_panes(1, 1)
        ws.set_column(0, len(allc.columns), 13)
    return path
