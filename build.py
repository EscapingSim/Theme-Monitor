"""Theme Monitor nightly build.

Pages written to docs/:
  index.html   - theme leaderboard. Every page uses one stock universe: data/theme_map.csv.
                 Thin themes are listed separately and are not ranked.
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
# Rotation page: SPDR sector ETFs, measured against SPY.
SECTOR_ETFS = {"XLK": "Technology", "XLC": "Communication Services", "XLY": "Consumer Discretionary",
               "XLP": "Consumer Staples", "XLE": "Energy", "XLF": "Financials", "XLV": "Health Care",
               "XLI": "Industrials", "XLB": "Materials", "XLRE": "Real Estate", "XLU": "Utilities"}
RRG_RATIO = 50     # rotation: RS-Ratio = RS vs its own N-day average (trend of relative strength)
RRG_MOM = 10       # rotation: RS-Momentum = RS-Ratio vs N days ago (is relative strength rising?)
RRG_TAIL = 12      # rotation: weekly points kept for the tails
FLOW_SHORT, FLOW_LONG = 5, 50   # rotation: recent vs normal window for dollar-volume share

# ---- settings you can edit ----
WEIGHTS = {"r1w": 0.2, "r1m": 0.5, "r3m": 0.3}   # theme/leader score blend
RANK_SESSIONS = (1, 5, 20)   # rank-change columns, counted in saved sessions
ROTATION_SESSIONS = 5        # IN/OUT lookback; must be one of RANK_SESSIONS
ROTATION_MIN_PLACES = 5      # IN/OUT when rank moves by at least this many places
MIN_LIQUID = 6               # main leaderboard needs at least this many liquid members
RS_MIN_PRICE = 3             # liquid member, and the theme-strength population: price
RS_MIN_DVOL = 2e6            # ...and 50-day average dollar volume
SPARK_DAYS = 63
CHUNK = 150               # tickers per download batch
UNIVERSE = "russell3000"  # "russell3000" (iShares IWV holdings) or "sp1500" (Wikipedia)
IWV_URL = ("https://www.ishares.com/us/products/239714/ishares-russell-3000-etf/1467271812596.ajax"
           "?fileType=csv&fileName=IWV_holdings&dataType=fund")
BR_MIN_PRICE = 5          # breadth: a stock counts on a day if close >= this...
BR_MIN_VOL = 100_000      # ...and its 20-day average volume (shares) >= this
BR_ROWS = 60              # breadth: sessions shown
BR_THRUST_R5 = 2.0        # breadth thrust when the 5-day (up 4% / down 4%) ratio is at least this
NEAR_HIGH_PCT = 5.0       # leadership: within this many percent of the 252-session high
# -------------------------------

# History files stay on this column set so older snapshots keep loading.
# Rank change reads the return columns; it does not add or rewrite them.
SNAPSHOT_RETURN_KEYS = ("r1d", "r1w", "r1m", "r3m", "ytd")
# Strength rank-change uses the same bar counts as the returns on that page.
STRENGTH_H_KEYS = ("r1d", "r1w", "r1m", "r3m", "r6m", "ytd")
STRENGTH_H_BARS = {"r1d": 1, "r1w": 5, "r1m": 21, "r3m": 63, "r6m": 126}

WIKI = {
    "S&P 500": ("https://en.wikipedia.org/wiki/List_of_S%26P_500_companies", "Symbol", "Security", "GICS Sector"),
    "S&P 400": ("https://en.wikipedia.org/wiki/List_of_S%26P_400_companies", "Symbol", "Security", "GICS Sector"),
    "S&P 600": ("https://en.wikipedia.org/wiki/List_of_S%26P_600_companies", "Symbol", "Security", "GICS Sector"),
}


def load_themes(tmap):
    """Themes-page rows from the same theme map the other pages use: one row per (theme, ticker),
    preferring the row with the strongest exposure when a ticker sits in several of a theme's sub-themes."""
    order = {"Pure-play": 0, "Major segment": 1, "Diversified": 2}
    rows = sorted(tmap, key=lambda r: order.get(r.get("exposure", ""), 3))
    seen, out = set(), []
    for r in rows:
        t = yfsym(r["ticker"])
        if (r["theme"], t) in seen:
            continue
        seen.add((r["theme"], t))
        out.append({"theme": r["theme"], "subtheme": r["subtheme"], "ticker": t, "company": r["company"],
                    "exposure": r.get("exposure", ""), "mega_theme": r.get("mega_theme", "")})
    return out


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
    out = {k: pd.concat(v, axis=1) if v else pd.DataFrame() for k, v in parts.items()}
    return {k: x.loc[:, ~x.columns.duplicated()] for k, x in out.items()}


