"""Theme Monitor nightly build.

Pages written to docs/:
  index.html   - theme leaderboard (your theme universe, data/tickers.csv)
  breadth.html - daily market breadth table (Stockbee-style) over the screened population
  strength.html - mega themes / themes / subthemes (data/theme_map.csv) ranked by relative strength vs the population

Run:  python build.py          (live data via yfinance)
      python build.py --demo   (synthetic prices, for testing the pages)
"""
import csv, io, json, sys, datetime as dt
from pathlib import Path
import numpy as np
import pandas as pd

ROOT = Path(__file__).parent
DATA = ROOT / "data"
BENCHMARKS = ["SPY", "QQQ", "IWM", "DIA"]

# ---- settings you can edit ----
WEIGHTS = {"r1w": 0.2, "r1m": 0.5, "r3m": 0.3}   # theme/leader score blend
SPARK_DAYS = 63
CHUNK = 150               # tickers per download batch
UNIVERSE = "russell3000"  # "russell3000" (iShares IWV holdings) or "sp1500" (Wikipedia)
IWV_URL = ("https://www.ishares.com/us/products/239714/ishares-russell-3000-etf/1467271812596.ajax"
           "?fileType=csv&fileName=IWV_holdings&dataType=fund")
BR_MIN_PRICE = 5          # breadth: a stock counts on a day if close >= this...
BR_MIN_VOL = 100_000      # ...and its 20-day average volume (shares) >= this
BR_ROWS = 60              # breadth: sessions shown
RS_MIN_PRICE = 3          # theme strength: population = stocks at/above this price...
RS_MIN_DVOL = 2e6         # ...with 50-day average dollar volume at/above this
# -------------------------------

WIKI = {
    "S&P 500": ("https://en.wikipedia.org/wiki/List_of_S%26P_500_companies", "Symbol", "Security", "GICS Sector"),
    "S&P 400": ("https://en.wikipedia.org/wiki/List_of_S%26P_400_companies", "Symbol", "Security", "GICS Sector"),
    "S&P 600": ("https://en.wikipedia.org/wiki/List_of_S%26P_600_companies", "Symbol", "Security", "GICS Sector"),
}


def load_themes():
    with open(DATA / "tickers.csv", newline="") as f:
        return [r for r in csv.DictReader(f) if r.get("ticker")]


def load_theme_map():
    """data/theme_map.csv: mega_theme, theme, subtheme, ticker, company, exposure, primary, basis."""
    p = DATA / "theme_map.csv"
    if not p.exists():
        return []
    with open(p, newline="", encoding="utf-8-sig") as f:
        return [r for r in csv.DictReader(f) if r.get("ticker")]


def yfsym(t):
    return t.strip().upper().replace(".", "-").replace("/", "-")


def load_broad(demo):
    """S&P 1500 (from Wikipedia) + optional data/extra_universe.csv. Cached for resilience."""
    cache = DATA / "universe_cache.csv"
    rows = {}
    if demo:
        for i in range(400):
            rows[f"DEMO{i:03d}"] = ("Demo Company %d" % i, "Demo")
    else:
        import requests
        ok = True
        if UNIVERSE == "russell3000":
            try:
                txt = requests.get(IWV_URL, headers={"User-Agent": "Mozilla/5.0"}, timeout=60).text
                start = next(i for i, ln in enumerate(txt.splitlines()) if ln.startswith("Ticker,"))
                df = pd.read_csv(io.StringIO("\n".join(txt.splitlines()[start:])))
                df = df[df["Asset Class"] == "Equity"]
                for _, r in df.iterrows():
                    t = str(r["Ticker"]).strip().replace(".", "-").replace(" ", "-")
                    if t and t != "nan" and t != "-":
                        rows[t] = (str(r["Name"]).title(), str(r.get("Sector", "")))
                print(f"Russell 3000 universe: {len(rows)} names")
            except Exception as e:
                print(f"Russell 3000 fetch failed ({e}); falling back to S&P 1500")
        for name, (url, sym, sec, gics) in (WIKI.items() if not rows else []):
            try:
                html = requests.get(url, headers={"User-Agent": "theme-monitor/1.0 (personal dashboard)"}, timeout=30).text
                tbl = next(t for t in pd.read_html(io.StringIO(html)) if sym in t.columns)
                for _, r in tbl.iterrows():
                    rows[str(r[sym]).replace(".", "-").strip()] = (str(r[sec]), str(r.get(gics, "")))
            except Exception as e:
                ok = False
                print(f"universe fetch failed for {name}: {e}")
        if ok and rows:
            pd.DataFrame([(k, *v) for k, v in rows.items()], columns=["ticker", "name", "sector"]).to_csv(cache, index=False)
        elif cache.exists():
            print("using cached universe")
            for _, r in pd.read_csv(cache).iterrows():
                rows.setdefault(r["ticker"], (r["name"], r["sector"]))
    extra = DATA / "extra_universe.csv"
    if extra.exists():
        for _, r in pd.read_csv(extra).iterrows():
            rows.setdefault(str(r["ticker"]).strip(), (str(r.get("name", "")), str(r.get("sector", ""))))
    return rows


