import React, { useMemo, useState } from 'react';
import {
  Activity,
  ArrowDown,
  ArrowUp,
  ArrowUpDown,
  BarChart3,
  Download,
  FileSpreadsheet,
  LineChart,
  Play,
  Search,
  TrendingDown,
  TrendingUp,
} from 'lucide-react';
import { api } from '../api';
import type { BacktestParams, BacktestResponse, BacktestTrade } from '../types';

interface Props {
  backtest: BacktestResponse | null;
  loading: boolean;
  progress?: { percent: number; message: string } | null;
  error?: string | null;
  params: BacktestParams;
  onParamsChange: (p: BacktestParams) => void;
  onRunBacktest: () => void;
  onViewOnChart: (trade: BacktestTrade) => void;
  onOpenExpiredOptions?: () => void;
}

type FilterTab = 'ALL' | 'WIN' | 'LOSS' | 'CE' | 'PE';
type SortKey = 'date' | 'side' | 'trigger_setup' | 'gap_pct' | 'entry_spot' | 'exit_reason' | 'net_pnl';
type SortDir = 'asc' | 'desc';

function formatInr(val: number): string {
  const sign = val < 0 ? '-' : '';
  return `${sign}₹${Math.abs(val).toLocaleString('en-IN', {
    minimumFractionDigits: 0,
    maximumFractionDigits: 2,
  })}`;
}

