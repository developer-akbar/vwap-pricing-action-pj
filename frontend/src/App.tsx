import React, { useEffect, useMemo, useState } from 'react';
import {
  Activity,
  BookOpen,
  CandlestickChart,
  History,
  LayoutDashboard,
  Menu,
  Radio,
  ShieldCheck,
  TrendingUp,
  Wifi,
  WifiOff,
  X,
} from 'lucide-react';
import { api, APP_PIN_STORAGE_KEY } from './api';
import { ChartInspector } from './components/ChartInspector';
import { Class7Backtester } from './components/Class7Backtester';
import { DashboardBacktest } from './components/DashboardBacktest';
import { ExpiredOptionsBacktester } from './components/ExpiredOptionsBacktester';
import { Fib916Backtester } from './components/Fib916Backtester';
import { FyersSetupManual } from './components/FyersSetupManual';
import { LiveScanner } from './components/LiveScanner';
import type {
  BacktestParams,
  BacktestResponse,
  BacktestTrade,
  FyersStatus,
  LiveHeaderResponse,
  TradeMode,
  UnderlyingSymbol,
} from './types';

type PageId = 'DASHBOARD' | 'CHART' | 'EXPIRED_BT' | 'FIB_916' | 'CLASS7' | 'SCANNER' | 'SETUP';

class ChartErrorBoundary extends React.Component<
  { children: React.ReactNode; onReset: () => void },
  { hasError: boolean; message: string }
> {
  constructor(props: { children: React.ReactNode; onReset: () => void }) {
    super(props);
    this.state = { hasError: false, message: '' };
  }
  static getDerivedStateFromError(error: Error) {
    return { hasError: true, message: error?.message || 'Unexpected chart error' };
  }
  render() {
    if (this.state.hasError) {
      return (
        <div className="rounded-xl border border-rose-500/40 bg-[#111827] p-6 text-center">
          <div className="text-sm font-bold text-rose-300">Chart Inspector Recovery</div>
          <p className="mt-1 text-xs text-gray-400">{this.state.message}</p>
          <button
            type="button"
            onClick={() => {
              this.setState({ hasError: false, message: '' });
              this.props.onReset();
            }}
            className="mt-4 rounded-lg bg-emerald-500 px-4 py-2 text-xs font-semibold text-gray-950 hover:bg-emerald-400"
          >
            Return to Backtest Lab
          </button>
        </div>
      );
    }
    return this.props.children;
  }
}

function isIndianMarketOpenIst(): boolean {
  const parts = new Intl.DateTimeFormat('en-US', {
    timeZone: 'Asia/Kolkata',
    weekday: 'short',
    hour: '2-digit',
    minute: '2-digit',
    hour12: false,
  }).formatToParts(new Date());
  const weekday = parts.find((p) => p.type === 'weekday')?.value ?? '';
  if (weekday === 'Sat' || weekday === 'Sun') return false;
  const hh = Number(parts.find((p) => p.type === 'hour')?.value ?? 0);
  const mm = Number(parts.find((p) => p.type === 'minute')?.value ?? 0);
  const mins = hh * 60 + mm;
  return mins >= 9 * 60 + 15 && mins <= 15 * 60 + 30;
}

