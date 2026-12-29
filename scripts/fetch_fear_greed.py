#!/usr/bin/env python3
"""Fetch the CNN Fear & Greed Index 5-year snapshot + S&P 500 / Nasdaq
daily closes -> docs/data/fear_greed.json.

CNN has no documented public API; this calls the same JSON endpoint the
https://www.cnn.com/markets/fear-and-greed page itself uses. Browser-like
headers are required (without them the endpoint answers HTTP 418).
The dated endpoint (graphdata/<YYYY-MM-DD>, ~5 years back) returns the full
response — current score, previous values, the 7 components and ~5 years of
history — so one CNN fetch is enough. History caps at ~5 years; an older
start date returns HTTP 500.
Index closes come from Yahoo's chart API (no key, no dependency). Yahoo
rate-limits GitHub Actions runner IPs (HTTP 429) — the fetch tries query1
then query2 with backoff, and if Yahoo is still unreachable the previous
closes from the existing snapshot are reused so the fresh CNN score is
still written instead of failing the whole job.
Run from the repo root:  python3 scripts/fetch_fear_greed.py
"""
import datetime
import json
import sys
import time
import urllib.request
from pathlib import Path

CNN_URL = "https://production.dataviz.cnn.io/index/fearandgreed/graphdata/{start}"
CNN_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36",
    "Referer": "https://www.cnn.com/markets/fear-and-greed",
    "Origin": "https://www.cnn.com",
    "Accept": "application/json",
}
YAHOO_URL = "https://{host}/v8/finance/chart/{symbol}?range=5y&interval=1d"
YAHOO_HOSTS = ("query1.finance.yahoo.com", "query2.finance.yahoo.com")
YAHOO_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36",
    "Accept": "application/json",
}
# Component keys whose per-day history the page does not use; only the
# current score/rating/timestamp are kept, to keep the snapshot lean.
COMPONENT_KEYS = (
    "market_momentum_sp500", "market_momentum_sp125", "stock_price_strength",
    "stock_price_breadth", "put_call_options", "market_volatility_vix",
    "market_volatility_vix_50", "junk_bond_demand", "safe_haven_demand",
)
OUT = Path(__file__).resolve().parent.parent / "docs" / "data" / "fear_greed.json"


def fetch_json(url, headers, attempts=1, backoff=5):
    last_exc = None
    for i in range(attempts):
        if i:
            time.sleep(backoff * i)
        req = urllib.request.Request(url, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                if r.status != 200:
                    raise RuntimeError(f"HTTP {r.status}")
                return json.loads(r.read())
        except Exception as e:
            print(f"fetch failed {url}: {e}", file=sys.stderr)
            last_exc = e
    raise last_exc


def fetch_yahoo(symbol):
    """Yahoo chart JSON for one symbol, or None if unreachable.

    Tries query1, then query2, then query1 again with backoff between
    attempts — GitHub Actions runner IPs get HTTP 429 on query1, and the
    second host is often not throttled at the same time.
    """
    hosts = (YAHOO_HOSTS[0], YAHOO_HOSTS[1], YAHOO_HOSTS[0])
    for i, host in enumerate(hosts):
        if i:
            time.sleep(5 * i)
        try:
            return fetch_json(YAHOO_URL.format(host=host, symbol=symbol), YAHOO_HEADERS)
        except Exception:
            continue
    return None


def five_years_ago():
    today = datetime.date.today()
    try:
        return today.replace(year=today.year - 5)
    except ValueError:  # Feb 29
        return today.replace(year=today.year - 5, day=28)


def main() -> int:
    prev = {}
    if OUT.exists():
        try:
            prev = json.loads(OUT.read_text(encoding="utf-8"))
        except Exception as e:
            print(f"previous snapshot unreadable, ignoring: {e}", file=sys.stderr)
            prev = {}
    start = five_years_ago().isoformat()
    try:
        data = fetch_json(CNN_URL.format(start=start), CNN_HEADERS, attempts=3, backoff=10)
    except Exception:
        return 1
    fg = data["fear_and_greed"]
    hist = data["fear_and_greed_historical"]["data"]
    print(f"score={fg['score']:.1f} rating={fg['rating']} ts={fg['timestamp']} history={len(hist)}")
    for key in COMPONENT_KEYS:
        if isinstance(data.get(key), dict):
            data[key].pop("data", None)
    # Index closes, as [epoch ms, close] pairs (CNN history uses epoch ms).
    for name, symbol in (("spx", "%5EGSPC"), ("ixic", "%5EIXIC")):
        pts = None
        y = fetch_yahoo(symbol)
        if y is not None:
            try:
                res = y["chart"]["result"][0]
                stamps = res["timestamp"]
                closes = res["indicators"]["quote"][0]["close"]
                pts = [[t * 1000, c] for t, c in zip(stamps, closes) if c is not None]
            except Exception as e:
                print(f"{name}: unexpected Yahoo response: {e}", file=sys.stderr)
                pts = None
        if pts is None or len(pts) < 1000:
            if pts is not None:
                print(f"{name}: only {len(pts)} points", file=sys.stderr)
            old = prev.get(name)
            if isinstance(old, list) and len(old) >= 1000:
                data[name] = old
                print(f"{name}: Yahoo unavailable, reusing previous {len(old)} closes")
                continue
            print(f"{name}: no usable Yahoo data and no previous closes, refusing to write", file=sys.stderr)
            return 1
        data[name] = pts
        print(f"{name}: {len(pts)} closes, first={pts[0][1]:.1f} last={pts[-1][1]:.1f}")
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(data, separators=(",", ":")), encoding="utf-8")
    print(f"wrote {OUT} ({OUT.stat().st_size} bytes)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