def _session_bars(tickers, target):
    """Build one daily OHLCV bar per ticker for `target` (an ET date) from Yahoo's hourly
    regular-session bars, which are available right after the close even when Yahoo's
    daily candle for that day is not."""
    import yfinance as yf
    rows = {k: {} for k in ("Open", "High", "Low", "Close", "Volume")}
    for i in range(0, len(tickers), CHUNK):
        batch = tickers[i:i + CHUNK]
        try:
            df = yf.download(batch, period="5d", interval="60m", prepost=False, auto_adjust=False,
                             progress=False, threads=True, group_by="column")
        except Exception as e:
            print(f"intraday batch {i} failed: {e}")
            continue
        if df is None or df.empty:
            continue
        idx = df.index.tz_convert("America/New_York") if df.index.tz is not None else df.index.tz_localize("UTC").tz_convert("America/New_York")
        day = df.loc[idx.date == target]
        if day.empty:
            continue
        get = lambda k: day[k].to_frame(batch[0]) if isinstance(day[k], pd.Series) else day[k]
        o, h, l, c, v = (get(k) for k in ("Open", "High", "Low", "Close", "Volume"))
        for t in c.columns:
            cc = c[t].dropna()
            if cc.empty:
                continue
            rows["Open"][t] = o[t].dropna().iloc[0] if o[t].notna().any() else cc.iloc[0]
            rows["High"][t] = h[t].max()
            rows["Low"][t] = l[t].min()
            rows["Close"][t] = cc.iloc[-1]
            rows["Volume"][t] = v[t].sum()
    return rows


def fetch_robust(tickers, demo=False):
    """Download daily prices. If Yahoo's daily candle for the latest completed session is
    missing for most tickers (common in the evening), build that session from hourly bars
    instead. Any session still covered by under half the usual tickers is dropped, so the
    pages fall back to the last complete day rather than showing a handful of stocks."""
    px = fetch(tickers, demo)
    if demo:
        return px
    now = pd.Timestamp.now(tz="America/New_York")
    target = now.date()
    if now.weekday() >= 5 or now.hour < 16:      # before today's close: latest session is the prior weekday
        target = (now - pd.offsets.BDay(1)).date()
    tgt = pd.Timestamp(target)
    c = px["Close"]
    have = int(c.loc[tgt].notna().sum()) if tgt in c.index else 0
    full = int(c.notna().sum(axis=1).max())
    print(f"daily bars for {target}: {have}/{len(tickers)} (best day {full})")
    if have < 0.9 * full:
        lacking = [t for t in tickers if t not in c.columns or tgt not in c.index or pd.isna(c.at[tgt, t])]
        rows = _session_bars(lacking, target)
        print(f"built {target} from hourly bars for {len(rows['Close'])}/{len(lacking)} tickers")
        if rows["Close"]:
            for k in px:
                patch = pd.DataFrame([rows[k]], index=[tgt])
                px[k] = px[k].combine_first(patch) if len(px[k].columns) else patch
                px[k] = px[k].sort_index()
    c = px["Close"]
    cov = c.notna().sum(axis=1)
    good = cov >= 0.5 * cov.max()
    last_good = good[good].index[-1]
    if last_good != c.index[-1]:
        print(f"dropping sparse trailing sessions after {last_good.date()}: {dict(cov[cov.index > last_good])}")
    return {k: x.loc[:last_good] for k, x in px.items()}


def pct(a, b):
    return None if (b is None or pd.isna(a) or pd.isna(b) or b == 0) else round((a / b - 1) * 100, 2)


def _num(x):
    if x is None:
        return None
    s = str(x).strip()
    if not s:
        return None
    try:
        v = float(s)
    except ValueError:
        return None
    if v != v:  # NaN
        return None
    return v


def member_liquid(close, volume):
    """Same screen as the theme-strength population: last close and 50-day average dollar volume."""
    if close is None or len(close) == 0 or pd.isna(close.iloc[-1]):
        return False
    vol = volume.reindex(close.index) if volume is not None else None
    if vol is None:
        return False
    dvol = (close * vol).iloc[-50:].mean()
    if pd.isna(dvol):
        return False
    return bool(float(close.iloc[-1]) >= RS_MIN_PRICE and float(dvol) >= RS_MIN_DVOL)


def theme_metrics(s, v):
    liq = member_liquid(s, v)
    s = s.dropna()
    if len(s) < 30:
        return None
    last = s.iloc[-1]
    back = lambda n: s.iloc[-1 - n] if len(s) > n else np.nan
    prior = s[s.index.year < s.index[-1].year]
    ytd_base = prior.iloc[-1] if len(prior) else s.iloc[0]
    vv = v.reindex(s.index).dropna()
    base = vv.iloc[-21:-1].mean() if len(vv) > 21 else 0
    prior_v = vv.iloc[:-1]
    base50 = prior_v.iloc[-50:].mean() if len(prior_v) >= 10 else 0
    spark = s.iloc[-SPARK_DAYS:]
    return {
        "close": round(float(last), 2),
        "r1d": pct(last, back(1)), "r1w": pct(last, back(5)), "r1m": pct(last, back(21)),
        "r3m": pct(last, back(63)), "ytd": pct(last, ytd_base),
        "a50": bool(last > s.iloc[-50:].mean()) if len(s) >= 50 else None,
        "a200": bool(last > s.iloc[-200:].mean()) if len(s) >= 200 else None,
        "off_hi": pct(last, s.iloc[-252:].max()),
        "relvol": round(float(vv.iloc[-1] / base), 2) if base > 0 else None,
        # Today's volume vs the prior 50 sessions (today is not in the average).
        "rv50": round(float(vv.iloc[-1] / base50), 2) if base50 and base50 > 0 else None,
        # Every other session, newest kept, 3 decimals: keeps the page light with ~5,000 stocks.
        "spark": [round(float(x / spark.iloc[0]), 3) for x in spark.iloc[::-1].iloc[::2].iloc[::-1]],
        "liq": liq,
    }


