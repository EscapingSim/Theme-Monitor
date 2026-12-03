# Theme Monitor

Nightly dashboard ranking stock themes and the leaders within each.

## One-time setup (about 15 minutes)
1. Create a free account at github.com.
2. Click **New repository**, name it `theme-monitor`, choose **Public**, and create it.
   (GitHub Pages on a free account requires a public repo. Only your ticker list and prices are visible.)
3. On the repo page, click **uploading an existing file** and drag in everything from this folder,
   including the `.github` folder. Commit.
   - If the `.github` folder doesn't upload (hidden folder), create it by hand: **Add file > Create new file**,
     name it `.github/workflows/nightly.yml`, and paste in the contents of that file.
4. **Settings > Pages**: Source = *Deploy from a branch*, Branch = `main`, folder = `/docs`. Save.
5. **Actions** tab: enable workflows if prompted, open *Nightly theme update*, click **Run workflow** once.
6. After about 2 minutes your dashboard is live at `https://<your-username>.github.io/theme-monitor/`.
   Bookmark it on your phone.

It then runs automatically every weekday at 5:30 PM Mountain.

## Changing things
- **Tickers/themes:** edit `data/tickers.csv` (theme, subtheme, ticker, company, exposure).
  Exposure must be `Pure-play`, `Major segment` or `Diversified`.
- **Leader score weights:** `WEIGHTS` at the top of `build.py`.
- **Run time:** the `cron` line in `.github/workflows/nightly.yml` (UTC).

Daily snapshots are saved to `data/history/` for future trend charts.

## Setups page (Minervini / Zanger)
`docs/setups.html` (Summary, Minervini, Zanger, Qullamaggie, Kell tabs) screens the S&P 1500 (pulled from Wikipedia nightly) plus your theme stocks.
- **Add stocks outside the S&P 1500:** create `data/extra_universe.csv` with columns `ticker,name,sector`.
- **Liquidity floor, leading-theme count:** settings at the top of `build.py` (`MIN_PRICE`, `MIN_DOLLAR_VOL`, `LEADING_THEMES`, `Q_MIN_ADR`, `EP_MIN_GAP`, `EP_MIN_RELVOL`).
- The universe list is cached in `data/universe_cache.csv` so a Wikipedia hiccup doesn't break the run.

## Positions page
`docs/positions.html` shows performance (1D–YTD) and moving-average trend checks for your holdings.
- **Edit `data/positions.csv`** to add or remove holdings. Columns: `ticker,name,theme`.
  Only `ticker` is required; name and theme fill in from `tickers.csv` when blank. A `CASH` row is ignored.
- Changes appear on the next nightly run (or run the workflow manually).
- No share counts or dollar values are stored or published.

## Breadth page
`docs/breadth.html`: daily breadth table (last 20/40/60 sessions) over every stock in the nightly download.
- Primary: stocks up/down 4%+ today, 5- and 10-day up/down ratios. Secondary: up/down 25%+ in a quarter and month,
  50%+ in a month, 13%+ in 34 days. Trend: % above 50D/200D, 52-week highs/lows. Also 10x ATR extension count and universe size.
- A stock counts on a given day if it closed at or above `BR_MIN_PRICE` with 20-day average volume of at least `BR_MIN_VOL` shares.

## Theme Strength page
`docs/strength.html`: switch between **Mega themes**, **Themes** and **Sub-themes** from `data/theme_map.csv`
(columns `mega_theme,theme,subtheme,ticker,company,exposure,primary,basis`; a ticker can appear in several rows).
- Relative strength is measured against the population: every downloaded stock priced at least `RS_MIN_PRICE`
  with 50-day average dollar volume of at least `RS_MIN_DVOL`.
- Chart: y = group median return minus population median for the chosen period; x = % above 50D, average RS rank, or % RS 80+.
- Click a group to list its stocks with their RS ranks (1-99 percentile vs the population).
