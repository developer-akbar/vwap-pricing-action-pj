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
import { AlertTriangle, Calendar, Download, Play, RefreshCw } from 'lucide-react';
import { api } from '../api';
import { attachPositionBoxOverlay } from '../utils/positionBoxOverlay';
import type { Class7PrepareStatus, Class7RunResponse, Class7ScannedDay, Class7Trade } from '../types';

type C7Period = 'Today' | 'Yesterday' | '1M' | '3M' | '6M' | '1Y' | 'Last Year' | 'CUSTOM';

function computePeriodDates(period: Exclude<C7Period, 'CUSTOM'>): { from: string; to: string } {
  const istNow = new Date(Date.now() + 330 * 60000);
  const toIso = (d: Date) => d.toISOString().slice(0, 10);
  if (period === 'Last Year') {
    const yr = istNow.getUTCFullYear() - 1;
    return { from: `${yr}-01-01`, to: `${yr}-12-31` };
  }
  if (period === 'Today') {
    return { from: toIso(istNow), to: toIso(istNow) };
  }
  const yest = new Date(istNow);
  yest.setUTCDate(yest.getUTCDate() - 1);
  if (period === 'Yesterday') {
    return { from: toIso(yest), to: toIso(yest) };
  }
  const start = new Date(yest);
  const months = period === '1Y' ? 12 : parseInt(period, 10);
  start.setUTCMonth(start.getUTCMonth() - months);
  start.setUTCDate(start.getUTCDate() + 1);
  return { from: toIso(start), to: toIso(yest) };
}

function formatIstTick(time: Time): string {
  if (typeof time !== 'number') return String(time);
  return new Date(time * 1000).toLocaleTimeString('en-IN', {
    timeZone: 'Asia/Kolkata',
    hour: '2-digit',
    minute: '2-digit',
    hour12: false,
  });
}

function downloadCsv(filename: string, headers: string[], rows: (string | number | null | undefined)[][]) {
  const esc = (v: string | number | null | undefined) => {
    const s = v === null || v === undefined ? '' : String(v);
    return s.includes(',') || s.includes('"') || s.includes('\n') ? `"${s.replace(/"/g, '""')}"` : s;
  };
  const csv = [headers.join(','), ...rows.map((r) => r.map(esc).join(','))].join('\n');
  const blob = new Blob([csv], { type: 'text/csv;charset=utf-8;' });
  const url = URL.createObjectURL(blob);
  const a = document.createElement('a');
  a.href = url;
  a.download = filename;
  a.click();
  URL.revokeObjectURL(url);
}