export const DashboardBacktest: React.FC<Props> = ({
  backtest,
  loading,
  progress,
  error,
  params,
  onParamsChange,
  onRunBacktest,
  onViewOnChart,
  onOpenExpiredOptions,
}) => {
  const [filterTab, setFilterTab] = useState<FilterTab>('ALL');
  const [search, setSearch] = useState('');
  const [sortKey, setSortKey] = useState<SortKey>('date');
  const [sortDir, setSortDir] = useState<SortDir>('desc');

  const handleSort = (key: SortKey) => {
    if (sortKey === key) {
      setSortDir((prev) => (prev === 'asc' ? 'desc' : 'asc'));
    } else {
      setSortKey(key);
      setSortDir(key === 'date' || key === 'net_pnl' ? 'desc' : 'asc');
    }
  };

  const renderSortIcon = (key: SortKey) => {
    if (sortKey !== key) return <ArrowUpDown className="inline h-3 w-3 opacity-40" />;
    return sortDir === 'asc' ? (
      <ArrowUp className="inline h-3 w-3 text-emerald-400" />
    ) : (
      <ArrowDown className="inline h-3 w-3 text-emerald-400" />
    );
  };

  const filteredTrades = useMemo(() => {
    if (!backtest?.trades) return [];
    const filtered = backtest.trades.filter((t) => {
      if (filterTab === 'WIN' && t.net_pnl <= 0) return false;
      if (filterTab === 'LOSS' && t.net_pnl > 0) return false;
      if (filterTab === 'CE' && t.side !== 'CE') return false;
      if (filterTab === 'PE' && t.side !== 'PE') return false;
      if (search.trim()) {
        const q = search.toLowerCase();
        return (
          t.date.toLowerCase().includes(q) ||
          t.trigger_setup.toLowerCase().includes(q) ||
          t.exit_reason.toLowerCase().includes(q) ||
          t.side.toLowerCase().includes(q)
        );
      }
      return true;
    });

    return [...filtered].sort((a, b) => {
      let cmp = 0;
      switch (sortKey) {
        case 'date':
          cmp = `${a.date} ${a.entry_time}`.localeCompare(`${b.date} ${b.entry_time}`);
          break;
        case 'side':
          cmp = a.side.localeCompare(b.side);
          break;
        case 'trigger_setup':
          cmp = a.trigger_setup.localeCompare(b.trigger_setup);
          break;
        case 'gap_pct':
          cmp = a.gap_pct - b.gap_pct;
          break;
        case 'entry_spot':
          cmp = a.entry_spot - b.entry_spot;
          break;
        case 'exit_reason':
          cmp = a.exit_reason.localeCompare(b.exit_reason);
          break;
        case 'net_pnl':
          cmp = a.net_pnl - b.net_pnl;
          break;
      }
      return sortDir === 'asc' ? cmp : -cmp;
    });
  }, [backtest, filterTab, search, sortKey, sortDir]);

  const summary = backtest?.summary;

  // Equity curve SVG path computation
  const equitySvg = useMemo(() => {
    const pts = backtest?.equity_curve ?? [];
    if (pts.length < 2) return null;
    const w = 680;
    const h = 210;
    const padX = 12;
    const padY = 16;
    const vals = pts.map((p) => p.equity);
    const minV = Math.min(...vals);
    const maxV = Math.max(...vals);
    const range = Math.max(maxV - minV, 1);

    const coords = pts.map((p, idx) => {
      const x = padX + (idx / (pts.length - 1)) * (w - padX * 2);
      const y = h - padY - ((p.equity - minV) / range) * (h - padY * 2);
      return { x, y, ...p };
    });

    const linePath = coords.map((c, i) => `${i === 0 ? 'M' : 'L'} ${c.x.toFixed(1)} ${c.y.toFixed(1)}`).join(' ');
    const areaPath = `${linePath} L ${coords[coords.length - 1].x.toFixed(1)} ${h - padY} L ${coords[0].x.toFixed(1)} ${h - padY} Z`;
    const isPositive = pts[pts.length - 1].equity >= pts[0].equity;
    return { w, h, linePath, areaPath, minV, maxV, isPositive, firstDate: pts[0].date, lastDate: pts[pts.length - 1].date };
  }, [backtest]);

  const maxMonthlyAbs = useMemo(() => {
    const m = backtest?.monthly_pnl ?? [];
    return Math.max(1, ...m.map((x) => Math.abs(x.pnl)));
  }, [backtest]);

  return (
    <div className="space-y-5">
      {/* Synthetic Preview Info Banner (hidden when real FYERS or cached option data is loaded) */}
      {backtest?.data_source === 'DEMO_SYNTHETIC' && (
        <div className="flex items-center gap-2.5 rounded-xl border border-amber-500/30 bg-amber-500/10 px-4 py-2.5 text-xs text-amber-200">
          <span className="rounded bg-amber-500/20 px-1.5 py-0.5 text-[10px] font-bold text-amber-300">
            PREVIEW
          </span>
          <span>
            Simulated Synthetic Preview — Uses synthetic futures/option candles. For real historical NSE/BSE option
            contracts and live V5 backtesting, open the{' '}
            <button
              type="button"
              onClick={onOpenExpiredOptions}
              className="font-semibold text-cyan-300 underline decoration-cyan-400/60 underline-offset-2 transition hover:text-cyan-200"
            >
              Expired Options
            </button>{' '}
            tab.
          </span>
        </div>
      )}

      {/* Top Control Bar */}
      <div className="rounded-xl border border-gray-800 bg-[#111827] p-3.5 shadow-lg sm:p-4">
        <div className="grid grid-cols-1 items-end gap-3 sm:grid-cols-2 lg:grid-cols-6">
          <div className="min-w-0 sm:col-span-2 lg:col-span-2">
            <label className="mb-1 block text-xs font-medium text-gray-400">Strategy</label>
            <select
              value={params.strategy_id ?? 'OPTION_VWAP_V5'}
              onChange={(e) =>
                onParamsChange({
                  ...params,
                  strategy_id: e.target.value as 'AG_VWAP_PA' | 'CANDLE_8_V2' | 'OPTION_VWAP_V4' | 'OPTION_VWAP_V5',
                })
              }
              className="w-full min-w-0 truncate rounded-lg border border-gray-700 bg-[#0B0F19] px-3 py-2 text-sm font-semibold text-amber-400 focus:border-emerald-500 focus:outline-none"
            >
              <option value="OPTION_VWAP_V5">AKAL VWAP Strike (Real Cached Options)</option>
              <option value="AG_VWAP_PA">PJ Futures VWAP &amp; Price Action (Experimental)</option>
              <option value="CANDLE_8_V2">8 Candlestick Reversal V2 (Experimental)</option>
              <option value="OPTION_VWAP_V4">Option VWAP V4 Legacy (Experimental)</option>
            </select>
          </div>
          <div className="min-w-0">
            <label className="mb-1 block text-xs font-medium text-gray-400">Capital (₹)</label>
            <input
              type="number"
              value={params.capital}
              onChange={(e) => onParamsChange({ ...params, capital: Number(e.target.value) || 100000 })}
              className="w-full min-w-0 rounded-lg border border-gray-700 bg-[#0B0F19] px-3 py-2 text-sm text-gray-100 focus:border-emerald-500 focus:outline-none"
            />
          </div>
          <div className="min-w-0">
            <label className="mb-1 block text-xs font-medium text-gray-400">Risk %</label>
            <input
              type="number"
              step="0.25"
              value={params.risk_per_trade_pct}
              onChange={(e) =>
                onParamsChange({ ...params, risk_per_trade_pct: Number(e.target.value) || 1 })
              }
              className="w-full min-w-0 rounded-lg border border-gray-700 bg-[#0B0F19] px-3 py-2 text-sm text-gray-100 focus:border-emerald-500 focus:outline-none"
            />
          </div>
          <div className="min-w-0">
            <label className="mb-1 block text-xs font-medium text-gray-400">R:R Ratio</label>
            <input
              type="number"
              step="0.5"
              value={params.risk_reward_ratio}
              onChange={(e) =>
                onParamsChange({ ...params, risk_reward_ratio: Number(e.target.value) || 1.5 })
              }
              className="w-full min-w-0 rounded-lg border border-gray-700 bg-[#0B0F19] px-3 py-2 text-sm text-gray-100 focus:border-emerald-500 focus:outline-none"
            />
          </div>
          <div className="min-w-0">
            <label className="mb-1 block text-xs font-medium text-gray-400">Lot Size</label>
            <input
              type="number"
              value={params.lot_size}
              onChange={(e) => onParamsChange({ ...params, lot_size: Number(e.target.value) || 65 })}
              className="w-full min-w-0 rounded-lg border border-gray-700 bg-[#0B0F19] px-3 py-2 text-sm text-gray-100 focus:border-emerald-500 focus:outline-none"
            />
          </div>
          <div className="min-w-0">
            <label className="mb-1 block text-xs font-medium text-gray-400">Max Trades / Day</label>
            <select
              value={params.max_trades_per_day}
              onChange={(e) =>
                onParamsChange({ ...params, max_trades_per_day: Number(e.target.value) || 1 })
              }
              className="w-full min-w-0 rounded-lg border border-gray-700 bg-[#0B0F19] px-3 py-2 text-sm text-gray-100 focus:border-emerald-500 focus:outline-none"
            >
              {[1, 2, 3, 4, 5].map((n) => (
                <option key={n} value={n}>
                  {n} {n === 1 ? '(Default)' : ''}
                </option>
              ))}
            </select>
          </div>
          <div className="min-w-0">
            <label className="mb-1 block text-xs font-medium text-gray-400">Start Date (1Y Default)</label>
            <input
              type="date"
              value={params.start_date ?? ''}
              onChange={(e) => onParamsChange({ ...params, start_date: e.target.value || null })}
              className="w-full min-w-0 rounded-lg border border-gray-700 bg-[#0B0F19] px-3 py-2 text-sm text-gray-100 [color-scheme:dark] focus:border-emerald-500 focus:outline-none"
            />
          </div>
          <div className="min-w-0">
            <label className="mb-1 block text-xs font-medium text-gray-400">End Date</label>
            <input
              type="date"
              value={params.end_date ?? ''}
              onChange={(e) => onParamsChange({ ...params, end_date: e.target.value || null })}
              className="w-full min-w-0 rounded-lg border border-gray-700 bg-[#0B0F19] px-3 py-2 text-sm text-gray-100 [color-scheme:dark] focus:border-emerald-500 focus:outline-none"
            />
          </div>

          <div className="flex flex-wrap items-center gap-2 sm:col-span-2 lg:col-span-3">
            <button
              onClick={onRunBacktest}
              disabled={loading}
              className="inline-flex items-center gap-2 rounded-lg bg-emerald-500 px-4 py-2 text-sm font-semibold text-gray-950 transition hover:bg-emerald-400 disabled:opacity-75"
            >
              <Play className="h-4 w-4" />
              {loading
                ? progress
                  ? `Running... ${progress.percent}% (${progress.message})`
                  : 'Running...'
                : params.start_date || params.end_date
                  ? 'Run Custom Backtest'
                  : 'Run 1-Year Backtest'}
            </button>
            <a
              href={api.exportXlsxUrl}
              className="inline-flex items-center gap-1.5 rounded-lg border border-gray-700 bg-[#0B0F19] px-3 py-2 text-xs font-medium text-gray-200 transition hover:border-amber-500/60 hover:text-amber-400"
            >
              <FileSpreadsheet className="h-4 w-4 text-emerald-400" />
              Export Excel
            </a>
            <a
              href={api.exportCsvUrl}
              className="inline-flex items-center gap-1.5 rounded-lg border border-gray-700 bg-[#0B0F19] px-3 py-2 text-xs font-medium text-gray-200 transition hover:border-amber-500/60 hover:text-amber-400"
            >
              <Download className="h-4 w-4 text-cyan-400" />
              CSV
            </a>
          </div>
        </div>
        {error && (
          <div className="mt-2.5 rounded-lg border border-rose-500/40 bg-rose-500/10 px-3 py-2 text-xs text-rose-300">
            {error}
          </div>
        )}
        {backtest && (
          <div className="mt-2.5 flex flex-wrap items-center justify-between gap-2 border-t border-gray-800/70 pt-2 text-xs text-gray-400">
            <div className="flex items-center gap-3">
              <span>
                Dataset:{' '}
                <span className="font-semibold text-cyan-300">
                  {backtest.data_source === 'REAL_CACHED_OPTIONS'
                    ? 'Real Cached Expired Options (0 API calls)'
                    : backtest.data_source === 'FYERS_LIVE' || backtest.data_source === 'FYERS_CACHED'
                      ? `Real FYERS 5m Historical Feed (${backtest.underlying})`
                      : 'Built-in 1-Year Synthetic 5m IST Feed'}
                </span>
              </span>
              <span>•</span>
              <span>{summary?.trading_days ?? 0} Trading Days</span>
            </div>
            {params.strategy_id === 'OPTION_VWAP_V5' && (
              <button
                type="button"
                onClick={onOpenExpiredOptions}
                className="text-[11px] font-medium text-cyan-300 underline underline-offset-2 hover:text-cyan-200"
              >
                Open Full Expired Options Suite →
              </button>
            )}
          </div>
        )}
      </div>

      {/* 6 KPI Cards */}
      <div className="grid grid-cols-2 gap-3 sm:grid-cols-3 lg:grid-cols-6">
        <div className="rounded-xl border border-gray-800 bg-[#111827] p-4">
          <div className="flex items-center justify-between text-xs text-gray-400">
            <span>Net 1-Year P&L</span>
            {(summary?.net_pnl ?? 0) >= 0 ? (
              <TrendingUp className="h-4 w-4 text-emerald-400" />
            ) : (
              <TrendingDown className="h-4 w-4 text-rose-400" />
            )}
          </div>
          <div
            className={`mt-2 text-xl font-bold ${(summary?.net_pnl ?? 0) >= 0 ? 'text-emerald-400' : 'text-rose-400'
              }`}
          >
            {summary ? formatInr(summary.net_pnl) : '—'}
          </div>
          <div className="mt-1 text-xs text-gray-400">
            {summary ? `${summary.net_pnl_pct >= 0 ? '+' : ''}${summary.net_pnl_pct}% ROI` : ''}
          </div>
        </div>

        <div className="rounded-xl border border-gray-800 bg-[#111827] p-4">
          <div className="flex items-center justify-between text-xs text-gray-400">
            <span>Win Rate</span>
            <Activity className="h-4 w-4 text-cyan-400" />
          </div>
          <div className="mt-2 text-xl font-bold text-gray-100">
            {summary ? `${summary.win_rate}%` : '—'}
          </div>
          <div className="mt-1 text-xs text-gray-400">
            {summary ? `${summary.winning_trades}W / ${summary.losing_trades}L` : ''}
          </div>
        </div>

        <div className="rounded-xl border border-gray-800 bg-[#111827] p-4">
          <div className="flex items-center justify-between text-xs text-gray-400">
            <span>Profit Factor</span>
            <BarChart3 className="h-4 w-4 text-amber-400" />
          </div>
          <div className="mt-2 text-xl font-bold text-amber-400">
            {summary ? summary.profit_factor.toFixed(2) : '—'}
          </div>
          <div className="mt-1 text-xs text-gray-400">Gross Win / Loss</div>
        </div>

        <div className="rounded-xl border border-gray-800 bg-[#111827] p-4">
          <div className="flex items-center justify-between text-xs text-gray-400">
            <span>Max Drawdown</span>
            <TrendingDown className="h-4 w-4 text-rose-400" />
          </div>
          <div className="mt-2 text-xl font-bold text-rose-400">
            {summary ? formatInr(summary.max_drawdown) : '—'}
          </div>
          <div className="mt-1 text-xs text-gray-400">
            {summary ? `-${summary.max_drawdown_pct}% Peak-to-Trough` : ''}
          </div>
        </div>

        <div className="rounded-xl border border-gray-800 bg-[#111827] p-4">
          <div className="flex items-center justify-between text-xs text-gray-400">
            <span>Total Trades</span>
            <LineChart className="h-4 w-4 text-purple-400" />
          </div>
          <div className="mt-2 text-xl font-bold text-gray-100">
            {summary ? summary.total_trades : '—'}
          </div>
          <div className="mt-1 text-xs text-gray-400">Max {params.max_trades_per_day} / day rule</div>
        </div>

        <div className="rounded-xl border border-gray-800 bg-[#111827] p-4">
          <div className="flex items-center justify-between text-xs text-gray-400">
            <span>Avg Daily P&L</span>
            <Activity className="h-4 w-4 text-emerald-400" />
          </div>
          <div
            className={`mt-2 text-xl font-bold ${(summary?.avg_daily_pnl ?? 0) >= 0 ? 'text-emerald-400' : 'text-rose-400'
              }`}
          >
            {summary ? formatInr(summary.avg_daily_pnl) : '—'}
          </div>
          <div className="mt-1 text-xs text-gray-400">Per trading session</div>
        </div>
      </div>

      {/* Equity Curve & Monthly P&L */}
      <div className="grid grid-cols-1 gap-4 lg:grid-cols-12">
        <div className="rounded-xl border border-gray-800 bg-[#111827] p-4 lg:col-span-7">
          <div className="mb-3 flex items-center justify-between">
            <div>
              <h3 className="text-sm font-semibold text-gray-100">Cumulative Equity Curve</h3>
              <p className="text-xs text-gray-400">Account growth across 1-year 5m IST sessions</p>
            </div>
            {summary && (
              <span className="rounded-md bg-gray-800 px-2.5 py-1 text-xs font-medium text-gray-200">
                Final: {formatInr(summary.final_capital)}
              </span>
            )}
          </div>
          {equitySvg ? (
            <div>
              <svg viewBox={`0 0 ${equitySvg.w} ${equitySvg.h}`} className="h-52 w-full overflow-visible">
                <defs>
                  <linearGradient id="eqGrad" x1="0" y1="0" x2="0" y2="1">
                    <stop
                      offset="0%"
                      stopColor={equitySvg.isPositive ? '#10B981' : '#F43F5E'}
                      stopOpacity="0.35"
                    />
                    <stop
                      offset="100%"
                      stopColor={equitySvg.isPositive ? '#10B981' : '#F43F5E'}
                      stopOpacity="0.0"
                    />
                  </linearGradient>
                </defs>
                <path d={equitySvg.areaPath} fill="url(#eqGrad)" />
                <path
                  d={equitySvg.linePath}
                  fill="none"
                  stroke={equitySvg.isPositive ? '#10B981' : '#F43F5E'}
                  strokeWidth="2.2"
                />
              </svg>
              <div className="mt-1 flex justify-between text-[11px] text-gray-500">
                <span>{equitySvg.firstDate}</span>
                <span>Min: {formatInr(equitySvg.minV)} • Max: {formatInr(equitySvg.maxV)}</span>
                <span>{equitySvg.lastDate}</span>
              </div>
            </div>
          ) : (
            <div className="flex h-52 items-center justify-center text-sm text-gray-500">
              Run a backtest to view equity curve.
            </div>
          )}
        </div>

        <div className="rounded-xl border border-gray-800 bg-[#111827] p-4 lg:col-span-5">
          <div className="mb-3">
            <h3 className="text-sm font-semibold text-gray-100">Monthly Net P&L Breakdown</h3>
            <p className="text-xs text-gray-400">Net realized P&L after ₹65 round-trip costs</p>
          </div>
          <div className="flex h-52 items-end gap-2 pt-4">
            {(backtest?.monthly_pnl ?? []).map((m) => {
              const pct = Math.max(8, Math.round((Math.abs(m.pnl) / maxMonthlyAbs) * 100));
              const isPos = m.pnl >= 0;
              return (
                <div key={m.month} className="group flex flex-1 flex-col items-center justify-end h-full">
                  <div className="mb-1 text-[10px] font-medium text-gray-400 opacity-0 transition group-hover:opacity-100">
                    {formatInr(m.pnl)}
                  </div>
                  <div className="flex w-full flex-1 items-end justify-center">
                    <div
                      style={{ height: `${pct}%` }}
                      className={`w-full max-w-[26px] rounded-t-md transition-all ${isPos ? 'bg-emerald-500/80 hover:bg-emerald-400' : 'bg-rose-500/80 hover:bg-rose-400'
                        }`}
                      title={`${m.month}: ${formatInr(m.pnl)}`}
                    />
                  </div>
                  <div className="mt-1.5 text-[10px] text-gray-500">{m.month.slice(5)}</div>
                </div>
              );
            })}
          </div>
        </div>
      </div>

      {/* Daily Trade & Entry/Exit Log Table */}
      <div className="rounded-xl border border-gray-800 bg-[#111827] p-4">
        <div className="mb-4 flex flex-wrap items-center justify-between gap-3">
          <div>
            <h3 className="text-sm font-semibold text-gray-100">
              Daily Trade &amp; Entry/Exit Log ({filteredTrades.length})
            </h3>
            <p className="text-xs text-gray-400">
              Click "View on Chart" on any trade to inspect VWAP, EMAs, Stochastic, and exact markers.
            </p>
          </div>
          <div className="flex flex-wrap items-center gap-2">
            <div className="flex rounded-lg border border-gray-700 bg-[#0B0F19] p-0.5 text-xs">
              {(['ALL', 'WIN', 'LOSS', 'CE', 'PE'] as FilterTab[]).map((tab) => (
                <button
                  key={tab}
                  onClick={() => setFilterTab(tab)}
                  className={`rounded-md px-2.5 py-1 font-medium transition ${filterTab === tab
                    ? 'bg-emerald-500 text-gray-950'
                    : 'text-gray-400 hover:text-gray-200'
                    }`}
                >
                  {tab === 'WIN' ? 'Winning' : tab === 'LOSS' ? 'Losing' : tab}
                </button>
              ))}
            </div>
            <div className="relative">
              <Search className="absolute left-2.5 top-2 h-3.5 w-3.5 text-gray-500" />
              <input
                type="text"
                placeholder="Search date, setup..."
                value={search}
                onChange={(e) => setSearch(e.target.value)}
                className="rounded-lg border border-gray-700 bg-[#0B0F19] py-1.5 pl-8 pr-3 text-xs text-gray-200 focus:border-emerald-500 focus:outline-none"
              />
            </div>
          </div>
        </div>

        <div className="w-full max-h-[420px] overflow-x-auto overflow-y-auto">
          <table className="w-full text-left text-xs">
            <thead className="sticky top-0 bg-[#0B0F19] text-gray-400">
              <tr>
                <th
                  onClick={() => handleSort('date')}
                  className="cursor-pointer select-none px-3 py-2.5 font-medium hover:text-gray-200"
                >
                  Date {renderSortIcon('date')}
                </th>
                <th
                  onClick={() => handleSort('side')}
                  className="cursor-pointer select-none px-3 py-2.5 font-medium hover:text-gray-200"
                >
                  Option Strike {renderSortIcon('side')}
                </th>
                <th
                  onClick={() => handleSort('trigger_setup')}
                  className="cursor-pointer select-none px-3 py-2.5 font-medium hover:text-gray-200"
                >
                  Setup Trigger {renderSortIcon('trigger_setup')}
                </th>
                <th
                  onClick={() => handleSort('gap_pct')}
                  className="cursor-pointer select-none px-3 py-2.5 font-medium hover:text-gray-200"
                >
                  Gap % {renderSortIcon('gap_pct')}
                </th>
                <th className="px-3 py-2.5 font-medium">Entry (Fut)</th>
                <th
                  onClick={() => handleSort('entry_spot')}
                  className="cursor-pointer select-none px-3 py-2.5 font-medium hover:text-gray-200"
                >
                  Option Entry / SL / Target {renderSortIcon('entry_spot')}
                </th>
                <th className="px-3 py-2.5 font-medium">Option Exit</th>
                <th
                  onClick={() => handleSort('exit_reason')}
                  className="cursor-pointer select-none px-3 py-2.5 font-medium hover:text-gray-200"
                >
                  Exit Reason {renderSortIcon('exit_reason')}
                </th>
                <th
                  onClick={() => handleSort('net_pnl')}
                  className="cursor-pointer select-none px-3 py-2.5 text-right font-medium hover:text-gray-200"
                >
                  Net P&amp;L {renderSortIcon('net_pnl')}
                </th>
                <th className="px-3 py-2.5 text-right font-medium">Action</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-gray-800/80">
              {filteredTrades.slice(0, 200).map((t) => (
                <tr key={t.id} className="transition hover:bg-gray-800/40">
                  <td className="whitespace-nowrap px-3 py-2.5 font-mono text-gray-200">{t.date}</td>
                  <td className="whitespace-nowrap px-3 py-2.5">
                    <div className="flex items-center gap-1.5">
                      {t.option_strike_label && (
                        <span className="font-mono font-bold text-gray-100">{t.option_strike_label}</span>
                      )}
                      <span
                        className={`rounded px-2 py-0.5 text-[10px] font-semibold ${t.side === 'CE'
                          ? 'bg-emerald-500/15 text-emerald-400'
                          : 'bg-rose-500/15 text-rose-400'
                          }`}
                      >
                        BUY {t.side}
                      </span>
                    </div>
                  </td>
                  <td className="px-3 py-2.5 text-gray-200">{t.trigger_setup}</td>
                  <td className="whitespace-nowrap px-3 py-2.5 font-mono text-gray-300">
                    {t.gap_pct >= 0 ? '+' : ''}
                    {t.gap_pct}%
                  </td>
                  <td className="whitespace-nowrap px-3 py-2.5 font-mono text-gray-300">
                    {t.entry_time} ({t.entry_spot})
                  </td>
                  <td className="whitespace-nowrap px-3 py-2.5 font-mono text-gray-300">
                    {t.option_entry != null ? (
                      <div>
                        <div>
                          ₹{t.option_entry} / <span className="text-rose-400">₹{t.option_sl}</span> /{' '}
                          <span className="text-emerald-400">₹{t.option_target}</span>
                        </div>
                        {t.sl_method && (
                          <div className="mt-0.5 flex items-center gap-1.5 text-[10px]">
                            <span
                              className={`rounded px-1.5 py-0.2 font-sans font-medium ${t.sl_method === '50% Big-Bar / VWAP SL'
                                ? 'bg-amber-500/15 text-amber-400'
                                : t.sl_method === 'Capped Risk SL'
                                  ? 'bg-rose-500/15 text-rose-400'
                                  : 'bg-cyan-500/15 text-cyan-400'
                                }`}
                            >
                              {t.sl_method}
                            </span>
                            {t.sl_points != null && t.target_points != null && (
                              <span className="text-gray-400">
                                (-{t.sl_points} / +{t.target_points} pts)
                              </span>
                            )}
                          </div>
                        )}
                      </div>
                    ) : (
                      <>
                        {t.entry_spot} / <span className="text-rose-400">{t.sl_spot}</span> /{' '}
                        <span className="text-emerald-400">{t.target_spot}</span>
                      </>
                    )}
                  </td>
                  <td className="whitespace-nowrap px-3 py-2.5 font-mono text-gray-300">
                    {t.exit_time} ({t.option_exit != null ? `₹${t.option_exit}` : t.exit_spot})
                  </td>
                  <td className="px-3 py-2.5">
                    <span className="rounded bg-gray-800 px-2 py-0.5 text-[11px] text-gray-300">
                      {t.exit_reason}
                    </span>
                  </td>
                  <td
                    className={`whitespace-nowrap px-3 py-2.5 text-right font-mono font-semibold ${t.net_pnl >= 0 ? 'text-emerald-400' : 'text-rose-400'
                      }`}
                  >
                    {formatInr(t.net_pnl)}
                  </td>
                  <td className="whitespace-nowrap px-3 py-2.5 text-right">
                    <button
                      onClick={() => onViewOnChart(t)}
                      className="rounded-md border border-amber-500/40 bg-amber-500/10 px-2.5 py-1 text-[11px] font-medium text-amber-400 transition hover:bg-amber-500/20"
                    >
                      View on Chart
                    </button>
                  </td>
                </tr>
              ))}
              {filteredTrades.length === 0 && (
                <tr>
                  <td colSpan={10} className="py-8 text-center text-gray-500">
                    No trades match the current filter.
                  </td>
                </tr>
              )}
            </tbody>
          </table>
        </div>
      </div>
    </div>
  );
};