def fetch(tickers, demo=False):
    if demo:
        idx = pd.bdate_range(end=pd.Timestamp.today().normalize(), periods=320)
        rng = np.random.default_rng(7)
        n = len(tickers)
        drift = rng.normal(0.0006, 0.0012, n)
        rets = rng.normal(drift, 0.022, (len(idx), n))
        c = pd.DataFrame(100 * np.exp(np.cumsum(rets, axis=0)), index=idx, columns=tickers)
        spread = np.abs(rng.normal(0.012, 0.006, c.shape))
        h, l = c * (1 + spread), c * (1 - spread)
        v = pd.DataFrame(rng.integers(3e5, 8e6, c.shape), index=idx, columns=tickers).astype(float)
        o = c.shift(1) * (1 + rng.normal(0, 0.005, c.shape))
        gap = rng.random(n) < 0.02                      # a few demo gap-ups for EP testing
        o.iloc[-1, gap] = c.iloc[-2, gap] * 1.15
        c.iloc[-1, gap] = c.iloc[-2, gap] * 1.18; h.iloc[-1, gap] = c.iloc[-1, gap] * 1.01
        v.iloc[-1, gap] = v.iloc[-1, gap] * 6
        return {"Open": o, "Close": c, "High": h, "Low": l, "Volume": v}
    import yfinance as yf
    parts = {k: [] for k in ("Open", "Close", "High", "Low", "Volume")}
    for i in range(0, len(tickers), CHUNK):
        batch = tickers[i:i + CHUNK]
        try:
            df = yf.download(batch, period="15mo", auto_adjust=False, progress=False, threads=True, group_by="column")
            for k in parts:
                x = df[k]
                if isinstance(x, pd.Series):
                    x = x.to_frame(batch[0])
                parts[k].append(x)
        except Exception as e:
            print(f"batch {i} failed: {e}")
    return {k: pd.concat(v, axis=1) for k, v in parts.items()}


def pct(a, b):
    return None if (b is None or pd.isna(a) or pd.isna(b) or b == 0) else round((a / b - 1) * 100, 2)


def theme_metrics(s, v):
    s = s.dropna()
    if len(s) < 30:
        return None
    last = s.iloc[-1]
    back = lambda n: s.iloc[-1 - n] if len(s) > n else np.nan
    prior = s[s.index.year < s.index[-1].year]
    ytd_base = prior.iloc[-1] if len(prior) else s.iloc[0]
    vv = v.reindex(s.index).dropna()
    base = vv.iloc[-21:-1].mean() if len(vv) > 21 else 0
    spark = s.iloc[-SPARK_DAYS:]
    return {
        "close": round(float(last), 2),
        "r1d": pct(last, back(1)), "r1w": pct(last, back(5)), "r1m": pct(last, back(21)),
        "r3m": pct(last, back(63)), "ytd": pct(last, ytd_base),
        "a50": bool(last > s.iloc[-50:].mean()) if len(s) >= 50 else None,
        "a200": bool(last > s.iloc[-200:].mean()) if len(s) >= 200 else None,
        "off_hi": pct(last, s.iloc[-252:].max()),
        "relvol": round(float(vv.iloc[-1] / base), 2) if base > 0 else None,
        "spark": [round(float(x / spark.iloc[0]), 4) for x in spark],
    }