def load_theme_history(as_of, membership):
    """Theme mean returns from data/history/*_themes.csv, by exposure filter.

    Sessions are the saved files in date order, strictly before ``as_of``, so a
    rerun does not count today as a previous session and a missing day is simply
    not in the list. The snapshot column set is unchanged. Returns None when
    there is nothing to compare.
    """
    folder = DATA / "history"
    if not folder.is_dir():
        return None
    paths = []
    for p in sorted(folder.glob("*_themes.csv")):
        day = p.name[:10]
        if len(day) == 10 and day[4] == "-" and day[7] == "-" and day < as_of:
            paths.append((day, p))
    if not paths:
        return None
    current = {r["theme"] for r in membership}
    pair = {(r["theme"], r["ticker"]): (r.get("exposure") or "") for r in membership}
    by_ticker = {}
    for (theme, ticker), exp in pair.items():
        by_ticker.setdefault(ticker, set()).add(exp)

    def exposure_for(theme, ticker):
        if (theme, ticker) in pair:
            return pair[(theme, ticker)]
        opts = by_ticker.get(ticker)
        if opts and len(opts) == 1:
            return next(iter(opts))
        return ""

    modes = ("pure", "core", "all")
    seen = {m: set() for m in modes}
    per_day, dates = [], []
    for day, path in paths:
        try:
            with open(path, newline="", encoding="utf-8-sig") as f:
                raw_rows = list(csv.DictReader(f))
        except Exception as e:
            print(f"history skip {path.name}: {e}")
            continue
        bags = {m: {} for m in modes}
        for row in raw_rows:
            theme = (row.get("theme") or "").strip()
            ticker = (row.get("ticker") or "").strip()
            if not theme or not ticker or theme not in current:
                continue
            vals = [_num(row.get(k)) for k in SNAPSHOT_RETURN_KEYS]
            exp = exposure_for(theme, ticker)
            bags["all"].setdefault(theme, {})[ticker] = vals
            if exp == "Pure-play":
                bags["pure"].setdefault(theme, {})[ticker] = vals
                bags["core"].setdefault(theme, {})[ticker] = vals
            elif exp == "Major segment":
                bags["core"].setdefault(theme, {})[ticker] = vals
        day_out = {}
        for mode in modes:
            day_out[mode] = {}
            for theme, ticks in bags[mode].items():
                seen[mode].add(theme)
                cols = list(zip(*(ticks[t] for t in ticks)))
                means = []
                for col in cols:
                    xs = [v for v in col if v is not None]
                    means.append(round(sum(xs) / len(xs), 6) if xs else None)
                day_out[mode][theme] = means
        per_day.append(day_out)
        dates.append(day)
    if not dates:
        return None
    hist = {"dates": dates, "keys": list(SNAPSHOT_RETURN_KEYS)}
    for mode in modes:
        hist[mode] = {theme: [per_day[i][mode].get(theme) for i in range(len(dates))] for theme in seen[mode]}
    return hist


