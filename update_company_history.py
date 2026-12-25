#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Refresh per-company adjusted daily price history for static GitHub Pages."""
import concurrent.futures, datetime, json, pathlib, time, urllib.request

ROOT = pathlib.Path(__file__).resolve().parent
DATA = ROOT / "data.json"
OUT = ROOT / "company_history"
START = int(datetime.datetime(2022, 6, 1, tzinfo=datetime.timezone.utc).timestamp())
END = int(time.time()) + 86400
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/131 Safari/537.36"

def fetch(ticker):
    url = (f"https://query1.finance.yahoo.com/v8/finance/chart/{ticker}"
           f"?period1={START}&period2={END}&interval=1d&events=div%2Csplits&includeAdjustedClose=true")
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=18) as response:
        payload = json.loads(response.read().decode("utf-8"))
    result = ((payload.get("chart") or {}).get("result") or [])
    if not result:
        raise RuntimeError("Yahoo Finance returned no chart result")
    obj = result[0]
    stamps = obj.get("timestamp") or []
    quote = ((obj.get("indicators") or {}).get("quote") or [{}])[0]
    adjusted = ((obj.get("indicators") or {}).get("adjclose") or [{}])[0].get("adjclose") or []
    closes, volumes = quote.get("close") or [], quote.get("volume") or []
    points = []
    for i, stamp in enumerate(stamps):
        if i >= len(closes) or closes[i] is None:
            continue
        point = {"date": datetime.datetime.fromtimestamp(stamp, datetime.timezone.utc).strftime("%Y-%m-%d"),
                 "close": round(float(closes[i]), 6)}
        if i < len(adjusted) and adjusted[i] is not None:
            point["adjclose"] = round(float(adjusted[i]), 6)
        if i < len(volumes) and volumes[i] is not None:
            point["volume"] = int(volumes[i])
        points.append(point)
    if len(points) < 5:
        raise RuntimeError(f"Only {len(points)} valid price points")
    return {"ticker": ticker, "source": "Yahoo Finance chart API · Adjusted Close",
            "updated_at": datetime.datetime.now(datetime.timezone.utc).isoformat().replace("+00:00", "Z"),
            "data_start": points[0]["date"], "data_end": points[-1]["date"],
            "note": "Adjusted close is used where the provider supplies it.", "points": points}

def main():
    OUT.mkdir(exist_ok=True)
    data = json.loads(DATA.read_text(encoding="utf-8"))
    tickers = sorted({str(h.get("ticker", "")).upper() for h in data.get("holdings", [])
                      if h.get("ticker") and str(h.get("ticker")).upper() != "CASH"})
    ok, failed = 0, []
    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
        futures = {pool.submit(fetch, ticker): ticker for ticker in tickers}
        for future in concurrent.futures.as_completed(futures):
            ticker = futures[future]
            path = OUT / f"{ticker}.json"
            try:
                payload = future.result()
                tmp = path.with_suffix(".json.tmp")
                tmp.write_text(json.dumps(payload, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
                tmp.replace(path)
                ok += 1
                print(f"[OK] {ticker}: {payload['data_end']} ({len(payload['points'])} sessions)")
            except Exception as exc:
                failed.append((ticker, str(exc)))
                print(f"[WARN] {ticker}: {exc} — previous cached file preserved")
    print(f"Company history refreshed: {ok}/{len(tickers)}")
    if failed:
        print("Unrefreshed tickers: " + ", ".join(t for t, _ in failed))
    # A failed optional company-history fetch must not invalidate the main fund data.
    return 0

if __name__ == "__main__":
    raise SystemExit(main())
