# Satoshi Signal Desk

A free, open-source **BTC-only** trading research app built with Python and Streamlit.
It combines classic technical indicators, smart-money concepts (SMC), ATR-based
risk management, optional news sentiment, a persistent signal journal and
copy-paste TradingView Pine Script generators.

> **Research and educational tool only. Not financial advice.** Crypto markets are
> volatile and signals can be wrong. Never risk money you cannot afford to lose.

## What is included in this build

- **Bitcoin / USD across seven timeframes:** 1m, 5m, 15m, 1h, 4h, 1D and 1W, with true
  OHLCV from Yahoo Finance's public chart endpoint and a CoinGecko fallback. The 4h
  series is resampled from 1h candles because Yahoo has no native BTC 4h interval.
- **Indicators:** RSI(14), MACD(12, 26, 9), MA7 / MA21 / MA50, rolling 20-day VWAP,
  ATR(14), volume ratio, support and resistance. Everything recalculates on the
  selected timeframe.
- **SMC engine:** causal swing structure, break of structure (BOS), liquidity sweeps,
  swing-high / swing-low liquidity pools, equal highs/lows, order blocks and
  three-candle fair value gaps (FVG).
- **Signal rules:** MACD momentum confirmation plus a confluence score built from RSI,
  trend, VWAP, order blocks, BOS, sweeps and FVGs. At least one primary SMC catalyst
  and two total catalysts are required by default.
- **Risk management:** entry at signal-close, SL = 1.5 × ATR, TP1 = 2 × ATR,
  TP2 = 3 × ATR, fixed $100 risk and computed position size.
- **News sentiment:** optional NewsAPI free key, weighted keyword scoring from -5 to
  +5, recency weighting and a confidence tilt/headwind cap on the latest signal.
- **Signal journal:** causal historical scan, conservative outcome evaluation
  (stop assumed first when SL and TP touch on the same candle), SQLite persistence,
  timeframe-aware rows, CSV export and date/side/status/confidence filters.
- **Live analysis panel:** the verdict (BUY / SELL / HOLD), a 0-10 confluence score,
  confidence, every pattern reason (RSI, MACD, MAs, order block, liquidity, BOS, FVG,
  volume, VWAP/support/resistance), trade levels, sizing and news impact.
- **Risk calculator:** enter account capital, choose 0.5% / 1% / 2% risk, and see max
  loss, stop distance, position size, notional and illustrative 10x futures margin.
- **Ranked setups:** the Signals tab ranks filtered setups by confluence strength
  (STRONG BUY, MEDIUM BUY, STEALTH SELL, etc.) and lets you sort the table by score,
  recency or confidence.
- **Reports:** download the live analysis as a PDF or CSV, and the full journal as CSV.
- **TradingView:** generated Pine Script v5 overlay, strategy backtest, RSI pane and
  MACD pane, all using the current strategy parameters. Copy from the Strategy tab.
- **UI:** dark terminal aesthetic, responsive layout, cache-aware auto-refresh, manual
  refresh, settings persisted to JSON, mobile-friendly CSS.

The first build is intentionally **BTC-only**. The data and analysis layers are
instrument-agnostic, and HDFC Bank (`HDFCBANK.BO`) is the next adapter.

## Screens in the app

| Tab | Contents |
|---|---|
| **Dashboard** | Live BTC quote, live signal analysis, risk calculator, PDF/CSV export, indicator cards, annotated chart, active setup, SMC map, news pulse |
| **Signals** | Ranked confluence setups, full signal journal with filters and sorting, outcomes, CSV export and detailed inspect |
| **News** | Last 7 days of Bitcoin headlines, sentiment gauge, article scoring |
| **Strategy** | Indicator/SMC/risk parameters, custom confluence rules, Pine Script copy-paste |
| **Settings** | NewsAPI key status, refresh and alert preferences, data sources, limits |

The chart marks order blocks in yellow, liquidity pools in red, BOS/sweeps, support
and resistance, plus the current signal arrow. FVGs are optional in the strategy
settings.

## Timeframes

Use the **Timeframe** dropdown in the sidebar. One selection drives the chart,
indicators, SMC scan, signal generation and the SQLite journal filter.