def main():
    demo = "--demo" in sys.argv
    themes = load_themes()
    broad = load_broad(demo)
    theme_tk = {u["ticker"] for u in themes}
    tmap = load_theme_map()
    if demo:   # demo: map theme-map rows onto the synthetic tickers
        dk = sorted(broad)
        tmap = [{**r, "ticker": dk[i % len(dk)]} for i, r in enumerate(tmap[:1200])]
    map_tk = {yfsym(r["ticker"]) for r in tmap}
    tickers = sorted(theme_tk | set(broad) | set(BENCHMARKS) | map_tk)
    px = fetch(tickers, demo)
    close, vol = px["Close"], px["Volume"]
    as_of = close.dropna(how="all").index[-1].strftime("%Y-%m-%d")
    generated = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    pop = [t for t in tickers if t not in BENCHMARKS and t in close]

    # ---------- theme leaderboard ----------
    tm, missing = {}, []
    for t in sorted(theme_tk | set(BENCHMARKS)):
        tm[t] = theme_metrics(close[t], vol[t]) if t in close else None
        if tm[t] is None and t not in BENCHMARKS:
            missing.append(t)
    stocks = [{**u, **tm[u["ticker"]]} for u in themes if tm.get(u["ticker"])]
    bench = {b: {k: tm[b][k] for k in ("r1d", "r1w", "r1m", "r3m", "ytd", "spark")} for b in BENCHMARKS if tm.get(b)}
    regime = market_regime(px, pop, tm)
    write("template.html", "index.html", {"as_of": as_of, "generated": generated, "weights": WEIGHTS,
        "bench": bench, "stocks": stocks, "missing": sorted(missing), "demo": demo, "regime": regime})
    hist = DATA / "history"
    hist.mkdir(exist_ok=True)
    pd.DataFrame([{k: s[k] for k in ("theme", "ticker", "close", "r1d", "r1w", "r1m", "r3m", "ytd")} for s in stocks]) \
        .to_csv(hist / f"{as_of}_themes.csv", index=False)

    # ---------- breadth + theme strength ----------
    write("template_breadth.html", "breadth.html", {"as_of": as_of, "generated": generated, "demo": demo,
        **breadth_table(px, pop, tmap, broad)})
    write("template_strength.html", "strength.html", {"as_of": as_of, "generated": generated, "demo": demo,
        **strength_payload(px, pop, tmap)})
    (ROOT / "docs" / ".nojekyll").write_text("")
    print(f"as_of {as_of}: themes {len(stocks)} rows ({len(missing)} missing {missing}); population {len(pop)}")


