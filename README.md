# AK Algo — VWAP & Price Action Studio

Full-stack intraday Indian index options trading, backtesting, and Pine Script strategy studio built for **NIFTY 50** and **SENSEX** using **FYERS API v3 (`fyers-apiv3`)**, **FastAPI**, **SQLite**, and **React + TypeScript + Lightweight Charts**.

---

## Project Overview & Architecture

```text
vwap-pricing-action-pj/
├── backend/                     # Python FastAPI + SQLite + FYERS API v3
│   ├── main.py                  # FastAPI server & REST endpoints (http://127.0.0.1:8000)
│   ├── database.py              # SQLite persistence & caching (backend/pj_algo.db)
│   ├── fyers_service.py         # FYERS v3 auth, spot/futures/option-chain & live feeds
│   ├── expired_options_service.py # Expired F&O downloader, Spot/Futures bias & V5 option backtester
│   ├── strategy_engine.py       # Underlying & ATM option backtest engine
│   ├── candlestick_patterns.py  # 8 candlestick reversal pattern engine
│   ├── diagnostic_engine.py     # Trade comparison & diagnostic utilities
│   ├── requirements.txt         # Python dependencies
│   └── pj_algo.db               # Local SQLite DB (gitignored; created on startup)
├── frontend/                    # React + TypeScript + Vite + Tailwind CSS + Lightweight Charts
│   ├── src/App.tsx              # Main app shell & navigation (http://127.0.0.1:5173)
│   ├── src/api.ts               # Backend API client
│   └── src/components/
│       ├── DashboardBacktest.tsx        # Backtest Lab
│       ├── ChartInspector.tsx           # 5m Candlestick + VWAP/EMA/Stochastic Inspector
│       ├── ExpiredOptionsBacktester.tsx # 1-Year Expired Options Backtester
│       ├── LiveScanner.tsx              # Live Market Auto-Polling Scanner
│       └── FyersSetupManual.tsx         # FYERS API v3 Setup & Strategy Handbook
| `PJ_Option_VWAP_V11_Buyer_V5.pine` | **AKAL VWAP Strike** (`VWAP Strike`) — Option Chart V5 Indicator (1-lot validated defaults) |
| `AKAL_916_Fibonacci.pine` | **AKAL 916 Fibonacci** (`916 Fib`) — 1m Opening `09:15` Breakout + Fib `1.618` / `1.5R` |
| `PJ_Option_VWAP_V11_Buyer_V4.pine` | Option Chart V4 Indicator (preserved baseline) |
| `PJ_Option_VWAP_V11_Buyer*.pine` | Earlier V1–V3 Option VWAP iterations |
| `PJ_8_Candlestick_Reversal*.pine` | 8 Candlestick Reversal Pine Script indicators |
| `Dhan_NIFTY_V11.txt` | **Market Compass** (`Compass`) — NIFTY 50 Spot V11 Bias & Zones |
└── .agents/rules/readme-maintenance.md  # Workspace rule to keep README.md updated
```

### Key Application Modules

| Tab / Module | Purpose |
| :--- | :--- |
| **Backtest Lab** (`DashboardBacktest.tsx`) | Runs underlying Futures/Spot & ATM option backtests, equity curve, KPI summary, and sortable trade log. |
| **Chart Inspector** (`ChartInspector.tsx`) | Interactive TradingView Lightweight Charts 5-minute IST candlestick viewer with VWAP, 13/50/200 EMA, Stochastic (14, 3, 3), and Entry/SL/Target markers. |
| **AKAL VWAP Strike (5m)** (`ExpiredOptionsBacktester.tsx`) | 2-step workflow: (1) Scan trading days (`0` Expired API quota) using Futures/Spot VWAP bias & auto-ATM strike mapping; (2) Download, cache, and backtest real expired weekly/monthly option contracts (`5m` V5, no synthetic fallback) with interactive chart inspection, Cumulative Equity Curve, Monthly Net P&L Breakdown, and CSV exports (`tv_expiry` / `tv_symbol` + FYERS symbols). |
| **916 Fibonacci (1m)** (`Fib916Backtester.tsx`) | Dedicated `1m` opening `09:15` breakout backtester (`09:15` H1/L1 range, `1m close > H1` entry, V2 `Fib 1.618` vs V3b `Max SL 25 + 1.3R + BE@1R`, Strike Mode `ATM` / `±50 OTM`, Skip `NEUTRAL` bias gate, `1m` candlestick chart, Equity Curve, Monthly P&L, and CSV export). |
| **Live Scanner (`V5` Co-Pilot)** (`LiveScanner.tsx`) | Auto-polling (`5s`) real-time two-chart `V5` Co-Pilot (`09:15–15:30 IST`): Morning Futures VWAP BIAS card (`09:20–09:50 IST`, auto-ATM strike + one-click TV/FYERS symbol copy), Live `V5` Option Entry Scanner (`09:19–11:30 IST`) with Web Audio beep + visual alert banner, `Entry / SL [6,21] / +1R BE / 1.3R TP` + 1-lot ₹ Risk/Reward, and `Max 2 Trades / Stop After 1st Win` discipline tracker. |
| **Fyers & Manual** (`FyersSetupManual.tsx`) | Configure FYERS `App ID`, `Secret Key`, and `Redirect URI`, generate the daily OAuth access token, and review strategy rules. |