| Code | Use | Yahoo interval / range | Chart window |
|---|---|---|---|
| 1m | Scalping | 1m / 7d | last 240 bars |
| 5m | Scalping | 5m / 60d | last 288 bars |
| 15m | Intraday | 15m / 60d | last 192 bars |
| 1h | Intraday | 1h / 180d | last 240 bars |
| 4h | Swing | 1h resampled to 4h / 365d | last 180 bars |
| 1D | Swing (default) | 1d / 1y | last 90 days |
| 1W | Position | 1wk / 5y | last 104 bars |

Intraday frames are trimmed before analysis so the browser stays responsive
(1m/5m/15m/1h/4h cap at 1,440-2,880 bars). The selected timeframe is saved to
`data/settings.json` and reused on the next visit. Signals are unique per
timeframe, so a 1h setup and a 4h setup at the same clock time never overwrite each
other.

## Quick start

### Requirements

- Python **3.11+** (tested on 3.12)
- Internet access for market data
- No API key is required for the core app

### Windows PowerShell

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
pip install -r requirements.txt
streamlit run app.py
```

If PowerShell blocks activation, run:

```powershell
Set-ExecutionPolicy -Scope CurrentUser RemoteSigned
```

Or call the interpreter directly:

```powershell
.\.venv\Scripts\python.exe -m streamlit run app.py
```

### macOS / Linux

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
streamlit run app.py
```

### With uv

```bash
uv venv
uv pip install -r requirements.txt
uv run streamlit run app.py
```

The app opens at `http://localhost:8501`.

## Optional: enable live news sentiment