def breadth_table(px, cols, tmap=(), broad=None):
    """Daily breadth counts over the population (Stockbee market-monitor style), plus the stocks behind
    each count so the page can drill into them by theme."""
    c, h, l, v = (px[k][cols] for k in ("Close", "High", "Low", "Volume"))
    elig = (c >= BR_MIN_PRICE) & (v.rolling(20, min_periods=10).mean() >= BR_MIN_VOL)
    cnt = lambda m: (m & elig).sum(axis=1)
    chg = c / c.shift(1) - 1
    up4, dn4 = cnt(chg >= 0.04), cnt(chg <= -0.04)
    ratio = lambda n: up4.rolling(n).sum() / dn4.rolling(n).sum().replace(0, np.nan)
    ret = lambda n: c / c.shift(n) - 1
    q, mo, d34 = ret(63), ret(21), ret(34)
    s50, s200 = c.rolling(50).mean(), c.rolling(200).mean()
    pc = c.shift(1)
    tr = np.maximum(h - l, np.maximum((h - pc).abs(), (l - pc).abs()))
    atr = tr.rolling(14).mean()
    ext = (c - s50) / atr
    hi = c > pc.rolling(251, min_periods=200).max()
    lo = c < pc.rolling(251, min_periods=200).min()
    share = lambda m, base: (m & elig).sum(axis=1) / (base & elig).sum(axis=1).replace(0, np.nan) * 100
    df = pd.DataFrame({
        "up4": up4, "dn4": dn4, "r5": ratio(5), "r10": ratio(10),
        "uq": cnt(q >= 0.25), "dq": cnt(q <= -0.25), "um": cnt(mo >= 0.25), "dm": cnt(mo <= -0.25),
        "um50": cnt(mo >= 0.50), "dm50": cnt(mo <= -0.50), "u34": cnt(d34 >= 0.13), "d34": cnt(d34 <= -0.13),
        "atr10": cnt(ext >= 10), "a50": share(c > s50, s50.notna()), "a200": share(c > s200, s200.notna()),
        "nh": cnt(hi), "nl": cnt(lo), "adv": cnt(chg > 0), "dec": cnt(chg < 0), "n": elig.sum(axis=1),
    }).iloc[-BR_ROWS:][::-1]
    rows = []
    for d, r in df.iterrows():
        row = {"d": d.strftime("%Y-%m-%d")}
        for k, x in r.items():
            row[k] = None if pd.isna(x) else (round(float(x), 2) if k in ("r5", "r10", "a50", "a200") else int(x))
        rows.append(row)

    # drill-down: for each count cell, the stocks in it and the value that qualified them
    drill = {"up4": (chg >= 0.04, chg * 100), "dn4": (chg <= -0.04, chg * 100),
             "uq": (q >= 0.25, q * 100), "dq": (q <= -0.25, q * 100), "um": (mo >= 0.25, mo * 100), "dm": (mo <= -0.25, mo * 100),
             "um50": (mo >= 0.50, mo * 100), "dm50": (mo <= -0.50, mo * 100), "u34": (d34 >= 0.13, d34 * 100), "d34": (d34 <= -0.13, d34 * 100),
             "atr10": (ext >= 10, ext), "nh": (hi, chg * 100), "nl": (lo, chg * 100)}
    dates = df.index
    E = elig.loc[dates].to_numpy()
    sym = np.array(cols)
    used, cells = {}, {}
    for k, (m, val) in drill.items():
        M = m.loc[dates].to_numpy() & E
        V = val.loc[dates].to_numpy()
        out = []
        for i in range(len(dates)):
            j = np.flatnonzero(M[i])
            j = j[np.argsort(-np.abs(np.nan_to_num(V[i, j])))]
            flat = []
            for jj in j:
                t = sym[jj]
                if t not in used:
                    used[t] = len(used)
                flat += [used[t], round(float(V[i, jj]), 1)]
            out.append(flat)
        cells[k] = out
    prim, anyrow = {}, {}
    for r in tmap:
        t = yfsym(r["ticker"])
        anyrow.setdefault(t, r)
        if r.get("primary") == "Y":
            prim.setdefault(t, r)
    tick = []
    for t in sorted(used, key=used.get):
        r = prim.get(t) or anyrow.get(t)
        name = (r or {}).get("company") or ((broad or {}).get(t, ("", ""))[0])
        tick.append([t, name] + ([r["mega_theme"], r["theme"], r["subtheme"]] if r else ["Unclassified"] * 3))
    return {"rows": rows, "min_price": BR_MIN_PRICE, "min_vol": BR_MIN_VOL, "tick": tick, "cells": cells}


def strength_payload(px, cols, tmap):
    """Per-stock returns and percentile ranks vs the whole population; grouping is done in the page."""
    c, v = px["Close"][cols], px["Volume"][cols]
    last = c.ffill().iloc[-1]
    dvol = (c * v).iloc[-50:].mean()
    popm = (last >= RS_MIN_PRICE) & (dvol >= RS_MIN_DVOL) & c.iloc[-1].notna()
    P = [t for t in cols if popm.get(t, False)]
    cp = c[P]
    prior = cp[cp.index.year < cp.index[-1].year]
    ytd_base = prior.iloc[-1] if len(prior) else cp.iloc[0]
    rets = {"r1d": cp.iloc[-1] / cp.iloc[-2] - 1, "r1w": cp.iloc[-1] / cp.iloc[-6] - 1,
            "r1m": cp.iloc[-1] / cp.iloc[-22] - 1, "r3m": cp.iloc[-1] / cp.iloc[-64] - 1,
            "r6m": cp.iloc[-1] / cp.iloc[-127] - 1, "ytd": cp.iloc[-1] / ytd_base - 1}
    prev3m = cp.iloc[-6] / cp.iloc[-69] - 1                      # 3M return as of 5 sessions ago
    pr = lambda s: (s.rank(pct=True) * 98 + 1).round()
    pct = {k: pr(x.dropna()) for k, x in rets.items()}
    pct3_prev = pr(prev3m.dropna())
    s50 = cp.iloc[-50:].mean()
    a50 = cp.iloc[-1] > s50
    pop = {k: round(float(x.median() * 100), 2) for k, x in rets.items()}
    pop["a50"] = round(float(a50.mean() * 100), 1)
    pop["n"] = len(P)
    stocks, byt = [], {}
    for r in tmap:
        byt.setdefault(yfsym(r["ticker"]), []).append(r)
    inpop = set(P)
    for t, rs in byt.items():
        if t not in inpop:
            continue
        g = lambda s: None if pd.isna(s.get(t, np.nan)) else round(float(s[t]) * 100, 2)
        gp = lambda s: None if pd.isna(s.get(t, np.nan)) else int(s[t])
        stocks.append({
            "t": rs[0]["ticker"], "n": rs[0]["company"],
            "m": [[r["mega_theme"], r["theme"], r["subtheme"], r["exposure"], r.get("primary") == "Y", r.get("basis", "")] for r in rs],
            "r": {k: g(x) for k, x in rets.items()}, "p": {k: gp(x) for k, x in pct.items()},
            "pp": gp(pct3_prev), "a50": bool(a50[t]), "px": round(float(last[t]), 2)})
    return {"pop": pop, "stocks": stocks, "min_price": RS_MIN_PRICE, "min_dvol": RS_MIN_DVOL / 1e6}