---

## Two-Chart Trading Workflow & Pine Scripts

The studio models a **two-chart intraday workflow**:

1. **Left Chart — Underlying Bias (`09:20–09:50 IST`):**
   - **App Backtester (`VWAP_MORNING_BO`):** Uses continuous NIFTY/SENSEX **Futures** real-volume session VWAP (`09:15 IST` reset) between `09:20` and `09:50 IST` (with reclaim/rejection flip support before `09:50`) to classify the day as `CALL`, `PUT`, or `NEUTRAL`.
   - **`Dhan_NIFTY_V11.txt`:** Spot-only (`5m` NIFTY 50) ATR-filtered swing structure (`15m`/`30m`/`60m`) + `15m` S/R zones, Fibonacci overlap, and `30m` bands.
2. **Right Chart — Option Strike Execution (`PJ_Option_VWAP_V11_Buyer_V5.pine`):**
   - Run on the selected **CE** or **PE** 5-minute option chart.
   - **Entry Window:** `09:19–11:30 IST`
   - **Setup:** Option candle closes above Option Intraday VWAP (`VWAP Cut` or `VWAP Wick Cut`), `vwapBodyPct >= 0.40`, `closeTopPct <= 0.40`, `Close - VWAP <= 2.8 * ATR(14)`, `RSI(14) <= 75`, and `Futures VWAP Side` confirmation (`SIDE` mode in the backtester) or `Morning Free + V11 HTF` on TradingView/FYERS charts.
   - **Risk & Exit (1-Lot Validated Defaults):** `R:R = 1.3`, `SL` clamped `6–21 pts`, `+1.0R` Breakeven Lock (`Entry + 1.0 pt`), `Max 2 Trades / Day`, and **Stop After 1st Win** (`wonToday` blocks Trade #2 if Trade #1 finishes in profit).

---

## Prerequisites

- **Python** `3.10+` (`3.12` recommended)
- **Node.js** `18+` and **npm**
- **Git**
- A **FYERS API v3 App** (free from [myapi.fyers.in](https://myapi.fyers.in/)):
  - Note your **App ID** (e.g., `XXXXXXXXXX-100`) and **Secret Key**.
  - Set the App **Redirect URL** to:
    ```text
    http://127.0.0.1:8000/api/fyers/callback
    ```

---

## Step-by-Step Local Setup Guide

### 1. Clone the Repository
```bash
git clone https://github.com/developer-akbar/vwap-pricing-action-pj.git
cd vwap-pricing-action-pj
```

### 2. Backend Setup (Python Virtual Environment)

**Windows (PowerShell):**
```powershell
cd backend
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
cd ..
```

**macOS / Linux:**
```bash
cd backend
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cd ..
```

### 3. Environment & Credentials Configuration
FYERS credentials (`App ID`, `Secret Key`, `Redirect URI`) and the daily `access_token` are stored locally in SQLite (`backend/pj_algo.db`, table `fyers_config`)—no manual `.env` file is required to start the app.

> **Security Note:** `*.db`, `*.log`, `.env`, and `.env.*` are excluded by `.gitignore`. Never commit `backend/pj_algo.db` or any API keys/tokens to Git.

### 4. Frontend Dependency Install
```bash
cd frontend
npm install
cd ..
```

### 5. Run Both Servers Locally

Open **two terminals** from the repository root:

**Terminal 1 — FastAPI Backend (`http://127.0.0.1:8000`):**

*Windows (PowerShell):*
```powershell
cd backend
.\.venv\Scripts\uvicorn.exe main:app --host 127.0.0.1 --port 8000 --reload
```

*macOS / Linux:*
```bash
cd backend
./.venv/bin/uvicorn main:app --host 127.0.0.1 --port 8000 --reload
```

**Terminal 2 — React + Vite Frontend (`http://127.0.0.1:5173`):**
```bash
cd frontend
npm run dev -- --host 127.0.0.1 --port 5173
```

Open **`http://127.0.0.1:5173`** in your browser.

### 6. Authenticate With FYERS (Daily Login)
1. Click the **Fyers & Manual** tab in the left sidebar.
2. Enter your FYERS **App ID**, **Secret Key**, and **Redirect URI** (`http://127.0.0.1:8000/api/fyers/callback`) and save.
3. Click **Generate Login URL**, sign in via FYERS, and authorize the session (the callback automatically saves your daily access token into `backend/pj_algo.db`).

---

## Database, Caching & Sharing Offline Data (`pj_algo.db`)

All historical Spot, Futures, and Expired F&O option candles, scanned trading day summaries, and backtest runs are cached in **`backend/pj_algo.db`** (`sqlite3`).

- Once a contract/day is fetched from FYERS, re-running backtests with different strategy parameters (`R:R`, `BE Trigger R`, `Start/Cutoff`, `Body/Wick` thresholds, etc.) makes **`0` API calls**.
- **Running Offline Without FYERS Prime:**
  - If you receive a shared `pj_algo.db` backup file (e.g., `pj_algo_1y_nifty_backup_2026-12-27.db`), copy it to **`backend/pj_algo.db`** before starting `uvicorn` (or restart the backend after replacing it).
  - In **Expired Options Backtester**, use **Scan Trading Days** (reads cached days) -> **Select All Cached (0 Quota)** -> **Run All Selected** to test the entire 1-year dataset completely offline with `0` FYERS Expired F&O requests.

---

## Cloud Deployment (Unified Vercel + Turso Cloud SQLite)

**AK Algo** deploys as a **single unified Vercel project** (`api/index.py` + `frontend/` via `vercel.json`) backed by **Turso Cloud SQLite**, while keeping local development (`127.0.0.1:8000` + `127.0.0.1:5173` + `backend/pj_algo.db`) identical:

### 1. Turso Cloud SQLite Setup
1. Create a database on [turso.tech](https://turso.tech) and generate an auth token.
2. Note your `TURSO_DATABASE_URL` (`libsql://...turso.io` or `https://...turso.io`) and `TURSO_AUTH_TOKEN`.

### 2. Deploy Unified Project on Vercel
1. Import the repository root (`vwap-pricing-action-pj`) in Vercel (`vercel.json` builds `frontend/dist` and routes `/api/*` to `api/index.py`).
2. Add these Environment Variables in Vercel Project Settings:
   - `TURSO_DATABASE_URL`: Your Turso database URL (if unset locally, falls back to `backend/pj_algo.db`).
   - `TURSO_AUTH_TOKEN`: Your Turso auth token.
   - `FYERS_APP_ID`: Your FYERS v3 App ID (or enter via **Fyers & Manual**).
   - `FYERS_SECRET_ID`: Your FYERS v3 Secret Key (or enter via **Fyers & Manual**).
   - `FYERS_REDIRECT_URI`: `https://your-vercel-app.vercel.app/api/fyers/callback`.
   - `APP_ACCESS_PIN`: Optional PIN to protect all `/api/*` routes (exempts `/api/health` and `/api/fyers/callback`).

> **Note:** `vercel.json` (`regions: ["bom1"]` Mumbai, `excludeFiles`) and `.vercelignore` automatically strip heavy unused `fyers-apiv3` transitive packages (`sphinx`, `boto3`, `botocore`, `s3transfer`, `setuptools`), `openpyxl` (falls back to CSV), and local caches so `api/index.py` stays well under Vercel's 225 MB Lambda size limit, and `FyersModel` writes logs to `tempfile.gettempdir() + "/"` (`/tmp/` on Vercel). `backend/Dockerfile` and `backend/Procfile` are also included if you prefer splitting the backend onto Koyeb (`VITE_API_BASE_URL` + `CORS_ORIGINS`).

### 3. One-Click Cache Upload (`pj_algo.db`) or CLI Sync to Turso
1. Open the deployed app, enter your `APP_ACCESS_PIN` if prompted, and go to **Fyers & Manual**.
2. In **Cloud & Local Database Sync (`pj_algo.db`)**, click **Upload `pj_algo.db` Cache** (automatically gzip-compressed in browser to stay under Vercel's 4.5 MB limit) and select your local `backend/pj_algo.db` to restore all cached option days, scanned spot days, and expiries into Turso Cloud in one click.
3. Alternatively, sync directly from your terminal:
   ```bash
   TURSO_DATABASE_URL="..." TURSO_AUTH_TOKEN="..." python backend/sync_local_to_turso.py
   ```

---

## Validated Strategy Defaults & Changelog

### Current Validated 1-Lot Defaults (`V5`)
- **Session Window:** `09:19–11:30 IST`
- **Risk-to-Reward (`rr_ratio`):** `1.3`
- **SL Clamp:** `6.0` – `21.0` pts (`min_sl_pts = 6.0`, `max_sl_pts = 21.0`)
- **Breakeven Lock (`be_trigger_r`):** `+1.0R` (`Entry + 1.0 pt`)
- **Candle Quality:** `vwap_body_pct = 0.40`, `close_top_pct = 0.40`, `allow_wick_vwap_cut = true`
- **Trade Cap:** `max_trades_per_day = 2` with `stop_after_first_win = true`
- **Bias Gate:** `require_futures_vwap = true` (`SIDE`), `skip_neutral_days = true`, `require_spot_or_breakout = false`
- **1-Lot Partial/Lock:** `book_partial_at_1r = false`, `lock_half_r_at_1r = false`

### Changelog
- **v1.0 (2026-12-27):**
  - Completed **248-day** 2026 NIFTY expired options cache & backtest (`187` directional days after skipping `NEUTRAL`).
  - Validated 1-lot (`65` qty) configuration: **`66.84%` Win Rate**, **`+1,277.98 pts`** (`+₹83,068.70` gross P&L), **`₹6,554.60` Max Drawdown**, and **`2.23` Profit Factor**.
  - **Added `AKAL VWAP Strike` (`VWAP Strike`, `PJ_Option_VWAP_V11_Buyer_V5.pine`) & `Market Compass` (`Compass`, `Dhan_NIFTY_V11.txt`)** indicator names, added **`916 Fibonacci (1m Opening Breakout)`** (`FIB_916` + `AKAL_916_Fibonacci.pine`) to **Expired Options Backtester**, upgraded `Backtest Lab` to fetch real 5m FYERS historical candles (cached in `underlying_5m_cache`) + run **`AKAL VWAP Strike (Real Cached Options)`**, hardened `ChartInspector` with timestamp sanitization & `ChartErrorBoundary`, and made the entire UI mobile-responsive (collapsible slide-over drawer, horizontally scrollable mobile ticker strip, and responsive grids/tables).
  - Added TradingView-formatted `tv_expiry` / `tv_symbol` columns and one-click symbol copy in the Trade Log and CSV exports.
  - Upgraded **Live Scanner** into a real-time `V5` Co-Pilot (Morning Futures VWAP BIAS card with `Yet to Decide` before `09:20`, `MARKET CLOSED — Last Session` after hours, and `SKIP (No Strike)` on choppy days; live Option `V5` entry scanner with audio beep + visual alert; `Max 2 / Stop After 1st Win` discipline tracker), added a live top-header ticker strip (`NIFTY 50`, `SENSEX`, `NIFTY FUT` via `GET /api/market/live-header`) with a global **`MARKET OPEN` / `MARKET CLOSED`** IST status pill, added **`PAPER (Simulated)` / `LIVE (Real FYERS Orders)`** safety badge, updated app branding to **AK Algo**, and added **Cumulative Equity Curve** & **Monthly Net P&L Breakdown** charts to **Expired Options Backtester**.