1. Create a free key at [newsapi.org](https://newsapi.org/register).
2. Either:
   - paste the key in **Settings → NewsAPI key** for the current session, or
   - copy `.streamlit/secrets.toml.example` to `.streamlit/secrets.toml` and set
     `NEWS_API_KEY = "..."`; or
   - set the `NEWS_API_KEY` environment variable.
3. Press **Refresh data now**.

The key is **not** written to `data/settings.json`. The app makes one NewsAPI request
(30 headlines) and caches it for 30 minutes, which keeps normal use far below the
100-requests/month free tier. Without a key, technical analysis and signals still run
with neutral sentiment; no headlines are invented.

## How the signal engine works

For every completed candle on the selected timeframe after the warm-up window:

1. **Momentum filter:** a BUY requires positive MACD histogram or a bullish MACD
   crossover; a SELL requires the mirror condition.
2. **RSI context:** oversold/overbought or recovering/rolling-over adds to the score.
   A long is blocked if RSI is already overbought, and a short is blocked if RSI is
   already oversold.
3. **Trend/VWAP:** price versus MA21, fast-vs-mid MA alignment and price versus
   rolling VWAP add points.
4. **SMC confluence:** defended bullish order block, recent bullish BOS, recent
   sell-side sweep and bullish FVG support (mirrored for sells).
5. **Gate:** score >= `min_score` (default 6), at least two SMC catalysts and at least
   one primary catalyst. A cooldown (default 5 bars) prevents repeated same-side
   signals.
6. **Risk:** `stop_distance = ATR × 1.5`, `quantity = risk_amount / stop_distance`,
   `TP1 = entry ± 2 × ATR`, `TP2 = entry ± 3 × ATR`.
7. **News:** the latest setup receives up to ±20 confidence points based on weighted
   news sentiment. Strong opposing news caps confidence at 55% but does not rewrite
   the trade levels.

Historical scans are **causal**: a pivot becomes usable only after its confirmation
window closes, order blocks are created at a break of structure, and FVGs become
actionable on the next candle. Historical outcomes are conservative: if a stop and a
target are both touched in one candle, the stop is assumed to have happened first.

Custom rules in the Strategy tab are declarative (field / operator / threshold /
weight). They never execute arbitrary Python.

## TradingView copy-paste

Open **Strategy → TradingView copy-paste**. Four generated scripts are available:

- **Overlay + alerts** — MAs, VWAP, BOS, sweeps, order blocks, BUY/SELL arrows,
  ATR stop/target plots, info table and alert conditions.
- **Strategy backtest** — a `strategy()` version with fixed dollar risk, SL/TP1/TP2
  exits and commission/slippage inputs.
- **RSI pane** — standalone RSI with oversold/overbought alerts.
- **MACD pane** — standalone MACD histogram/lines with crossover alerts.

Paste each into TradingView's Pine Editor and click **Add to chart**. The scripts use
Pine Script v5 and are generated from the current app settings. TradingView fills and
intrabar sequencing can differ from this app's evaluator; backtest results are
illustrative.

## Free data sources and limits

| Provider | Used for | Free limit / note |
|---|---|---|
| Yahoo Finance public chart API | True OHLCV for BTC-USD across 1m-1W | Unofficial public endpoint; can throttle; intraday history is shorter |
| CoinGecko | Live spot quote and fallback history | ~10 calls/min; fallback OHLC is synthetic |
| NewsAPI | Bitcoin headlines | 100 requests/month |
| Streamlit | UI | Open-source framework |
| Plotly | Charts | Open-source library |

The app caches candles for 15 minutes, quotes for 5 minutes and news for 30 minutes.
Yahoo is used for OHLC because CoinGecko's free market-chart endpoint does not provide
true OHLC; when Yahoo fails, the app falls back to daily CoinGecko points and clearly
labels the chart as synthetic.

## Project structure

```text
app.py                        Streamlit entrypoint, tabs and wiring
signal_desk/
  config.py                   Settings dataclass, validation, JSON persistence
  storage.py                  SQLite signal journal
  charts.py                   Plotly three-panel dashboard chart
  tradingview.py              Generated Pine Script v5 snippets
  ui.py                       Dark responsive CSS and HTML cards
  data/
    market.py                 Yahoo OHLCV, CoinGecko spot + fallback
    news.py                   NewsAPI client
  analysis/
    indicators.py             RSI, MACD, MAs, ATR, VWAP
    smc.py                    Swings, BOS, sweeps, order blocks, FVG, liquidity
    sentiment.py              Weighted headline sentiment (-5 to +5)
    signals.py                Scoring, risk levels, outcomes, ranking
    brief.py                  Human-readable live analysis reasons
  export.py                   Dependency-free PDF report + CSV builders
.streamlit/config.toml        Dark theme
.streamlit/secrets.toml.example
data/settings.json            Created on first save (no secrets)
data/signals.db               Created on first run
tests/                        Unit tests for indicators, causality, risk, storage
Dockerfile                    Optional deployment image
```

## Run the tests

```bash
pip install -r requirements-dev.txt
pytest -q
```

Key tests include no-look-ahead checks for indicators and SMC features, risk geometry,
outcome ordering, sentiment scoring, timeframe mapping and resampling, per-timeframe
SQLite rows, legacy-schema migration, analysis briefs, PDF/CSV exports, risk geometry,
SQLite round-trips and Pine generation.

## Deploy for free

### Option A — Streamlit Community Cloud (easiest)

1. Push this folder to a public GitHub repository. `data/*.db` and
   `data/settings.json` are git-ignored.
2. Go to [share.streamlit.io](https://share.streamlit.io) and create a new app from
   the repository.
3. Set **Main file path** to `app.py`.
4. In **App settings → Secrets**, add:

   ```toml
   NEWS_API_KEY = "your_newsapi_key"
   ```

   The secret is optional.
5. Deploy. Streamlit installs `requirements.txt` automatically.

The Streamlit Cloud filesystem is ephemeral, so the SQLite journal is rebuilt when
the container restarts. For persistent journaling, add a hosted database later.

### Option B — Hugging Face Spaces

1. Create a **Streamlit** Space.
2. Upload the project files (or connect the GitHub repo).
3. Add `NEWS_API_KEY` under **Settings → Variables and secrets**.
4. The Space runs `app.py` with Streamlit.

### Option C — Docker / Render free web service

The included `Dockerfile` runs Streamlit on port 8501:

```bash
docker build -t satoshi-signal-desk .
docker run -p 8501:8501 -e NEWS_API_KEY="" satoshi-signal-desk
```

On Render, create a **Web Service** from the repo, choose **Docker**, and set the
service port to `8501`. Free services sleep when idle, so the app may take a few
seconds to wake. A persistent disk is required if you want the SQLite journal to
survive redeploys.

> Public deployments should use a server-side NewsAPI secret. Never commit a real
> `.streamlit/secrets.toml` or put an API key in `data/settings.json`.

## Roadmap

- HDFC Bank (`HDFCBANK.BO`) market adapter with the same SMC/risk pipeline.
- More robust pattern rules and a proper walk-forward evaluator.
- Hosted database for durable journaling on Streamlit Cloud.
- Outbound notifications (email/Discord) with explicit opt-in.
- Optional broker integrations for one-click trade tickets (explicit opt-in).

## License

MIT. See [LICENSE](LICENSE).