def market_regime(px, cols, tm):
    c, h, l = px["Close"], px["High"], px["Low"]
    out = {}
    for b in BENCHMARKS:
        s = c[b].dropna()
        out[b] = {"close": round(float(s.iloc[-1]), 2), "a50": bool(s.iloc[-1] > s.iloc[-50:].mean()),
                  "a200": bool(s.iloc[-1] > s.iloc[-200:].mean())}
    u = c[cols].iloc[-260:]
    ma50, ma200 = u.rolling(50).mean(), u.rolling(200).mean()
    b50 = ((u > ma50).sum(axis=1) / ma50.notna().sum(axis=1)).iloc[-60:] * 100
    b200 = float(((u > ma200).sum(axis=1) / ma200.notna().sum(axis=1)).iloc[-1] * 100)
    cc = c[cols]
    # daily new 52-week closing highs / lows (today's close vs the prior 251 closes), last 60 sessions
    prior = cc.shift(1)
    nh_s = (cc > prior.rolling(251, min_periods=200).max()).sum(axis=1).iloc[-60:]
    nl_s = (cc < prior.rolling(251, min_periods=200).min()).sum(axis=1).iloc[-60:]
    nh, nl = int(nh_s.iloc[-1]), int(nl_s.iloc[-1])
    spy, qqq, br = out["SPY"], out["QQQ"], float(b50.iloc[-1])
    idx_up = spy["a50"] and qqq["a50"]
    if idx_up and spy["a200"] and qqq["a200"] and br >= 50:
        label, tone, note = "Uptrend", "up", "Healthy tape. Breakouts have the best odds; normal position sizing."
    elif not spy["a200"] or (not spy["a50"] and br < 30):
        label, tone, note = "Correction", "down", "Defensive. Most breakouts fail here; cash and tight watchlists."
    elif idx_up and br < 50:
        label, tone, note = "Narrow / under pressure", "mid", ("Indexes are holding up but most stocks are not. "
                                                              "Stick to the leaders, size down, take profits faster.")
    else:
        label, tone, note = "Under pressure", "mid", "Mixed tape. Be selective, size down, take profits faster."
    return {"label": label, "tone": tone, "note": note, "spy": spy, "qqq": qqq,
            "b50": round(br, 1), "b50_5d": round(float(b50.iloc[-6]), 1), "b200": round(b200, 1),
            "nh": nh, "nl": nl, "nh_series": [int(x) for x in nh_s], "nl_series": [int(x) for x in nl_s],
            "nh10": round(float(nh_s.iloc[-10:].mean()), 1), "nl10": round(float(nl_s.iloc[-10:].mean()), 1),
            "b50_series": [round(float(x), 1) for x in b50], "n": len(cols),
            "idx": {b: {k: tm[b][k] for k in ("r1d", "r1w", "r1m", "r3m", "ytd")} for b in BENCHMARKS if tm.get(b)}}


def write(tpl, out, payload):
    html = (ROOT / tpl).read_text().replace("/*__DATA__*/null", json.dumps(payload, separators=(",", ":")))
    (ROOT / "docs" / out).write_text(html)


if __name__ == "__main__":
    main()