def demo_theme_history(close, membership):
    """Rank-change history from the synthetic price path.

    Saved snapshots are real sessions and do not match demo prices, so --demo
    builds the same payload shape from the generated closes. The last bar is
    today and is not included.
    """
    if close is None or len(close) < 80:
        return None
    if not isinstance(close.index, pd.DatetimeIndex):
        close = close.copy()
        close.index = pd.to_datetime(close.index)
    idx = close.index
    years = np.asarray(idx.year)
    ytd_i = np.zeros(len(idx), dtype=int)
    prev = -1
    for i in range(len(idx)):
        if i and years[i] != years[i - 1]:
            prev = i - 1
        ytd_i[i] = prev if prev >= 0 else 0
    end = len(idx) - 1
    first = max(63, end - 45)
    if first >= end:
        return None
    members = [r for r in membership if r.get("ticker") in close.columns and r.get("theme")]
    series = {}
    for r in members:
        t = r["ticker"]
        if t not in series:
            series[t] = close[t].to_numpy(dtype=float)
    bars = (1, 5, 21, 63)
    dates, per_day = [], []
    modes = ("pure", "core", "all")
    seen = {m: set() for m in modes}

    def one(arr, i, n):
        j = i - n
        if j < 0:
            return None
        a, b = arr[i], arr[j]
        if a != a or b != b or b == 0:
            return None
        return round(float(a / b - 1) * 100, 2)

    for i in range(first, end):
        bags = {m: {} for m in modes}
        for r in members:
            arr = series[r["ticker"]]
            vals = [one(arr, i, n) for n in bars]
            yb, a = arr[ytd_i[i]], arr[i]
            vals.append(None if (a != a or yb != yb or yb == 0) else round(float(a / yb - 1) * 100, 2))
            exp = r.get("exposure") or ""
            theme, ticker = r["theme"], r["ticker"]
            bags["all"].setdefault(theme, {})[ticker] = vals
            if exp == "Pure-play":
                bags["pure"].setdefault(theme, {})[ticker] = vals
                bags["core"].setdefault(theme, {})[ticker] = vals
            elif exp == "Major segment":
                bags["core"].setdefault(theme, {})[ticker] = vals
        day_out = {}
        for mode in modes:
            day_out[mode] = {}
            for theme, ticks in bags[mode].items():
                seen[mode].add(theme)
                cols = list(zip(*(ticks[t] for t in ticks)))
                means = []
                for col in cols:
                    xs = [v for v in col if v is not None]
                    means.append(round(sum(xs) / len(xs), 6) if xs else None)
                day_out[mode][theme] = means
        per_day.append(day_out)
        dates.append(pd.Timestamp(idx[i]).strftime("%Y-%m-%d"))
    if not dates:
        return None
    hist = {"dates": dates, "keys": list(SNAPSHOT_RETURN_KEYS)}
    for mode in modes:
        hist[mode] = {theme: [per_day[k][mode].get(theme) for k in range(len(dates))] for theme in seen[mode]}
    return hist


def history_returns(cp, lags):
    """Per-ticker returns as of each lag, for the strength page's rank change.

    ``lags`` are sessions before the last row. Keys follow STRENGTH_H_KEYS.
    A missing window (not enough bars, or a null price) is None.
    """
    out = {t: [] for t in cp.columns}
    n = len(cp)
    if n == 0:
        return out
    if not isinstance(cp.index, pd.DatetimeIndex):
        cp = cp.copy()
        cp.index = pd.to_datetime(cp.index)
    for lag in lags:
        if lag >= n:
            for t in out:
                out[t].append([None] * len(STRENGTH_H_KEYS))
            continue
        end = cp.iloc[-1 - lag]
        asof = cp.index[-1 - lag]
        prior = cp[cp.index.year < asof.year]
        ytd_base = prior.iloc[-1] if len(prior) else cp.iloc[0]
        cols = {}
        for key in STRENGTH_H_KEYS:
            if key == "ytd":
                r = (end / ytd_base - 1.0) * 100.0
            else:
                bars = STRENGTH_H_BARS[key]
                if lag + bars >= n:
                    r = pd.Series(np.nan, index=cp.columns)
                else:
                    r = (end / cp.iloc[-1 - lag - bars] - 1.0) * 100.0
            cols[key] = r.replace([np.inf, -np.inf], np.nan)
        for t in cp.columns:
            vals = []
            for key in STRENGTH_H_KEYS:
                x = cols[key][t]
                vals.append(None if pd.isna(x) else round(float(x), 2))
            out[t].append(vals)
    return out


