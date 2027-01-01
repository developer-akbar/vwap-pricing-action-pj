import React, { useEffect, useMemo, useRef, useState } from 'react';
import {
  CandlestickSeries,
  ColorType,
  LineStyle,
  createChart,
  createSeriesMarkers,
  type SeriesMarker,
  type Time,
  type UTCTimestamp,
} from 'lightweight-charts';
import {
  AlertTriangle,
  Calendar,
  Check,
  Copy,
  Download,
  Play,
  RefreshCw,
} from 'lucide-react';
import { api } from '../api';
import { attachPositionBoxOverlay } from '../utils/positionBoxOverlay';
import type {
  ExpiredBacktestResponse,
  ExpiredQuota,
  ScannedTradingDay,
} from '../types';

type Period = '1M' | '3M' | '6M' | '1Y' | 'Today' | 'Last year';

function periodDates(period: Period, now = new Date()) {
  // Use UTC date operations on the IST calendar, independent of browser time zone.
  const end = new Date(now.getTime() + 330 * 60000);
  const closed = end.getUTCHours() * 60 + end.getUTCMinutes() >= 930;
  if (period === 'Last year') {
    const year = end.getUTCFullYear() - 1;
    return { from: year + '-01-01', to: year + '-12-31', closed };
  }
  if (!closed && period !== 'Today') end.setUTCDate(end.getUTCDate() - 1);
  const start = new Date(end);
  if (period !== 'Today') {
    const months = period === '1Y' ? 12 : parseInt(period, 10);
    const last = new Date(Date.UTC(end.getUTCFullYear(), end.getUTCMonth() - months + 1, 0));
    start.setUTCMonth(end.getUTCMonth() - months, Math.min(end.getUTCDate(), last.getUTCDate()));
    start.setUTCDate(start.getUTCDate() + 1);
  }
  return { from: start.toISOString().slice(0, 10), to: end.toISOString().slice(0, 10), closed };
}


function formatTradingViewExpiry(underlying: string, expiryDateStr: string, fyersSymbol?: string): string {
  if (!expiryDateStr || expiryDateStr.length < 10) return expiryDateStr;
  const root = underlying.toUpperCase().includes('SENSEX') ? 'SENSEX' : 'NIFTY';
  const [yyStr, mmStr, ddStr] = expiryDateStr.split('-');
  const yy = yyStr.slice(-2);
  const year = Number(yyStr);
  const monthIdx = Number(mmStr) - 1;
  const day = Number(ddStr);
  const months = ['JAN', 'FEB', 'MAR', 'APR', 'MAY', 'JUN', 'JUL', 'AUG', 'SEP', 'OCT', 'NOV', 'DEC'];
  const mmm = months[monthIdx] ?? 'DEC';
  const daysInMonth = new Date(year, monthIdx + 1, 0).getDate();
  const hasMonthTagInSym = fyersSymbol ? new RegExp(`${yy}${mmm}\\d`).test(fyersSymbol) : false;
  const isMonthly = hasMonthTagInSym || day + 7 > daysInMonth;
  return isMonthly ? `${root}${yy}${mmm}` : `${root}${ddStr}${mmm}`;
}

function downloadCsv(filename: string, headers: string[], rows: (string | number | null | undefined)[][]) {
  const escape = (v: unknown) => `"${String(v ?? '').replace(/"/g, '""')}"`;
  const csv = [headers.map(escape).join(','), ...rows.map((r) => r.map(escape).join(','))].join('\n');
  const blob = new Blob([csv], { type: 'text/csv;charset=utf-8;' });
  const url = URL.createObjectURL(blob);
  const a = document.createElement('a');
  a.href = url;
  a.download = filename;
  a.click();
  URL.revokeObjectURL(url);
}

function formatIstTick(time: Time): string {
  if (typeof time !== 'number' || !Number.isFinite(time)) return '';
  return new Date(time * 1000).toLocaleTimeString('en-IN', {
    timeZone: 'Asia/Kolkata',
    hour: '2-digit',
    minute: '2-digit',
    hour12: false,
  });
}

