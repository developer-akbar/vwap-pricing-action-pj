import React, { useCallback, useEffect, useState } from 'react';
import {
  Activity,
  AlertOctagon,
  BarChart2,
  CheckCircle2,
  Clock,
  RefreshCw,
  ShieldAlert,
  TrendingDown,
  TrendingUp,
  XCircle,
} from 'lucide-react';
import { api } from '../api';
import type { ScannerStatus, TradeMode, UnderlyingSymbol } from '../types';

interface Props {
  underlying: UnderlyingSymbol;
  mode: TradeMode;
}

function getNext5MinCountdown(): string {
  const now = new Date();
  const secs = now.getMinutes() * 60 + now.getSeconds();
  const rem = 300 - (secs % 300);
  const mm = String(Math.floor(rem / 60)).padStart(2, '0');
  const ss = String(rem % 60).padStart(2, '0');
  return `${mm}:${ss}`;
}

export const LiveScanner: React.FC<Props> = ({ underlying, mode }) => {
  const [status, setStatus] = useState<ScannerStatus | null>(null);
  const [loading, setLoading] = useState(false);
  const [autoRefresh, setAutoRefresh] = useState(true);
  const [maxTradesPerDay, setMaxTradesPerDay] = useState<number>(1);
  const [countdown, setCountdown] = useState(getNext5MinCountdown());

  const fetchStatus = useCallback(async () => {
    setLoading(true);
    try {
      const data = await api.getScannerStatus(underlying, maxTradesPerDay);
      setStatus(data);
    } finally {
      setLoading(false);
    }
  }, [underlying, maxTradesPerDay]);

  useEffect(() => {
    fetchStatus();
    const timer = setInterval(() => setCountdown(getNext5MinCountdown()), 1000);
    return () => clearInterval(timer);
  }, [fetchStatus, mode]);

  useEffect(() => {
    if (!autoRefresh) return;
    const pollId = setInterval(() => {
      fetchStatus();
    }, 5000);
    return () => clearInterval(pollId);
  }, [autoRefresh, fetchStatus]);

  const handleSquareOff = async () => {
    await api.squareOffAll(underlying);
    await fetchStatus();
  };

  const activePos = status?.open_positions?.[0] ?? null;

  return (
    <div className="space-y-5">
      {/* Top Bar */}
      <div className="flex flex-wrap items-center justify-between gap-4 rounded-xl border border-gray-800 bg-[#111827] p-4">
        <div className="flex items-center gap-4">
          <div className="flex h-11 w-11 items-center justify-center rounded-xl bg-amber-500/15 text-amber-400">
            <Clock className="h-5 w-5" />
          </div>
          <div>
            <div className="flex items-center gap-2 text-xs text-gray-400">
              <span>Next 5-Min IST Candle Close</span>
              <span
                className={`rounded px-1.5 py-0.5 text-[10px] font-semibold ${status?.is_market_hours
                  ? 'bg-emerald-500/15 text-emerald-400'
                  : 'bg-gray-800 text-gray-400'
                  }`}
              >
                {status?.is_market_hours ? 'MARKET OPEN (09:15–15:30 IST)' : 'AFTER HOURS (09:15–15:30 IST)'}
              </span>
            </div>
            <div className="font-mono text-2xl font-bold text-gray-100">{countdown}</div>
          </div>
        </div>

        <div className="flex flex-wrap items-center gap-3">
          {/* Max Trades / Day Selector */}
          <div className="flex items-center gap-2 rounded-lg border border-gray-700 bg-[#0B0F19] px-3 py-1.5 text-xs">
            <span className="text-gray-400">Max Trades / Day:</span>
            <select
              value={maxTradesPerDay}
              onChange={(e) => setMaxTradesPerDay(Number(e.target.value) || 1)}
              className="bg-transparent font-semibold text-gray-100 focus:outline-none"
            >
              {[1, 2, 3, 4, 5].map((n) => (
                <option key={n} value={n} className="bg-[#0B0F19]">
                  {n}
                </option>
              ))}
            </select>
          </div>

          {/* Auto-Refresh Live (5s) Switch */}
          <label className="flex cursor-pointer items-center gap-2 rounded-lg border border-gray-700 bg-[#0B0F19] px-3 py-2 text-xs">
            <input
              type="checkbox"
              checked={autoRefresh}
              onChange={(e) => setAutoRefresh(e.target.checked)}
              className="h-3.5 w-3.5 accent-emerald-500"
            />
            <span className={autoRefresh ? 'font-semibold text-emerald-400' : 'text-gray-400'}>
              Auto-Refresh Live (5s)
            </span>
          </label>

          <div className="rounded-lg border border-gray-700 bg-[#0B0F19] px-3 py-2 text-xs">
            <span className="text-gray-400">Mode: </span>
            <span className={mode === 'LIVE' ? 'font-bold text-rose-400' : 'font-bold text-emerald-400'}>
              {mode}
            </span>
          </div>
          <button
            onClick={fetchStatus}
            disabled={loading}
            className="inline-flex items-center gap-2 rounded-lg border border-gray-700 bg-[#0B0F19] px-3.5 py-2 text-xs font-medium text-gray-200 transition hover:border-cyan-500/60 hover:text-cyan-400"
          >
            <RefreshCw className={`h-3.5 w-3.5 ${loading ? 'animate-spin' : ''}`} />
            Poll Now
          </button>
          <button
            onClick={handleSquareOff}
            className="inline-flex items-center gap-2 rounded-lg bg-rose-600 px-4 py-2 text-xs font-semibold text-white transition hover:bg-rose-500"
          >
            <AlertOctagon className="h-4 w-4" />
            Square Off All
          </button>
        </div>
      </div>

      {/* Live Metrics Strip */}
      {status && (
        <div className="grid grid-cols-2 gap-4 md:grid-cols-4">
          <div className="rounded-xl border border-gray-800 bg-[#111827] p-4">
            <div className="flex items-center justify-between text-xs text-gray-400">
              <span>Live LTP ({status.underlying.replace('NSE:', '')})</span>
              <Activity className="h-4 w-4 text-emerald-400" />
            </div>
            <div className="mt-1.5 font-mono text-xl font-bold text-gray-100">{status.spot}</div>
            <div className="mt-0.5 text-[11px] text-gray-400">Prev Close: {status.prev_spot}</div>
          </div>

          <div className="rounded-xl border border-gray-800 bg-[#111827] p-4">
            <div className="flex items-center justify-between text-xs text-gray-400">
              <span>Live Intraday VWAP</span>
              <TrendingUp className="h-4 w-4 text-amber-400" />
            </div>
            <div className="mt-1.5 font-mono text-xl font-bold text-amber-400">{status.vwap}</div>
            <div className="mt-0.5 text-[11px] text-gray-400">
              {status.vwap_relation} ({status.vwap_distance_pct}%)
            </div>
          </div>

          <div className="rounded-xl border border-gray-800 bg-[#111827] p-4">
            <div className="flex items-center justify-between text-xs text-gray-400">
              <span>Futures Volume (5m)</span>
              <BarChart2 className="h-4 w-4 text-cyan-400" />
            </div>
            <div className="mt-1.5 font-mono text-xl font-bold text-cyan-400">
              {status.volume > 0 ? status.volume.toLocaleString('en-IN') : status.eff_volume.toLocaleString('en-IN')}
            </div>
            <div className="mt-0.5 text-[11px] text-gray-400">VWAP Source: {status.vwap_source}</div>
          </div>

          <div className="rounded-xl border border-gray-800 bg-[#111827] p-4">
            <div className="flex items-center justify-between text-xs text-gray-400">
              <span>Stochastic (14, 3, 3)</span>
              <Activity className="h-4 w-4 text-purple-400" />
            </div>
            <div className="mt-1.5 font-mono text-xl font-bold text-gray-100">
              {status.stoch_k} / {status.stoch_d}
            </div>
            <div className="mt-0.5 text-[11px] text-gray-400">Cross: {status.stoch_cross}</div>
          </div>
        </div>
      )}

      {/* Checklist + Active Position */}
      <div className="grid grid-cols-1 gap-4 lg:grid-cols-12">
        <div className="rounded-xl border border-gray-800 bg-[#111827] p-4 lg:col-span-6">
          <h3 className="mb-3 text-sm font-semibold text-gray-100">Real-Time Candle Condition Checklist</h3>
          {status ? (
            <div className="space-y-2.5 text-xs">
              <div className="flex items-center justify-between rounded-lg bg-[#0B0F19] px-3 py-2.5">
                <span className="text-gray-400">LTP vs Intraday VWAP ({status.vwap_source})</span>
                <span className="font-mono font-semibold text-gray-100">
                  {status.spot} vs <span className="text-amber-400">{status.vwap}</span> ({status.vwap_relation},{' '}
                  {status.vwap_distance_pct}%)
                </span>
              </div>
              <div className="flex items-center justify-between rounded-lg bg-[#0B0F19] px-3 py-2.5">
                <span className="text-gray-400">Candle Price Action Pattern</span>
                <span className="font-semibold text-cyan-400">{status.pa_pattern}</span>
              </div>
              <div className="flex items-center justify-between rounded-lg bg-[#0B0F19] px-3 py-2.5">
                <span className="text-gray-400">Stochastic (14, 3, 3) Cross</span>
                <span className="font-mono font-semibold text-gray-100">
                  %K {status.stoch_k} / %D {status.stoch_d} ({status.stoch_cross})
                </span>
              </div>
              <div className="flex items-center justify-between rounded-lg bg-[#0B0F19] px-3 py-2.5">
                <span className="text-gray-400">Daily Trade Count</span>
                <span className="font-mono font-semibold text-gray-100">
                  {status.daily_trade_count} / {status.max_trades_per_day}
                </span>
              </div>
              <div className="flex items-center justify-between rounded-lg bg-[#0B0F19] px-3 py-2.5">
                <span className="text-gray-400">Daily Loss Limit Remaining</span>
                <span className="font-mono font-semibold text-emerald-400">
                  ₹{Math.max(0, status.daily_loss_limit + status.daily_pnl).toLocaleString('en-IN')} / ₹
                  {status.daily_loss_limit.toLocaleString('en-IN')}
                </span>
              </div>
              <div className="flex items-center justify-between rounded-lg bg-[#0B0F19] px-3 py-2.5">
                <span className="text-gray-400">Signal Status</span>
                {status.signal_ce ? (
                  <span className="inline-flex items-center gap-1 font-semibold text-emerald-400">
                    <CheckCircle2 className="h-4 w-4" /> BUY CE TRIGGERED
                  </span>
                ) : status.signal_pe ? (
                  <span className="inline-flex items-center gap-1 font-semibold text-rose-400">
                    <CheckCircle2 className="h-4 w-4" /> BUY PE TRIGGERED
                  </span>
                ) : (
                  <span className="inline-flex items-center gap-1 text-gray-400">
                    <XCircle className="h-4 w-4" /> Waiting for Setup
                  </span>
                )}
              </div>
            </div>
          ) : (
            <div className="py-10 text-center text-xs text-gray-500">Loading scanner state...</div>
          )}
        </div>

        <div className="rounded-xl border border-gray-800 bg-[#111827] p-4 lg:col-span-6">
          <h3 className="mb-3 text-sm font-semibold text-gray-100">Active Position &amp; Trailing SL Tracker</h3>
          {activePos ? (
            <div className="space-y-3 rounded-xl border border-emerald-500/30 bg-[#0B0F19] p-4">
              <div className="flex items-center justify-between">
                <div>
                  <span
                    className={`rounded px-2 py-0.5 text-xs font-bold ${activePos.side === 'CE'
                      ? 'bg-emerald-500/20 text-emerald-400'
                      : 'bg-rose-500/20 text-rose-400'
                      }`}
                  >
                    BUY {activePos.side}
                  </span>
                  <span className="ml-2 font-mono text-sm font-semibold text-gray-100">
                    {activePos.option_symbol}
                  </span>
                </div>
                <span className="text-xs text-gray-400">Qty: {activePos.qty}</span>
              </div>
              <div className="grid grid-cols-3 gap-3 text-xs">
                <div>
                  <div className="text-gray-400">Entry Spot</div>
                  <div className="font-mono text-sm font-semibold text-gray-100">{activePos.entry_spot}</div>
                </div>
                <div>
                  <div className="text-gray-400">Trailing SL (13 EMA)</div>
                  <div className="font-mono text-sm font-semibold text-amber-400">
                    {activePos.trailing_sl_spot}
                  </div>
                </div>
                <div>
                  <div className="text-gray-400">Target Spot</div>
                  <div className="font-mono text-sm font-semibold text-emerald-400">
                    {activePos.target_spot}
                  </div>
                </div>
              </div>
              <div className="text-[11px] text-gray-400">
                Setup: {activePos.trigger_setup} • Order ID: {activePos.order_id}
              </div>
            </div>
          ) : (
            <div className="flex h-48 flex-col items-center justify-center rounded-xl border border-dashed border-gray-800 bg-[#0B0F19] text-center">
              <ShieldAlert className="mb-2 h-6 w-6 text-gray-600" />
              <div className="text-xs font-medium text-gray-400">No Active Open Position</div>
              <div className="mt-1 text-[11px] text-gray-500">
                Scanner monitors 09:25–14:45 IST and squares off at 15:15 IST.
              </div>
            </div>
          )}
        </div>
      </div>

      {/* Live / Paper Trade Log */}
      <div className="rounded-xl border border-gray-800 bg-[#111827] p-4">
        <h3 className="mb-3 text-sm font-semibold text-gray-100">Session Execution Log</h3>
        <div className="max-h-64 overflow-auto">
          <table className="w-full text-left text-xs">
            <thead className="bg-[#0B0F19] text-gray-400">
              <tr>
                <th className="px-3 py-2">Mode</th>
                <th className="px-3 py-2">Option Symbol</th>
                <th className="px-3 py-2">Side</th>
                <th className="px-3 py-2">Setup</th>
                <th className="px-3 py-2">Entry</th>
                <th className="px-3 py-2">Exit</th>
                <th className="px-3 py-2">Status</th>
                <th className="px-3 py-2 text-right">Net P&amp;L</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-gray-800/70">
              {(status?.recent_trades ?? []).map((t) => (
                <tr key={t.id}>
                  <td className="px-3 py-2 font-mono">{t.mode}</td>
                  <td className="px-3 py-2 font-mono text-gray-200">{t.option_symbol}</td>
                  <td className="px-3 py-2">
                    {t.side === 'CE' ? (
                      <span className="inline-flex items-center gap-1 text-emerald-400">
                        <TrendingUp className="h-3 w-3" /> CE
                      </span>
                    ) : (
                      <span className="inline-flex items-center gap-1 text-rose-400">
                        <TrendingDown className="h-3 w-3" /> PE
                      </span>
                    )}
                  </td>
                  <td className="px-3 py-2 text-gray-300">{t.trigger_setup}</td>
                  <td className="px-3 py-2 font-mono text-gray-300">
                    {t.entry_time} ({t.entry_spot})
                  </td>
                  <td className="px-3 py-2 font-mono text-gray-300">
                    {t.exit_time ? `${t.exit_time} (${t.exit_spot})` : '—'}
                  </td>
                  <td className="px-3 py-2">{t.status}</td>
                  <td
                    className={`px-3 py-2 text-right font-mono font-semibold ${t.net_pnl >= 0 ? 'text-emerald-400' : 'text-rose-400'
                      }`}
                  >
                    ₹{t.net_pnl.toFixed(2)}
                  </td>
                </tr>
              ))}
              {(!status?.recent_trades || status.recent_trades.length === 0) && (
                <tr>
                  <td colSpan={8} className="py-6 text-center text-gray-500">
                    No paper or live trades executed yet in this session.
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