def main():
    if ROTATION_SESSIONS not in RANK_SESSIONS:
        raise SystemExit("ROTATION_SESSIONS must be one of RANK_SESSIONS")
    demo = "--demo" in sys.argv
    # One universe for every page: the tickers in data/theme_map.csv (plus index benchmarks).
    broad = load_broad(demo) if demo else {}
    tmap = load_theme_map()
    if demo:   # demo: map theme-map rows onto the synthetic tickers
        dk = sorted(broad)
        tmap = [{**r, "ticker": dk[i % len(dk)]} for i, r in enumerate(tmap[:1200])]
    themes = load_themes(tmap)
    theme_tk = {u["ticker"] for u in themes}
    map_tk = {yfsym(r["ticker"]) for r in tmap}
    tickers = sorted(theme_tk | set(BENCHMARKS) | map_tk | set(SECTOR_ETFS))
    px = fetch_robust(tickers, demo)
    close, vol = px["Close"], px["Volume"]
    as_of = close.dropna(how="all").index[-1].strftime("%Y-%m-%d")
    generated = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    pop = [t for t in tickers if t not in BENCHMARKS and t not in SECTOR_ETFS and t in close]

    # ---------- theme leaderboard ----------
    tm, missing = {}, []
    for t in sorted(theme_tk | set(BENCHMARKS)):
        tm[t] = theme_metrics(close[t], vol[t]) if t in close else None
        if tm[t] is None and t not in BENCHMARKS:
            missing.append(t)
    stocks = [{**u, **tm[u["ticker"]]} for u in themes if tm.get(u["ticker"])]
    bench = {b: {k: tm[b][k] for k in ("r1d", "r1w", "r1m", "r3m", "ytd", "spark")} for b in BENCHMARKS if tm.get(b)}
    regime = market_regime(px, pop, tm)
    # Saved snapshots are real sessions. Demo prices are a different path, so
    # --demo rebuilds the same history shape from the synthetic closes.
    theme_hist = demo_theme_history(close, themes) if demo else load_theme_history(as_of, themes)
    if theme_hist:
        print(f"rank history: {len(theme_hist['dates'])} prior sessions, latest {theme_hist['dates'][-1]}")
    write("template.html", "index.html", {"as_of": as_of, "generated": generated, "weights": WEIGHTS,
        "bench": bench, "stocks": stocks, "missing": sorted(missing), "demo": demo, "regime": regime,
        "hist": theme_hist, "min_liquid": MIN_LIQUID, "rotation_min": ROTATION_MIN_PLACES,
        "rotation_sessions": ROTATION_SESSIONS, "rank_sessions": list(RANK_SESSIONS),
        "liq_price": RS_MIN_PRICE, "liq_dvol": RS_MIN_DVOL, "near_high": NEAR_HIGH_PCT})
    hist = DATA / "history"
    hist.mkdir(exist_ok=True)
    # Same columns as every older snapshot. Rank change and liquidity are not stored here.
    snap_cols = ("theme", "ticker", "close") + SNAPSHOT_RETURN_KEYS
    pd.DataFrame([{k: s[k] for k in snap_cols} for s in stocks]).to_csv(hist / f"{as_of}_themes.csv", index=False)

    # ---------- breadth + theme strength ----------
    breadth = breadth_table(px, pop, tmap, broad)
    _check_breadth(regime, breadth)
    write("template_breadth.html", "breadth.html", {"as_of": as_of, "generated": generated, "demo": demo,
        **breadth})
    write("template_strength.html", "strength.html", {"as_of": as_of, "generated": generated, "demo": demo,
        **strength_payload(px, pop, tmap)})
    write("template_rotation.html", "rotation.html", {"as_of": as_of, "generated": generated, "demo": demo,
        **rotation_payload(px, pop, tmap)})
    write("template_rsqqq.html", "rsqqq.html", {"as_of": as_of, "generated": generated, "demo": demo,
        **rsqqq_payload(px, pop, tmap)})
    (ROOT / "docs" / ".nojekyll").write_text("")
    print(f"as_of {as_of}: themes {len(stocks)} rows ({len(missing)} missing {missing}); population {len(pop)}")