export const Fib916Backtester: React.FC = () => {
  const [underlying, setUnderlying] = useState<'NSE:NIFTY50-INDEX' | 'BSE:SENSEX-INDEX'>('NSE:NIFTY50-INDEX');
  const [rangeFrom, setRangeFrom] = useState(() => periodDates('3M').from);
  const [rangeTo, setRangeTo] = useState(() => periodDates('3M').to);
  const [activePreset, setActivePreset] = useState<Period | 'CUSTOM'>('3M');

  const [scanning, setScanning] = useState(false);
  const [scannedDays, setScannedDays] = useState<ScannedTradingDay[]>([]);
  const [selectedDates, setSelectedDates] = useState<Record<string, boolean>>({});
  const [quota, setQuota] = useState<ExpiredQuota | null>(null);
  const [running, setRunning] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [result, setResult] = useState<ExpiredBacktestResponse | null>(null);
  const [activeChartKey, setActiveChartKey] = useState<string>('');
  const [copiedRowKey, setCopiedRowKey] = useState<string | null>(null);

  // Clean 4-Control Set for 916 Fibonacci (1m)
  const [strikeOffset, setStrikeOffset] = useState<number>(0); // 0 = ATM, -1 = ±50 (1-Strike OTM)
  const [skipNeutralDays, setSkipNeutralDays] = useState<boolean>(false);
  const [fibCapSl25, setFibCapSl25] = useState<boolean>(false); // false = V2 (Fib 1.618), true = V3b (Max SL 25 + 1.3R + BE@1R)
  const [fibExt, setFibExt] = useState<number>(1.618);
  const [cutoffTime, setCutoffTime] = useState<string>('11:30');
  const [skip0DteExpiry, setSkip0DteExpiry] = useState<boolean>(false);
  const [simMode, setSimMode] = useState<'REALISTIC' | 'PINE_COMPATIBLE'>('REALISTIC');
  const [allowSimultaneousTouch, setAllowSimultaneousTouch] = useState<boolean>(false);
  const [brokeragePerOrder, setBrokeragePerOrder] = useState<number>(20);
  const [taxesPct, setTaxesPct] = useState<number>(0.1);
  const [slippagePts, setSlippagePts] = useState<number>(0);
  const [backendInfo, setBackendInfo] = useState<{ git_commit?: string; fib916_schema_version?: string } | null>(null);
  const [prepareJob, setPrepareJob] = useState<import('../types').Fib916PrepareStatus | null>(null);
  const [loadedCandlesMap, setLoadedCandlesMap] = useState<Record<string, import('../types').ExpiredCandlePoint[]>>({});
  const lotSize = underlying.includes('SENSEX') ? 20 : 65;

  const chartContainerRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    api.getExpiredQuota().then(setQuota).catch(() => {});
    api.getBackendHealth().then(setBackendInfo).catch(() => {});
    api.getFib916PrepareStatus().then(setPrepareJob).catch(() => {});
  }, []);

  useEffect(() => {
    if (!prepareJob || (prepareJob.status !== 'RUNNING' && prepareJob.status !== 'PAUSED')) return;
    const id = window.setInterval(async () => {
      try {
        const st = await api.getFib916PrepareStatus();
        setPrepareJob(st);
        if (st.updated_cache_keys && st.updated_cache_keys.length > 0) {
          const updatedSet = new Set(st.updated_cache_keys);
          setScannedDays((prev) =>
            prev.map((d) => ({
              ...d,
              ce_cached: d.ce_cached || updatedSet.has(`${d.date}|CE`),
              pe_cached: d.pe_cached || updatedSet.has(`${d.date}|PE`),
            }))
          );
        }
        if (st.status === 'COMPLETED' || st.status === 'CANCELLED' || st.status === 'FAILED') {
          api.getExpiredQuota().then(setQuota).catch(() => {});
        }
      } catch {
        // ignore transient poll errors
      }
    }, 1500);
    return () => window.clearInterval(id);
  }, [prepareJob?.status]);

  // Invalidate stale scans & results whenever Step 1 scan inputs change
  useEffect(() => {
    setScannedDays([]);
    setSelectedDates({});
    setResult(null);
  }, [underlying, rangeFrom, rangeTo, strikeOffset]);

  const applyPeriodPreset = (preset: Period) => {
    const dates = periodDates(preset);
    setRangeFrom(dates.from);
    setRangeTo(dates.to);
    setError(preset === 'Today' && !dates.closed ? 'Today becomes available after the regular 15:30 IST close.' : null);
    setActivePreset(preset);
  };

  const isDayZeroQuota = (d: ScannedTradingDay): boolean => {
    const wantCe = !skipNeutralDays || d.spot_bias === 'CALL';
    const wantPe = !skipNeutralDays || d.spot_bias === 'PUT';
    return (!wantCe || d.ce_cached) && (!wantPe || d.pe_cached);
  };

  const cacheCoverageStats = useMemo(() => {
    const total = scannedDays.length;
    const ceCount = scannedDays.filter((d) => d.ce_cached).length;
    const peCount = scannedDays.filter((d) => d.pe_cached).length;
    const bothCount = scannedDays.filter((d) => d.ce_cached && d.pe_cached).length;
    const missingContracts = scannedDays.reduce((acc, d) => acc + (d.ce_cached ? 0 : 1) + (d.pe_cached ? 0 : 1), 0);
    return { total, ceCount, peCount, bothCount, missingContracts };
  }, [scannedDays]);

  const cachedDaysCount = useMemo(
    () => scannedDays.filter(isDayZeroQuota).length,
    [scannedDays, skipNeutralDays]
  );

  const handleScanDays = async () => {
    setScanning(true);
    setError(null);
    try {
      const res = await api.scanExpiredTradingDays({
        underlying,
        range_from: rangeFrom,
        range_to: rangeTo,
        resolution: '1',
        direction_mode: 'VWAP_MORNING_BO',
        strike_offset: strikeOffset,
      });
      setScannedDays(res.days);
      setQuota(res.quota);
      const sel: Record<string, boolean> = {};
      for (const d of res.days) sel[d.date] = true;
      setSelectedDates(sel);
    } catch (e: unknown) {
      setError(e instanceof Error ? e.message : 'Failed to scan trading days');
    } finally {
      setScanning(false);
    }
  };

  const runBatch = async (maxUncached: number | null, cachedOnly = false) => {
    const chosen = scannedDays.filter((d) => selectedDates[d.date]);
    if (chosen.length === 0) {
      setError('Select at least one trading day from Step 1.');
      return;
    }
    const [endHour, endMin] = cutoffTime.split(':').map((x) => Number(x) || 0);
    setRunning(true);
    setError(null);
    setLoadedCandlesMap({});
    try {
      const res = await api.runExpiredBatchBacktest({
        underlying,
        resolution: '1',
        strategy_id: 'FIB_916',
        side_mode: skipNeutralDays ? 'V11_GUIDED' : 'BOTH',
        plan_mode: 'PRIME',
        skip_neutral_days: skipNeutralDays,
        max_uncached_calls: cachedOnly ? 0 : maxUncached,
        days: chosen,
        params: {
          end_hour: endHour || 11,
          end_min: endMin || 30,
          fib_cap_sl_25: fibCapSl25,
          fib_entry_mode: 'TOUCH',
          fib_ext: fibExt,
          skip_0dte_expiry: skip0DteExpiry,
          sim_mode: simMode,
          allow_simultaneous_touch: allowSimultaneousTouch,
          brokerage_per_order: brokeragePerOrder,
          taxes_pct: taxesPct,
          slippage_pts: slippagePts,
          cached_only: cachedOnly,
        },
      });
      const hasRequiredTopLevel =
        !!res.applied_settings &&
        Array.isArray(res.day_statuses) &&
        !!res.skip_summary &&
        !!res.quota_reconciliation &&
        res.summary.gross_pnl !== undefined &&
        res.summary.total_costs !== undefined;
      const hasRequiredTrades = (res.trades ?? []).every(
        (t) =>
          t.ce_symbol !== undefined &&
          t.pe_symbol !== undefined &&
          t.sim_mode !== undefined &&
          t.lot_size !== undefined &&
          t.original_sl !== undefined &&
          t.gross_points !== undefined &&
          t.net_points !== undefined &&
          t.costs_rs !== undefined
      );
      if (!hasRequiredTopLevel || !hasRequiredTrades) {
        setResult(null);
        setError(
          'Backend Version Mismatch: /api/expired-bt/run-batch is missing required FIB_916 v2 fields (applied_settings, day_statuses, skip_summary, quota_reconciliation, gross_pnl, total_costs, or per-trade fields). Restart the local backend on port 8000.'
        );
        return;
      }

      setResult(res);
      setQuota(res.quota);
      if (res.contracts.length > 0) {
        const withTrades = res.contracts.find((c) => c.trade_count > 0) ?? res.contracts[0];
        setActiveChartKey(`${withTrades.date ?? ''}|${withTrades.symbol}`);
      }
      // Refresh Step 1 CE & PE cache status automatically after each batch
      api.scanExpiredTradingDays({
        underlying,
        range_from: rangeFrom,
        range_to: rangeTo,
        resolution: '1',
        direction_mode: 'VWAP_MORNING_BO',
        strike_offset: strikeOffset,
      }).then((scanRes) => {
        setScannedDays(scanRes.days);
        setQuota(scanRes.quota);
      }).catch(() => {});
    } catch (e: unknown) {
      setError(e instanceof Error ? e.message : '916 Fibonacci backtest failed');
    } finally {
      setRunning(false);
    }
  };

  const activeContractResult = useMemo(() => {
    if (!result || result.contracts.length === 0) return null;
    const base =
      result.contracts.find((c) => `${c.date ?? ''}|${c.symbol}` === activeChartKey) ??
      result.contracts[0];
    const key = `${base.date ?? ''}|${base.symbol}`;
    if (base.candles.length === 0 && loadedCandlesMap[key]) {
      return { ...base, candles: loadedCandlesMap[key] };
    }
    return base;
  }, [result, activeChartKey, loadedCandlesMap]);

  useEffect(() => {
    if (!activeContractResult || activeContractResult.candles.length > 0) return;
    if (!activeContractResult.date || activeContractResult.strike == null) return;
    const key = `${activeContractResult.date}|${activeContractResult.symbol}`;
    if (loadedCandlesMap[key]) return;
    api.getFib916ChartCandles({
      underlying,
      date: activeContractResult.date,
      expiry_date: activeContractResult.expiry_date,
      strike: activeContractResult.strike,
      option_type: activeContractResult.option_type,
    }).then((res) => {
      setLoadedCandlesMap((prev) => ({ ...prev, [key]: res.candles }));
    }).catch(() => {});
  }, [activeContractResult, underlying, loadedCandlesMap]);

  const { equitySvg, monthlyPnl, maxMonthlyAbs } = useMemo(() => {
    const trades = result?.trades ?? [];
    if (trades.length === 0) {
      return { equitySvg: null, monthlyPnl: [] as { month: string; pnl: number }[], maxMonthlyAbs: 1 };
    }
    const sorted = [...trades].sort((a, b) =>
      `${a.date} ${a.entry_time}`.localeCompare(`${b.date} ${b.entry_time}`)
    );
    const startCap = 100000;
    let runningCap = startCap;
    const pts: { date: string; equity: number }[] = [{ date: sorted[0].date, equity: startCap }];
    const monthMap = new Map<string, number>();
    for (const t of sorted) {
      const p = Number(t.pnl || 0);
      runningCap += p;
      pts.push({ date: t.date, equity: Math.round(runningCap * 100) / 100 });
      const ym = String(t.date || '').slice(0, 7);
      if (ym) monthMap.set(ym, (monthMap.get(ym) ?? 0) + p);
    }
    const w = 680;
    const h = 200;
    const padX = 12;
    const padY = 16;
    const vals = pts.map((p) => p.equity);
    const minV = Math.min(...vals);
    const maxV = Math.max(...vals);
    const range = Math.max(maxV - minV, 1);
    const coords = pts.map((p, idx) => ({
      x: padX + (idx / Math.max(pts.length - 1, 1)) * (w - padX * 2),
      y: h - padY - ((p.equity - minV) / range) * (h - padY * 2),
    }));
    const linePath = coords.map((c, i) => `${i === 0 ? 'M' : 'L'} ${c.x.toFixed(1)} ${c.y.toFixed(1)}`).join(' ');
    const areaPath = `${linePath} L ${coords[coords.length - 1].x.toFixed(1)} ${h - padY} L ${coords[0].x.toFixed(1)} ${h - padY} Z`;
    const monthlyArr = Array.from(monthMap.entries())
      .sort(([a], [b]) => a.localeCompare(b))
      .map(([month, pnl]) => ({ month, pnl: Math.round(pnl * 100) / 100 }));
    return {
      equitySvg: {
        w,
        h,
        linePath,
        areaPath,
        minV,
        maxV,
        endEquity: pts[pts.length - 1].equity,
        isPositive: pts[pts.length - 1].equity >= pts[0].equity,
        firstDate: pts[0].date,
        lastDate: pts[pts.length - 1].date,
      },
      monthlyPnl: monthlyArr,
      maxMonthlyAbs: Math.max(1, ...monthlyArr.map((m) => Math.abs(m.pnl))),
    };
  }, [result]);

  useEffect(() => {
    if (!chartContainerRef.current || !activeContractResult) return;
    const bars = activeContractResult.candles.filter(
      (c) => typeof c.time === 'number' && Number.isFinite(c.time) && c.time > 0
    );
    if (bars.length === 0) return;

    const chart = createChart(chartContainerRef.current, {
      layout: {
        background: { type: ColorType.Solid, color: '#0B0F19' },
        textColor: '#9CA3AF',
      },
      grid: {
        vertLines: { color: '#1F2937' },
        horzLines: { color: '#1F2937' },
      },
      width: chartContainerRef.current.clientWidth,
      height: window.innerWidth < 640 ? 320 : 440,
      timeScale: {
        timeVisible: true,
        secondsVisible: false,
        borderColor: '#374151',
        tickMarkFormatter: (t: Time) => formatIstTick(t),
      },
      localization: {
        timeFormatter: (t: Time) => formatIstTick(t),
      },
      rightPriceScale: { borderColor: '#374151' },
    });

    const candleSeries = chart.addSeries(CandlestickSeries, {
      upColor: '#10B981',
      downColor: '#F43F5E',
      borderVisible: false,
      wickUpColor: '#10B981',
      wickDownColor: '#F43F5E',
    });

    const uniqueMap = new Map<number, typeof bars[0]>();
    for (const b of bars) uniqueMap.set(b.time, b);
    const sorted = Array.from(uniqueMap.values()).sort((a, b) => a.time - b.time);

    candleSeries.setData(
      sorted.map((c) => ({
        time: c.time as UTCTimestamp,
        open: c.open,
        high: c.high,
        low: c.low,
        close: c.close,
      }))
    );

    const markers: SeriesMarker<Time>[] = [];
    for (const t of activeContractResult.trades) {
      if (t.entry_ts > 0) {
        markers.push({
          time: t.entry_ts as UTCTimestamp,
          position: 'belowBar',
          color: '#22C55E',
          shape: 'arrowUp',
          text: `916 BUY @ ${t.entry_price}`,
        });
      }
      if (t.exit_ts > 0) {
        markers.push({
          time: t.exit_ts as UTCTimestamp,
          position: 'aboveBar',
          color: t.pnl >= 0 ? '#10B981' : '#EF4444',
          shape: 'circle',
          text: `${t.exit_reason} @ ${t.exit_price}`,
        });
      }
    }
    markers.sort((a, b) => Number(a.time) - Number(b.time));
    if (markers.length > 0) createSeriesMarkers(candleSeries, markers);

    const firstTrade = activeContractResult.trades[0];
    if (firstTrade) {
      candleSeries.createPriceLine({
        price: firstTrade.entry_price,
        color: '#38BDF8',
        lineWidth: 1,
        lineStyle: LineStyle.Dashed,
        axisLabelVisible: true,
        title: `Entry ${firstTrade.entry_price}`,
      });
      candleSeries.createPriceLine({
        price: firstTrade.sl_price,
        color: '#F43F5E',
        lineWidth: 1,
        lineStyle: LineStyle.Dotted,
        axisLabelVisible: true,
        title: `SL ${firstTrade.sl_price}`,
      });
      candleSeries.createPriceLine({
        price: firstTrade.target_price,
        color: '#22C55E',
        lineWidth: 2,
        lineStyle: LineStyle.Dashed,
        axisLabelVisible: true,
        title: `Target ${firstTrade.target_price}`,
      });
    }

    chart.timeScale().fitContent();
    const detachBoxes = attachPositionBoxOverlay(
      chart,
      candleSeries,
      chartContainerRef.current,
      activeContractResult.trades.map((t) => ({
        entryTs: t.entry_ts,
        exitTs: t.exit_ts,
        entryPrice: t.entry_price,
        slPrice: t.sl_price,
        targetPrice: t.target_price,
        points: t.points,
        pnl: t.pnl,
        exitReason: t.exit_reason,
      }))
    );
    const handleResize = () => {
      if (chartContainerRef.current) {
        chart.applyOptions({ width: chartContainerRef.current.clientWidth });
      }
    };
    window.addEventListener('resize', handleResize);
    return () => {
      window.removeEventListener('resize', handleResize);
      detachBoxes();
      chart.remove();
    };
  }, [activeContractResult]);

  const handleExportCsv = () => {
    if (!result) return;
    const headers = [
      'date', 'expiry_date', 'tv_expiry', 'tv_symbol', 'fyers_symbol', 'ce_symbol', 'pe_symbol', 'side',
      'setup', 'sim_mode', 'bias_source', 'trigger_time', 'entry_time', 'entry_price', 'original_sl',
      'sl_price', 'target_price', 'target_miss_min', 'target_miss_max', 'exit_time', 'exit_price', 'exit_reason', 'lot_size',
      'gross_points', 'gross_pnl', 'costs_rs', 'net_points', 'net_pnl',
    ];
    const rows = result.trades.map((t) => {
      const tvExp = formatTradingViewExpiry(underlying, t.expiry_date, t.option_symbol);
      const tvSym = `${tvExp}${t.strike ?? ''}${t.option_type}`;
      return [
        t.date, t.expiry_date, tvExp, tvSym, t.option_symbol, t.ce_symbol ?? '', t.pe_symbol ?? '', t.option_type,
        t.setup, t.sim_mode ?? '', t.bias_source ?? '', t.trigger_time ?? t.entry_time, t.entry_time, t.entry_price,
        t.original_sl ?? t.sl_price, t.sl_price, t.target_price, t.target_miss_min ?? "", t.target_miss_max ?? "", t.exit_time, t.exit_price, t.exit_reason,
        t.lot_size, t.gross_points ?? t.points, t.gross_pnl ?? t.pnl, t.costs_rs ?? 0, t.net_points ?? t.points, t.net_pnl ?? t.pnl,
      ];
    });
    downloadCsv(`fib916_1m_trades_${underlying.replace(':', '_')}.csv`, headers, rows);
  };

  return (
    <div className="space-y-5">
      {/* Header */}
      <div className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-gray-800 bg-[#111827] p-4">
        <div>
          <h2 className="flex items-center gap-2 text-base font-bold text-white">
            <Calendar className="h-4 w-4 text-cyan-400" />
            916 Fibonacci (1-Minute Opening Breakout)
          </h2>
          <p className="text-xs text-gray-400">
            Entry: H1 + 0.55 • Max SL: 30 pts • 11:30 Abort • 15:00 Exit • Real FYERS 1m Expired Options (No Synthetic Data)
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          {backendInfo && (
            <div className="rounded-lg border border-cyan-500/30 bg-cyan-500/10 px-3 py-1.5 font-mono text-[11px] text-cyan-300">
              Build: {backendInfo.git_commit ?? 'unknown'} • {backendInfo.fib916_schema_version ?? 'legacy'}
            </div>
          )}
          {quota && (
            <div className="rounded-lg border border-emerald-500/30 bg-emerald-500/10 px-3 py-1.5 text-xs font-medium text-emerald-300">
              FYERS Prime • 1m Cache Ready
            </div>
          )}
        </div>
      </div>

      {/* Step 1: Scan & 1m Cache Status */}
      <div className="rounded-xl border border-gray-800 bg-[#111827] p-4 space-y-3">
        <div className="text-xs font-semibold uppercase tracking-wider text-gray-400">
          1. Scan Trading Days (Auto-ATM • 1m Cache Status)
        </div>
        <div className="flex flex-wrap items-end gap-3">
          <div>
            <label className="mb-1 block text-[11px] text-gray-400">Underlying</label>
            <select
              value={underlying}
              onChange={(e) => setUnderlying(e.target.value as 'NSE:NIFTY50-INDEX' | 'BSE:SENSEX-INDEX')}
              className="rounded-lg border border-gray-700 bg-[#0B0F19] px-3 py-1.5 text-xs text-gray-100"
            >
              <option value="NSE:NIFTY50-INDEX">NIFTY 50 (Step 50, Lot 65)</option>
              <option value="BSE:SENSEX-INDEX">SENSEX (Step 100, Lot 20)</option>
            </select>
          </div>
          <div>
            <label className="mb-1 block text-[11px] text-gray-400">Quick Period</label>
            <div className="flex rounded-lg border border-gray-700 bg-[#0B0F19] p-0.5 text-[11px]">
              {(['1M', '3M', '6M', '1Y', 'Last year', 'Today'] as const).map((p) => (
                <button
                  key={p}
                  type="button"
                  onClick={() => applyPeriodPreset(p)}
                  className={`rounded px-2.5 py-1 font-semibold ${
                    activePreset === p ? 'bg-cyan-500 text-gray-950' : 'text-gray-400 hover:text-white'
                  }`}
                >
                  {p}
                </button>
              ))}
            </div>
          </div>
          <div>
            <label className="mb-1 block text-[11px] text-gray-400">From</label>
            <input
              type="date"
              value={rangeFrom}
              onChange={(e) => { setRangeFrom(e.target.value); setActivePreset('CUSTOM'); }}
              className="rounded-lg border border-gray-700 bg-[#0B0F19] px-2.5 py-1.5 text-xs text-gray-100 [color-scheme:dark]"
            />
          </div>
          <div>
            <label className="mb-1 block text-[11px] text-gray-400">To</label>
            <input
              type="date"
              value={rangeTo}
              onChange={(e) => { setRangeTo(e.target.value); setActivePreset('CUSTOM'); }}
              className="rounded-lg border border-gray-700 bg-[#0B0F19] px-2.5 py-1.5 text-xs text-gray-100 [color-scheme:dark]"
            />
          </div>
          <button
            onClick={handleScanDays}
            disabled={scanning}
            className="inline-flex items-center gap-1.5 rounded-lg bg-cyan-500 px-3.5 py-2 text-xs font-semibold text-gray-950 hover:bg-cyan-400 disabled:opacity-60"
          >
            <RefreshCw className={`h-3.5 w-3.5 ${scanning ? 'animate-spin' : ''}`} />
            {scanning ? 'Scanning...' : '1. Scan Trading Days'}
          </button>
        </div>

        {scannedDays.length > 0 && (
          <div className="space-y-2.5 pt-2">
            <div className="flex flex-wrap items-center justify-between gap-2 text-xs">
              <div className="flex flex-wrap items-center gap-2">
                <button
                  type="button"
                  onClick={() => {
                    const next: Record<string, boolean> = {};
                    for (const d of scannedDays) next[d.date] = isDayZeroQuota(d);
                    setSelectedDates(next);
                  }}
                  className="rounded border border-emerald-500/40 bg-emerald-500/15 px-2.5 py-1 text-[11px] font-semibold text-emerald-300"
                >
                  Select All Cached ({cachedDaysCount}/{scannedDays.length})
                </button>
                <button
                  type="button"
                  onClick={() => {
                    const next: Record<string, boolean> = {};
                    for (const d of scannedDays) next[d.date] = !isDayZeroQuota(d);
                    setSelectedDates(next);
                  }}
                  className="rounded border border-amber-500/40 bg-amber-500/15 px-2.5 py-1 text-[11px] font-semibold text-amber-300"
                >
                  Select All Uncached
                </button>
                <button
                  type="button"
                  onClick={() => {
                    const next: Record<string, boolean> = {};
                    for (const d of scannedDays) next[d.date] = true;
                    setSelectedDates(next);
                  }}
                  className="rounded border border-gray-700 bg-[#0B0F19] px-2.5 py-1 text-[11px] text-gray-300"
                >
                  Select All
                </button>
                <button
                  type="button"
                  onClick={() => setSelectedDates({})}
                  className="rounded border border-gray-700 bg-[#0B0F19] px-2.5 py-1 text-[11px] text-gray-400"
                >
                  Clear
                </button>
              </div>
              <div className="flex flex-wrap items-center gap-2">
                <button
                  type="button"
                  onClick={async () => {
                    const chosen = scannedDays.filter((d) => selectedDates[d.date]);
                    if (chosen.length === 0) {
                      setError('Select at least one trading day to prepare data.');
                      return;
                    }
                    setError(null);
                    try {
                      const st = await api.startFib916Prepare({ underlying, days: chosen });
                      setPrepareJob(st);
                    } catch (e: unknown) {
                      setError(e instanceof Error ? e.message : 'Failed to start data preparation');
                    }
                  }}
                  disabled={running || prepareJob?.status === 'RUNNING' || prepareJob?.status === 'PAUSED'}
                  className="inline-flex items-center gap-1.5 rounded-lg border border-amber-500/40 bg-amber-500/15 px-3 py-1.5 text-xs font-semibold text-amber-300 hover:bg-amber-500/25 disabled:opacity-50"
                >
                  <RefreshCw className={`h-3.5 w-3.5 ${prepareJob?.status === 'RUNNING' ? 'animate-spin' : ''}`} />
                  2. Download / Prepare Missing Data
                </button>
                <button
                  type="button"
                  onClick={() => runBatch(0, true)}
                  disabled={running}
                  className="inline-flex items-center gap-1.5 rounded-lg bg-emerald-500 px-3.5 py-1.5 text-xs font-bold text-gray-950 hover:bg-emerald-400 disabled:opacity-50"
                >
                  <Play className="h-3.5 w-3.5" />
                  {running ? 'Running Cached...' : '3. Run Backtest Using Cached Data'}
                </button>
              </div>
            </div>

            <div className="flex flex-wrap items-center gap-3 rounded-lg border border-gray-800 bg-[#0B0F19] px-3 py-2 text-[11px] text-gray-300">
              <span>Sessions: <strong>{cacheCoverageStats.total}</strong></span>
              <span>Fully Cached: <strong className="text-emerald-400">{cacheCoverageStats.bothCount}/{cacheCoverageStats.total}</strong></span>
              <span>CE Cached: <strong className="text-cyan-300">{cacheCoverageStats.ceCount}</strong></span>
              <span>PE Cached: <strong className="text-cyan-300">{cacheCoverageStats.peCount}</strong></span>
              <span>Missing Contracts: <strong className="text-amber-300">{cacheCoverageStats.missingContracts}</strong></span>
            </div>

            {prepareJob && prepareJob.status !== 'IDLE' && (
              <div className="rounded-lg border border-cyan-500/30 bg-[#0B0F19] p-3 text-[11px] space-y-2">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div className="flex flex-wrap items-center gap-3 text-gray-200">
                    <span className="font-bold text-cyan-300">Prepare Job: {prepareJob.status}</span>
                    <span>Contracts: <strong>{prepareJob.completed_contracts}/{prepareJob.total_contracts}</strong> ({prepareJob.progress_pct}%)</span>
                    {prepareJob.current_date && <span>Current: <strong className="font-mono">{prepareJob.current_date}</strong></span>}
                    <span>API: <strong>{prepareJob.api_calls}</strong></span>
                    <span>Cache Hits: <strong>{prepareJob.cache_hits}</strong></span>
                    <span>Retries: <strong>{prepareJob.retries}</strong></span>
                    <span>Failed: <strong className="text-rose-400">{prepareJob.failed_contracts.length}</strong></span>
                    <span>Elapsed: <strong>{prepareJob.elapsed_sec}s</strong></span>
                    {prepareJob.eta_sec != null && <span>ETA: <strong>{prepareJob.eta_sec}s</strong></span>}
                  </div>
                  <div className="flex flex-wrap items-center gap-1.5">
                    {prepareJob.status === 'RUNNING' && (
                      <button type="button" onClick={() => api.pauseFib916Prepare().then(setPrepareJob)} className="rounded border border-amber-500/40 bg-amber-500/15 px-2 py-0.5 text-amber-300">Pause</button>
                    )}
                    {prepareJob.status === 'PAUSED' && (
                      <button type="button" onClick={() => api.resumeFib916Prepare().then(setPrepareJob)} className="rounded border border-emerald-500/40 bg-emerald-500/15 px-2 py-0.5 text-emerald-300">Resume</button>
                    )}
                    {(prepareJob.status === 'RUNNING' || prepareJob.status === 'PAUSED') && (
                      <button type="button" onClick={() => api.cancelFib916Prepare().then(setPrepareJob)} className="rounded border border-rose-500/40 bg-rose-500/15 px-2 py-0.5 text-rose-300">Cancel</button>
                    )}
                    {prepareJob.status !== 'RUNNING' && prepareJob.status !== 'PAUSED' && prepareJob.failed_contracts.length > 0 && (
                      <button type="button" onClick={() => api.retryFib916PrepareFailed().then(setPrepareJob)} className="rounded border border-cyan-500/40 bg-cyan-500/15 px-2 py-0.5 text-cyan-300">Retry Failed ({prepareJob.failed_contracts.length})</button>
                    )}
                  </div>
                </div>
                <div className="h-1.5 w-full overflow-hidden rounded bg-gray-800">
                  <div className="h-full bg-cyan-400 transition-all" style={{ width: `${Math.min(100, prepareJob.progress_pct)}%` }} />
                </div>
              </div>
            )}

            <details open>
              <summary className="cursor-pointer py-2 text-xs font-semibold text-cyan-300">Trading days ({scannedDays.length})</summary>
            <div className="w-full max-h-60 overflow-auto rounded-lg border border-gray-800 bg-[#0B0F19]">
              <table className="w-full text-left text-xs">
                <thead className="sticky top-0 border-b border-gray-800 bg-[#111827] text-[11px] uppercase text-gray-400">
                  <tr>
                    <th className="px-3 py-2">Sel</th>
                    <th className="px-3 py-2">Date</th>
                    <th className="px-3 py-2">Active Expiry</th>
                    <th className="px-3 py-2 text-right">Spot 9:15</th>
                    <th className="px-3 py-2 text-right">Strike</th>
                    <th className="px-3 py-2">
                      VWAP Morning Bias
                      {!skipNeutralDays && <span className="ml-1 text-[9px] font-normal text-gray-500">(Info Only)</span>}
                    </th>
                    <th className="px-3 py-2">Selected Strategy</th>
                    <th className="px-3 py-2">CE 1m Cache</th>
                    <th className="px-3 py-2">PE 1m Cache</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-gray-800/60">
                  {scannedDays.map((d) => (
                    <tr key={d.date} className="hover:bg-gray-900/50">
                      <td className="px-3 py-1.5">
                        <input
                          type="checkbox"
                          checked={!!selectedDates[d.date]}
                          onChange={(e) => setSelectedDates((prev) => ({ ...prev, [d.date]: e.target.checked }))}
                          className="accent-emerald-500"
                        />
                      </td>
                      <td className="whitespace-nowrap px-3 py-1.5 font-mono text-gray-200">{d.date}</td>
                      <td className="whitespace-nowrap px-3 py-1.5 font-mono text-cyan-300" title={d.expiry_date}>
                        {formatTradingViewExpiry(underlying, d.expiry_date)}
                      </td>
                      <td className="px-3 py-1.5 text-right font-mono text-gray-200">{d.spot_open.toFixed(2)}</td>
                      <td className="px-3 py-1.5 text-right font-mono font-bold text-amber-300">{d.atm_strike}</td>
                      <td className="px-3 py-1.5">
                        <span
                          className={`rounded px-2 py-0.5 text-[10px] font-bold ${
                            d.spot_bias === 'CALL'
                                ? 'bg-emerald-500/20 text-emerald-300'
                                : d.spot_bias === 'PUT'
                                  ? 'bg-rose-500/20 text-rose-300'
                                  : 'bg-gray-700/60 text-gray-300'
                          }`}
                        >
                          {d.spot_bias}
                        </span>
                      </td>
                      <td className="whitespace-nowrap px-3 py-1.5 text-[11px] font-semibold text-cyan-300">
                        {!skipNeutralDays
                          ? 'BOTH (CE & PE Race)'
                          : d.spot_bias === 'CALL'
                            ? 'Guided CALL (CE)'
                            : d.spot_bias === 'PUT'
                              ? 'Guided PUT (PE)'
                              : 'Skip (NEUTRAL)'}
                      </td>
                      <td className="px-3 py-1.5 text-[11px]">
                        {d.ce_cached ? (
                          <span className="text-emerald-400">Cached</span>
                        ) : prepareJob?.failed_contracts?.some((f) => f.date === d.date && f.side === 'CE') ? (
                          <span className="text-rose-400">Failed</span>
                        ) : d.is_active ? (
                          <span className="text-cyan-300">Active / Needs History</span>
                        ) : (
                          <span className="text-amber-400">Needs Expired API</span>
                        )}
                      </td>
                      <td className="px-3 py-1.5 text-[11px]">
                        {d.pe_cached ? (
                          <span className="text-emerald-400">Cached</span>
                        ) : prepareJob?.failed_contracts?.some((f) => f.date === d.date && f.side === 'PE') ? (
                          <span className="text-rose-400">Failed</span>
                        ) : d.is_active ? (
                          <span className="text-cyan-300">Active / Needs History</span>
                        ) : (
                          <span className="text-amber-400">Needs Expired API</span>
                        )}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            </details>
          </div>
        )}
      </div>

      {/* Step 2: Clean 4-Control Panel for 916 Fibonacci */}
      <div className="rounded-xl border border-gray-800 bg-[#111827] p-4">
        <div className="mb-3 text-xs font-semibold uppercase tracking-wider text-gray-400">
          2. 916 Fibonacci Controls (1m Resolution • Lot {lotSize})
        </div>
        <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-5">
          <div>
            <label className="mb-1 block text-[11px] text-gray-400">Strike Mode</label>
            <select
              value={strikeOffset}
              onChange={(e) => setStrikeOffset(Number(e.target.value))}
              className="w-full rounded-lg border border-gray-700 bg-[#0B0F19] px-3 py-2 text-xs text-gray-100"
            >
              <option value={0}>ATM (0)</option>
              <option value={-1}>± 50 pts (1-Strike OTM)</option>
            </select>
          </div>
          <div>
            <label className="mb-1 block text-[11px] text-gray-400">Bias Filter</label>
            <select
              value={skipNeutralDays ? 'SKIP_NEUTRAL' : 'ALL'}
              onChange={(e) => setSkipNeutralDays(e.target.value === 'SKIP_NEUTRAL')}
              className="w-full rounded-lg border border-gray-700 bg-[#0B0F19] px-3 py-2 text-xs text-gray-100"
            >
              <option value="ALL">Trade All Days (CE vs PE Race — FIA Default)</option>
              <option value="SKIP_NEUTRAL">Skip NEUTRAL Days (Futures Bias)</option>
            </select>
          </div>
          <div>
            <label className="mb-1 block text-[11px] text-gray-400">Exit Mode</label>
            <select
              value={fibCapSl25 ? 'V3B' : 'V2'}
              onChange={(e) => setFibCapSl25(e.target.value === 'V3B')}
              className="w-full rounded-lg border border-amber-500/40 bg-[#0B0F19] px-3 py-2 text-xs font-semibold text-amber-300"
            >
              <option value="V2">V2: Fib Extension Target</option>
              <option value="V3B">V3b: Cap SL &le; 25 + 1.3R + BE@1.0R</option>
            </select>
          </div>
          <div>
            <label className="mb-1 block text-[11px] text-gray-400">Fib Extension</label>
            <select
              value={fibExt}
              disabled={fibCapSl25}
              onChange={(e) => setFibExt(Number(e.target.value))}
              className="w-full rounded-lg border border-cyan-500/40 bg-[#0B0F19] px-3 py-2 text-xs font-semibold text-cyan-300 disabled:opacity-40"
            >
              <option value={1.618}>1.618 (Standard Fib)</option>
              <option value={1.168}>1.168 (Conservative Fib)</option>
              <option value={1.272}>1.272 (Mid Fib)</option>
              <option value={2.0}>2.000 (1:1 Extension)</option>
            </select>
          </div>
          <div>
            <label className="mb-1 block text-[11px] text-gray-400">Cutoff Time (IST)</label>
            <select
              value={cutoffTime}
              onChange={(e) => setCutoffTime(e.target.value)}
              className="w-full rounded-lg border border-gray-700 bg-[#0B0F19] px-3 py-2 text-xs text-gray-100"
            >
              <option value="11:30">11:30 IST (Default)</option>
              <option value="12:30">12:30 IST</option>
              <option value="13:30">13:30 IST</option>
              <option value="14:45">14:45 IST</option>
            </select>
          </div>
        </div>
        <div className="mt-3 flex flex-wrap items-center gap-4 border-t border-gray-800/70 pt-2.5 text-xs">
          <div>
            <label className="mb-1 block text-[11px] text-gray-400">Simulation Mode</label>
            <select
              value={simMode}
              onChange={(e) => setSimMode(e.target.value as 'REALISTIC' | 'PINE_COMPATIBLE')}
              className="rounded-lg border border-gray-700 bg-[#0B0F19] px-2.5 py-1.5 text-xs text-gray-100"
            >
              <option value="REALISTIC">Realistic Fills (Gap/Tick/Ambiguity)</option>
              <option value="PINE_COMPATIBLE">Pine-Compatible (Trigger Fill)</option>
            </select>
          </div>
          <div>
            <label className="mb-1 block text-[11px] text-gray-400">Brokerage/Order (₹)</label>
            <input
              type="number"
              min={0}
              step={5}
              value={brokeragePerOrder}
              onChange={(e) => setBrokeragePerOrder(Number(e.target.value) || 0)}
              className="w-24 rounded-lg border border-gray-700 bg-[#0B0F19] px-2.5 py-1.5 text-xs text-gray-100"
            />
          </div>
          <div>
            <label className="mb-1 block text-[11px] text-gray-400">Taxes (%)</label>
            <input
              type="number"
              min={0}
              step={0.05}
              value={taxesPct}
              onChange={(e) => setTaxesPct(Number(e.target.value) || 0)}
              className="w-20 rounded-lg border border-gray-700 bg-[#0B0F19] px-2.5 py-1.5 text-xs text-gray-100"
            />
          </div>
          <div>
            <label className="mb-1 block text-[11px] text-gray-400">Slippage (pts)</label>
            <input
              type="number"
              min={0}
              step={0.05}
              value={slippagePts}
              onChange={(e) => setSlippagePts(Number(e.target.value) || 0)}
              className="w-20 rounded-lg border border-gray-700 bg-[#0B0F19] px-2.5 py-1.5 text-xs text-gray-100"
            />
          </div>
          <label className="mt-4 flex cursor-pointer items-center gap-2 text-gray-300">
            <input
              type="checkbox"
              checked={skip0DteExpiry}
              onChange={(e) => setSkip0DteExpiry(e.target.checked)}
              className="accent-amber-400"
            />
            <span>Skip 0-DTE Expiry</span>
          </label>
          <label className="mt-4 flex cursor-pointer items-center gap-2 text-gray-300">
            <input
              type="checkbox"
              checked={allowSimultaneousTouch}
              onChange={(e) => setAllowSimultaneousTouch(e.target.checked)}
              className="accent-cyan-400"
            />
            <span>Allow Simultaneous Touch</span>
          </label>
        </div>
      </div>

      {error && (
        <div className="flex items-center gap-2 rounded-xl border border-rose-500/40 bg-rose-500/10 p-3 text-xs text-rose-300">
          <AlertTriangle className="h-4 w-4 shrink-0" />
          <span>{error}</span>
        </div>
      )}

      {/* Step 3: Results & 1m Chart */}
      {result && (
        <>
          <div className="grid grid-cols-2 gap-3 sm:grid-cols-3 lg:grid-cols-6">
            <div className="rounded-xl border border-gray-800 bg-[#111827] p-3.5">
              <div className="text-[11px] text-gray-400">Trades</div>
              <div className="mt-1 text-xl font-bold text-white">{result.summary.total_trades}</div>
              <div className="text-[11px] text-gray-500">{result.summary.winning_trades}W / {result.summary.losing_trades}L</div>
            </div>
            <div className="rounded-xl border border-gray-800 bg-[#111827] p-3.5">
              <div className="text-[11px] text-gray-400">Win Rate</div>
              <div className="mt-1 text-xl font-bold text-emerald-400">{result.summary.win_rate}%</div>
              <div className="text-[11px] text-gray-500">{result.summary.contracts_tested} days</div>
            </div>
            <div className="rounded-xl border border-gray-800 bg-[#111827] p-3.5">
              <div className="text-[11px] text-gray-400">Net Points</div>
              <div className={`mt-1 text-xl font-bold ${result.summary.net_points >= 0 ? 'text-emerald-400' : 'text-rose-400'}`}>
                {result.summary.net_points >= 0 ? '+' : ''}{result.summary.net_points}
              </div>
              <div className="text-[11px] text-gray-500">1m Option pts</div>
            </div>
            <div className="rounded-xl border border-gray-800 bg-[#111827] p-3.5">
              <div className="text-[11px] text-gray-400">Net P&amp;L (Gross / Costs)</div>
              <div className={`mt-1 text-xl font-bold ${result.summary.net_pnl >= 0 ? 'text-emerald-400' : 'text-rose-400'}`}>
                ₹{result.summary.net_pnl.toLocaleString('en-IN')}
              </div>
              <div className="text-[11px] text-gray-500">
                Gross ₹{(result.summary.gross_pnl ?? result.summary.net_pnl).toLocaleString('en-IN')} • Costs ₹{(result.summary.total_costs ?? 0).toLocaleString('en-IN')}
              </div>
            </div>
            <div className="rounded-xl border border-gray-800 bg-[#111827] p-3.5">
              <div className="text-[11px] text-gray-400">Max Drawdown</div>
              <div className="mt-1 text-xl font-bold text-rose-400">₹{result.summary.max_drawdown.toLocaleString('en-IN')}</div>
              <div className="text-[11px] text-gray-500">Peak-to-trough</div>
            </div>
            <div className="rounded-xl border border-gray-800 bg-[#111827] p-3.5">
              <div className="text-[11px] text-gray-400">Profit Factor</div>
              <div className="mt-1 text-xl font-bold text-amber-400">{result.summary.profit_factor}</div>
              <div className="text-[11px] text-gray-500">Cache {result.summary.cache_hits} / API {result.summary.api_calls}</div>
            </div>
          </div>

          {/* Applied Settings, Skip Reasons & Quota Reconciliation */}
          {(result.applied_settings || result.skip_summary || result.quota_reconciliation) && (
            <details className="rounded-xl border border-gray-800 bg-[#111827] p-3.5 text-[11px] text-gray-300 space-y-2">
              <summary className="cursor-pointer font-semibold text-cyan-300">
                Run details · {result.day_statuses?.length ?? 0} sessions · {result.day_statuses?.filter(d => d.status !== 'TRADED').length ?? 0} skipped or without trades
              </summary>
              {result.applied_settings && (
                <div className="flex flex-wrap items-center gap-2">
                  <span className="font-semibold text-cyan-300">Applied:</span>
                  <span>Side: {String(result.applied_settings.side_mode)}</span>
                  <span>• Sim: {String(result.applied_settings.sim_mode)}</span>
                  <span>• Exit: {String(result.applied_settings.exit_mode)}</span>
                  <span>• Lot: {String(result.applied_settings.lot_size)}</span>
                  <span>• Costs: ₹{String(result.applied_settings.brokerage_per_order)}/ord + {String(result.applied_settings.taxes_pct)}%</span>
                </div>
              )}
              {result.skip_summary && (
                <div className="flex flex-wrap items-center gap-2">
                  <span className="font-semibold text-amber-300">Session Outcomes:</span>
                  {Object.entries(result.skip_summary).map(([k, v]) => (
                    <span key={k} className="rounded border border-gray-700 bg-[#0B0F19] px-2 py-0.5 font-mono">
                      {k}: {v}
                    </span>
                  ))}
                </div>
              )}
              {result.quota_reconciliation && (
                <div className="flex flex-wrap items-center gap-3 text-gray-400">
                  <span className="font-semibold text-emerald-300">Quota Reconciliation:</span>
                  <span>Contracts API: {result.quota_reconciliation.contracts_api_calls ?? 0}</span>
                  <span>Candles API: {result.quota_reconciliation.candles_api_calls ?? 0}</span>
                  <span>No-Data: {result.quota_reconciliation.no_data_calls ?? 0}</span>
                  <span>Retries: {result.quota_reconciliation.retry_calls ?? 0}</span>
                  <span>Total Calls: {result.quota_reconciliation.total_api_calls ?? 0}</span>
                </div>
              )}
              {result.day_statuses && result.day_statuses.some((d) => d.status !== 'TRADED') && (
                <div className="flex flex-wrap items-center gap-2 pt-1 text-[11px]">
                  <span className="font-semibold text-rose-300">Skipped / Non-Traded Dates:</span>
                  {result.day_statuses
                    .filter((d) => d.status !== 'TRADED')
                    .map((d) => (
                      <span key={d.date} className="rounded border border-rose-500/30 bg-rose-500/10 px-2 py-0.5 font-mono text-rose-200">
                        {d.date}: {d.status} ({d.reason})
                      </span>
                    ))}
                </div>
              )}
            </details>
          )}

          {equitySvg && (
            <div className="grid grid-cols-1 gap-4 lg:grid-cols-12">
              <div className="rounded-xl border border-gray-800 bg-[#111827] p-4 lg:col-span-7">
                <div className="mb-2 flex items-center justify-between">
                  <h3 className="text-sm font-semibold text-gray-100">Cumulative Equity Curve</h3>
                  <span className={`font-mono text-xs font-bold ${equitySvg.isPositive ? 'text-emerald-400' : 'text-rose-400'}`}>
                    ₹{equitySvg.endEquity.toLocaleString('en-IN')}
                  </span>
                </div>
                <svg viewBox={`0 0 ${equitySvg.w} ${equitySvg.h}`} className="h-48 w-full overflow-visible">
                  <path d={equitySvg.areaPath} fill={equitySvg.isPositive ? 'rgba(16,185,129,0.2)' : 'rgba(244,63,94,0.2)'} />
                  <path d={equitySvg.linePath} fill="none" stroke={equitySvg.isPositive ? '#10B981' : '#F43F5E'} strokeWidth="2.2" />
                </svg>
              </div>
              <div className="rounded-xl border border-gray-800 bg-[#111827] p-4 lg:col-span-5">
                <h3 className="mb-2 text-sm font-semibold text-gray-100">Monthly Net P&amp;L Breakdown</h3>
                <div className="flex h-48 items-end gap-2 pt-4">
                  {monthlyPnl.map((m) => {
                    const pct = Math.max(8, Math.round((Math.abs(m.pnl) / maxMonthlyAbs) * 100));
                    return (
                      <div key={m.month} className="flex h-full flex-1 flex-col items-center justify-end">
                        <div
                          style={{ height: `${pct}%` }}
                          className={`w-full max-w-[34px] rounded-t ${m.pnl >= 0 ? 'bg-emerald-500/80' : 'bg-rose-500/80'}`}
                          title={`${m.month}: ₹${m.pnl.toLocaleString('en-IN')}`}
                        />
                        <div className="mt-1 text-[10px] text-gray-400">{m.month.slice(2)}</div>
                      </div>
                    );
                  })}
                </div>
              </div>
            </div>
          )}

          {/* Interactive 1m Candlestick Chart */}
          {result.contracts.length > 0 && (
            <div className="rounded-xl border border-gray-800 bg-[#111827] p-4">
              <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
                <select
                  value={activeChartKey}
                  onChange={(e) => setActiveChartKey(e.target.value)}
                  className="w-full rounded-lg border border-gray-700 bg-[#0B0F19] px-3 py-1.5 text-xs font-semibold text-amber-400 sm:w-auto"
                >
                  {result.contracts.map((c) => {
                    const key = `${c.date ?? ''}|${c.symbol}`;
                    return (
                      <option key={key} value={key}>
                        {c.date} • {c.strike} {c.option_type} ({c.candle_count} 1m bars, Gross ₹{(c.gross_pnl ?? c.net_pnl ?? 0).toLocaleString('en-IN')}, Net ₹{(c.net_pnl ?? 0).toLocaleString('en-IN')})
                      </option>
                    );
                  })}
                </select>
                <div className="flex flex-wrap items-center gap-2">
                  <button
                    type="button"
                    onClick={handleExportCsv}
                    className="inline-flex items-center gap-1.5 rounded-lg border border-gray-700 bg-[#0B0F19] px-3 py-1.5 text-xs text-gray-200 hover:border-cyan-500/60"
                  >
                    <Download className="h-3.5 w-3.5 text-cyan-400" />
                    Export CSV
                  </button>
                  <button
                    type="button"
                    onClick={() => {
                      const amb = (result.day_statuses ?? []).filter((d) => d.status.startsWith('AMBIGUOUS'));
                      downloadCsv(
                        `fib916_ambiguous_${underlying.replace(':', '_')}.csv`,
                        ['date', 'expiry_date', 'status', 'reason', 'ce_symbol', 'pe_symbol', 'sim_mode'],
                        amb.map((d) => [d.date, d.expiry_date ?? '', d.status, d.reason, d.ce_symbol ?? '', d.pe_symbol ?? '', d.sim_mode ?? ''])
                      );
                    }}
                    className="inline-flex items-center gap-1.5 rounded-lg border border-amber-500/40 bg-amber-500/10 px-3 py-1.5 text-xs text-amber-300 hover:border-amber-400"
                  >
                    <Download className="h-3.5 w-3.5" />
                    Export Ambiguous Cases
                  </button>
                </div>
              </div>
              <div ref={chartContainerRef} className="w-full" />
            </div>
          )}

          {/* Trade-by-Trade Log */}
          <div className="rounded-xl border border-gray-800 bg-[#111827] p-4">
            <h3 className="mb-3 text-sm font-semibold text-gray-100">Trade-by-Trade Log ({result.trades.length})</h3>
            <div className="w-full overflow-x-auto">
              <table className="w-full text-left text-xs">
                <thead className="border-b border-gray-800 text-[11px] uppercase text-gray-400">
                  <tr>
                    <th className="px-3 py-2">Date</th>
                    <th className="px-3 py-2">Expiry</th>
                    <th className="px-3 py-2">Strike</th>
                    <th className="px-3 py-2">Setup / Source</th>
                    <th className="px-3 py-2">Trigger / Entry</th>
                    <th className="px-3 py-2">Orig SL / Trail SL / TP</th>
                    <th className="px-3 py-2" title="Net losses only. Distance from best premium during trade to target. A range means the exit minute high may have occurred after the stop.">Target missed (pts)</th>
                    <th className="px-3 py-2">Exit</th>
                    <th className="px-3 py-2">Reason</th>
                    <th className="px-3 py-2 text-right">Gross ₹</th>
                    <th className="px-3 py-2 text-right">Net ₹</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-gray-800/60">
                  {result.trades.map((t, idx) => {
                    const tvExp = formatTradingViewExpiry(underlying, t.expiry_date, t.option_symbol);
                    const tvSym = `${tvExp}${t.strike ?? ''}${t.option_type}`;
                    const rk = `${t.date}-${idx}`;
                    return (
                      <tr key={rk} className="hover:bg-gray-900/50">
                        <td className="whitespace-nowrap px-3 py-2 font-mono text-gray-200">{t.date}</td>
                        <td className="whitespace-nowrap px-3 py-2 font-mono text-cyan-300" title={t.expiry_date}>{tvExp}</td>
                        <td className="whitespace-nowrap px-3 py-2 font-mono">
                          <div className="flex items-center gap-1.5">
                            <span className="font-bold text-white">{t.strike} {t.option_type}</span>
                            <button
                              type="button"
                              onClick={() => {
                                navigator.clipboard?.writeText(tvSym);
                                setCopiedRowKey(rk);
                                setTimeout(() => setCopiedRowKey(null), 1500);
                              }}
                              title={`Copy ${tvSym}`}
                              className="text-gray-400 hover:text-cyan-300"
                            >
                              {copiedRowKey === rk ? <Check className="h-3.5 w-3.5 text-emerald-400" /> : <Copy className="h-3.5 w-3.5" />}
                            </button>
                          </div>
                        </td>
                        <td className="whitespace-nowrap px-3 py-2 text-amber-300" title={`CE: ${t.ce_symbol ?? '-'} | PE: ${t.pe_symbol ?? '-'}`}>
                          <div>{t.setup}</div>
                          <div className="text-[10px] text-gray-500">{t.sim_mode ?? 'REALISTIC'} • {t.bias_source ?? '-'}</div>
                        </td>
                        <td className="whitespace-nowrap px-3 py-2 font-mono text-gray-200">{t.trigger_time ?? t.entry_time} ({t.entry_price})</td>
                        <td className="whitespace-nowrap px-3 py-2 font-mono text-gray-400">{t.original_sl ?? t.sl_price} / {t.sl_price} / {t.target_price}</td>
                        <td className="whitespace-nowrap px-3 py-2 font-mono text-amber-300">
                          {t.target_miss_min == null || t.target_miss_max == null ? '—' :
                            t.target_miss_min === t.target_miss_max ? t.target_miss_min.toFixed(2) :
                            t.target_miss_min.toFixed(2) + '–' + t.target_miss_max.toFixed(2)}
                        </td>
                        <td className="whitespace-nowrap px-3 py-2 font-mono text-gray-200">{t.exit_time} ({t.exit_price})</td>
                        <td className="whitespace-nowrap px-3 py-2 font-semibold text-gray-200">{t.exit_reason}</td>
                        <td className={`whitespace-nowrap px-3 py-2 text-right font-mono font-bold ${(t.gross_pnl ?? t.pnl) >= 0 ? 'text-emerald-400' : 'text-rose-400'}`}>
                          ₹{(t.gross_pnl ?? t.pnl).toLocaleString('en-IN')}
                        </td>
                        <td className={`whitespace-nowrap px-3 py-2 text-right font-mono font-bold ${t.pnl >= 0 ? 'text-emerald-400' : 'text-rose-400'}`}>
                          ₹{t.pnl.toLocaleString('en-IN')}
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          </div>
        </>
      )}
    </div>
  );
};