export const Class7Backtester: React.FC = () => {
  const [rangeFrom, setRangeFrom] = useState<string>('2026-01-01');
  const [rangeTo, setRangeTo] = useState<string>('2026-12-31');
  const [activePeriod, setActivePeriod] = useState<C7Period>('Last Year');

  const [selectionMode, setSelectionMode] = useState<'ATM' | 'PREMIUM' | 'FIXED_ITM'>('PREMIUM');
  const [premPreset, setPremPreset] = useState<string>('300');
  const [customPrem, setCustomPrem] = useState<number>(300);
  const premiumThreshold = premPreset === 'CUSTOM' ? customPrem : Number(premPreset);
  const [itmPreset, setItmPreset] = useState<string>('150');
  const [customItm, setCustomItm] = useState<number>(150);
  const itmOffset = itmPreset === 'CUSTOM' ? customItm : Number(itmPreset);

  const [bufPreset, setBufPreset] = useState<string>('1');
  const [customBuf, setCustomBuf] = useState<number>(1);
  const entryBuffer = bufPreset === 'CUSTOM' ? customBuf : Number(bufPreset);

  const [smallThresh, setSmallThresh] = useState<number>(20);
  const [largeThresh, setLargeThresh] = useState<number>(60);

  const [slPreset, setSlPreset] = useState<string>('0.55');
  const [customSl, setCustomSl] = useState<number>(0.55);
  const fibSlRatio = slPreset === 'CUSTOM' ? customSl : Number(slPreset);

  const [targetPreset, setTargetPreset] = useState<string>('1.618');
  const [customTarget, setCustomTarget] = useState<number>(1.618);
  const targetMult = targetPreset === 'CUSTOM' ? customTarget : Number(targetPreset);

  const [wickSl, setWickSl] = useState<boolean>(false);
  const [nextMinuteFills, setNextMinuteFills] = useState<boolean>(false);
  const [cutoffTime, setCutoffTime] = useState<string>('11:30');
  const [exitTime, setExitTime] = useState<string>('15:00');
  const [brokerage, setBrokerage] = useState<number>(20);
  const [taxesPct, setTaxesPct] = useState<number>(0.1);
  const [slippagePts, setSlippagePts] = useState<number>(0);
  const [skipExpiryDays, setSkipExpiryDays] = useState<boolean>(false);
  const [compareAllTargets, setCompareAllTargets] = useState<boolean>(true);

  const [scanning, setScanning] = useState<boolean>(false);
  const [running, setRunning] = useState<boolean>(false);
  const [error, setError] = useState<string | null>(null);
  const [scannedDays, setScannedDays] = useState<Class7ScannedDay[]>([]);
  const [availableThresholds, setAvailableThresholds] = useState<Record<string, number>>({});
  const [prepareJob, setPrepareJob] = useState<Class7PrepareStatus | null>(null);
  const [result, setResult] = useState<Class7RunResponse | null>(null);
  const [selectedTradeDate, setSelectedTradeDate] = useState<string>('');
  const [chartCandles, setChartCandles] = useState<
    Array<{ time: number; open: number; high: number; low: number; close: number; volume: number }>
  >([]);

  const chartContainerRef = useRef<HTMLDivElement | null>(null);

  // Invalidate stale scan/results/preparation progress when date range or strike selection changes
  useEffect(() => {
    setScannedDays([]);
    setResult(null);
    setChartCandles([]);
    setPrepareJob((prev) => (prev?.status === 'RUNNING' ? prev : null));
  }, [rangeFrom, rangeTo, selectionMode, premPreset, customPrem, itmPreset, customItm]);

  useEffect(() => {
    api.getClass7PrepareStatus().then(setPrepareJob).catch(() => {});
  }, []);

  useEffect(() => {
    if (!prepareJob || prepareJob.status !== 'RUNNING') return;
    const id = window.setInterval(async () => {
      try {
        const st = await api.getClass7PrepareStatus();
        setPrepareJob(st);
        if (st.status === 'COMPLETED' || st.status === 'FAILED') {
          if (scannedDays.length > 0) {
            api.scanClass7Days({
              range_from: rangeFrom,
              range_to: rangeTo,
              selection_mode: selectionMode,
              premium_threshold: premiumThreshold,
              itm_offset: itmOffset,
            }).then((r) => {
              setScannedDays(r.days);
              setAvailableThresholds(r.available_thresholds || {});
            }).catch(() => {});
          }
        }
      } catch {
        // ignore transient poll error
      }
    }, 1500);
    return () => window.clearInterval(id);
  }, [prepareJob?.status, rangeFrom, rangeTo, selectionMode, premiumThreshold, itmOffset, scannedDays.length]);

  const handleRun = async (overrideTargetMult?: number) => {
    if (scannedDays.length === 0) {
      setError('Click "1. Scan Trading Days" first.');
      return;
    }
    const useTarget = overrideTargetMult ?? targetMult;
    setRunning(true);
    setError(null);
    try {
      const res = await api.runClass7Backtest({
        days: scannedDays,
        selection_mode: selectionMode,
        premium_threshold: premiumThreshold,
        itm_offset: itmOffset,
        entry_buffer: entryBuffer,
        small_thresh: smallThresh,
        large_thresh: largeThresh,
        fib_sl_ratio: fibSlRatio,
        target_mult: useTarget,
        wick_sl: wickSl,
        next_minute_fills: nextMinuteFills,
        cutoff_time: cutoffTime,
        exit_time: exitTime,
        brokerage_per_order: brokerage,
        taxes_pct: taxesPct,
        slippage_pts: slippagePts,
        skip_expiry_days: skipExpiryDays,
        compare_all_targets: compareAllTargets,
      });
      setResult(res);
      if (res.trades.length > 0) {
        setSelectedTradeDate(res.trades[0].date);
      }
    } catch (e: unknown) {
      setError(e instanceof Error ? e.message : 'Class 7 backtest failed');
    } finally {
      setRunning(false);
    }
  };

  const activeTrade: Class7Trade | null = useMemo(() => {
    if (!result || result.trades.length === 0) return null;
    return result.trades.find((t) => t.date === selectedTradeDate) ?? result.trades[0];
  }, [result, selectedTradeDate]);

  useEffect(() => {
    if (!activeTrade || activeTrade.strike == null) {
      setChartCandles([]);
      return;
    }
    api
      .getClass7Chart({
        date: activeTrade.date,
        expiry_date: activeTrade.expiry_date,
        strike: activeTrade.strike,
        option_type: activeTrade.option_type,
      })
      .then((res) => setChartCandles(res.candles))
      .catch(() => setChartCandles([]));
  }, [activeTrade]);

  useEffect(() => {
    if (!chartContainerRef.current || chartCandles.length === 0 || !activeTrade) return;
    const chart = createChart(chartContainerRef.current, {
      layout: { background: { type: ColorType.Solid, color: '#0B0F19' }, textColor: '#9CA3AF' },
      grid: { vertLines: { color: '#1F2937' }, horzLines: { color: '#1F2937' } },
      width: chartContainerRef.current.clientWidth,
      height: 440,
      timeScale: {
        timeVisible: true,
        secondsVisible: false,
        borderColor: '#374151',
        tickMarkFormatter: (t: Time) => formatIstTick(t),
      },
      localization: { timeFormatter: (t: Time) => formatIstTick(t) },
      rightPriceScale: { borderColor: '#374151' },
    });

    const candleSeries = chart.addSeries(CandlestickSeries, {
      upColor: '#10B981',
      downColor: '#F43F5E',
      borderVisible: false,
      wickUpColor: '#10B981',
      wickDownColor: '#F43F5E',
    });

    candleSeries.setData(
      chartCandles.map((c) => ({
        time: c.time as UTCTimestamp,
        open: c.open,
        high: c.high,
        low: c.low,
        close: c.close,
      }))
    );

    const refTs = chartCandles[0].time as UTCTimestamp;
    const markers: SeriesMarker<Time>[] = [
      {
        time: refTs,
        position: 'aboveBar',
        color: '#F59E0B',
        shape: 'circle',
        text: `09:15 Ref (R=${activeTrade.range})`,
      },
      {
        time: activeTrade.entry_ts as UTCTimestamp,
        position: 'belowBar',
        color: '#22C55E',
        shape: 'arrowUp',
        text: `BUY @ ${activeTrade.entry_price}`,
      },
      {
        time: activeTrade.exit_ts as UTCTimestamp,
        position: 'aboveBar',
        color: activeTrade.net_pnl >= 0 ? '#10B981' : '#EF4444',
        shape: 'arrowDown',
        text: `${activeTrade.exit_reason} @ ${activeTrade.exit_price}`,
      },
    ];
    markers.sort((a, b) => Number(a.time) - Number(b.time));
    createSeriesMarkers(candleSeries, markers);

    const priceLines: Array<{ price: number; color: string; title: string; style: LineStyle }> = [
      { price: activeTrade.first_high, color: '#9CA3AF', title: `H ${activeTrade.first_high}`, style: LineStyle.Dotted },
      { price: activeTrade.first_low, color: '#9CA3AF', title: `L ${activeTrade.first_low}`, style: LineStyle.Dotted },
      { price: activeTrade.entry_price, color: '#38BDF8', title: `Entry ${activeTrade.entry_price}`, style: LineStyle.Dashed },
      { price: activeTrade.sl_price, color: '#F43F5E', title: `SL ${activeTrade.sl_price}`, style: LineStyle.Dotted },
      { price: activeTrade.t1_price, color: '#22C55E', title: `T1 ${activeTrade.t1_price}`, style: LineStyle.Dashed },
      { price: activeTrade.t2_price, color: '#14B8A6', title: `T2 ${activeTrade.t2_price}`, style: LineStyle.Dotted },
      { price: activeTrade.t3_price, color: '#A855F7', title: `T3 ${activeTrade.t3_price}`, style: LineStyle.Dotted },
    ];
    for (const pl of priceLines) {
      candleSeries.createPriceLine({
        price: pl.price,
        color: pl.color,
        lineWidth: 1,
        lineStyle: pl.style,
        axisLabelVisible: true,
        title: pl.title,
      });
    }

    chart.timeScale().fitContent();
    const detachBoxes = attachPositionBoxOverlay(chart, candleSeries, chartContainerRef.current, [
      {
        entryTs: activeTrade.entry_ts,
        exitTs: activeTrade.exit_ts,
        entryPrice: activeTrade.entry_price,
        slPrice: activeTrade.sl_price,
        targetPrice: activeTrade.target_price,
        points: Math.round((activeTrade.exit_price - activeTrade.entry_price) * 100) / 100,
        pnl: activeTrade.net_pnl,
        exitReason: activeTrade.exit_reason,
      },
    ]);

    const onResize = () => {
      if (chartContainerRef.current) chart.applyOptions({ width: chartContainerRef.current.clientWidth });
    };
    window.addEventListener('resize', onResize);
    return () => {
      window.removeEventListener('resize', onResize);
      detachBoxes();
      chart.remove();
    };
  }, [chartCandles, activeTrade]);

  const equitySvg = useMemo(() => {
    const trades = result?.trades ?? [];
    if (trades.length === 0) return null;
    let cur = 0;
    const pts = [0];
    for (const t of trades) {
      cur += t.net_pnl;
      pts.push(Math.round(cur * 100) / 100);
    }
    const w = 680;
    const h = 180;
    const pad = 12;
    const minV = Math.min(...pts);
    const maxV = Math.max(...pts);
    const rng = Math.max(1, maxV - minV);
    const coords = pts.map((v, i) => ({
      x: pad + (i / Math.max(1, pts.length - 1)) * (w - pad * 2),
      y: h - pad - ((v - minV) / rng) * (h - pad * 2),
    }));
    const linePath = coords.map((c, i) => `${i === 0 ? 'M' : 'L'} ${c.x.toFixed(1)} ${c.y.toFixed(1)}`).join(' ');
    const areaPath = `${linePath} L ${coords[coords.length - 1].x.toFixed(1)} ${h - pad} L ${coords[0].x.toFixed(1)} ${h - pad} Z`;
    return { w, h, linePath, areaPath, endVal: pts[pts.length - 1], isPositive: pts[pts.length - 1] >= 0 };
  }, [result]);

  const maxMonthlyAbs = useMemo(() => {
    if (!result?.monthly?.length) return 1;
    return Math.max(1, ...result.monthly.map((m) => Math.abs(m.net_pnl)));
  }, [result]);

  const handleExportCsv = () => {
    if (!result) return;
    const headers = [
      'date', 'expiry_date', 'strike', 'side', 'option_symbol',
      'first_open', 'first_high', 'first_low', 'first_close', 'range', 'fib_base', 'fib_width',
      'trigger_price', 'entry_time', 'entry_price', 'sl_price', 't1_price', 't2_price', 't3_price',
      'target_price', 'exit_time', 'exit_price', 'exit_reason', 'target_missed_pts',
      'lot_size', 'investment', 'gross_pnl', 'costs_rs', 'net_pnl',
    ];
    const rows = result.trades.map((t) => [
      t.date, t.expiry_date, t.strike, t.option_type, t.option_symbol,
      t.first_open, t.first_high, t.first_low, t.first_close, t.range, t.fib_base, t.fib_width,
      t.trigger_price, t.entry_time, t.entry_price, t.sl_price, t.t1_price, t.t2_price, t.t3_price,
      t.target_price, t.exit_time, t.exit_price, t.exit_reason, t.target_missed_pts,
      t.lot_size, t.investment, t.gross_pnl, t.costs_rs, t.net_pnl,
    ]);
    downloadCsv(`class7_${selectionMode}_${selectionMode === 'FIXED_ITM' ? itmOffset : premiumThreshold}_trades.csv`, headers, rows);
  };

  const premOptionEnabled = (th: string) => {
    if (th === '300') return true;
    const cnt = availableThresholds[th];
    return cnt === undefined || cnt > 0;
  };

  return (
    <div className="space-y-5">
      <div className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-gray-800 bg-[#111827] p-4">
        <div>
          <h2 className="flex items-center gap-2 text-base font-bold text-white">
            <Calendar className="h-4 w-4 text-emerald-400" />
            916 Fibonacci – Class 7 (NIFTY 1m • Independent Engine)
          </h2>
          <p className="text-xs text-gray-400">
            09:15 Reference Candle • Fib Base/Width &amp; Close-SL Confirmation • ATM &amp; ITM Premium Selection • 100% Local Cache
          </p>
        </div>
      </div>

      {/* Controls */}
      <div className="rounded-xl border border-gray-800 bg-[#111827] p-4 space-y-4">
        <div className="flex flex-wrap items-end gap-3">
          <div>
            <label className="mb-1 block text-[11px] text-gray-400">Quick Period</label>
            <div className="flex flex-wrap rounded-lg border border-gray-700 bg-[#0B0F19] p-0.5 text-[11px]">
              {(['Today', 'Yesterday', '1M', '3M', '6M', '1Y', 'Last Year'] as const).map((p) => (
                <button
                  key={p}
                  type="button"
                  onClick={() => {
                    const dt = computePeriodDates(p);
                    setRangeFrom(dt.from);
                    setRangeTo(dt.to);
                    setActivePeriod(p);
                  }}
                  className={`rounded px-2 py-1 font-semibold ${
                    activePeriod === p ? 'bg-cyan-500 text-gray-950' : 'text-gray-400 hover:text-white'
                  }`}
                >
                  {p}
                </button>
              ))}
            </div>
          </div>
          <div>
            <label className="mb-1 block text-[11px] text-gray-400">From</label>
            <input type="date" value={rangeFrom} onChange={(e) => { setRangeFrom(e.target.value); setActivePeriod('CUSTOM'); }} className="rounded-lg border border-gray-700 bg-[#0B0F19] px-2.5 py-1.5 text-xs text-gray-100 [color-scheme:dark]" />
          </div>
          <div>
            <label className="mb-1 block text-[11px] text-gray-400">To</label>
            <input type="date" value={rangeTo} onChange={(e) => { setRangeTo(e.target.value); setActivePeriod('CUSTOM'); }} className="rounded-lg border border-gray-700 bg-[#0B0F19] px-2.5 py-1.5 text-xs text-gray-100 [color-scheme:dark]" />
          </div>
          <div>
            <label className="mb-1 block text-[11px] text-gray-400">Strike Mode</label>
            <select value={selectionMode} onChange={(e) => setSelectionMode(e.target.value as 'ATM' | 'PREMIUM' | 'FIXED_ITM')} className="rounded-lg border border-gray-700 bg-[#0B0F19] px-3 py-1.5 text-xs text-gray-100">
              <option value="PREMIUM">Premium-Based (ITM)</option>
              <option value="FIXED_ITM">Fixed ITM Offset</option>
              <option value="ATM">ATM Strike</option>
            </select>
          </div>
          {selectionMode === 'FIXED_ITM' && (
            <div>
              <label className="mb-1 block text-[11px] text-gray-400">ITM Offset (pts)</label>
              <div className="flex items-center gap-1.5">
                <select value={itmPreset} onChange={(e) => setItmPreset(e.target.value)} className="rounded-lg border border-gray-700 bg-[#0B0F19] px-2.5 py-1.5 text-xs text-gray-100">
                  {['50', '100', '150', '200', '250', '300'].map((off) => (
                    <option key={off} value={off}>{off}</option>
                  ))}
                  <option value="CUSTOM">Custom</option>
                </select>
                {itmPreset === 'CUSTOM' && (
                  <input type="number" step={50} min={50} value={customItm} onChange={(e) => setCustomItm(Number(e.target.value) || 150)} className="w-20 rounded-lg border border-gray-700 bg-[#0B0F19] px-2 py-1.5 text-xs text-gray-100" />
                )}
              </div>
            </div>
          )}
          {selectionMode === 'PREMIUM' && (
            <div>
              <label className="mb-1 block text-[11px] text-gray-400">Premium Threshold (₹)</label>
              <div className="flex items-center gap-1.5">
                <select value={premPreset} onChange={(e) => setPremPreset(e.target.value)} className="rounded-lg border border-gray-700 bg-[#0B0F19] px-2.5 py-1.5 text-xs text-gray-100">
                  {['200', '250', '300', '350', '400'].map((th) => (
                    <option key={th} value={th} disabled={!premOptionEnabled(th)}>
                      ₹{th}+ {availableThresholds[th] !== undefined ? `(${availableThresholds[th]}d)` : ''}
                    </option>
                  ))}
                  <option value="CUSTOM">Custom</option>
                </select>
                {premPreset === 'CUSTOM' && (
                  <input type="number" value={customPrem} onChange={(e) => setCustomPrem(Number(e.target.value) || 0)} className="w-20 rounded-lg border border-gray-700 bg-[#0B0F19] px-2 py-1.5 text-xs text-gray-100" />
                )}
              </div>
            </div>
          )}
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <button
            onClick={async () => {
              setScanning(true);
              setError(null);
              setPrepareJob((prev) => (prev?.status === 'RUNNING' ? prev : null));
              try {
                const res = await api.scanClass7Days({
                  range_from: rangeFrom,
                  range_to: rangeTo,
                  selection_mode: selectionMode,
                  premium_threshold: premiumThreshold,
                  itm_offset: itmOffset,
                });
                setScannedDays(res.days);
                setAvailableThresholds(res.available_thresholds || {});
              } catch (e: unknown) {
                setError(e instanceof Error ? e.message : 'Class 7 scan failed');
              } finally {
                setScanning(false);
              }
            }}
            disabled={scanning}
            className="inline-flex items-center gap-1.5 rounded-lg bg-cyan-500 px-3.5 py-2 text-xs font-semibold text-gray-950 hover:bg-cyan-400 disabled:opacity-50"
          >
            <RefreshCw className={`h-3.5 w-3.5 ${scanning ? 'animate-spin' : ''}`} />
            {scanning ? 'Scanning...' : 'Scan Trading Days'}
          </button>
          <button
            type="button"
            onClick={async () => {
              if (scannedDays.length === 0) {
                setError('Click "Scan Trading Days" first.');
                return;
              }
              setError(null);
              try {
                const st = await api.startClass7Prepare({ days: scannedDays, selection_mode: selectionMode, premium_threshold: premiumThreshold, itm_offset: itmOffset });
                setPrepareJob(st);
              } catch (e: unknown) {
                setError(e instanceof Error ? e.message : 'Failed to start preparation');
              }
            }}
            disabled={running || scannedDays.length === 0 || prepareJob?.status === 'RUNNING'}
            className="inline-flex items-center gap-1.5 rounded-lg border border-amber-500/40 bg-amber-500/15 px-3 py-2 text-xs font-semibold text-amber-300 hover:bg-amber-500/25 disabled:opacity-50"
          >
            <RefreshCw className={`h-3.5 w-3.5 ${prepareJob?.status === 'RUNNING' ? 'animate-spin' : ''}`} />
            Download / Prepare Missing Data
          </button>
          {prepareJob && prepareJob.failed_contracts.length > 0 && prepareJob.status !== 'RUNNING' && (
            <button
              type="button"
              onClick={() => api.retryClass7PrepareFailed().then(setPrepareJob).catch((e) => setError(String(e)))}
              className="inline-flex items-center gap-1.5 rounded-lg border border-rose-500/40 bg-rose-500/15 px-3 py-2 text-xs font-semibold text-rose-300 hover:bg-rose-500/25"
            >
              Retry Failed ({prepareJob.failed_contracts.length})
            </button>
          )}
          <button onClick={() => handleRun()} disabled={running || scannedDays.length === 0} className="inline-flex items-center gap-1.5 rounded-lg bg-emerald-500 px-3.5 py-2 text-xs font-bold text-gray-950 hover:bg-emerald-400 disabled:opacity-50">
            <Play className="h-3.5 w-3.5" />
            {running ? 'Running Cached...' : 'Run Backtest Using Cached Data'}
          </button>
        </div>

        {prepareJob && prepareJob.status !== 'IDLE' && (
          <div className="rounded-lg border border-cyan-500/30 bg-[#0B0F19] p-3 text-[11px] space-y-2">
            <div className="flex flex-wrap items-center gap-3 text-gray-200">
              <span className="font-bold text-cyan-300">Prepare: {prepareJob.status}</span>
              <span>Dates: <strong>{prepareJob.completed_dates}/{prepareJob.total_dates}</strong> ({prepareJob.progress_pct}%)</span>
              {prepareJob.current_date && <span>Current: <strong className="font-mono">{prepareJob.current_date}</strong></span>}
              <span>API: <strong>{prepareJob.api_calls}</strong></span>
              <span>Cache Hits: <strong>{prepareJob.cache_hits}</strong></span>
              <span>Retries: <strong>{prepareJob.retries}</strong></span>
              <span>Failed: <strong className="text-rose-400">{prepareJob.failed_contracts.length}</strong></span>
              <span>Elapsed: <strong>{prepareJob.elapsed_sec}s</strong></span>
              {prepareJob.eta_sec != null && <span>ETA: <strong>{prepareJob.eta_sec}s</strong></span>}
            </div>
            <div className="h-1.5 w-full overflow-hidden rounded bg-gray-800">
              <div className="h-full bg-cyan-400 transition-all" style={{ width: `${Math.min(100, prepareJob.progress_pct)}%` }} />
            </div>
          </div>
        )}

        <div className="grid grid-cols-2 gap-3 border-t border-gray-800/70 pt-3 sm:grid-cols-3 lg:grid-cols-6 text-xs">
          <div>
            <label className="mb-1 block text-[11px] text-gray-400">Entry Buffer (pts)</label>
            <select value={bufPreset} onChange={(e) => setBufPreset(e.target.value)} className="w-full rounded-lg border border-gray-700 bg-[#0B0F19] px-2.5 py-1.5 text-xs text-gray-100">
              <option value="0.55">+0.55</option>
              <option value="1">+1.00 (Class 7)</option>
              <option value="2">+2.00</option>
              <option value="CUSTOM">Custom</option>
            </select>
            {bufPreset === 'CUSTOM' && <input type="number" step={0.05} value={customBuf} onChange={(e) => setCustomBuf(Number(e.target.value) || 0)} className="mt-1 w-full rounded border border-gray-700 bg-[#0B0F19] px-2 py-1 text-xs" />}
          </div>
          <div>
            <label className="mb-1 block text-[11px] text-gray-400">Small / Large Range</label>
            <div className="flex gap-1.5">
              <input type="number" value={smallThresh} onChange={(e) => setSmallThresh(Number(e.target.value) || 20)} className="w-1/2 rounded-lg border border-gray-700 bg-[#0B0F19] px-2 py-1.5 text-xs" title="Small Candle Threshold" />
              <input type="number" value={largeThresh} onChange={(e) => setLargeThresh(Number(e.target.value) || 60)} className="w-1/2 rounded-lg border border-gray-700 bg-[#0B0F19] px-2 py-1.5 text-xs" title="Large Candle Threshold" />
            </div>
          </div>
          <div>
            <label className="mb-1 block text-[11px] text-gray-400">Fibonacci SL Ratio</label>
            <select value={slPreset} onChange={(e) => setSlPreset(e.target.value)} className="w-full rounded-lg border border-gray-700 bg-[#0B0F19] px-2.5 py-1.5 text-xs text-gray-100">
              <option value="0.5">0.50 (50%)</option>
              <option value="0.55">0.55 (55% Class 7)</option>
              <option value="0.6">0.60 (60%)</option>
              <option value="CUSTOM">Custom</option>
            </select>
            {slPreset === 'CUSTOM' && <input type="number" step={0.05} value={customSl} onChange={(e) => setCustomSl(Number(e.target.value) || 0.55)} className="mt-1 w-full rounded border border-gray-700 bg-[#0B0F19] px-2 py-1 text-xs" />}
          </div>
          <div>
            <label className="mb-1 block text-[11px] text-gray-400">Target Multiplier</label>
            <select value={targetPreset} onChange={(e) => setTargetPreset(e.target.value)} className="w-full rounded-lg border border-amber-500/40 bg-[#0B0F19] px-2.5 py-1.5 text-xs font-semibold text-amber-300">
              <option value="1.618">T1: 1.618</option>
              <option value="2.618">T2: 2.618</option>
              <option value="3.618">T3: 3.618</option>
              <option value="CUSTOM">Custom</option>
            </select>
            {targetPreset === 'CUSTOM' && <input type="number" step={0.1} value={customTarget} onChange={(e) => setCustomTarget(Number(e.target.value) || 1.618)} className="mt-1 w-full rounded border border-gray-700 bg-[#0B0F19] px-2 py-1 text-xs" />}
          </div>
          <div>
            <label className="mb-1 block text-[11px] text-gray-400">SL &amp; Fill Execution</label>
            <div className="space-y-1">
              <select value={wickSl ? 'WICK' : 'CLOSE'} onChange={(e) => setWickSl(e.target.value === 'WICK')} className="w-full rounded border border-gray-700 bg-[#0B0F19] px-2 py-1 text-[11px]">
                <option value="CLOSE">Candle Close SL (Class 7)</option>
                <option value="WICK">Wick SL</option>
              </select>
              <select value={nextMinuteFills ? 'NEXT' : 'TRIGGER'} onChange={(e) => setNextMinuteFills(e.target.value === 'NEXT')} className="w-full rounded border border-gray-700 bg-[#0B0F19] px-2 py-1 text-[11px]">
                <option value="TRIGGER">Trigger Fills</option>
                <option value="NEXT">Next-Minute Fills</option>
              </select>
            </div>
          </div>
          <div className="grid grid-cols-2 gap-2">
            <div>
              <label className="mb-1 block text-[11px] text-gray-400">Entry Cutoff (IST)</label>
              <input type="text" value={cutoffTime} onChange={(e) => setCutoffTime(e.target.value)} className="w-full rounded border border-gray-700 bg-[#0B0F19] px-2 py-1.5 text-xs" />
            </div>
            <div>
              <label className="mb-1 block text-[11px] text-gray-400">Exit Time (IST)</label>
              <input type="text" value={exitTime} onChange={(e) => setExitTime(e.target.value)} className="w-full rounded border border-gray-700 bg-[#0B0F19] px-2 py-1.5 text-xs" />
            </div>
            <div>
              <label className="mb-1 block text-[11px] text-gray-400">Brokerage (₹/ord)</label>
              <input type="number" value={brokerage} onChange={(e) => setBrokerage(Number(e.target.value) || 0)} className="w-full rounded border border-gray-700 bg-[#0B0F19] px-2 py-1.5 text-xs" />
            </div>
            <div>
              <label className="mb-1 block text-[11px] text-gray-400">Taxes (%)</label>
              <input type="number" step={0.05} value={taxesPct} onChange={(e) => setTaxesPct(Number(e.target.value) || 0)} className="w-full rounded border border-gray-700 bg-[#0B0F19] px-2 py-1.5 text-xs" />
            </div>
          </div>
        </div>

        <div className="flex flex-wrap items-center gap-4 border-t border-gray-800/70 pt-2 text-xs text-gray-300">
          <div className="flex items-center gap-1.5">
            <span>Slippage (pts):</span>
            <input type="number" step={0.05} value={slippagePts} onChange={(e) => setSlippagePts(Number(e.target.value) || 0)} className="w-16 rounded border border-gray-700 bg-[#0B0F19] px-2 py-1 text-xs" />
          </div>
          <label className="flex cursor-pointer items-center gap-2">
            <input type="checkbox" checked={skipExpiryDays} onChange={(e) => setSkipExpiryDays(e.target.checked)} className="accent-amber-400" />
            <span>Skip Expiry Days</span>
          </label>
          <label className="flex cursor-pointer items-center gap-2">
            <input type="checkbox" checked={compareAllTargets} onChange={(e) => setCompareAllTargets(e.target.checked)} className="accent-emerald-400" />
            <span>Compare All Three Targets (T1 / T2 / T3)</span>
          </label>
        </div>
      </div>

      {error && (
        <div className="flex items-center gap-2 rounded-xl border border-rose-500/40 bg-rose-500/10 p-3 text-xs text-rose-300">
          <AlertTriangle className="h-4 w-4 shrink-0" />
          <span>{error}</span>
        </div>
      )}

      {/* Scanned Trading Days Accordion */}
      {scannedDays.length > 0 && (
        <details open className="rounded-xl border border-gray-800 bg-[#111827] p-4">
          <summary className="cursor-pointer text-xs font-semibold text-cyan-300">
            Trading Days ({scannedDays.length}) • CE Cached: {scannedDays.filter((d) => d.ce_cached).length} • PE Cached: {scannedDays.filter((d) => d.pe_cached).length}
          </summary>
          <div className="mt-3 max-h-60 overflow-auto rounded-lg border border-gray-800 bg-[#0B0F19]">
            <table className="w-full text-left text-xs">
              <thead className="sticky top-0 border-b border-gray-800 bg-[#111827] text-[11px] uppercase text-gray-400">
                <tr>
                  <th className="px-3 py-2">Date</th>
                  <th className="px-3 py-2">Expiry</th>
                  <th className="px-3 py-2 text-right">Spot Open</th>
                  <th className="px-3 py-2 text-right">ATM</th>
                  <th className="px-3 py-2 text-right">CE Strike (09:15 Prem)</th>
                  <th className="px-3 py-2 text-right">PE Strike (09:15 Prem)</th>
                  <th className="px-3 py-2">CE Cache</th>
                  <th className="px-3 py-2">PE Cache</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-gray-800/60">
                {scannedDays.map((d) => (
                  <tr key={d.date} className="hover:bg-gray-900/50">
                    <td className="px-3 py-1.5 font-mono text-gray-200">{d.date}</td>
                    <td className="px-3 py-1.5 font-mono text-cyan-300">{d.expiry_date}</td>
                    <td className="px-3 py-1.5 text-right font-mono">{d.spot_open.toFixed(2)}</td>
                    <td className="px-3 py-1.5 text-right font-mono text-amber-300">{d.atm_strike}</td>
                    <td className="px-3 py-1.5 text-right font-mono">
                      {d.ce_strike ?? '—'} {d.ce_premium_0915 != null ? `(₹${d.ce_premium_0915})` : ''}
                    </td>
                    <td className="px-3 py-1.5 text-right font-mono">
                      {d.pe_strike ?? '—'} {d.pe_premium_0915 != null ? `(₹${d.pe_premium_0915})` : ''}
                    </td>
                    <td className="px-3 py-1.5 text-[11px]">
                      {d.ce_cached ? <span className="text-emerald-400">Cached</span> : <span className="text-rose-400">{d.ce_status}</span>}
                    </td>
                    <td className="px-3 py-1.5 text-[11px]">
                      {d.pe_cached ? <span className="text-emerald-400">Cached</span> : <span className="text-rose-400">{d.pe_status}</span>}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </details>
      )}

      {/* Results Dashboard */}
      {result && (
        <>
          <div className="grid grid-cols-2 gap-3 sm:grid-cols-4 lg:grid-cols-8">
            <div className="rounded-xl border border-gray-800 bg-[#111827] p-3">
              <div className="text-[11px] text-gray-400">Trades</div>
              <div className="mt-1 text-lg font-bold text-white">{result.summary.trades}</div>
              <div className="text-[10px] text-gray-500">{result.summary.wins}W / {result.summary.losses}L</div>
            </div>
            <div className="rounded-xl border border-gray-800 bg-[#111827] p-3">
              <div className="text-[11px] text-gray-400">Win Rate</div>
              <div className="mt-1 text-lg font-bold text-emerald-400">{result.summary.win_rate}%</div>
              <div className="text-[10px] text-gray-500">PF {result.summary.profit_factor}</div>
            </div>
            <div className="rounded-xl border border-gray-800 bg-[#111827] p-3">
              <div className="text-[11px] text-gray-400">Gross P&amp;L</div>
              <div className={`mt-1 text-lg font-bold ${result.summary.gross_pnl >= 0 ? 'text-emerald-400' : 'text-rose-400'}`}>
                ₹{result.summary.gross_pnl.toLocaleString('en-IN')}
              </div>
              <div className="text-[10px] text-gray-500">Costs ₹{result.summary.total_costs.toLocaleString('en-IN')}</div>
            </div>
            <div className="rounded-xl border border-gray-800 bg-[#111827] p-3">
              <div className="text-[11px] text-gray-400">Net P&amp;L</div>
              <div className={`mt-1 text-lg font-bold ${result.summary.net_pnl >= 0 ? 'text-emerald-400' : 'text-rose-400'}`}>
                ₹{result.summary.net_pnl.toLocaleString('en-IN')}
              </div>
              <div className="text-[10px] text-gray-500">Exp ₹{result.summary.expectancy}</div>
            </div>
            <div className="rounded-xl border border-gray-800 bg-[#111827] p-3">
              <div className="text-[11px] text-gray-400">Max Drawdown</div>
              <div className="mt-1 text-lg font-bold text-rose-400">₹{result.summary.max_drawdown.toLocaleString('en-IN')}</div>
            </div>
            <div className="rounded-xl border border-gray-800 bg-[#111827] p-3">
              <div className="text-[11px] text-gray-400">Avg Win</div>
              <div className="mt-1 text-lg font-bold text-emerald-400">₹{result.summary.avg_win.toLocaleString('en-IN')}</div>
            </div>
            <div className="rounded-xl border border-gray-800 bg-[#111827] p-3">
              <div className="text-[11px] text-gray-400">Avg Loss</div>
              <div className="mt-1 text-lg font-bold text-rose-400">₹{result.summary.avg_loss.toLocaleString('en-IN')}</div>
            </div>
            <div className="rounded-xl border border-gray-800 bg-[#111827] p-3">
              <div className="text-[11px] text-gray-400">Max Consec L</div>
              <div className="mt-1 text-lg font-bold text-amber-400">{result.summary.max_consecutive_losses}</div>
            </div>
          </div>

          <div className="grid grid-cols-2 gap-3 sm:grid-cols-4 lg:grid-cols-7">
            <div className="rounded-xl border border-gray-800 bg-[#111827] p-3">
              <div className="text-[11px] text-gray-400">Min Investment</div>
              <div className="mt-1 text-sm font-bold font-mono text-gray-100">₹{(result.summary.min_investment ?? 0).toLocaleString('en-IN')}</div>
            </div>
            <div className="rounded-xl border border-gray-800 bg-[#111827] p-3">
              <div className="text-[11px] text-gray-400">Avg Investment</div>
              <div className="mt-1 text-sm font-bold font-mono text-cyan-300">₹{(result.summary.avg_investment ?? 0).toLocaleString('en-IN')}</div>
            </div>
            <div className="rounded-xl border border-gray-800 bg-[#111827] p-3">
              <div className="text-[11px] text-gray-400">Median Investment</div>
              <div className="mt-1 text-sm font-bold font-mono text-gray-100">₹{(result.summary.median_investment ?? 0).toLocaleString('en-IN')}</div>
            </div>
            <div className="rounded-xl border border-gray-800 bg-[#111827] p-3">
              <div className="text-[11px] text-gray-400">Max Investment</div>
              <div className="mt-1 text-sm font-bold font-mono text-amber-300">₹{(result.summary.max_investment ?? 0).toLocaleString('en-IN')}</div>
            </div>
            <div className="rounded-xl border border-gray-800 bg-[#111827] p-3">
              <div className="text-[11px] text-gray-400">90th %ile Inv</div>
              <div className="mt-1 text-sm font-bold font-mono text-amber-200">₹{(result.summary.p90_investment ?? 0).toLocaleString('en-IN')}</div>
            </div>
            <div className="rounded-xl border border-gray-800 bg-[#111827] p-3">
              <div className="text-[11px] text-gray-400">Trades &gt; ₹15,000</div>
              <div className="mt-1 text-sm font-bold font-mono text-rose-300">{result.summary.trades_gt_15000 ?? 0}</div>
            </div>
            <div className="rounded-xl border border-gray-800 bg-[#111827] p-3">
              <div className="text-[11px] text-gray-400">Trades &gt; ₹20,000</div>
              <div className="mt-1 text-sm font-bold font-mono text-rose-400">{result.summary.trades_gt_20000 ?? 0}</div>
            </div>
          </div>

          {result.target_comparison.length > 0 && (
            <div className="rounded-xl border border-gray-800 bg-[#111827] p-4">
              <h3 className="mb-2 text-sm font-semibold text-gray-100">Target Comparison (T1 / T2 / T3)</h3>
              <div className="overflow-x-auto">
                <table className="w-full text-left text-xs">
                  <thead className="border-b border-gray-800 text-[11px] uppercase text-gray-400">
                    <tr>
                      <th className="px-3 py-2">Target</th>
                      <th className="px-3 py-2">Trades</th>
                      <th className="px-3 py-2">Win %</th>
                      <th className="px-3 py-2 text-right">Gross ₹</th>
                      <th className="px-3 py-2 text-right">Net ₹</th>
                      <th className="px-3 py-2 text-right">Max DD ₹</th>
                      <th className="px-3 py-2 text-right">PF</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-gray-800/60">
                    {result.target_comparison.map((tc) => {
                      const active = Math.abs(targetMult - tc.target_mult) < 1e-4;
                      return (
                        <tr
                          key={tc.label}
                          onClick={() => {
                            setTargetPreset(String(tc.target_mult));
                            handleRun(tc.target_mult);
                          }}
                          className={`cursor-pointer transition ${active ? 'bg-amber-500/15' : 'hover:bg-gray-900/60'}`}
                        >
                          <td className="px-3 py-2 font-semibold text-amber-300">{tc.label} {active ? '✓' : ''}</td>
                          <td className="px-3 py-2">{tc.trades} ({tc.wins}W)</td>
                          <td className="px-3 py-2">{tc.win_rate}%</td>
                          <td className="px-3 py-2 text-right font-mono">₹{tc.gross_pnl.toLocaleString('en-IN')}</td>
                          <td className={`px-3 py-2 text-right font-mono font-bold ${tc.net_pnl >= 0 ? 'text-emerald-400' : 'text-rose-400'}`}>₹{tc.net_pnl.toLocaleString('en-IN')}</td>
                          <td className="px-3 py-2 text-right font-mono text-rose-400">₹{tc.max_drawdown.toLocaleString('en-IN')}</td>
                          <td className="px-3 py-2 text-right font-mono">{tc.profit_factor}</td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              </div>
            </div>
          )}

          {result.day_statuses && result.day_statuses.some((d) => d.status !== 'TRADED') && (
            <details className="rounded-xl border border-gray-800 bg-[#111827] p-4">
              <summary className="cursor-pointer text-xs font-semibold text-rose-300">
                Missing &amp; Skipped Dates ({result.day_statuses.filter((d) => d.status !== 'TRADED').length})
              </summary>
              <div className="mt-2 flex flex-wrap gap-2 text-[11px]">
                {result.day_statuses
                  .filter((d) => d.status !== 'TRADED')
                  .map((d) => (
                    <span key={d.date} className="rounded border border-rose-500/30 bg-rose-500/10 px-2 py-0.5 font-mono text-rose-200">
                      {d.date}: {d.status} ({d.reason})
                    </span>
                  ))}
              </div>
            </details>
          )}

          {equitySvg && (
            <div className="grid grid-cols-1 gap-4 lg:grid-cols-12">
              <div className="rounded-xl border border-gray-800 bg-[#111827] p-4 lg:col-span-7">
                <div className="mb-2 flex items-center justify-between">
                  <h3 className="text-sm font-semibold text-gray-100">Cumulative Net Equity Curve</h3>
                  <span className={`font-mono text-xs font-bold ${equitySvg.isPositive ? 'text-emerald-400' : 'text-rose-400'}`}>
                    ₹{equitySvg.endVal.toLocaleString('en-IN')}
                  </span>
                </div>
                <svg viewBox={`0 0 ${equitySvg.w} ${equitySvg.h}`} className="h-44 w-full overflow-visible">
                  <path d={equitySvg.areaPath} fill={equitySvg.isPositive ? 'rgba(16,185,129,0.2)' : 'rgba(244,63,94,0.2)'} />
                  <path d={equitySvg.linePath} fill="none" stroke={equitySvg.isPositive ? '#10B981' : '#F43F5E'} strokeWidth="2.2" />
                </svg>
              </div>
              <div className="rounded-xl border border-gray-800 bg-[#111827] p-4 lg:col-span-5">
                <h3 className="mb-2 text-sm font-semibold text-gray-100">Monthly Net P&amp;L</h3>
                <div className="flex h-44 items-end gap-2 pt-4">
                  {result.monthly.map((m) => {
                    const pct = Math.max(8, Math.round((Math.abs(m.net_pnl) / maxMonthlyAbs) * 100));
                    return (
                      <div key={m.month} className="flex h-full flex-1 flex-col items-center justify-end">
                        <div style={{ height: `${pct}%` }} className={`w-full max-w-[30px] rounded-t ${m.net_pnl >= 0 ? 'bg-emerald-500/80' : 'bg-rose-500/80'}`} title={`${m.month}: ₹${m.net_pnl.toLocaleString('en-IN')}`} />
                        <div className="mt-1 text-[10px] text-gray-400">{m.month.slice(2)}</div>
                      </div>
                    );
                  })}
                </div>
              </div>
            </div>
          )}

          {/* Chart */}
          {result.trades.length > 0 && (
            <div className="rounded-xl border border-gray-800 bg-[#111827] p-4">
              <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
                <select value={selectedTradeDate} onChange={(e) => setSelectedTradeDate(e.target.value)} className="rounded-lg border border-gray-700 bg-[#0B0F19] px-3 py-1.5 text-xs font-semibold text-amber-300">
                  {result.trades.map((t) => (
                    <option key={t.date} value={t.date}>
                      {t.date} • {t.strike} {t.option_type} • {t.exit_reason} (Net ₹{t.net_pnl})
                    </option>
                  ))}
                </select>
                <button type="button" onClick={handleExportCsv} className="inline-flex items-center gap-1.5 rounded-lg border border-gray-700 bg-[#0B0F19] px-3 py-1.5 text-xs text-gray-200 hover:border-cyan-500/60">
                  <Download className="h-3.5 w-3.5 text-cyan-400" />
                  Export CSV
                </button>
              </div>
              <div ref={chartContainerRef} className="w-full" />
            </div>
          )}

          {/* Detailed Trade Table */}
          <div className="rounded-xl border border-gray-800 bg-[#111827] p-4">
            <h3 className="mb-3 text-sm font-semibold text-gray-100">Detailed Trade Table ({result.trades.length})</h3>
            <div className="w-full overflow-x-auto">
              <table className="w-full text-left text-xs">
                <thead className="border-b border-gray-800 text-[11px] uppercase text-gray-400">
                  <tr>
                    <th className="px-2 py-2">Date</th>
                    <th className="px-2 py-2">Strike</th>
                    <th className="px-2 py-2">09:15 OHLC</th>
                    <th className="px-2 py-2">R / Base / W</th>
                    <th className="px-2 py-2">Entry</th>
                    <th className="px-2 py-2">SL</th>
                    <th className="px-2 py-2">T1 / T2 / T3</th>
                    <th className="px-2 py-2">Exit</th>
                    <th className="px-2 py-2">Reason</th>
                    <th className="px-2 py-2">Missed</th>
                    <th className="px-2 py-2 text-right">Inv ₹</th>
                    <th className="px-2 py-2 text-right">Gross</th>
                    <th className="px-2 py-2 text-right">Costs</th>
                    <th className="px-2 py-2 text-right">Net ₹</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-gray-800/60">
                  {result.trades.map((t) => (
                    <tr key={t.date} onClick={() => setSelectedTradeDate(t.date)} className="cursor-pointer hover:bg-gray-900/50">
                      <td className="whitespace-nowrap px-2 py-1.5 font-mono text-gray-200">{t.date}</td>
                      <td className="whitespace-nowrap px-2 py-1.5 font-mono font-bold text-white">{t.strike} {t.option_type}</td>
                      <td className="whitespace-nowrap px-2 py-1.5 font-mono text-gray-400">{t.first_open}/{t.first_high}/{t.first_low}/{t.first_close}</td>
                      <td className="whitespace-nowrap px-2 py-1.5 font-mono text-gray-300">{t.range} / {t.fib_base} / {t.fib_width}</td>
                      <td className="whitespace-nowrap px-2 py-1.5 font-mono text-cyan-300">{t.entry_time} ({t.entry_price})</td>
                      <td className="whitespace-nowrap px-2 py-1.5 font-mono text-rose-300">{t.sl_price}</td>
                      <td className="whitespace-nowrap px-2 py-1.5 font-mono text-emerald-300">{t.t1_price}/{t.t2_price}/{t.t3_price}</td>
                      <td className="whitespace-nowrap px-2 py-1.5 font-mono text-gray-200">{t.exit_time} ({t.exit_price})</td>
                      <td className="whitespace-nowrap px-2 py-1.5 font-semibold">{t.exit_reason}</td>
                      <td className="whitespace-nowrap px-2 py-1.5 font-mono text-amber-300">{t.target_missed_pts == null ? '—' : t.target_missed_pts.toFixed(2)}</td>
                      <td className="whitespace-nowrap px-2 py-1.5 text-right font-mono text-cyan-200">₹{(t.investment ?? Math.round(t.entry_price * t.lot_size)).toLocaleString('en-IN')}</td>
                      <td className="whitespace-nowrap px-2 py-1.5 text-right font-mono">₹{t.gross_pnl}</td>
                      <td className="whitespace-nowrap px-2 py-1.5 text-right font-mono text-gray-400">₹{t.costs_rs}</td>
                      <td className={`whitespace-nowrap px-2 py-1.5 text-right font-mono font-bold ${t.net_pnl >= 0 ? 'text-emerald-400' : 'text-rose-400'}`}>₹{t.net_pnl}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </div>
        </>
      )}
    </div>
  );
};
