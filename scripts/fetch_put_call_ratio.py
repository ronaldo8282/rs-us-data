#!/usr/bin/env python3
"""Append the latest CBOE put/call ratios to docs/data/put_call_ratio.json.

Source: CBOE U.S. Options Daily Market Statistics page
(https://www.cboe.com/us/options/market_statistics/daily/?dt=YYYY-MM-DD),
which embeds the day's ratios and per-product call/put volumes as JSON in
the page payload. History in the JSON file was backfilled once from the
frozen CBOE CSV archive (2006-11-01..2019-10-04) plus this same daily page
(2019-10-07 onward); this script only appends missing weekdays after the
last stored date, so it is idempotent and safe to run daily.

S&P 500 closes (chart overlay) come from Yahoo's chart API, same as
scripts/fetch_fear_greed.py; if Yahoo is unreachable the ratio rows are
still written and the close is left null for the new days.

Run from the repo root:  python3 scripts/fetch_put_call_ratio.py
"""
import datetime
import json
import re
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

OUT = Path(__file__).resolve().parent.parent / "docs" / "data" / "put_call_ratio.json"
CBOE_URL = "https://www.cboe.com/us/options/market_statistics/daily/?dt={date}"
HEADERS = {
    "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36",
    "Accept": "text/html",
}
YAHOO_URL = "https://{host}/v8/finance/chart/%5EGSPC?range=1mo&interval=1d"
YAHOO_HOSTS = ("query1.finance.yahoo.com", "query2.finance.yahoo.com")

# Row layout (must match docs/index.html):
# [date, total, index, equity, etp, vix, spx, sp500_close,
#  total_call, total_put, index_call, index_put, equity_call, equity_put,
#  etp_call, etp_put, vix_call, vix_put, spx_call, spx_put]
SERIES = ("total", "index", "equity", "etp", "vix", "spx")
RATIO_MAP = {
    "TOTAL": "total", "INDEX": "index", "EXCHANGE TRADED PRODUCTS": "etp",
    "EQUITY": "equity", "CBOE VOLATILITY INDEX (VIX)": "vix",
}
VOL_MAP = {
    "SUM OF ALL PRODUCTS": "total", "INDEX OPTIONS": "index",
    "EXCHANGE TRADED PRODUCTS": "etp", "EQUITY OPTIONS": "equity",
    "CBOE VOLATILITY INDEX (VIX)": "vix",
}


def fetch_text(url, headers):
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=30) as r:
        if r.status != 200:
            raise RuntimeError(f"HTTP {r.status}")
        return r.read().decode("utf-8", "replace")


def parse_day(html):
    """Ratios + volumes from one daily-statistics page; {} if no data
    (weekend/holiday/not yet published)."""
    out = {}
    for name, val in re.findall(
            r'\\"name\\":\\"([^\\"]*PUT/CALL RATIO)\\",\\"value\\":\\"([\d.]+)\\"', html):
        key = name.replace(" PUT/CALL RATIO", "")
        k = RATIO_MAP.get(key) or ("spx" if key.startswith("SPX") else None)
        if k:
            out[k] = float(val)
    for name, call, put in re.findall(
            r'\\"([A-Z][A-Z +()]+)\\":\[\{\\"name\\":\\"VOLUME\\",'
            r'\\"call\\":(\d+),\\"put\\":(\d+)', html):
        k = VOL_MAP.get(name) or ("spx" if name.startswith("SPX") else None)
        if k:
            out[k + "_call"] = int(call)
            out[k + "_put"] = int(put)
    return out


def fetch_spx_closes():
    """{iso_date: close} for the last month, or {} if Yahoo unreachable."""
    headers = dict(HEADERS, Accept="application/json")
    for host in YAHOO_HOSTS:
        try:
            data = json.loads(fetch_text(YAHOO_URL.format(host=host), headers))
            res = data["chart"]["result"][0]
            stamps = res["timestamp"]
            closes = res["indicators"]["quote"][0]["close"]
            out = {}
            for t, c in zip(stamps, closes):
                if c is not None:
                    d = datetime.datetime.fromtimestamp(
                        t, datetime.timezone.utc).date().isoformat()
                    out[d] = round(c, 2)
            if out:
                return out
        except Exception as e:
            print(f"yahoo {host} failed: {e}", file=sys.stderr)
    return {}


def main() -> int:
    if not OUT.exists():
        print(f"{OUT} missing; run the one-off backfill first", file=sys.stderr)
        return 1
    data = json.loads(OUT.read_text(encoding="utf-8"))
    rows = data["rows"]
    have = {r[0] for r in rows}
    last = max(have) if have else "2019-10-04"
    start = datetime.date.fromisoformat(last) + datetime.timedelta(days=1)
    # CBOE publishes after the US close; asking for future dates is harmless
    # (empty payload), but cap at today in US Eastern terms (UTC-4 is close
    # enough: a not-yet-published day just returns no data).
    today = (datetime.datetime.now(datetime.timezone.utc)
             - datetime.timedelta(hours=4)).date()
    closes = fetch_spx_closes()
    added = 0
    d = start
    while d <= today:
        if d.weekday() < 5 and d.isoformat() not in have:
            try:
                html = fetch_text(CBOE_URL.format(date=d.isoformat()), HEADERS)
            except urllib.error.HTTPError as e:
                print(f"{d}: HTTP {e.code}", file=sys.stderr)
                if e.code in (403, 429):
                    break
                html = ""
            except Exception as e:
                print(f"{d}: fetch failed: {e}", file=sys.stderr)
                html = ""
            day = parse_day(html) if html else {}
            if day.get("equity") is not None and day.get("equity_call"):
                row = [d.isoformat()]
                row += [day.get(k) for k in SERIES]
                row.append(closes.get(d.isoformat()))
                for k in SERIES:
                    row += [day.get(k + "_call"), day.get(k + "_put")]
                rows.append(row)
                have.add(d.isoformat())
                added += 1
                print(f"{d}: equity={day.get('equity')} total={day.get('total')}")
            time.sleep(0.3)
        d += datetime.timedelta(days=1)
    # Backfill any missing recent closes on rows already stored.
    fixed = 0
    for r in rows:
        if r[7] is None and r[0] in closes:
            r[7] = closes[r[0]]
            fixed += 1
    rows.sort(key=lambda r: r[0])
    data["updated"] = rows[-1][0] if rows else None
    OUT.write_text(json.dumps(data, separators=(",", ":")), encoding="utf-8")
    print(f"added={added} closes_fixed={fixed} rows={len(rows)} "
          f"last={data['updated']} bytes={OUT.stat().st_size}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
