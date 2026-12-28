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
- **Tickers/themes:** edit `data/theme_map.csv` (mega_theme, theme, subtheme, ticker, company, exposure, primary, basis). Every page (Themes, Theme Strength, Breadth) uses this one list.
  Exposure must be `Pure-play`, `Major segment` or `Diversified`.
- **Leader score weights:** `WEIGHTS` at the top of `build.py`.
- **Liquidity gate:** `MIN_LIQUID`, `RS_MIN_PRICE` and `RS_MIN_DVOL` in `build.py`. A theme is ranked only when it has at least `MIN_LIQUID` members priced at or above `RS_MIN_PRICE` with 50-day average dollar volume of at least `RS_MIN_DVOL` (the same screen as Theme Strength). Thinner themes are listed under **Watch: thin themes** and are not ranked. Each row shows member and liquid counts.
- **Rank change:** `RANK_SESSIONS` (1, 5 and 20) and rotation at `ROTATION_MIN_PLACES` places over `ROTATION_SESSIONS` sessions. Positive means the theme moved up. These read `data/history/` and do not change the snapshot columns.
- **Leadership quality:** `NEAR_HIGH_PCT` is how close a liquid member must be to its 252-session high to count. The themes table shows that count as n/liquid and a percent, plus **Med RV**, the median of today's volume divided by the prior 50 sessions.
- **Run time:** the `cron` line in `.github/workflows/nightly.yml` (UTC).

Daily snapshots are saved to `data/history/` (`theme`, `ticker`, `close`, and the return columns). A missing session is skipped. The page shows a dash when that lookback is not on disk.

## Breadth page
`docs/breadth.html`: daily breadth table (last 20/40/60 sessions) over every stock in the nightly download.
- Primary: stocks up/down 4%+ today, 5- and 10-day up/down ratios. Secondary: up/down 25%+ in a quarter and month,
  50%+ in a month, 13%+ in 34 days. Trend: % above 50D/200D, 52-week highs/lows. Also 10x ATR extension count and universe size.
- A stock counts on a given day if it closed at or above `BR_MIN_PRICE` with 20-day average volume of at least `BR_MIN_VOL` shares. The regime card on the themes page uses this same screen for % above the 50-day and 200-day, and for new highs and lows.
- A **breadth thrust** flag prints on this page and on the regime card when the 5-day ratio of stocks up 4%+ to stocks down 4%+ is at least `BR_THRUST_R5` (2.0).

## Theme Strength page
`docs/strength.html`: switch between **Mega themes**, **Themes** and **Sub-themes** from `data/theme_map.csv`
(columns `mega_theme,theme,subtheme,ticker,company,exposure,primary,basis`; a ticker can appear in several rows).
- Relative strength is measured against the population: every downloaded stock priced at least `RS_MIN_PRICE`
  with 50-day average dollar volume of at least `RS_MIN_DVOL`.
- Chart: y = group median return minus population median for the chosen period; x = % above 50D, average RS rank, or % RS 80+.
- Click a group to list its stocks with their RS ranks (1-99 percentile vs the population).
- **Δ1 / Δ5 / Δ20** is the change in vs-population rank over that many sessions, using the level, period and filters on the page. Rotation lists groups that moved at least `ROTATION_MIN_PLACES` places over `ROTATION_SESSIONS` sessions. The curated snapshots only cover the index universe, so this page takes those sessions from the price history in the nightly download.
- **Emerging** ranks groups by RS change over 5 sessions (the existing RS chg 1W field), so a group can lead that view while its return rank is middling. **Leaders** is the return-versus-population sort.
- **Near 52W** and **Med RV** match the themes table: members within `NEAR_HIGH_PCT` of the 252-session high, and median relative volume versus the prior 50 sessions.

## RS vs QQQ page

`rsqqq.html` ranks the same liquid population as Theme Strength against QQQ instead of against each other.

- **vs QQQ** columns: stock return minus QQQ return over 1D / 1W / 1M / 3M / 6M / YTD, in percentage points.
- **RS line** = close ÷ QQQ close. **3M / 52W** badges mark an RS line at that high; **LEAD** marks an RS line at a 3-month high while price is not.
- **Red-day up**: of QQQ's last `RSQ_RED_DAYS` down days, how many the stock closed up; **red-day excess** is its average return minus QQQ's on those days.
- Themes / Sub-themes views roll the filtered stocks up by group; click a group to see its stocks. Click a stock to open it in TradingView.