export function App() {
  const [page, setPage] = useState<PageId>('DASHBOARD');
  const [activeFuturesSymbol, setActiveFuturesSymbol] = useState<string>('NSE:NIFTY26DECFUT');
  const [underlying, setUnderlying] = useState<UnderlyingSymbol>('NSE:NIFTY26DECFUT');
  const [mode, setMode] = useState<TradeMode>('PAPER');
  const [fyersStatus, setFyersStatus] = useState<FyersStatus | null>(null);
  const [backtest, setBacktest] = useState<BacktestResponse | null>(null);
  const [loadingBt, setLoadingBt] = useState(false);
  const [btProgress, setBtProgress] = useState<{ percent: number; message: string } | null>(null);
  const [btError, setBtError] = useState<string | null>(null);

  const [params, setParams] = useState<BacktestParams>({
    underlying: 'NSE:NIFTY26DECFUT',
    capital: 100000,
    max_trades_per_day: 1,
    max_daily_loss_pct: 2.0,
    risk_per_trade_pct: 1.0,
    risk_reward_ratio: 1.5,
    lot_size: 65,
    atm_delta: 0.5,
    round_trip_cost: 65,
    strategy_id: 'OPTION_VWAP_V5',
    start_date: null,
    end_date: null,
  });

  const [selectedDate, setSelectedDate] = useState<string>('');
  const [selectedTrade, setSelectedTrade] = useState<BacktestTrade | null>(null);
  const [liveHeader, setLiveHeader] = useState<LiveHeaderResponse | null>(null);
  const [pinModalOpen, setPinModalOpen] = useState(false);
  const [pinInput, setPinInput] = useState('');
  const [mobileMenuOpen, setMobileMenuOpen] = useState(false);

  useEffect(() => {
    const onUnauthorized = () => setPinModalOpen(true);
    window.addEventListener('ak-algo-unauthorized', onUnauthorized);
    return () => window.removeEventListener('ak-algo-unauthorized', onUnauthorized);
  }, []);

  const handleSavePin = (e: React.FormEvent) => {
    e.preventDefault();
    if (!pinInput.trim()) return;
    window.localStorage.setItem(APP_PIN_STORAGE_KEY, pinInput.trim());
    setPinModalOpen(false);
    setPinInput('');
    window.location.reload();
  };

  useEffect(() => {
    const loadHeader = () => {
      api.getLiveHeader().then(setLiveHeader).catch(() => { });
    };
    loadHeader();
    const timer = setInterval(() => {
      if (liveHeader?.is_market_hours !== false) {
        loadHeader();
      }
    }, 5000);
    return () => clearInterval(timer);
  }, [liveHeader?.is_market_hours]);

  useEffect(() => {
    api
      .getFyersStatus()
      .then((st) => {
        setFyersStatus(st);
        if (st.active_nifty_futures) {
          setActiveFuturesSymbol(st.active_nifty_futures);
          setUnderlying(st.active_nifty_futures);
          setParams((prev) => ({ ...prev, underlying: st.active_nifty_futures! }));
        }
      })
      .catch(() => { });
    setLoadingBt(true);
    api
      .getLatestBacktest()
      .then((res) => {
        setBacktest(res);
        if (res.equity_curve.length > 0) {
          setSelectedDate(res.equity_curve[res.equity_curve.length - 1].date);
        }
      })
      .finally(() => setLoadingBt(false));
  }, []);

  const handleUnderlyingChange = (sym: UnderlyingSymbol) => {
    setUnderlying(sym);
    const defaultLot = sym.includes('BANK') ? 30 : 65;
    setParams((prev) => ({ ...prev, underlying: sym, lot_size: defaultLot }));
  };

  const handleRunBacktest = async () => {
    setLoadingBt(true);
    setBtError(null);
    setBtProgress({ percent: 2, message: 'Starting backtest...' });
    try {
      await api.runBacktest({ ...params, underlying });
      const pollInterval = setInterval(async () => {
        try {
          const prog = await api.getBacktestProgress();
          setBtProgress({ percent: prog.percent, message: prog.message });
          if (prog.status === 'completed') {
            clearInterval(pollInterval);
            const res = await api.getLatestBacktest();
            setBacktest(res);
            if (res.trades.length > 0) {
              setSelectedDate(res.trades[res.trades.length - 1].date);
            } else if (res.equity_curve.length > 0) {
              setSelectedDate(res.equity_curve[res.equity_curve.length - 1].date);
            }
            setLoadingBt(false);
            setBtProgress(null);
          } else if (prog.status === 'error') {
            clearInterval(pollInterval);
            setBtError(prog.message || 'Backtest failed');
            setLoadingBt(false);
            setBtProgress(null);
          }
        } catch (err) {
          clearInterval(pollInterval);
          setBtError(err instanceof Error ? err.message : 'Progress polling failed');
          setLoadingBt(false);
          setBtProgress(null);
        }
      }, 1500);
    } catch (err) {
      setBtError(err instanceof Error ? err.message : 'Failed to start backtest');
      setLoadingBt(false);
      setBtProgress(null);
    }
  };

  const handleModeToggle = async (newMode: TradeMode) => {
    setMode(newMode);
    await api.setScannerMode(newMode, underlying).catch(() => { });
  };

  const handleViewOnChart = (trade: BacktestTrade) => {
    setSelectedTrade(trade);
    setSelectedDate(trade.date);
    setPage('CHART');
  };

  const availableDates = useMemo(() => {
    if (!backtest?.equity_curve) return [];
    return [...backtest.equity_curve.map((e) => e.date)].reverse();
  }, [backtest]);

  const navItems: { id: PageId; label: string; icon: React.ReactNode }[] = [
    { id: 'DASHBOARD', label: 'Backtest Lab', icon: <LayoutDashboard className="h-4 w-4" /> },
    { id: 'CHART', label: 'Chart Inspector', icon: <CandlestickChart className="h-4 w-4" /> },
    { id: 'EXPIRED_BT', label: 'AKAL VWAP Strike (5m)', icon: <History className="h-4 w-4" /> },
    { id: 'FIB_916', label: '916 Fibonacci (1m)', icon: <TrendingUp className="h-4 w-4" /> },
    { id: 'CLASS7', label: '916 Fibonacci – Class 7', icon: <TrendingUp className="h-4 w-4 text-emerald-400" /> },
    { id: 'SCANNER', label: 'Live Scanner', icon: <Radio className="h-4 w-4" /> },
    { id: 'SETUP', label: 'Fyers & Manual', icon: <BookOpen className="h-4 w-4" /> },
  ];

  return (
    <div className="flex min-h-screen w-full overflow-x-hidden bg-[#0B0F19] text-gray-100">
      {/* Desktop Left Sidebar */}
      <aside className="hidden w-60 shrink-0 flex-col border-r border-gray-800 bg-[#111827] md:flex">
        <div className="border-b border-gray-800 px-4 py-4">
          <div className="flex items-center gap-2.5">
            <div className="flex h-9 w-9 items-center justify-center rounded-lg bg-emerald-500/15 text-emerald-400">
              <Activity className="h-5 w-5" />
            </div>
            <div>
              <div className="text-sm font-bold tracking-tight text-white">AK Algo</div>
              <div className="text-[11px] font-medium text-amber-400">VWAP &amp; Price Action</div>
            </div>
          </div>
        </div>

        <nav className="flex-1 space-y-1 p-3">
          {navItems.map((item) => (
            <button
              key={item.id}
              onClick={() => setPage(item.id)}
              className={`flex w-full items-center gap-3 rounded-lg px-3 py-2.5 text-xs font-medium transition ${page === item.id
                ? 'bg-emerald-500/15 text-emerald-400 border border-emerald-500/30'
                : 'text-gray-400 hover:bg-gray-800/60 hover:text-gray-100'
                }`}
            >
              {item.icon}
              {item.label}
            </button>
          ))}
        </nav>

        <div className="border-t border-gray-800 p-4 text-[11px] text-gray-400">
          <div className="flex items-center gap-1.5 text-gray-300">
            <ShieldCheck className="h-3.5 w-3.5 text-emerald-400" />
            <span>5m IST • EOD 15:15</span>
          </div>
          <div className="mt-1 text-gray-500">
            Max {params.max_trades_per_day} Trade{params.max_trades_per_day > 1 ? 's' : ''}/Day • 2% Daily Cap
          </div>
        </div>
      </aside>

      {/* Mobile Slide-Over Navigation Drawer */}
      {mobileMenuOpen && (
        <div className="fixed inset-0 z-50 flex md:hidden">
          <div
            className="fixed inset-0 bg-black/70 backdrop-blur-xs"
            onClick={() => setMobileMenuOpen(false)}
          />
          <aside className="relative z-10 flex w-64 max-w-[80vw] flex-col border-r border-gray-800 bg-[#111827] shadow-2xl">
            <div className="flex items-center justify-between border-b border-gray-800 px-4 py-3.5">
              <div className="flex items-center gap-2.5">
                <div className="flex h-8 w-8 items-center justify-center rounded-lg bg-emerald-500/15 text-emerald-400">
                  <Activity className="h-4 w-4" />
                </div>
                <div>
                  <div className="text-sm font-bold tracking-tight text-white">AK Algo</div>
                  <div className="text-[10px] font-medium text-amber-400">VWAP &amp; Price Action</div>
                </div>
              </div>
              <button
                type="button"
                onClick={() => setMobileMenuOpen(false)}
                aria-label="Close navigation menu"
                className="rounded-lg p-1.5 text-gray-400 hover:bg-gray-800 hover:text-white"
              >
                <X className="h-5 w-5" />
              </button>
            </div>
            <nav className="flex-1 space-y-1 p-3">
              {navItems.map((item) => (
                <button
                  key={item.id}
                  onClick={() => {
                    setPage(item.id);
                    setMobileMenuOpen(false);
                  }}
                  className={`flex w-full items-center gap-3 rounded-lg px-3 py-2.5 text-xs font-medium transition ${page === item.id
                    ? 'bg-emerald-500/15 text-emerald-400 border border-emerald-500/30'
                    : 'text-gray-400 hover:bg-gray-800/60 hover:text-gray-100'
                    }`}
                >
                  {item.icon}
                  {item.label}
                </button>
              ))}
            </nav>
            <div className="border-t border-gray-800 p-4 text-[11px] text-gray-400">
              <div className="flex items-center gap-1.5 text-gray-300">
                <ShieldCheck className="h-3.5 w-3.5 text-emerald-400" />
                <span>5m IST • EOD 15:15</span>
              </div>
            </div>
          </aside>
        </div>
      )}

      {/* Main Content */}
      <div className="flex min-w-0 flex-1 flex-col overflow-hidden">
        {/* Top Status Bar */}
        <header className="w-full space-y-2 border-b border-gray-800 bg-[#111827]/95 px-3 py-2.5 md:space-y-2.5 md:px-6 md:py-3">
          {/* Line 1: Hamburger (mobile) + Title + Market Open/Closed Pill (+ Desktop Ticker) */}
          <div className="flex items-center justify-between gap-2 md:gap-3">
            <div className="flex min-w-0 items-center gap-2.5">
              <button
                type="button"
                onClick={() => setMobileMenuOpen(true)}
                aria-label="Open navigation menu"
                className="inline-flex h-9 w-9 shrink-0 items-center justify-center rounded-lg border border-gray-700 bg-[#0B0F19] text-gray-200 hover:border-emerald-500/50 md:hidden"
              >
                <Menu className="h-4 w-4" />
              </button>
              <div className="min-w-0">
                <h1 className="truncate text-sm font-bold tracking-tight text-white md:text-base">
                  <span className="md:hidden">AK Algo</span>
                  <span className="hidden md:inline">AK Algo — VWAP &amp; Price Action Studio</span>
                </h1>
                <p className="hidden truncate text-[11px] text-gray-400 sm:block">
                  Intraday Indian Index Options • Fyers API v3 • 1-Year Backtester
                </p>
              </div>
            </div>

            <div className="flex shrink-0 items-center gap-3">
              {/* Desktop inline ticker */}
              {liveHeader && liveHeader.items.some((q) => q.ltp > 0) && (
                <div className="hidden items-center gap-3 overflow-x-auto whitespace-nowrap rounded-xl border border-gray-800 bg-[#0B0F19] px-3.5 py-1.5 lg:flex">
                  {liveHeader.items.map((q) => {
                    const isUp = q.change >= 0;
                    return (
                      <div
                        key={q.symbol}
                        className="flex shrink-0 items-center gap-2 whitespace-nowrap border-r border-gray-800 pr-3 last:border-r-0 last:pr-0 text-xs tabular-nums"
                        title={`${q.symbol} • Updated ${liveHeader.updated_at}`}
                      >
                        <span className="font-semibold text-gray-300">{q.label}</span>
                        <span className="font-mono font-bold text-white">
                          {q.ltp.toLocaleString('en-IN', { minimumFractionDigits: 2, maximumFractionDigits: 2 })}
                        </span>
                        <span
                          className={`rounded px-1.5 py-0.5 font-mono text-[10px] font-semibold ${
                            isUp ? 'bg-emerald-500/15 text-emerald-400' : 'bg-rose-500/15 text-rose-400'
                          }`}
                        >
                          {isUp ? '+' : ''}{q.change.toFixed(2)} ({isUp ? '+' : ''}{q.change_pct.toFixed(2)}%)
                        </span>
                      </div>
                    );
                  })}
                </div>
              )}

              {(() => {
                const isMarketOpen = liveHeader?.is_market_hours ?? isIndianMarketOpenIst();
                return (
                  <span
                    title="NSE / BSE Market Hours: Mon–Fri 09:15–15:30 IST"
                    className={`inline-flex shrink-0 items-center gap-1.5 whitespace-nowrap rounded-full border px-2.5 py-1 text-[10px] font-bold tracking-wide md:px-3 md:text-[11px] ${
                      isMarketOpen
                        ? 'border-emerald-500/40 bg-emerald-500/15 text-emerald-300'
                        : 'border-amber-500/30 bg-slate-800/80 text-amber-300'
                    }`}
                  >
                    <span
                      className={`h-2 w-2 rounded-full ${
                        isMarketOpen ? 'animate-pulse bg-emerald-400' : 'bg-amber-400'
                      }`}
                    />
                    {isMarketOpen ? 'MARKET OPEN' : 'MARKET CLOSED'}
                  </span>
                );
              })()}
            </div>
          </div>

          {/* Line 2 (Mobile & Tablet): Horizontal Scrollable Ticker Strip */}
          {liveHeader && liveHeader.items.some((q) => q.ltp > 0) && (
            <div className="flex flex-nowrap items-center gap-2 overflow-x-auto pb-1 lg:hidden">
              {liveHeader.items.map((q) => {
                const isUp = q.change >= 0;
                return (
                  <div
                    key={q.symbol}
                    className="flex shrink-0 items-center gap-1.5 whitespace-nowrap rounded-lg border border-gray-800 bg-[#0B0F19] px-2.5 py-1 text-[11px] tabular-nums"
                  >
                    <span className="font-semibold text-gray-300">{q.label}</span>
                    <span className="font-mono font-bold text-white">
                      {q.ltp.toLocaleString('en-IN', { minimumFractionDigits: 2, maximumFractionDigits: 2 })}
                    </span>
                    <span
                      className={`rounded px-1 py-0.5 font-mono text-[10px] font-semibold ${
                        isUp ? 'bg-emerald-500/15 text-emerald-400' : 'bg-rose-500/15 text-rose-400'
                      }`}
                    >
                      {isUp ? '+' : ''}{q.change_pct.toFixed(2)}%
                    </span>
                  </div>
                );
              })}
            </div>
          )}

          {/* Line 3: Compact Control Strip (Full-width stack on mobile, right-aligned on desktop) */}
          <div className="flex flex-wrap items-center justify-between gap-2 border-t border-gray-800/80 pt-2 md:justify-end md:gap-2.5 md:pt-2.5">
            {/* Underlying Selector */}
            <select
              value={underlying}
              onChange={(e) => handleUnderlyingChange(e.target.value as UnderlyingSymbol)}
              className="h-8 w-full rounded-lg border border-gray-700 bg-[#0B0F19] px-3 text-xs font-semibold text-gray-100 focus:border-emerald-500 focus:outline-none sm:w-auto"
            >
              <option value={activeFuturesSymbol}>
                {activeFuturesSymbol.replace('NSE:', '')} (Futures • True Vol)
              </option>
              <option value="NSE:NIFTY50-INDEX">NIFTY 50 (Spot)</option>
              <option value="NSE:BANKNIFTY-INDEX">BANKNIFTY (Spot)</option>
            </select>

            <div className="flex flex-wrap items-center gap-2">
              {/* PAPER vs LIVE Switch + Safety Badge */}
              <div className="flex h-8 items-center gap-2">
                <div className="flex h-8 items-center rounded-lg border border-gray-700 bg-[#0B0F19] p-0.5 text-xs">
                  <button
                    onClick={() => handleModeToggle('PAPER')}
                    title="PAPER (Simulated): No real orders are sent to FYERS"
                    className={`h-full rounded-md px-2.5 font-semibold transition sm:px-3 ${mode === 'PAPER'
                      ? 'bg-emerald-500 text-gray-950'
                      : 'text-gray-400 hover:text-gray-200'
                      }`}
                  >
                    PAPER
                  </button>
                  <button
                    onClick={() => handleModeToggle('LIVE')}
                    title="LIVE (Real FYERS Orders): Sends real intraday orders to FYERS"
                    className={`h-full rounded-md px-2.5 font-semibold transition sm:px-3 ${mode === 'LIVE' ? 'bg-rose-500 text-white' : 'text-gray-400 hover:text-gray-200'
                      }`}
                  >
                    LIVE
                  </button>
                </div>
                <span
                  title={mode === 'LIVE' ? 'Real intraday orders armed on FYERS' : 'Simulated execution only — no real orders'}
                  className={`inline-flex h-8 items-center whitespace-nowrap rounded-lg border px-2 text-[10px] font-semibold sm:px-2.5 sm:text-[11px] ${
                    mode === 'LIVE'
                      ? 'border-rose-500/50 bg-rose-500/15 text-rose-300'
                      : 'border-emerald-500/30 bg-emerald-500/10 text-emerald-300'
                  }`}
                >
                  {mode === 'LIVE' ? 'LIVE (Real Orders)' : 'PAPER (Simulated)'}
                </span>
              </div>

              {/* Fyers Connection Badge */}
              <button
                onClick={() => setPage('SETUP')}
                className={`inline-flex h-8 shrink-0 items-center gap-1.5 whitespace-nowrap rounded-lg border px-2.5 text-xs font-medium transition sm:px-3 ${fyersStatus?.has_token
                  ? 'border-emerald-500/40 bg-emerald-500/10 text-emerald-400'
                  : 'border-amber-500/40 bg-amber-500/10 text-amber-400'
                  }`}
              >
                {fyersStatus?.has_token ? (
                  <>
                    <Wifi className="h-3.5 w-3.5" />
                    Fyers Connected
                  </>
                ) : (
                  <>
                    <WifiOff className="h-3.5 w-3.5" />
                    Connect Fyers
                  </>
                )}
              </button>
            </div>
          </div>
        </header>

        {/* Page Body */}
        <main className="flex-1 overflow-y-auto p-3 sm:p-4 md:p-6">
          {page === 'DASHBOARD' && (
            <DashboardBacktest
              backtest={backtest}
              loading={loadingBt}
              progress={btProgress}
              error={btError}
              params={params}
              onParamsChange={setParams}
              onRunBacktest={handleRunBacktest}
              onViewOnChart={handleViewOnChart}
              onOpenExpiredOptions={() => setPage('EXPIRED_BT')}
            />
          )}
          {page === 'CHART' && (
            <ChartErrorBoundary onReset={() => setPage('DASHBOARD')}>
              <ChartInspector
                underlying={underlying}
                selectedDate={selectedDate}
                selectedTrade={selectedTrade}
                availableDates={availableDates}
                onDateChange={setSelectedDate}
              />
            </ChartErrorBoundary>
          )}
          {page === 'EXPIRED_BT' && <ExpiredOptionsBacktester />}
          {page === 'FIB_916' && <Fib916Backtester />}
          {page === 'CLASS7' && <Class7Backtester />}
          {page === 'SCANNER' && <LiveScanner underlying={underlying} mode={mode} />}
          {page === 'SETUP' && <FyersSetupManual onStatusUpdated={setFyersStatus} />}
        </main>
      </div>

      {/* Access PIN Lock Screen Modal (when APP_ACCESS_PIN returns 401) */}
      {pinModalOpen && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/75 p-4 backdrop-blur-sm">
          <form
            onSubmit={handleSavePin}
            className="w-full max-w-sm space-y-4 rounded-2xl border border-gray-800 bg-[#111827] p-6 shadow-2xl"
          >
            <div className="flex items-center gap-2.5">
              <div className="flex h-9 w-9 items-center justify-center rounded-lg bg-amber-500/15 text-amber-400">
                <ShieldCheck className="h-5 w-5" />
              </div>
              <div>
                <h2 className="text-sm font-bold text-white">AK Algo — Enter Access PIN</h2>
                <p className="text-[11px] text-gray-400">Protected cloud backend. Enter PIN to unlock.</p>
              </div>
            </div>
            <input
              type="password"
              autoFocus
              placeholder="Enter Access PIN..."
              value={pinInput}
              onChange={(e) => setPinInput(e.target.value)}
              className="w-full rounded-lg border border-gray-700 bg-[#0B0F19] px-3 py-2 text-sm text-white focus:border-emerald-500 focus:outline-none"
            />
            <button
              type="submit"
              className="w-full rounded-lg bg-emerald-500 py-2 text-xs font-bold text-gray-950 transition hover:bg-emerald-400"
            >
              Unlock AK Algo
            </button>
          </form>
        </div>
      )}
    </div>
  );
}

export default App;
