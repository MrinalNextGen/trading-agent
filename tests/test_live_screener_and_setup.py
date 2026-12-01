"""screener --live and check_setup, with Upstox mocked (no network, no real token)."""
import base64
import json
from datetime import datetime, timedelta

import pandas as pd
import pytest

import check_setup
import screener as screener_cli
from trading_agent import screener, upstox
from trading_agent.screener import ScreenParams, add_live, screen


def daily(symbol, rng, close=1000.0, volume=200_000):
    dates = pd.bdate_range("2026-11-02", periods=20)
    return pd.DataFrame({"Date": dates, "Symbol": symbol, "Open": close, "High": close + rng, "Low": close,
                         "Close": close, "Volume": volume, "Turnover Cr": 1.0, "Delivery %": 50.0})


def valid_token():
    enc = lambda d: base64.urlsafe_b64encode(json.dumps(d).encode()).decode().rstrip("=")  # noqa: E731
    return f"{enc({'alg': 'HS256'})}.{enc({'exp': int((datetime.now() + timedelta(hours=4)).timestamp())})}.s"


DATA = pd.concat([daily("NOWDEAR", 40, close=2400), daily("NOWCHEAP", 40, close=2600), daily("SLOW", 10)])
LIVE = pd.DataFrame({"Symbol": ["NOWDEAR", "NOWCHEAP"], "Live LTP": [2550.0, 2450.0],
                     "Today Range (₹)": [12.0, 45.0], "Today Volume": [50_000, 90_000]})


def test_live_price_decides_the_price_rule():
    res, _, _ = screen(DATA, ScreenParams())
    assert list(res.loc[res["PASS"], "Symbol"]) == ["NOWDEAR"]           # on yesterday's close
    out = add_live(res, LIVE, ScreenParams()).set_index("Symbol")
    assert bool(out.loc["NOWCHEAP", "PASS"]) and not bool(out.loc["NOWDEAR", "PASS"])
    assert out.loc["NOWDEAR", "Result"] == "live price ₹2550 > ₹2,500"
    assert out.loc["NOWCHEAP", "Today > ₹30"] == "yes" and out.loc["NOWDEAR", "Today > ₹30"] == "not yet"
    assert out.loc["SLOW", "Today > ₹30"] == "" and not bool(out.loc["SLOW", "PASS"])


def test_live_fetch_needs_a_token(monkeypatch):
    monkeypatch.setattr(upstox, "credentials", lambda: {"access_token": ""})
    with pytest.raises(upstox.UpstoxError, match="check_setup.py --login"):
        screener.load_upstox_live(["RELIANCE"])


def test_screener_live_end_to_end(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(screener_cli, "load_nse_sessions", lambda n, progress=None: DATA)
    monkeypatch.setattr(upstox, "credentials", lambda: {"access_token": valid_token()})
    monkeypatch.setattr(upstox, "load_instruments", lambda: pd.DataFrame(
        {"trading_symbol": ["NOWDEAR", "NOWCHEAP"], "instrument_key": ["NSE_EQ|A", "NSE_EQ|B"], "name": ["", ""]}))
    asked = {}

    def fake_quotes(token, keys):
        asked.update(keys)
        return pd.DataFrame({"Ticker": ["NOWDEAR", "NOWCHEAP"], "LTP": [2550.0, 2450.0], "Day High": [2560, 2470],
                             "Day Low": [2548, 2425], "Volume": [50_000, 90_000]})

    monkeypatch.setattr(upstox, "fetch_quotes", fake_quotes)
    out = tmp_path / "s.xlsx"
    assert screener_cli.main(["--live", "--out", str(out)]) == 0
    text = capsys.readouterr().out
    assert "Live: Upstox prices for 2 candidate stocks" in text and "NOWCHEAP" in text
    assert set(asked) == {"NOWDEAR", "NOWCHEAP"}                         # SLOW wasn't a candidate
    passed = pd.read_excel(out, sheet_name="Passed", skiprows=4)
    assert list(passed["Symbol"]) == ["NOWCHEAP"] and "Live LTP" in passed.columns


class R:
    def __init__(self, code, body=None, location=""):
        self.status_code, self.headers = code, {"Location": location, "content-type": "application/json"}
        self.text = json.dumps(body or {})
        self._body = body or {}

    def json(self):
        return self._body


@pytest.mark.parametrize("secret_code, ok", [("UDAPI100057", True), ("UDAPI100069", False)])
def test_setup_check_reads_upstox_answers(monkeypatch, capsys, secret_code, ok):
    monkeypatch.setattr(check_setup.requests, "get",
                        lambda *a, **k: R(302, location="https://login.upstox.com/login/v2/oauth/authorize?x"))
    monkeypatch.setattr(check_setup.requests, "post",
                        lambda *a, **k: R(401, {"errors": [{"errorCode": secret_code}]}))
    c = {"api_key": "k", "api_secret": "s", "redirect_uri": "https://127.0.0.1:5000/"}
    assert check_setup.check_keys(c) is ok
    out = capsys.readouterr().out
    assert "accepts your API key" in out
    assert ("accepts your API secret" in out) is ok


def test_setup_check_spots_env_saved_with_wrong_name(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(check_setup, "ENV_PATH", tmp_path / ".env")
    monkeypatch.setattr(check_setup, "ROOT", tmp_path)
    (tmp_path / ".env.txt").write_text("x")
    assert not check_setup.check_env()
    assert "found '.env.txt' instead" in capsys.readouterr().out
