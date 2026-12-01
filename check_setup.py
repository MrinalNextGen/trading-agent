"""Check that everything is set up — .env, Upstox key/secret/token, live quotes, NSE and Yahoo data.

  python check_setup.py            # run all checks
  python check_setup.py --login    # log in to Upstox here in the terminal and save today's token
"""
from __future__ import annotations

import argparse
import sys
import webbrowser
from datetime import date, timedelta

import requests

from trading_agent import upstox
from trading_agent.settings import ENV_PATH, ROOT, safe_console

OK, BAD, INFO = "[OK]  ", "[FAIL]", "[..]  "


def line(tag: str, msg: str) -> None:
    print(f"{tag} {msg}")


def check_env() -> bool:
    if ENV_PATH.exists():
        line(OK, f".env found: {ENV_PATH}")
        return True
    line(BAD, f".env not found in {ROOT}")
    for wrong in (".env.txt", "env", "trading-agent.env", ".env.example.txt"):
        if (ROOT / wrong).exists():
            line(INFO, f"found '{wrong}' instead — rename it to exactly '.env'")
    line(INFO, "create it with:  copy .env.example .env   (Windows)  /  cp .env.example .env   (Mac)")
    return False


def check_keys(c: dict) -> bool:
    good = True
    for name, val in (("UPSTOX_API_KEY", c["api_key"]), ("UPSTOX_API_SECRET", c["api_secret"]),
                      ("UPSTOX_REDIRECT_URI", c["redirect_uri"])):
        if val and not val.startswith("your-"):
            line(OK, f"{name} is set")
        else:
            line(BAD, f"{name} is missing in .env")
            good = False
    if not good:
        return False
    r = requests.get(upstox.login_url(c["api_key"], c["redirect_uri"]), allow_redirects=False, timeout=30)
    if r.status_code in (301, 302) and "login.upstox.com" in r.headers.get("Location", ""):
        line(OK, "Upstox accepts your API key + redirect URL")
    else:
        line(BAD, f"Upstox rejected the API key / redirect URL ({r.status_code}): {r.text[:150]}")
        return False
    r = requests.post(upstox.TOKEN_URL, timeout=30, headers={"accept": "application/json"}, data={
        "code": "check-only", "client_id": c["api_key"], "client_secret": c["api_secret"],
        "redirect_uri": c["redirect_uri"], "grant_type": "authorization_code"})
    code = ((r.json().get("errors") or [{}])[0].get("errorCode") if r.headers.get("content-type", "").startswith(
        "application/json") else None)
    if code == "UDAPI100057":  # "Invalid Auth code" = the secret itself was accepted
        line(OK, "Upstox accepts your API secret")
    elif code == "UDAPI100069":
        line(BAD, "Upstox says the API secret is wrong — copy it again from the Upstox developer console")
        return False
    else:
        line(INFO, f"could not confirm the secret (Upstox replied {r.status_code} {code})")
    return True


def login(c: dict) -> None:
    url = upstox.login_url(c["api_key"], c["redirect_uri"])
    print("\n1. Log in to Upstox in the browser window (or open this link):\n   " + url)
    try:
        webbrowser.open(url)
    except Exception:
        pass
    print(f"2. After login the browser goes to {c['redirect_uri']}?code=… (the page won't load — that's fine).")
    pasted = input("3. Paste that whole address here and press Enter: ").strip()
    token = upstox.exchange_code(upstox.extract_code(pasted), c["api_key"], c["api_secret"], c["redirect_uri"])
    upstox.save_token(token)
    line(OK, "today's token saved to .env")


def check_token(c: dict) -> bool:
    token = upstox.credentials()["access_token"]
    if not token:
        line(BAD, "no Upstox access token yet — run:  python check_setup.py --login   (once a day)")
        return False
    exp = upstox.token_expiry(token)
    if not upstox.token_is_valid(token):
        line(BAD, f"Upstox token expired{f' at {exp:%d %b %H:%M}' if exp else ''} — run:  python check_setup.py --login")
        return False
    line(OK, f"Upstox token valid{f' until {exp:%d %b %H:%M}' if exp else ''}")
    try:
        keys, _ = upstox.instrument_keys(["RELIANCE.NS", "TCS.NS"], upstox.load_instruments())
        q = upstox.fetch_quotes(token, keys)
        for _, r in q.iterrows():
            line(OK, f"live quote {r['Symbol']}: LTP ₹{r['LTP']:,.2f}  (day high {r['Day High']}, low {r['Day Low']})")
        return True
    except upstox.UpstoxError as e:
        line(BAD, f"live quotes: {e}")
        return False


def check_public_data() -> None:
    from trading_agent.screener import load_nse_sessions

    try:
        d = load_nse_sessions(1, end=date.today())
        line(OK, f"NSE bhavcopy (screener data): latest day {d['Date'].max():%d %b %Y}, {d['Symbol'].nunique()} stocks")
    except Exception as e:
        line(BAD, f"NSE bhavcopy: {e}")
    try:
        import yfinance as yf

        h = yf.Ticker("RELIANCE.NS").history(period="5d")
        if len(h):
            line(OK, f"Yahoo Finance (backtest data): RELIANCE close {h['Close'].iloc[-1]:,.2f} on {h.index[-1]:%d %b %Y}")
        else:
            line(BAD, "Yahoo Finance returned no data")
    except Exception as e:
        line(BAD, f"Yahoo Finance: {e}")


def main(argv: list[str] | None = None) -> int:
    safe_console()
    a = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    a.add_argument("--login", action="store_true", help="log in to Upstox and save today's token")
    args = a.parse_args(argv)

    print("Settings")
    if not check_env():
        return 1
    c = upstox.credentials()
    print("\nUpstox")
    keys_ok = check_keys(c)
    if keys_ok and args.login:
        login(c)
    if keys_ok:
        check_token(c)
    print("\nPublic market data (no login needed)")
    check_public_data()
    print("\nWhat uses what:  backtest = Yahoo · screener = NSE files (+ Upstox with --live) · "
          "app Live page / notebooks = Upstox")
    return 0


if __name__ == "__main__":
    sys.exit(main())