def _rrg(idx, bench):
    """JdK-style relative rotation: RS-Ratio (relative strength vs its own trend) and
    RS-Momentum (rate of change of RS-Ratio), both centred on 100."""
    rs = idx / bench
    ratio = 100 * rs / rs.rolling(RRG_RATIO, min_periods=RRG_RATIO // 2).mean()
    mom = 100 * ratio / ratio.shift(RRG_MOM)
    return ratio, mom


def _tail(ratio, mom):
    """Weekly points (every 5 sessions, newest last) for the last RRG_TAIL weeks."""
    r, m = ratio.iloc[::-1].iloc[::5].iloc[::-1], mom.iloc[::-1].iloc[::5].iloc[::-1]
    pts = [[round(float(a), 2), round(float(b), 2)] for a, b in zip(r.iloc[-RRG_TAIL:], m.iloc[-RRG_TAIL:])
           if pd.notna(a) and pd.notna(b)]
    return pts


def rotation_payload(px, cols, tmap):
    """Where the money is rotating: a relative rotation graph plus dollar-volume share, for sector ETFs,
    mega themes and themes. Theme groups are equal-weighted from liquid members (same screen as the other
    pages) and measured against the equal-weighted liquid population, so groups compare with each other."""
    c, v = px["Close"], px["Volume"]
    cp, vp = c[cols], v[cols]
    dv = (cp * vp)
    last = cp.ffill().iloc[-1]
    liq = (last >= RS_MIN_PRICE) & (dv.iloc[-50:].mean() >= RS_MIN_DVOL)
    L = [t for t in cols if liq.get(t, False)]
    ret = cp[L].pct_change(fill_method=None).clip(-0.5, 1.0)
    pop_idx = (1 + ret.mean(axis=1).fillna(0)).cumprod()
    pop_dv = dv[L].sum(axis=1)
    pop_ret = {k: float(pop_idx.iloc[-1] / pop_idx.iloc[-1 - n] - 1) * 100 for k, n in (("r1w", 5), ("r1m", 21))}

    def flow(gdv, gret, total):
        share = gdv / total.replace(0, np.nan)
        now = share.iloc[-FLOW_SHORT:].mean()
        norm = share.iloc[-FLOW_LONG - FLOW_SHORT:-FLOW_SHORT].mean()
        upv = gdv.iloc[-FLOW_SHORT:][gret.iloc[-FLOW_SHORT:] > 0].sum()
        tot = gdv.iloc[-FLOW_SHORT:].sum()
        return {"share": round(float(now) * 100, 2) if pd.notna(now) else None,
                "flow": round(float(now / norm), 2) if pd.notna(now) and norm and norm > 0 else None,
                "upv": round(float(upv / tot) * 100, 1) if tot > 0 else None,
                "dv5": round(float(gdv.iloc[-FLOW_SHORT:].mean()) / 1e6, 1)}

    def group(name, parent, members):
        m = [t for t in members if t in ret.columns]
        if len(m) < MIN_LIQUID:
            return None
        gret = ret[m].mean(axis=1).fillna(0)
        idx = (1 + gret).cumprod()
        ratio, mom = _rrg(idx, pop_idx)
        tail = _tail(ratio, mom)
        if len(tail) < 2:
            return None
        g = {"name": name, "parent": parent, "n": len(m), "tail": tail,
             "r1w": round((float(idx.iloc[-1] / idx.iloc[-6] - 1) * 100) - pop_ret["r1w"], 2),
             "r1m": round((float(idx.iloc[-1] / idx.iloc[-22] - 1) * 100) - pop_ret["r1m"], 2)}
        g.update(flow(dv[m].sum(axis=1), gret, pop_dv))
        return g

    out = {"mega": [], "theme": []}
    by_mega, by_theme, parent = {}, {}, {}
    for r in tmap:
        t = yfsym(r["ticker"])
        by_mega.setdefault(r["mega_theme"], set()).add(t)
        by_theme.setdefault(r["theme"], set()).add(t)
        parent[r["theme"]] = r["mega_theme"]
    for k, d in (("mega", by_mega), ("theme", by_theme)):
        for name, mem in d.items():
            g = group(name, "" if k == "mega" else parent[name], mem)
            if g:
                out[k].append(g)
    # sector ETFs vs SPY; dollar-volume share among the eleven ETFs
    etf = [e for e in SECTOR_ETFS if e in c.columns and c[e].notna().sum() > 60]
    secs = []
    if "SPY" in c.columns and etf:
        spy = c["SPY"].ffill()
        edv = (c[etf] * v[etf])
        tot = edv.sum(axis=1)
        for e in etf:
            s = c[e].ffill()
            ratio, mom = _rrg(s, spy)
            tail = _tail(ratio, mom)
            if len(tail) < 2:
                continue
            g = {"name": SECTOR_ETFS[e], "parent": e, "n": 1, "tail": tail,
                 "r1w": round((float(s.iloc[-1] / s.iloc[-6]) - float(spy.iloc[-1] / spy.iloc[-6])) * 100, 2),
                 "r1m": round((float(s.iloc[-1] / s.iloc[-22]) - float(spy.iloc[-1] / spy.iloc[-22])) * 100, 2)}
            g.update(flow(edv[e], s.pct_change(fill_method=None).fillna(0), tot))
            secs.append(g)
    out["etf"] = secs
    return {"groups": out, "pop_n": len(L), "ratio_n": RRG_RATIO, "mom_n": RRG_MOM,
            "flow_short": FLOW_SHORT, "flow_long": FLOW_LONG, "min_liquid": MIN_LIQUID}


def screened_breadth(c, v):
    """Breadth series on the Breadth-page universe. The regime card reads this same result."""
    elig = (c >= BR_MIN_PRICE) & (v.rolling(20, min_periods=10).mean() >= BR_MIN_VOL)
    chg = c / c.shift(1) - 1
    up4 = ((chg >= 0.04) & elig).sum(axis=1)
    dn4 = ((chg <= -0.04) & elig).sum(axis=1)
    r5 = up4.rolling(5).sum() / dn4.rolling(5).sum().replace(0, np.nan)
    s50, s200 = c.rolling(50).mean(), c.rolling(200).mean()
    share = lambda m, base: (m & elig).sum(axis=1) / (base & elig).sum(axis=1).replace(0, np.nan) * 100
    prior = c.shift(1)
    hi = c > prior.rolling(251, min_periods=200).max()
    lo = c < prior.rolling(251, min_periods=200).min()
    return {
        "elig": elig, "chg": chg, "up4": up4, "dn4": dn4, "r5": r5, "s50": s50,
        "a50": share(c > s50, s50.notna()), "a200": share(c > s200, s200.notna()),
        "hi": hi, "lo": lo, "nh": (hi & elig).sum(axis=1), "nl": (lo & elig).sum(axis=1),
        "n": elig.sum(axis=1),
    }


def breadth_table(px, cols, tmap=(), broad=None):
    """Daily breadth counts over the population (Stockbee market-monitor style), plus the stocks behind
    each count so the page can drill into them by theme."""
    c, h, l, v = (px[k][cols] for k in ("Close", "High", "Low", "Volume"))
    sb = screened_breadth(c, v)
    elig, chg = sb["elig"], sb["chg"]
    up4, dn4 = sb["up4"], sb["dn4"]
    cnt = lambda m: (m & elig).sum(axis=1)
    ratio = lambda n: up4.rolling(n).sum() / dn4.rolling(n).sum().replace(0, np.nan)
    ret = lambda n: c / c.shift(n) - 1
    q, mo, d34 = ret(63), ret(21), ret(34)
    s50 = sb["s50"]
    pc = c.shift(1)
    tr = np.maximum(h - l, np.maximum((h - pc).abs(), (l - pc).abs()))
    atr = tr.rolling(14).mean()
    ext = (c - s50) / atr
    hi, lo = sb["hi"], sb["lo"]
    df = pd.DataFrame({
        "up4": up4, "dn4": dn4, "r5": sb["r5"], "r10": ratio(10),
        "uq": cnt(q >= 0.25), "dq": cnt(q <= -0.25), "um": cnt(mo >= 0.25), "dm": cnt(mo <= -0.25),
        "um50": cnt(mo >= 0.50), "dm50": cnt(mo <= -0.50), "u34": cnt(d34 >= 0.13), "d34": cnt(d34 <= -0.13),
        "atr10": cnt(ext >= 10), "a50": sb["a50"], "a200": sb["a200"],
        "nh": sb["nh"], "nl": sb["nl"], "adv": cnt(chg > 0), "dec": cnt(chg < 0), "n": sb["n"],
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
    latest = rows[0]["r5"] if rows else None
    return {"rows": rows, "min_price": BR_MIN_PRICE, "min_vol": BR_MIN_VOL, "tick": tick, "cells": cells,
            "thrust_r5": BR_THRUST_R5,
            "thrust": latest is not None and latest >= BR_THRUST_R5}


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
    vp = v[P]
    base_v = vp.iloc[:-1].tail(50).mean().replace(0, np.nan)
    rv = (vp.iloc[-1] / base_v).replace([np.inf, -np.inf], np.nan)
    off = (cp.iloc[-1] / cp.tail(252).max() - 1.0) * 100
    off = off.replace([np.inf, -np.inf], np.nan)
    pop = {k: round(float(x.median() * 100), 2) for k, x in rets.items()}
    pop["a50"] = round(float(a50.mean() * 100), 1)
    pop["n"] = len(P)
    # Curated snapshots in data/history/ do not cover this universe, so rank change
    # is taken from the same price window the page already uses.
    hmap = history_returns(cp, RANK_SESSIONS)
    empty_h = [[None] * len(STRENGTH_H_KEYS) for _ in RANK_SESSIONS]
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
            "pp": gp(pct3_prev), "a50": bool(a50[t]), "px": round(float(last[t]), 2),
            "h": hmap.get(t, empty_h),
            "oh": None if pd.isna(off.get(t, np.nan)) else round(float(off[t]), 2),
            "rv": None if pd.isna(rv.get(t, np.nan)) else round(float(rv[t]), 2)})
    return {"pop": pop, "stocks": stocks, "min_price": RS_MIN_PRICE, "min_dvol": RS_MIN_DVOL / 1e6,
            "rank_sessions": list(RANK_SESSIONS), "rotation_min": ROTATION_MIN_PLACES,
            "rotation_sessions": ROTATION_SESSIONS, "h_keys": list(STRENGTH_H_KEYS),
            "near_high": NEAR_HIGH_PCT}


RSQ_BENCH = "QQQ"
RSQ_RED_DAYS = 20      # red-day strength: the last N sessions the benchmark closed down
RSQ_SPARK = 126        # RS-line sparkline length (sessions)


def rsqqq_payload(px, cols, tmap):
    """Relative strength vs QQQ: excess returns, RS-line highs, and how stocks act on QQQ down days."""
    c, v = px["Close"][cols], px["Volume"][cols]
    q = px["Close"][RSQ_BENCH].ffill()
    last = c.ffill().iloc[-1]
    dvol = (c * v).iloc[-50:].mean()
    popm = (last >= RS_MIN_PRICE) & (dvol >= RS_MIN_DVOL) & c.iloc[-1].notna()
    P = [t for t in cols if popm.get(t, False)]
    cp = c[P].ffill()
    prior = cp[cp.index.year < cp.index[-1].year]
    yb = prior.iloc[-1] if len(prior) else cp.iloc[0]
    qprior = q[q.index.year < q.index[-1].year]
    qyb = qprior.iloc[-1] if len(qprior) else q.iloc[0]
    bars = {"r1d": 1, "r1w": 5, "r1m": 21, "r3m": 63, "r6m": 126}
    qr = {k: q.iloc[-1] / q.iloc[-1 - n] - 1 for k, n in bars.items()}
    qr["ytd"] = q.iloc[-1] / qyb - 1
    ex = {k: (cp.iloc[-1] / cp.iloc[-1 - n] - 1) - qr[k] for k, n in bars.items()}
    ex["ytd"] = (cp.iloc[-1] / yb - 1) - qr["ytd"]
    rs = cp.div(q, axis=0)
    rs_now = rs.iloc[-1]
    hi63 = rs_now >= rs.iloc[-63:].max() * 0.999
    hi252 = rs_now >= rs.iloc[-252:].max() * 0.999
    px_hi63 = cp.iloc[-1] >= cp.iloc[-63:].max() * 0.999
    lead = hi63 & ~px_hi63                       # RS line at a new high before price
    off = (cp.iloc[-1] / cp.tail(252).max() - 1) * 100
    a50 = cp.iloc[-1] > cp.iloc[-50:].mean()
    # Red-day strength: the last N sessions QQQ closed down.
    qd = q.pct_change()
    red = qd[qd < 0].tail(RSQ_RED_DAYS).index
    sd = cp.pct_change().loc[red]
    red_up = (sd > 0).sum()
    red_ex = (sd.sub(qd.loc[red], axis=0)).mean() * 100
    red_n = sd.notna().sum()
    spk = rs.iloc[-RSQ_SPARK:]
    spk = (spk / spk.iloc[0])[::2]
    byt = {}
    for r in tmap:
        byt.setdefault(yfsym(r["ticker"]), []).append(r)
    stocks = []
    num = lambda s, t, k=2, m=1: None if pd.isna(s.get(t, np.nan)) else round(float(s[t]) * m, k)
    for t in P:
        rows = byt.get(t)
        if not rows:
            continue
        pr = next((r for r in rows if r.get("primary") == "Y"), rows[0])
        stocks.append({
            "t": pr["ticker"], "n": pr["company"], "th": pr["theme"], "st": pr["subtheme"], "mg": pr["mega_theme"],
            "ths": sorted({r["theme"] for r in rows}),
            "px": round(float(last[t]), 2), "dv": round(float(dvol[t]) / 1e6, 1),
            "x": {k: num(s, t, 2, 100) for k, s in ex.items()},
            "h63": bool(hi63[t]), "h252": bool(hi252[t]), "ld": bool(lead[t]),
            "ru": int(red_up[t]), "rn": int(red_n[t]), "re": num(red_ex, t, 2),
            "oh": num(off, t, 1), "a50": bool(a50[t]),
            "sp": [None if pd.isna(x) else round(float(x), 3) for x in spk[t].tolist()]})
    return {"bench": RSQ_BENCH, "q": {k: round(float(x) * 100, 2) for k, x in qr.items()},
            "qsp": [round(float(x), 2) for x in q.iloc[-RSQ_SPARK:][::2].tolist()],
            "red_days": len(red), "red_from": red[0].strftime("%Y-%m-%d") if len(red) else None,
            "stocks": stocks, "mega": {r["theme"]: r["mega_theme"] for r in tmap},
            "min_price": RS_MIN_PRICE, "min_dvol": RS_MIN_DVOL / 1e6}


def _rnum(x, n):
    return None if x is None or pd.isna(x) else round(float(x), n)


def _check_breadth(regime, bt):
    """The regime card and the Breadth page share one universe, so the latest readings must match."""
    row = (bt.get("rows") or [None])[0]
    if not row:
        return
    pairs = (("b50", "a50"), ("b200", "a200"), ("nh", "nh"), ("nl", "nl"), ("n", "n"), ("r5", "r5"))
    for a, b in pairs:
        x, y = regime.get(a), row.get(b)
        if x is None or y is None:
            continue
        if abs(float(x) - float(y)) > 1e-6:
            raise SystemExit(f"regime {a}={x} disagrees with the Breadth page {b}={y}")


def market_regime(px, cols, tm):
    c = px["Close"]
    out = {}
    for b in BENCHMARKS:
        s = c[b].dropna()
        out[b] = {"close": round(float(s.iloc[-1]), 2), "a50": bool(s.iloc[-1] > s.iloc[-50:].mean()),
                  "a200": bool(s.iloc[-1] > s.iloc[-200:].mean())}
    # Same price and volume screen as the Breadth page, including the history of the sparkline.
    sb = screened_breadth(c[cols], px["Volume"][cols])
    b50 = sb["a50"].iloc[-60:]
    b200 = sb["a200"].iloc[-1]
    nh_s, nl_s = sb["nh"].iloc[-60:], sb["nl"].iloc[-60:]
    nh, nl = int(nh_s.iloc[-1]), int(nl_s.iloc[-1])
    r5 = sb["r5"].iloc[-1]
    n_elig = sb["n"].iloc[-1]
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
            "b50": _rnum(br, 2), "b50_5d": _rnum(b50.iloc[-6], 2), "b200": _rnum(b200, 2),
            "nh": nh, "nl": nl, "nh_series": [int(x) for x in nh_s], "nl_series": [int(x) for x in nl_s],
            "nh10": round(float(nh_s.iloc[-10:].mean()), 1), "nl10": round(float(nl_s.iloc[-10:].mean()), 1),
            "b50_series": [0 if pd.isna(x) else round(float(x), 1) for x in b50],
            "n": int(n_elig) if pd.notna(n_elig) else 0,
            "r5": _rnum(r5, 2), "thrust": bool(pd.notna(r5) and float(r5) >= BR_THRUST_R5),
            "thrust_r5": BR_THRUST_R5, "min_price": BR_MIN_PRICE, "min_vol": BR_MIN_VOL,
            "idx": {b: {k: tm[b][k] for k in ("r1d", "r1w", "r1m", "r3m", "ytd")} for b in BENCHMARKS if tm.get(b)}}


def write(tpl, out, payload):
    html = (ROOT / tpl).read_text().replace("/*__DATA__*/null", json.dumps(payload, separators=(",", ":")))
    (ROOT / "docs" / out).write_text(html)


if __name__ == "__main__":
    main()
