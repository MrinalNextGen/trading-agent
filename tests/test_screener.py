"""Screener rules + NSE bhavcopy handling (no network)."""
from datetime import date

import pandas as pd
import pytest

from trading_agent import screener
from trading_agent.screener import ScreenParams, screen


def daily(symbol: str, ranges: list[float], close: float = 1000.0, volume: float = 200_000) -> pd.DataFrame:
    dates = pd.bdate_range("2026-11-02", periods=len(ranges))
    return pd.DataFrame({"Date": dates, "Symbol": symbol, "Open": close, "High": close + pd.Series(ranges).values,
                         "Low": close, "Close": close, "Volume": volume, "Turnover Cr": close * volume / 1e7,
                         "Delivery %": 50.0})


def test_rules():
    data = pd.concat([
        daily("GOOD", [31] * 20),
        daily("ONEDAYLOW", [31] * 19 + [30]),          # exactly ₹30 is not "more than 30"
        daily("PRICEY", [50] * 20, close=2600),
        daily("THIN", [40] * 20, volume=50_000),
        daily("NEW", [40] * 20).iloc[8:],               # listed only 12 sessions ago
    ])
    res, rng, vol = screen(data, ScreenParams())
    r = res.set_index("Symbol")
    assert list(res.loc[res["PASS"], "Symbol"]) == ["GOOD"]
    assert r.loc["ONEDAYLOW", "Days Range > ₹"] == 19 and bool(r.loc["ONEDAYLOW", "Near Miss"])
    assert "price" in r.loc["PRICEY", "Result"] and "low volume" in r.loc["THIN", "Result"]
    assert "sessions" in r.loc["NEW", "Result"]
    assert rng.shape[1] == 20 and vol.loc["GOOD"].iloc[0] == 200_000
    # "around 20 days": allowing 19 of 20 lets ONEDAYLOW through
    res19, _, _ = screen(data, ScreenParams(min_days=19))
    assert set(res19.loc[res19["PASS"], "Symbol"]) == {"GOOD", "ONEDAYLOW"}


def test_zero_volume_day_fails_volume_rule():
    d = daily("GAP", [40] * 20, volume=500_000)
    d.loc[d.index[5], "Volume"] = 0
    res, _, _ = screen(d, ScreenParams())
    assert not res.loc[0, "PASS"] and "no trades" in res.loc[0, "Result"]


SAMPLE = ("SYMBOL, SERIES, DATE1, PREV_CLOSE, OPEN_PRICE, HIGH_PRICE, LOW_PRICE, LAST_PRICE, CLOSE_PRICE, AVG_PRICE, "
          "TTL_TRD_QNTY, TURNOVER_LACS, NO_OF_TRADES, DELIV_QTY, DELIV_PER\n"
          "ABC, EQ, {d}, 100, 101, 140, 99, 120, 121, 118, 250000, 295.0, 900, 1000, 40.5\n"
          "XYZ, SM, {d}, 50, 50, 55, 49, 54, 54, 52, 1000, 0.52, 10, 500, -\n")


class Resp:
    def __init__(self, code, text):
        self.status_code, self.text = code, text


def test_bhavcopy_parsing_and_holiday_detection(tmp_path, monkeypatch):
    monkeypatch.setattr(screener, "BHAV_DIR", tmp_path)
    served = {"27112026": SAMPLE.format(d="27-Nov-2026"),
              "24112026": SAMPLE.format(d="23-Nov-2026")}     # holiday: NSE re-serves the previous day

    def fake_get(url, headers, timeout):
        key = url.rsplit("_", 1)[1].split(".")[0]
        return Resp(200, served[key]) if key in served else Resp(404, "")

    monkeypatch.setattr(screener.requests, "get", fake_get)
    df = screener.fetch_bhavcopy(date(2026, 11, 27))
    assert list(df["Symbol"]) == ["ABC"]                      # SME series dropped
    row = df.iloc[0]
    assert (row["High"] - row["Low"], row["Volume"], row["Turnover Cr"]) == (41, 250000, pytest.approx(2.95))
    assert screener.fetch_bhavcopy(date(2026, 11, 24)) is None  # wrong date inside -> holiday
    assert (tmp_path / "sec_bhavdata_full_24112026.csv").read_text() == screener.HOLIDAY
    assert screener.fetch_bhavcopy(date(2026, 11, 25)) is None  # 404


def test_defaults_match_the_request():
    p = ScreenParams()
    assert (p.days, p.min_range, p.required_days, p.max_price, p.min_avg_volume) == (20, 30, 20, 2500, 100_000)
