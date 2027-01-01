import React, { useEffect, useMemo, useRef, useState } from 'react';
import {
  CandlestickSeries,
  ColorType,
  LineSeries,
  createChart,
  createSeriesMarkers,
  type SeriesMarker,
  type Time,
  type UTCTimestamp,
} from 'lightweight-charts';
import {
  AlertTriangle,
  Check,
  CheckSquare,
  Copy,
  Download,
  History,
  Layers,
  Play,
  Radar,
} from 'lucide-react';
import { api } from '../api';
import { attachPositionBoxOverlay } from '../utils/positionBoxOverlay';
import type {
  ExpiredBacktestResponse,
  ExpiredQuota,
  ScannedTradingDay,
} from '../types';

type SideMode = 'V11_GUIDED' | 'BOTH' | 'PE_ONLY' | 'CE_ONLY';
type PeriodPreset = '1D' | '1W' | '1M' | '3M' | '6M' | '1Y' | 'CUSTOM';

function subtractDaysIso(baseIso: string, days: number): string {
  const dt = new Date(`${baseIso}T00:00:00Z`);
  dt.setUTCDate(dt.getUTCDate() - days);
  return dt.toISOString().slice(0, 10);
}

const MONTH_ABBR = ['JAN', 'FEB', 'MAR', 'APR', 'MAY', 'JUN', 'JUL', 'AUG', 'SEP', 'OCT', 'NOV', 'DEC'];

function formatTradingViewExpiry(
  underlying: string,
  expiryDateStr: string,
  optionSymbol?: string
): string {
  const root = underlying.toUpperCase().includes('SENSEX') ? 'SENSEX' : 'NIFTY';
  const parts = expiryDateStr.split('-').map(Number);
  if (parts.length !== 3 || parts.some(Number.isNaN)) return expiryDateStr;
  const [year, month, day] = parts;
  const mmm = MONTH_ABBR[month - 1] ?? 'XXX';
  const yy = String(year).slice(-2);
  const dd = String(day).padStart(2, '0');
  const daysInMonth = new Date(Date.UTC(year, month, 0)).getUTCDate();
  const hasMonthTagInSym = optionSymbol ? optionSymbol.toUpperCase().includes(`${yy}${mmm}`) : false;
  const isMonthly = hasMonthTagInSym || day + 7 > daysInMonth;
  return isMonthly ? `${root}${yy}${mmm}` : `${root}${dd}${mmm}`;
}

function toIsoDate(d: Date): string {
  return d.toISOString().slice(0, 10);
}

function downloadCsv(
  filename: string,
  headers: string[],
  rows: (string | number | boolean | null | undefined)[][]
) {
  const escape = (v: unknown) => {
    const s = v === null || v === undefined ? '' : String(v);
    return s.includes(',') || s.includes('"') || s.includes('\n')
      ? `"${s.replace(/"/g, '""')}"`
      : s;
  };
  const csv = [headers.join(','), ...rows.map((r) => r.map(escape).join(','))].join('\n');
  const blob = new Blob([csv], { type: 'text/csv;charset=utf-8;' });
  const url = URL.createObjectURL(blob);
  const a = document.createElement('a');
  a.href = url;
  a.download = filename;
  a.click();
  URL.revokeObjectURL(url);
}

export const ExpiredOptionsBacktester: React.FC = () => {
  const today = useMemo(() => new Date(), []);
  const yesterdayStr = useMemo(() => toIsoDate(new Date(today.getTime() - 86400000)), [today]);

  const [underlying, setUnderlying] = useState<'NSE:NIFTY50-INDEX' | 'BSE:SENSEX-INDEX'>('NSE:NIFTY50-INDEX');
  const [periodPreset, setPeriodPreset] = useState<PeriodPreset>('1M');
  const [rangeFrom, setRangeFrom] = useState<string>(() => toIsoDate(new Date(today.getTime() - 30 * 86400000)));
  const [rangeTo, setRangeTo] = useState<string>(() => toIsoDate(new Date(today.getTime() - 86400000)));
  const [resolution, setResolution] = useState<string>('5');

  const [scannedDays, setScannedDays] = useState<ScannedTradingDay[]>([]);
  const [selectedDates, setSelectedDates] = useState<Record<string, boolean>>({});
  const [sideMode, setSideMode] = useState<SideMode>('V11_GUIDED');
  const [planMode, setPlanMode] = useState<'PRIME' | 'STANDARD'>('PRIME');
  const [skipNeutralDays, setSkipNeutralDays] = useState<boolean>(true);

  const [quota, setQuota] = useState<ExpiredQuota | null>(null);
  const [scanning, setScanning] = useState(false);
  const [running, setRunning] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [result, setResult] = useState<ExpiredBacktestResponse | null>(null);

  const [activeChartKey, setActiveChartKey] = useState<string>('');
  const [copiedRowKey, setCopiedRowKey] = useState<string | null>(null);
  const [showRefEma, setShowRefEma] = useState<boolean>(false);
  const [chartWindow, setChartWindow] = useState<'FULL' | 'MORNING'>('FULL');

  const [directionMode, setDirectionMode] = useState<'VWAP_MORNING_BO' | 'PJ_SPOT_PLAN' | 'PJ_FUT_WATCH' | 'V11_MORNING'>('VWAP_MORNING_BO');
  const [strikeOffset, setStrikeOffset] = useState<number>(0);

  // Pine Script V4 Parameters (validated winning C1 preset defaults)
  const [spotBiasMode, setSpotBiasMode] = useState<'OFF (Option Chart Only)' | 'Morning Free + V11 HTF' | 'Strict V11 Spot Bias'>('Morning Free + V11 HTF');
  const [startHour, setStartHour] = useState<number>(9);
  const [startMin, setStartMin] = useState<number>(20);
  const [endHour, setEndHour] = useState<number>(11);
  const [endMin, setEndMin] = useState<number>(30);
  const [maxTradesPerDay, setMaxTradesPerDay] = useState<number>(2);
  const [stopAfterFirstWin, setStopAfterFirstWin] = useState<boolean>(true);
  const [requireSpotOrBreakout, setRequireSpotOrBreakout] = useState<boolean>(false);
  const [requireFuturesVwap, setRequireFuturesVwap] = useState<boolean>(true);
  const [futuresVwapMode, setFuturesVwapMode] = useState<'SIDE' | 'STRICT_CROSS'>('SIDE');
  const [useSpotZone, setUseSpotZone] = useState<boolean>(false);
  const [bookPartialAt1R, setBookPartialAt1R] = useState<boolean>(false);
  const [lockHalfRAt1R, setLockHalfRAt1R] = useState<boolean>(false);
  const [vwapBodyPct, setVwapBodyPct] = useState<number>(0.40);
  const [closeTopPct, setCloseTopPct] = useState<number>(0.40);
  const [allowWickCut, setAllowWickCut] = useState<boolean>(true);
  const [allowVwapBounce, setAllowVwapBounce] = useState<boolean>(false);
  const [maxExtendAtr, setMaxExtendAtr] = useState<number>(2.8);
  const [rsiMaxBuy, setRsiMaxBuy] = useState<number>(75);
  const [rrRatio, setRrRatio] = useState<number>(1.3);
  const [minSlPts, setMinSlPts] = useState<number>(6);
  const [maxSlPts, setMaxSlPts] = useState<number>(21);
  const [beTriggerOption, setBeTriggerOption] = useState<string>('1.0');
  const [lotSize, setLotSize] = useState<number>(65);

  const chartContainerRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    api.getExpiredQuota().then(setQuota).catch(() => { });
  }, []);

  const handleUnderlyingChange = (sym: 'NSE:NIFTY50-INDEX' | 'BSE:SENSEX-INDEX') => {
    setUnderlying(sym);
    setLotSize(sym.includes('SENSEX') ? 20 : 65);
    setScannedDays([]);
    setSelectedDates({});
    setResult(null);
  };

  const runScanWithDates = async (fromDate: string, toDate: string) => {
    setScanning(true);
    setError(null);
    try {
      const res = await api.scanExpiredTradingDays({
        underlying,
        range_from: fromDate,
        range_to: toDate,
        resolution,
        direction_mode: directionMode,
        strike_offset: strikeOffset,
      });
      setScannedDays(res.days);
      setQuota(res.quota);
      const sel: Record<string, boolean> = {};
      for (const d of res.days) sel[d.date] = true;
      setSelectedDates(sel);
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Failed to scan trading days');
    } finally {
      setScanning(false);
    }
  };

  const handleScanDays = () => runScanWithDates(rangeFrom, rangeTo);

  const handlePresetSelect = (preset: PeriodPreset) => {
    setPeriodPreset(preset);
    if (preset === 'CUSTOM') return;
    const daysBackMap: Record<Exclude<PeriodPreset, 'CUSTOM'>, number> = {
      '1D': 0,
      '1W': 7,
      '1M': 30,
      '3M': 90,
      '6M': 180,
      '1Y': 365,
    };
    const nextTo = yesterdayStr;
    const nextFrom = subtractDaysIso(yesterdayStr, daysBackMap[preset]);
    setRangeFrom(nextFrom);
    setRangeTo(nextTo);
    void runScanWithDates(nextFrom, nextTo);
  };

  const selectedDayObjects = useMemo(
    () => scannedDays.filter((d) => selectedDates[d.date]),
    [scannedDays, selectedDates]
  );

  const uncachedCallStats = useMemo(() => {
    let totalTargets = 0;
    let uncachedCalls = 0;
    for (const d of selectedDayObjects) {
      const wantCe =
        sideMode === 'BOTH' ||
        sideMode === 'CE_ONLY' ||
        (sideMode === 'V11_GUIDED' &&
          (d.spot_bias === 'CALL' || (!skipNeutralDays && d.spot_bias === 'NEUTRAL')));
      const wantPe =
        sideMode === 'BOTH' ||
        sideMode === 'PE_ONLY' ||
        (sideMode === 'V11_GUIDED' &&
          (d.spot_bias === 'PUT' || (!skipNeutralDays && d.spot_bias === 'NEUTRAL')));

      if (wantCe) {
        totalTargets += 1;
        if (!d.ce_cached && !d.is_active) uncachedCalls += 1;
      }
      if (wantPe) {
        totalTargets += 1;
        if (!d.pe_cached && !d.is_active) uncachedCalls += 1;
      }
    }
    return { totalTargets, uncachedCalls };
  }, [selectedDayObjects, sideMode, skipNeutralDays]);

  const runBatch = async (maxUncached: number | null) => {
    if (selectedDayObjects.length === 0) {
      setError('Select at least one trading day from Step 1.');
      return;
    }
    setRunning(true);
    setError(null);
    try {
      const res = await api.runExpiredBatchBacktest({
        underlying,
        resolution,
        strategy_id: 'OPTION_VWAP_V5',
        side_mode: sideMode,
        plan_mode: planMode,
        skip_neutral_days: skipNeutralDays,
        max_uncached_calls: maxUncached,
        days: selectedDayObjects,
        params: {
          spot_bias_mode: spotBiasMode,
          start_hour: startHour,
          start_min: startMin,
          end_hour: endHour,
          end_min: endMin,
          max_trades_per_day: maxTradesPerDay,
          stop_after_first_win: stopAfterFirstWin,
          require_spot_or_breakout: requireSpotOrBreakout,
          require_futures_vwap: requireFuturesVwap,
          futures_vwap_mode: futuresVwapMode,
          use_spot_zone: useSpotZone,
          zone_tol_atr: 0.20,
          book_partial_at_1r: bookPartialAt1R,
          lock_half_r_at_1r: lockHalfRAt1R,
          vwap_body_pct: vwapBodyPct,
          close_top_pct: closeTopPct,
          allow_wick_vwap_cut: allowWickCut,
          allow_vwap_bounce: allowVwapBounce,
          max_extend_atr: maxExtendAtr,
          rsi_max_buy: rsiMaxBuy,
          rr_ratio: rrRatio,
          min_sl_pts: minSlPts,
          max_sl_pts: maxSlPts,
          be_trigger_r: beTriggerOption === 'T0.85' ? 0 : Number(beTriggerOption),
          be_target_frac: beTriggerOption === 'T0.85' ? 0.85 : 0,
          fill_on_next_open: true,
          lot_size: lotSize,
        },
      });
      setResult(res);
      setQuota(res.quota);
      if (res.contracts.length > 0) {
        const first = res.contracts[0];
        setActiveChartKey(`${first.date ?? ''}|${first.symbol}`);
      }
      // Refresh scan cache status cleanly without extra Spot calls? Update local cached flags:
      const newlyCached = new Set(res.contracts.filter((c) => c.candle_count > 0).map((c) => `${c.symbol}|${c.date ?? ''}`));
      setScannedDays((prev) =>
        prev.map((d) => ({
          ...d,
          ce_cached: d.ce_cached || (d.ce_symbol ? newlyCached.has(`${d.ce_symbol}|${d.date}`) : false),
          pe_cached: d.pe_cached || (d.pe_symbol ? newlyCached.has(`${d.pe_symbol}|${d.date}`) : false),
        }))
      );
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Batch backtest failed');
    } finally {
      setRunning(false);
    }
  };

  const activeContractResult = useMemo(() => {
    if (!result || result.contracts.length === 0) return null;
    return (
      result.contracts.find((c) => `${c.date ?? ''}|${c.symbol}` === activeChartKey) ??
      result.contracts[0]
    );
  }, [result, activeChartKey]);

  const visibleCandles = useMemo(() => {
    if (!activeContractResult) return [];
    if (chartWindow === 'MORNING') {
      return activeContractResult.candles.filter((c) => c.time_str <= '12:00');
    }
    return activeContractResult.candles;
  }, [activeContractResult, chartWindow]);

  useEffect(() => {
    if (!chartContainerRef.current || visibleCandles.length === 0) return;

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
        tickMarkFormatter: (t: Time) =>
          typeof t === 'number'
            ? new Date(t * 1000).toLocaleTimeString('en-IN', {
              timeZone: 'Asia/Kolkata',
              hour: '2-digit',
              minute: '2-digit',
              hour12: false,
            })
            : String(t),
      },
      rightPriceScale: { borderColor: '#374151' },
      localization: {
        timeFormatter: (t: Time) =>
          typeof t === 'number'
            ? new Date(t * 1000).toLocaleString('en-IN', {
              timeZone: 'Asia/Kolkata',
              month: 'short',
              day: '2-digit',
              hour: '2-digit',
              minute: '2-digit',
              hour12: false,
            })
            : String(t),
      },
    });

    const candleSeries = chart.addSeries(CandlestickSeries, {
      upColor: '#10B981',
      downColor: '#F43F5E',
      borderVisible: false,
      wickUpColor: '#10B981',
      wickDownColor: '#F43F5E',
    });

    const vwapSeries = chart.addSeries(LineSeries, {
      color: '#F59E0B',
      lineWidth: 2,
      title: 'Option VWAP',
    });

    const emaSeries = showRefEma
      ? chart.addSeries(LineSeries, {
        color: '#22D3EE',
        lineWidth: 1,
        title: 'Ref EMA 9',
      })
      : null;

    candleSeries.setData(
      visibleCandles.map((c) => ({
        time: c.time as UTCTimestamp,
        open: c.open,
        high: c.high,
        low: c.low,
        close: c.close,
      }))
    );
    vwapSeries.setData(
      visibleCandles.map((c) => ({
        time: c.time as UTCTimestamp,
        value: c.opt_vwap,
      }))
    );
    if (emaSeries) {
      emaSeries.setData(
        visibleCandles.map((c) => ({
          time: c.time as UTCTimestamp,
          value: c.opt_ema,
        }))
      );
    }

    const markers: SeriesMarker<Time>[] = [];
    for (const c of visibleCandles) {
      if (!c.marker_type) continue;
      const isBuy = c.marker_type.startsWith('BUY');
      const isTp = c.marker_type === 'TP HIT';
      const isBe = c.marker_type === 'BE HIT';
      markers.push({
        time: c.time as UTCTimestamp,
        position: isBuy ? 'belowBar' : 'aboveBar',
        color: isBuy ? '#10B981' : isTp ? '#22C55E' : isBe ? '#9CA3AF' : '#F43F5E',
        shape: isBuy ? 'arrowUp' : 'arrowDown',
        text: `${c.marker_type} @ ${c.marker_price ?? c.close}`,
      });
    }
    createSeriesMarkers(candleSeries, markers);
    chart.timeScale().fitContent();

    const detachBoxes = attachPositionBoxOverlay(
      chart,
      candleSeries,
      chartContainerRef.current,
      (activeContractResult?.trades ?? []).map((t) => ({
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
  }, [visibleCandles, showRefEma, activeContractResult]);

  const handleDownloadCandlesCsv = () => {
    if (!activeContractResult) return;
    const headers = [
      'timestamp_ist', 'date', 'time', 'open', 'high', 'low', 'close', 'volume',
      'oi', 'iv', 'delta', 'gamma', 'theta', 'vega',
      'opt_vwap', 'opt_ema', 'opt_atr', 'opt_rsi', 'signal_buy', 'marker_type', 'marker_price',
    ];
    const rows = activeContractResult.candles.map((c) => [
      c.timestamp, c.date, c.time_str, c.open, c.high, c.low, c.close, c.volume,
      c.oi, c.iv, c.delta, c.gamma, c.theta, c.vega,
      c.opt_vwap, c.opt_ema, c.opt_atr, c.opt_rsi, c.signal_buy, c.marker_type, c.marker_price,
    ]);
    downloadCsv(
      `${activeContractResult.symbol.replace(':', '_')}_${activeContractResult.date ?? ''}_candles.csv`,
      headers,
      rows
    );
  };

  const handleDownloadScannedDaysCsv = () => {
    if (scannedDays.length === 0) return;
    const headers = [
      'date',
      'expiry_date',
      'tv_expiry',
      'spot_open',
      'atm_strike',
      'spot_bias',
      'tv_symbol',
      'fyers_symbol',
      'cache_status',
    ];
    const rows = scannedDays.map((d) => {
      const fyersSym =
        d.spot_bias === 'CALL'
          ? d.ce_symbol ?? ''
          : d.spot_bias === 'PUT'
          ? d.pe_symbol ?? ''
          : [d.ce_symbol, d.pe_symbol].filter(Boolean).join(' | ');
      const tvExp = formatTradingViewExpiry(underlying, d.expiry_date, fyersSym || undefined);
      const tvSym =
        d.spot_bias === 'CALL'
          ? `${tvExp}${d.atm_strike}CE`
          : d.spot_bias === 'PUT'
          ? `${tvExp}${d.atm_strike}PE`
          : `${tvExp}${d.atm_strike}CE | ${tvExp}${d.atm_strike}PE`;
      const status = isDayZeroQuota(d) ? (d.is_active ? 'Active (0 Quota)' : 'Cached') : 'Needs API';
      return [d.date, d.expiry_date, tvExp, d.spot_open, d.atm_strike, d.spot_bias, tvSym, fyersSym, status];
    });
    downloadCsv(`scanned_trading_days_${underlying.replace(':', '_')}_${rangeFrom}_${rangeTo}.csv`, headers, rows);
  };

  const handleDownloadTradesCsv = () => {
    if (!result) return;
    const s = result.summary;
    const headers = [
      'date', 'expiry_date', 'tv_expiry', 'tv_symbol', 'fyers_symbol', 'side', 'setup',
      'entry_time', 'entry_price', 'exit_time', 'exit_price', 'exit_reason', 'points', 'pnl_inr',
    ];
    const summaryRows: (string | number)[][] = [
      ['SUMMARY', `${s.total_trades} Trades`, `${s.winning_trades}W / ${s.losing_trades}L`, `WR ${s.win_rate}%`, `PF ${s.profit_factor}`, `Net Pts ${s.net_points}`, `Net PnL ${s.net_pnl}`, `MaxDD ${s.max_drawdown}`, '', '', '', '', '', ''],
      [],
    ];
    const tradeRows = result.trades.map((t) => {
      const tvExp = formatTradingViewExpiry(underlying, t.expiry_date, t.option_symbol);
      const tvSym = `${tvExp}${t.strike ?? ''}${t.option_type}`;
      return [
        t.date, t.expiry_date, tvExp, tvSym, t.option_symbol, t.option_type, t.setup,
        t.entry_time, t.entry_price, t.exit_time, t.exit_price, t.exit_reason, t.points, t.pnl,
      ];
    });
    downloadCsv(`expired_options_full_trade_log_${underlying.replace(':', '_')}.csv`, headers, [...summaryRows, ...tradeRows]);
  };

  const isDayZeroQuota = (d: ScannedTradingDay): boolean => {
    const wantCe =
      sideMode === 'BOTH' ||
      sideMode === 'CE_ONLY' ||
      (sideMode === 'V11_GUIDED' &&
        (d.spot_bias === 'CALL' || (!skipNeutralDays && d.spot_bias === 'NEUTRAL')));
    const wantPe =
      sideMode === 'BOTH' ||
      sideMode === 'PE_ONLY' ||
      (sideMode === 'V11_GUIDED' &&
        (d.spot_bias === 'PUT' || (!skipNeutralDays && d.spot_bias === 'NEUTRAL')));
    const ceReady = !wantCe || d.ce_cached || !!d.is_active;
    const peReady = !wantPe || d.pe_cached || !!d.is_active;
    return ceReady && peReady;
  };

  const cachedDaysCount = useMemo(
    () => scannedDays.filter(isDayZeroQuota).length,
    [scannedDays, sideMode]
  );

  // Cumulative Equity Curve & Monthly Net P&L Breakdown from result.trades
  const { equitySvg, monthlyPnl, maxMonthlyAbs } = useMemo(() => {
    const trades = result?.trades ?? [];
    if (trades.length === 0) {
      return { equitySvg: null, monthlyPnl: [] as { month: string; pnl: number }[], maxMonthlyAbs: 1 };
    }
    const sorted = [...trades].sort((a, b) =>
      `${a.date} ${a.entry_time}`.localeCompare(`${b.date} ${b.entry_time}`)
    );
    const startCap = 100000;
    let running = startCap;
    const pts: { date: string; equity: number }[] = [{ date: sorted[0].date, equity: startCap }];
    const monthMap = new Map<string, number>();

    for (const t of sorted) {
      const p = Number(t.pnl || 0);
      running += p;
      pts.push({ date: t.date, equity: Math.round(running * 100) / 100 });
      const ym = String(t.date || '').slice(0, 7);
      if (ym) monthMap.set(ym, (monthMap.get(ym) ?? 0) + p);
    }

    const w = 680;
    const h = 210;
    const padX = 12;
    const padY = 16;
    const vals = pts.map((p) => p.equity);
    const minV = Math.min(...vals);
    const maxV = Math.max(...vals);
    const range = Math.max(maxV - minV, 1);
    const coords = pts.map((p, idx) => {
      const x = padX + (idx / Math.max(pts.length - 1, 1)) * (w - padX * 2);
      const y = h - padY - ((p.equity - minV) / range) * (h - padY * 2);
      return { x, y };
    });
    const linePath = coords
      .map((c, idx) => `${idx === 0 ? 'M' : 'L'} ${c.x.toFixed(1)} ${c.y.toFixed(1)}`)
      .join(' ');
    const areaPath = `${linePath} L ${coords[coords.length - 1].x.toFixed(1)} ${h - padY} L ${coords[0].x.toFixed(1)} ${h - padY} Z`;
    const isPositive = pts[pts.length - 1].equity >= pts[0].equity;

    const monthlyArr = Array.from(monthMap.entries())
      .sort(([a], [b]) => a.localeCompare(b))
      .map(([month, pnl]) => ({ month, pnl: Math.round(pnl * 100) / 100 }));
    const maxAbs = Math.max(1, ...monthlyArr.map((m) => Math.abs(m.pnl)));

    return {
      equitySvg: {
        w,
        h,
        linePath,
        areaPath,
        minV,
        maxV,
        endEquity: pts[pts.length - 1].equity,
        isPositive,
        firstDate: pts[0].date,
        lastDate: pts[pts.length - 1].date,
      },
      monthlyPnl: monthlyArr,
      maxMonthlyAbs: maxAbs,
    };
  }, [result]);

  const selectAllCached = () => {
    const next: Record<string, boolean> = {};
    for (const d of scannedDays) next[d.date] = isDayZeroQuota(d);
    setSelectedDates(next);
  };

  const selectAllUncached = () => {
    const next: Record<string, boolean> = {};
    for (const d of scannedDays) next[d.date] = !isDayZeroQuota(d);
    setSelectedDates(next);
  };

  const selectAllDays = () => {
    const next: Record<string, boolean> = {};
    for (const d of scannedDays) next[d.date] = true;
    setSelectedDates(next);
  };

  const clearSelection = () => {
    setSelectedDates({});
  };

  const allSelected = scannedDays.length > 0 && selectedDayObjects.length === scannedDays.length;

  return (
    <div className="space-y-5">
      {/* Header & Quota Banner */}
      <div className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-gray-800 bg-[#111827] p-4">
        <div className="flex items-center gap-3">
          <div className="flex h-10 w-10 items-center justify-center rounded-lg bg-amber-500/15 text-amber-400">
            <History className="h-5 w-5" />
          </div>
          <div>
            <h2 className="text-base font-bold text-white">
              Expired Options Backtester (Market Compass + AKAL VWAP Strike)
            </h2>
            <p className="text-xs text-gray-400">
              Resolves 09:15 Spot Open → Morning ATM Strike • 12:00 PM New-Entry Cutoff • Single-Day SQLite Cache
            </p>
          </div>
        </div>

        <div className="flex flex-wrap items-center gap-3">
          <div className="flex rounded-lg border border-gray-700 bg-[#0B0F19] p-0.5 text-xs">
            <button
              onClick={() => setPlanMode('PRIME')}
              className={`rounded-md px-3 py-1 font-semibold transition ${
                planMode === 'PRIME' ? 'bg-emerald-500 text-gray-950' : 'text-gray-400 hover:text-gray-200'
              }`}
            >
              FYERS Prime (Unlimited)
            </button>
            <button
              onClick={() => setPlanMode('STANDARD')}
              className={`rounded-md px-3 py-1 font-semibold transition ${
                planMode === 'STANDARD' ? 'bg-amber-500 text-gray-950' : 'text-gray-400 hover:text-gray-200'
              }`}
            >
              Standard (10/day)
            </button>
          </div>

          {quota && (
            <div
              className={`flex items-center gap-2 rounded-lg border px-3 py-1.5 text-xs font-medium ${
                planMode === 'PRIME'
                  ? 'border-emerald-500/30 bg-emerald-500/10 text-emerald-300'
                  : quota.warning
                    ? 'border-rose-500/40 bg-rose-500/10 text-rose-300'
                    : 'border-emerald-500/30 bg-emerald-500/10 text-emerald-300'
              }`}
            >
              {planMode === 'STANDARD' && quota.warning && <AlertTriangle className="h-4 w-4" />}
              {planMode === 'PRIME' ? (
                <span>
                  FYERS Prime Active (500/min • 5L/day • 0.30s throttle) • Used today: <strong>{quota.used}</strong>
                </span>
              ) : (
                <span>
                  FYERS Expired API Today: <strong>{quota.used} / {quota.limit}</strong> uncached requests
                  {quota.warning ? ' (Approaching Standard 10/day limit)' : ''}
                </span>
              )}
            </div>
          )}
        </div>
      </div>

      {/* Step 1: Spot Scan Controls */}
      <div className="rounded-xl border border-gray-800 bg-[#111827] p-4">
        <div className="mb-3 flex flex-wrap items-end gap-3">
          <div className="min-w-[210px]">
            <label className="mb-1 block text-[11px] text-gray-400">Underlying Index</label>
            <select
              value={underlying}
              onChange={(e) => handleUnderlyingChange(e.target.value as 'NSE:NIFTY50-INDEX' | 'BSE:SENSEX-INDEX')}
              className="w-full rounded-lg border border-gray-700 bg-[#0B0F19] px-3 py-2 text-xs font-semibold text-gray-100"
            >
              <option value="NSE:NIFTY50-INDEX">NIFTY 50 (Step 50 • Lot 65)</option>
              <option value="BSE:SENSEX-INDEX">SENSEX (Step 100 • Lot 20)</option>
            </select>
          </div>
          <div>
            <label className="mb-1 block text-[11px] text-gray-400">Quick Period (NSE Style)</label>
            <div className="flex flex-wrap gap-1 rounded-lg border border-gray-700 bg-[#0B0F19] p-1">
              {(['1D', '1W', '1M', '3M', '6M', '1Y', 'CUSTOM'] as const).map((preset) => (
                <button
                  key={preset}
                  onClick={() => handlePresetSelect(preset)}
                  disabled={scanning}
                  className={`rounded px-2.5 py-1 text-xs font-semibold transition ${
                    periodPreset === preset
                      ? 'bg-amber-500 text-gray-950'
                      : 'text-gray-300 hover:bg-gray-800'
                  }`}
                >
                  {preset === 'CUSTOM' ? 'Custom' : preset}
                </button>
              ))}
            </div>
          </div>
          {periodPreset === 'CUSTOM' && (
            <>
              <div>
                <label className="mb-1 block text-[11px] text-gray-400">From Date</label>
                <input
                  type="date"
                  value={rangeFrom}
                  onChange={(e) => setRangeFrom(e.target.value)}
                  className="rounded-lg border border-gray-700 bg-[#0B0F19] px-3 py-2 text-xs text-gray-100"
                />
              </div>
              <div>
                <label className="mb-1 block text-[11px] text-gray-400">To Date (Max Yesterday)</label>
                <input
                  type="date"
                  max={yesterdayStr}
                  value={rangeTo}
                  onChange={(e) => setRangeTo(e.target.value > yesterdayStr ? yesterdayStr : e.target.value)}
                  className="rounded-lg border border-gray-700 bg-[#0B0F19] px-3 py-2 text-xs text-gray-100"
                />
              </div>
            </>
          )}
          <div>
            <label className="mb-1 block text-[11px] text-gray-400">Resolution</label>
            <select
              value={resolution}
              onChange={(e) => setResolution(e.target.value)}
              className="rounded-lg border border-gray-700 bg-[#0B0F19] px-3 py-2 text-xs text-gray-100"
            >
              <option value="1">1 min</option>
              <option value="3">3 min</option>
              <option value="5">5 min (Default)</option>
              <option value="15">15 min</option>
              <option value="1D">1 Day</option>
            </select>
          </div>
          <div>
            <label className="mb-1 block text-[11px] text-gray-400">Direction Mode</label>
            <select
              value={directionMode}
              onChange={(e) => setDirectionMode(e.target.value as 'VWAP_MORNING_BO' | 'PJ_SPOT_PLAN' | 'PJ_FUT_WATCH' | 'V11_MORNING')}
              className="rounded-lg border border-gray-700 bg-[#0B0F19] px-3 py-2 text-xs text-amber-300 font-semibold"
            >
              <option value="VWAP_MORNING_BO">Morning Spot VWAP BO (09:15–09:50)</option>
              <option value="PJ_SPOT_PLAN">PJ Spot 09:15 PLAN (New V5 Default)</option>
              <option value="PJ_FUT_WATCH">PJ Futures 09:15–09:45 WATCH</option>
              <option value="V11_MORNING">Spot V11 Bias (09:15–12:00)</option>
            </select>
          </div>
          <div>
            <label className="mb-1 block text-[11px] text-gray-400">Strike Offset</label>
            <select
              value={strikeOffset}
              onChange={(e) => setStrikeOffset(Number(e.target.value))}
              className="rounded-lg border border-gray-700 bg-[#0B0F19] px-3 py-2 text-xs text-gray-100"
            >
              <option value={0}>ATM (0)</option>
              <option value={1}>1-Strike ITM (+50 / +100)</option>
              <option value={-1}>1-Strike OTM</option>
            </select>
          </div>
          <button
            onClick={handleScanDays}
            disabled={scanning}
            className="inline-flex items-center gap-2 rounded-lg bg-amber-500 px-4 py-2 text-xs font-bold text-gray-950 hover:bg-amber-400 disabled:opacity-50"
          >
            <Radar className="h-4 w-4" />
            {scanning ? 'Scanning Spot & Expiries...' : '1. Scan Trading Days'}
          </button>
          <span className="text-[11px] text-emerald-400">
            {rangeFrom} → {rangeTo} • 0 Expired Quota
          </span>
        </div>

        {/* Daily ATM & V11 Bias Table */}
        {scannedDays.length > 0 && (
          <div className="mt-3 space-y-2">
            <div className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-gray-800 bg-[#0B0F19] px-3 py-2">
              <div className="flex flex-wrap items-center gap-2">
                <button
                  onClick={selectAllCached}
                  className="rounded-md border border-emerald-500/40 bg-emerald-500/15 px-2.5 py-1 text-[11px] font-semibold text-emerald-300 hover:bg-emerald-500/25"
                >
                  Select All Cached (0 Quota)
                </button>
                <button
                  onClick={selectAllUncached}
                  className="rounded-md border border-amber-500/40 bg-amber-500/15 px-2.5 py-1 text-[11px] font-semibold text-amber-300 hover:bg-amber-500/25"
                >
                  Select All Uncached
                </button>
                <button
                  onClick={selectAllDays}
                  className="rounded-md border border-gray-700 bg-gray-800/70 px-2.5 py-1 text-[11px] font-medium text-gray-200 hover:bg-gray-700"
                >
                  Select All
                </button>
                <button
                  onClick={clearSelection}
                  className="rounded-md border border-gray-700 bg-gray-800/70 px-2.5 py-1 text-[11px] font-medium text-gray-400 hover:text-gray-200"
                >
                  Clear Selection
                </button>
              </div>
              <div className="flex flex-wrap items-center gap-2">
                <span className="rounded-md border border-emerald-500/30 bg-emerald-500/10 px-2.5 py-1 text-[11px] font-semibold text-emerald-300">
                  Total Cached Days: {cachedDaysCount} / {scannedDays.length}
                </span>
                <button
                  onClick={handleDownloadScannedDaysCsv}
                  className="inline-flex items-center gap-1.5 rounded-md border border-gray-700 bg-gray-800/80 px-2.5 py-1 text-[11px] font-semibold text-gray-200 hover:border-amber-500/50"
                >
                  <Download className="h-3 w-3 text-amber-400" /> Export Scanned Days CSV
                </button>
              </div>
            </div>

            <div className="w-full max-h-64 overflow-auto rounded-lg border border-gray-800 bg-[#0B0F19]">
              <table className="w-full text-left text-xs">
                <thead className="sticky top-0 border-b border-gray-800 bg-[#111827] text-[11px] uppercase text-gray-400">
                  <tr>
                    <th className="px-3 py-2">
                      <input
                        type="checkbox"
                        checked={allSelected}
                        onChange={(e) => {
                          const val = e.target.checked;
                          const next: Record<string, boolean> = {};
                          for (const d of scannedDays) next[d.date] = val;
                          setSelectedDates(next);
                        }}
                        className="accent-emerald-500"
                      />
                    </th>
                    <th className="px-3 py-2">Date</th>
                    <th className="px-3 py-2">Active Expiry</th>
                    <th className="px-3 py-2 text-right">Spot 9:15 Open</th>
                    <th className="px-3 py-2">Breakout</th>
                    <th className="px-3 py-2 text-right">Strike</th>
                    <th className="px-3 py-2">Morning Bias</th>
                    <th className="px-3 py-2">CE Cache</th>
                    <th className="px-3 py-2">PE Cache</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-gray-800/60">
                  {scannedDays.map((d) => (
                    <tr key={d.date} className="hover:bg-gray-800/40">
                      <td className="px-3 py-1.5">
                        <input
                          type="checkbox"
                          checked={!!selectedDates[d.date]}
                          onChange={(e) =>
                            setSelectedDates((prev) => ({ ...prev, [d.date]: e.target.checked }))
                          }
                          className="accent-emerald-500"
                        />
                      </td>
                      <td className="px-3 py-1.5 font-mono text-gray-200">{d.date}</td>
                      <td className="px-3 py-1.5 font-mono text-gray-300" title={d.expiry_date}>
                        <span className="rounded bg-gray-800/80 px-1.5 py-0.5 text-[11px] font-semibold text-cyan-300">
                          {formatTradingViewExpiry(underlying, d.expiry_date)}
                        </span>
                      </td>
                      <td className="px-3 py-1.5 text-right font-mono text-gray-200">
                        {d.spot_open.toFixed(2)}
                      </td>
                      <td className="px-3 py-1.5 font-mono text-[11px] text-cyan-300">
                        {d.breakout_time ? `${d.breakout_time} @ ${d.breakout_spot?.toFixed(1)}` : '—'}
                      </td>
                      <td className="px-3 py-1.5 text-right font-mono font-bold text-amber-300">
                        {d.atm_strike}
                      </td>
                      <td className="px-3 py-1.5">
                        <span
                          className={`inline-block rounded px-2 py-0.5 text-[10px] font-bold ${d.spot_bias === 'CALL'
                              ? 'bg-emerald-500/20 text-emerald-300'
                              : d.spot_bias === 'PUT'
                                ? 'bg-rose-500/20 text-rose-300'
                                : 'bg-gray-700/60 text-gray-300'
                            }`}
                        >
                          {d.spot_bias === 'NEUTRAL' ? 'BOTH / NEUTRAL' : d.spot_bias}
                        </span>
                      </td>
                      <td className="px-3 py-1.5">
                        <span
                          className={`text-[11px] font-medium ${d.ce_cached
                              ? 'text-emerald-400'
                              : d.is_active
                                ? 'text-cyan-400'
                                : 'text-amber-400'
                            }`}
                        >
                          {d.ce_cached
                            ? 'Cached'
                            : d.is_active
                              ? 'Active (0 Quota)'
                              : 'Needs API'}
                        </span>
                      </td>
                      <td className="px-3 py-1.5">
                        <span
                          className={`text-[11px] font-medium ${d.pe_cached
                              ? 'text-emerald-400'
                              : d.is_active
                                ? 'text-cyan-400'
                                : 'text-amber-400'
                            }`}
                        >
                          {d.pe_cached
                            ? 'Cached'
                            : d.is_active
                              ? 'Active (0 Quota)'
                              : 'Needs API'}
                        </span>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </div>
        )}
      </div>

      {/* Step 2: Option Side Mode & Batch Execution */}
      <div className="flex flex-wrap items-center justify-between gap-4 rounded-xl border border-gray-800 bg-[#111827] p-4">
        <div className="flex flex-wrap items-center gap-4">
          <div>
            <label className="mb-1 block text-[11px] text-gray-400">2. Option Side Mode</label>
            <select
              value={sideMode}
              onChange={(e) => setSideMode(e.target.value as SideMode)}
              className="rounded-lg border border-gray-700 bg-[#0B0F19] px-3 py-2 text-xs font-semibold text-amber-300"
            >
              <option value="V11_GUIDED">Spot V11 Bias Guided (Recommended — Saves Quota)</option>
              <option value="BOTH">Both ATM CE &amp; PE</option>
              <option value="PE_ONLY">Only ATM PE</option>
              <option value="CE_ONLY">Only ATM CE</option>
            </select>
          </div>

          <label className="flex items-center gap-1.5 rounded-lg border border-gray-700 bg-[#0B0F19] px-3 py-2 text-xs font-medium text-amber-300">
            <input
              type="checkbox"
              checked={skipNeutralDays}
              onChange={(e) => setSkipNeutralDays(e.target.checked)}
              className="accent-amber-500"
            />
            Skip NEUTRAL Days
          </label>

          <div className="rounded-lg border border-gray-800 bg-[#0B0F19] px-3 py-2 text-xs">
            <span className="text-gray-400">Selected: </span>
            <strong className="text-white">{selectedDayObjects.length} days</strong>
            <span className="mx-2 text-gray-600">|</span>
            <span className="text-gray-400">Targets: </span>
            <strong className="text-white">{uncachedCallStats.totalTargets}</strong>
            <span className="mx-2 text-gray-600">|</span>
            <span className="text-gray-400">Uncached API Calls Needed: </span>
            <strong className={planMode === 'STANDARD' && uncachedCallStats.uncachedCalls > 10 ? 'text-amber-400' : 'text-emerald-400'}>
              {uncachedCallStats.uncachedCalls}
            </strong>
          </div>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <button
            onClick={() => runBatch(planMode === 'PRIME' ? 50 : 10)}
            disabled={running || selectedDayObjects.length === 0}
            className="inline-flex items-center gap-2 rounded-lg border border-amber-500/40 bg-amber-500/15 px-3.5 py-2 text-xs font-bold text-amber-300 hover:bg-amber-500/25 disabled:opacity-50"
          >
            <Layers className="h-4 w-4" />
            {running ? 'Running...' : `Run Next Batch (Max ${planMode === 'PRIME' ? 50 : 10} Uncached)`}
          </button>
          <button
            onClick={() => runBatch(null)}
            disabled={running || selectedDayObjects.length === 0}
            className="inline-flex items-center gap-2 rounded-lg bg-emerald-500 px-4 py-2 text-xs font-bold text-gray-950 hover:bg-emerald-400 disabled:opacity-50"
          >
            <Play className="h-4 w-4" />
            {running ? 'Running...' : 'Run All Selected'}
          </button>
        </div>
      </div>

      {/* Step 3: AKAL VWAP Strike (5m) Inputs */}
      <div className="rounded-xl border border-gray-800 bg-[#111827] p-4">
        <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
          <span className="text-xs font-semibold uppercase tracking-wider text-gray-400">
            3. AKAL VWAP Strike (V5 — 5m) Strategy Inputs
          </span>
        </div>
        <div className="grid grid-cols-2 gap-3 sm:grid-cols-4 lg:grid-cols-8">
          <div className="col-span-2">
            <label className="mb-1 block text-[11px] text-gray-400">Spot V11 Gate (Inside V4)</label>
            <select
              value={spotBiasMode}
              onChange={(e) => setSpotBiasMode(e.target.value as typeof spotBiasMode)}
              className="w-full rounded-lg border border-gray-700 bg-[#0B0F19] px-2.5 py-1.5 text-xs text-gray-100"
            >
              <option value="OFF (Option Chart Only)">OFF (Option Chart Only)</option>
              <option value="Morning Free + V11 HTF">Morning Free + V11 HTF</option>
              <option value="Strict V11 Spot Bias">Strict V11 Spot Bias</option>
            </select>
          </div>
          <div>
            <label className="mb-1 block text-[11px] text-gray-400">Start (HH:MM)</label>
            <div className="flex gap-1">
              <input type="number" min={9} max={14} value={startHour} onChange={(e) => setStartHour(Number(e.target.value))} className="w-1/2 rounded border border-gray-700 bg-[#0B0F19] px-2 py-1.5 text-xs text-gray-100" />
              <input type="number" min={0} max={59} value={startMin} onChange={(e) => setStartMin(Number(e.target.value))} className="w-1/2 rounded border border-gray-700 bg-[#0B0F19] px-2 py-1.5 text-xs text-gray-100" />
            </div>
          </div>
          <div>
            <label className="mb-1 block text-[11px] text-gray-400">Cutoff (HH:MM)</label>
            <div className="flex gap-1">
              <input type="number" min={10} max={15} value={endHour} onChange={(e) => setEndHour(Number(e.target.value))} className="w-1/2 rounded border border-gray-700 bg-[#0B0F19] px-2 py-1.5 text-xs text-gray-100" />
              <input type="number" min={0} max={59} value={endMin} onChange={(e) => setEndMin(Number(e.target.value))} className="w-1/2 rounded border border-gray-700 bg-[#0B0F19] px-2 py-1.5 text-xs text-gray-100" />
            </div>
          </div>
          <div>
            <label className="mb-1 block text-[11px] text-gray-400">Max Trades/Day</label>
            <input type="number" min={1} max={10} value={maxTradesPerDay} onChange={(e) => setMaxTradesPerDay(Number(e.target.value) || 1)} className="w-full rounded border border-gray-700 bg-[#0B0F19] px-2 py-1.5 text-xs text-gray-100" />
          </div>
          <div>
            <label className="mb-1 block text-[11px] text-gray-400">Body Min Frac</label>
            <input type="number" step={0.05} min={0.15} max={0.9} value={vwapBodyPct} onChange={(e) => setVwapBodyPct(Number(e.target.value))} className="w-full rounded border border-gray-700 bg-[#0B0F19] px-2 py-1.5 text-xs text-gray-100" />
          </div>
          <div>
            <label className="mb-1 block text-[11px] text-gray-400">Close Top Frac</label>
            <input type="number" step={0.05} min={0.1} max={0.6} value={closeTopPct} onChange={(e) => setCloseTopPct(Number(e.target.value))} className="w-full rounded border border-gray-700 bg-[#0B0F19] px-2 py-1.5 text-xs text-gray-100" />
          </div>
          <div>
            <label className="mb-1 block text-[11px] text-gray-400">Max ATR Extend</label>
            <input type="number" step={0.2} min={1} max={6} value={maxExtendAtr} onChange={(e) => setMaxExtendAtr(Number(e.target.value))} className="w-full rounded border border-gray-700 bg-[#0B0F19] px-2 py-1.5 text-xs text-gray-100" />
          </div>
          <div>
            <label className="mb-1 block text-[11px] text-gray-400">Max RSI</label>
            <input type="number" min={55} max={90} value={rsiMaxBuy} onChange={(e) => setRsiMaxBuy(Number(e.target.value))} className="w-full rounded border border-gray-700 bg-[#0B0F19] px-2 py-1.5 text-xs text-gray-100" />
          </div>
          <div>
            <label className="mb-1 block text-[11px] text-gray-400">R:R Ratio</label>
            <input type="number" step={0.1} min={1} max={5} value={rrRatio} onChange={(e) => setRrRatio(Number(e.target.value))} className="w-full rounded border border-gray-700 bg-[#0B0F19] px-2 py-1.5 text-xs text-gray-100" />
          </div>
          <div>
            <label className="mb-1 block text-[11px] text-gray-400">Min / Max SL</label>
            <div className="flex gap-1">
              <input type="number" min={2} value={minSlPts} onChange={(e) => setMinSlPts(Number(e.target.value))} className="w-1/2 rounded border border-gray-700 bg-[#0B0F19] px-2 py-1.5 text-xs text-gray-100" />
              <input type="number" min={8} value={maxSlPts} onChange={(e) => setMaxSlPts(Number(e.target.value))} className="w-1/2 rounded border border-gray-700 bg-[#0B0F19] px-2 py-1.5 text-xs text-gray-100" />
            </div>
          </div>
          <div>
            <label className="mb-1 block text-[11px] text-gray-400">Lot Size</label>
            <input type="number" min={1} value={lotSize} onChange={(e) => setLotSize(Number(e.target.value) || 65)} className="w-full rounded border border-gray-700 bg-[#0B0F19] px-2 py-1.5 text-xs text-gray-100" />
          </div>
          <div className="col-span-2 flex flex-wrap items-center gap-3 pt-4 text-xs text-gray-300">
            <label className="flex items-center gap-1.5">
              <input type="checkbox" checked={allowWickCut} onChange={(e) => setAllowWickCut(e.target.checked)} className="accent-emerald-500" />
              Wick Cut
            </label>
            <label className="flex items-center gap-1.5">
              <input type="checkbox" checked={allowVwapBounce} onChange={(e) => setAllowVwapBounce(e.target.checked)} className="accent-emerald-500" />
              VWAP Bounce
            </label>
            <label className="flex items-center gap-1.5">
              <span className="text-[11px] text-gray-400">BE Trigger:</span>
              <select
                value={beTriggerOption}
                onChange={(e) => setBeTriggerOption(e.target.value)}
                className="rounded border border-gray-700 bg-[#0B0F19] px-2 py-1 text-xs text-emerald-300"
              >
                <option value="0">OFF (0)</option>
                <option value="1.0">+1.0R</option>
                <option value="1.2">+1.2R</option>
                <option value="1.5">+1.5R</option>
                <option value="T0.85">V5: 0.85 * Target (Close)</option>
              </select>
            </label>
            <label className="flex items-center gap-1.5 text-cyan-300 font-medium">
              <input type="checkbox" checked={bookPartialAt1R} onChange={(e) => setBookPartialAt1R(e.target.checked)} className="accent-cyan-500" />
              Book 80% @ +1.0R (Trail 20%)
            </label>
            <label className="flex items-center gap-1.5 text-emerald-300 font-medium">
              <input type="checkbox" checked={lockHalfRAt1R} onChange={(e) => setLockHalfRAt1R(e.target.checked)} className="accent-emerald-500" />
              1-Lot Profit Lock (+0.5R @ +1.0R)
            </label>
            <label className="flex items-center gap-1.5 text-amber-300 font-medium">
              <input type="checkbox" checked={stopAfterFirstWin} onChange={(e) => setStopAfterFirstWin(e.target.checked)} className="accent-amber-500" />
              Stop After 1st Win (Max 2 Only If 1st Fails)
            </label>
            <label className="flex items-center gap-1.5 text-emerald-300 font-medium">
              <input type="checkbox" checked={requireSpotOrBreakout} onChange={(e) => setRequireSpotOrBreakout(e.target.checked)} className="accent-emerald-500" />
              Spot 15m OR Breakout (09:15–09:30)
            </label>
            <label className="flex items-center gap-1.5 text-amber-300 font-medium">
              <input type="checkbox" checked={requireFuturesVwap} onChange={(e) => setRequireFuturesVwap(e.target.checked)} className="accent-amber-500" />
              Futures VWAP
              {requireFuturesVwap && (
                <select
                  value={futuresVwapMode}
                  onChange={(e) => setFuturesVwapMode(e.target.value as 'SIDE' | 'STRICT_CROSS')}
                  className="ml-1 rounded border border-gray-700 bg-[#0B0F19] px-1.5 py-0.5 text-[11px] text-amber-300"
                >
                  <option value="SIDE">Side (C &gt; V)</option>
                  <option value="STRICT_CROSS">V5 Strict Cross</option>
                </select>
              )}
            </label>
            <label className="flex items-center gap-1.5 text-purple-300 font-medium">
              <input type="checkbox" checked={useSpotZone} onChange={(e) => setUseSpotZone(e.target.checked)} className="accent-purple-500" />
              15m Spot S/R Zone Filter
            </label>
          </div>
        </div>
      </div>

      {error && (
        <div className="rounded-xl border border-rose-500/40 bg-rose-500/10 p-3 text-xs text-rose-300">
          {error}
        </div>
      )}

      {result && result.summary.skipped_due_to_batch_limit ? (
        <div className="flex items-center gap-2 rounded-xl border border-amber-500/40 bg-amber-500/10 p-3 text-xs text-amber-300">
          <CheckSquare className="h-4 w-4 shrink-0" />
          <span>
            Batch limit reached: <strong>{result.summary.skipped_due_to_batch_limit}</strong> remaining uncached contracts were deferred. Click <strong>Run Next Batch</strong> (or resume tomorrow if daily quota is full) to cache and test the rest!
          </span>
        </div>
      ) : null}

      {/* Results Section */}
      {result && (
        <>
          <div className="grid grid-cols-2 gap-3 sm:grid-cols-3 lg:grid-cols-6">
            <div className="rounded-xl border border-gray-800 bg-[#111827] p-3.5">
              <div className="text-[11px] text-gray-400">Total Trades</div>
              <div className="mt-1 text-xl font-bold text-white">{result.summary.total_trades}</div>
              <div className="text-[11px] text-gray-500">
                {result.summary.winning_trades}W / {result.summary.losing_trades}L
              </div>
            </div>
            <div className="rounded-xl border border-gray-800 bg-[#111827] p-3.5">
              <div className="text-[11px] text-gray-400">Win Rate</div>
              <div className="mt-1 text-xl font-bold text-emerald-400">{result.summary.win_rate}%</div>
              <div className="text-[11px] text-gray-500">{result.summary.contracts_tested} day-contracts</div>
            </div>
            <div className="rounded-xl border border-gray-800 bg-[#111827] p-3.5">
              <div className="text-[11px] text-gray-400">Net Points</div>
              <div className={`mt-1 text-xl font-bold ${result.summary.net_points >= 0 ? 'text-emerald-400' : 'text-rose-400'}`}>
                {result.summary.net_points >= 0 ? '+' : ''}{result.summary.net_points}
              </div>
              <div className="text-[11px] text-gray-500">Option pts</div>
            </div>
            <div className="rounded-xl border border-gray-800 bg-[#111827] p-3.5">
              <div className="text-[11px] text-gray-400">Net P&amp;L</div>
              <div className={`mt-1 text-xl font-bold ${result.summary.net_pnl >= 0 ? 'text-emerald-400' : 'text-rose-400'}`}>
                ₹{result.summary.net_pnl.toLocaleString('en-IN')}
              </div>
              <div className="text-[11px] text-gray-500">Lot {lotSize}</div>
            </div>
            <div className="rounded-xl border border-gray-800 bg-[#111827] p-3.5">
              <div className="text-[11px] text-gray-400">Max Drawdown</div>
              <div className="mt-1 text-xl font-bold text-rose-400">
                ₹{result.summary.max_drawdown.toLocaleString('en-IN')}
              </div>
              <div className="text-[11px] text-gray-500">Peak-to-trough</div>
            </div>
            <div className="rounded-xl border border-gray-800 bg-[#111827] p-3.5">
              <div className="text-[11px] text-gray-400">Profit Factor</div>
              <div className="mt-1 text-xl font-bold text-amber-400">{result.summary.profit_factor}</div>
              <div className="text-[11px] text-gray-500">
                Cache {result.summary.cache_hits} / API {result.summary.api_calls}
              </div>
            </div>
          </div>

          {/* Cumulative Equity Curve & Monthly Net P&L Breakdown */}
          {equitySvg && (
            <div className="grid grid-cols-1 gap-4 lg:grid-cols-12">
              <div className="rounded-xl border border-gray-800 bg-[#111827] p-4 lg:col-span-7">
                <div className="mb-3 flex items-center justify-between">
                  <div>
                    <h3 className="text-sm font-semibold text-gray-100">Cumulative Equity Curve</h3>
                    <p className="text-xs text-gray-400">
                      Account growth from ₹1,00,000 base across {result.summary.total_trades} real option trades
                    </p>
                  </div>
                  <div className="text-right font-mono text-xs">
                    <div className="text-gray-400">Ending Equity</div>
                    <div className={`font-bold ${equitySvg.isPositive ? 'text-emerald-400' : 'text-rose-400'}`}>
                      ₹{equitySvg.endEquity.toLocaleString('en-IN')}
                    </div>
                  </div>
                </div>
                <svg viewBox={`0 0 ${equitySvg.w} ${equitySvg.h}`} className="h-52 w-full overflow-visible">
                  <defs>
                    <linearGradient id="expEqGrad" x1="0" y1="0" x2="0" y2="1">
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
                  <path d={equitySvg.areaPath} fill="url(#expEqGrad)" />
                  <path
                    d={equitySvg.linePath}
                    fill="none"
                    stroke={equitySvg.isPositive ? '#10B981' : '#F43F5E'}
                    strokeWidth="2.2"
                  />
                </svg>
                <div className="mt-1 flex justify-between text-[11px] text-gray-500">
                  <span>{equitySvg.firstDate}</span>
                  <span>
                    Min: ₹{equitySvg.minV.toLocaleString('en-IN')} • Max: ₹{equitySvg.maxV.toLocaleString('en-IN')}
                  </span>
                  <span>{equitySvg.lastDate}</span>
                </div>
              </div>

              <div className="rounded-xl border border-gray-800 bg-[#111827] p-4 lg:col-span-5">
                <div className="mb-3">
                  <h3 className="text-sm font-semibold text-gray-100">Monthly Net P&amp;L Breakdown</h3>
                  <p className="text-xs text-gray-400">Realized option P&amp;L per month (Lot {lotSize})</p>
                </div>
                <div className="flex h-52 items-end gap-2 pt-4">
                  {monthlyPnl.map((m) => {
                    const pct = Math.max(8, Math.round((Math.abs(m.pnl) / maxMonthlyAbs) * 100));
                    const isPos = m.pnl >= 0;
                    return (
                      <div key={m.month} className="group flex h-full flex-1 flex-col items-center justify-end">
                        <div className="mb-1 text-[10px] font-mono text-gray-300 opacity-0 transition group-hover:opacity-100">
                          {isPos ? '+' : ''}₹{Math.round(m.pnl).toLocaleString('en-IN')}
                        </div>
                        <div
                          style={{ height: `${pct}%` }}
                          className={`w-full max-w-[34px] rounded-t transition ${
                            isPos ? 'bg-emerald-500/80 hover:bg-emerald-400' : 'bg-rose-500/80 hover:bg-rose-400'
                          }`}
                          title={`${m.month}: ₹${m.pnl.toLocaleString('en-IN')}`}
                        />
                        <div className="mt-1.5 text-[10px] text-gray-400">{m.month.slice(2)}</div>
                      </div>
                    );
                  })}
                </div>
              </div>
            </div>
          )}

          {/* Setup Breakdown Metrics */}
          {result.setup_breakdown && result.setup_breakdown.length > 0 && (
            <div className="grid grid-cols-1 gap-3 sm:grid-cols-3">
              {result.setup_breakdown.map((sb) => (
                <div
                  key={sb.setup}
                  className="flex items-center justify-between rounded-xl border border-gray-800 bg-[#111827] px-4 py-3"
                >
                  <div>
                    <div className="text-xs font-bold text-amber-300">{sb.setup}</div>
                    <div className="text-[11px] text-gray-400">
                      {sb.trades} trades ({sb.wins}W / {sb.losses}L) • WR{' '}
                      <span className="font-semibold text-white">{sb.win_rate}%</span>
                    </div>
                  </div>
                  <div className="text-right">
                    <div
                      className={`text-sm font-bold font-mono ${sb.net_points >= 0 ? 'text-emerald-400' : 'text-rose-400'
                        }`}
                    >
                      {sb.net_points >= 0 ? '+' : ''}
                      {sb.net_points} pts
                    </div>
                    <div className="text-[11px] text-gray-400 font-mono">
                      ₹{sb.net_pnl.toLocaleString('en-IN')}
                    </div>
                  </div>
                </div>
              ))}
            </div>
          )}

          {/* Interactive Candlestick Chart */}
          <div className="rounded-xl border border-gray-800 bg-[#111827] p-4">
            <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
              <div className="flex flex-wrap items-center gap-3">
                <select
                  value={activeChartKey}
                  onChange={(e) => setActiveChartKey(e.target.value)}
                  className="w-full max-w-full rounded-lg border border-gray-700 bg-[#0B0F19] px-3 py-1.5 text-xs font-semibold text-amber-400 sm:w-auto"
                >
                  {result.contracts.map((c) => {
                    const key = `${c.date ?? ''}|${c.symbol}`;
                    return (
                      <option key={key} value={key}>
                        {c.date} • {c.strike} {c.option_type} ({c.candle_count} bars, {c.trade_count} trades){c.from_cache ? ' [Cached]' : ''}
                      </option>
                    );
                  })}
                </select>

                <div className="flex rounded-lg border border-gray-700 bg-[#0B0F19] p-0.5 text-[11px]">
                  <button
                    onClick={() => setChartWindow('FULL')}
                    className={`rounded px-2.5 py-1 font-semibold ${chartWindow === 'FULL' ? 'bg-amber-500 text-gray-950' : 'text-gray-400'}`}
                  >
                    Full Day (09:15–15:30)
                  </button>
                  <button
                    onClick={() => setChartWindow('MORNING')}
                    className={`rounded px-2.5 py-1 font-semibold ${chartWindow === 'MORNING' ? 'bg-amber-500 text-gray-950' : 'text-gray-400'}`}
                  >
                    Morning (09:15–12:00)
                  </button>
                </div>

                <label className="flex items-center gap-1.5 text-xs text-gray-300">
                  <input
                    type="checkbox"
                    checked={showRefEma}
                    onChange={(e) => setShowRefEma(e.target.checked)}
                    className="accent-cyan-400"
                  />
                  Show Ref EMA 9
                </label>
              </div>

              <div className="flex gap-2">
                <button
                  onClick={handleDownloadCandlesCsv}
                  disabled={!activeContractResult}
                  className="inline-flex items-center gap-1.5 rounded-lg border border-gray-700 bg-[#0B0F19] px-3 py-1.5 text-xs font-semibold text-gray-200 hover:border-amber-500/50"
                >
                  <Download className="h-3.5 w-3.5 text-amber-400" /> Candles + Indicators CSV
                </button>
                <button
                  onClick={handleDownloadTradesCsv}
                  disabled={result.trades.length === 0}
                  className="inline-flex items-center gap-1.5 rounded-lg border border-gray-700 bg-[#0B0F19] px-3 py-1.5 text-xs font-semibold text-gray-200 hover:border-emerald-500/50"
                >
                  <Download className="h-3.5 w-3.5 text-emerald-400" /> Export Full Backtest Trade Log CSV
                </button>
              </div>
            </div>

            <div ref={chartContainerRef} className="w-full overflow-hidden rounded-lg border border-gray-800" />
          </div>

          {/* Trade Log Table */}
          <div className="rounded-xl border border-gray-800 bg-[#111827] p-4">
            <div className="mb-3 text-xs font-semibold uppercase tracking-wider text-gray-400">
              Trade-by-Trade Log ({result.trades.length})
            </div>
            <div className="overflow-x-auto">
              <table className="w-full text-left text-xs">
                <thead className="border-b border-gray-800 text-[11px] uppercase text-gray-400">
                  <tr>
                    <th className="py-2 pr-3">Expiry</th>
                    <th className="py-2 pr-3">Strike / Contract</th>
                    <th className="py-2 pr-3">Setup</th>
                    <th className="py-2 pr-3">Entry Time</th>
                    <th className="py-2 pr-3 text-right">Entry</th>
                    <th className="py-2 pr-3 text-right">SL / TP</th>
                    <th className="py-2 pr-3">Exit Time</th>
                    <th className="py-2 pr-3 text-right">Exit</th>
                    <th className="py-2 pr-3">Reason</th>
                    <th className="py-2 pr-3 text-right">Pts</th>
                    <th className="py-2 text-right">P&amp;L (₹)</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-gray-800/60">
                  {result.trades.length === 0 ? (
                    <tr>
                      <td colSpan={11} className="py-6 text-center text-gray-500">
                        No trades triggered for the selected days &amp; parameters.
                      </td>
                    </tr>
                  ) : (
                    result.trades.map((t, idx) => {
                      const rowKey = `${t.option_symbol}-${t.entry_ts}-${idx}`;
                      const tvExpiry = formatTradingViewExpiry(underlying, t.expiry_date, t.option_symbol);
                      const tvContract = `${tvExpiry}${t.strike ?? ''}${t.option_type}`;
                      const isCopied = copiedRowKey === rowKey;
                      return (
                      <tr key={rowKey} className="hover:bg-gray-800/40">
                        <td className="py-2 pr-3 font-mono text-gray-300" title={t.expiry_date}>
                          <span className="rounded bg-gray-800/80 px-1.5 py-0.5 text-[11px] font-semibold text-gray-200">
                            {tvExpiry}
                          </span>
                        </td>
                        <td className="py-2 pr-3 font-mono text-amber-300">
                          <div className="inline-flex items-center gap-1.5">
                            <span>{t.strike ?? '-'} {t.option_type}</span>
                            <button
                              type="button"
                              onClick={() => {
                                void navigator.clipboard.writeText(tvContract);
                                setCopiedRowKey(rowKey);
                                setTimeout(() => {
                                  setCopiedRowKey((prev) => (prev === rowKey ? null : prev));
                                }, 1500);
                              }}
                              title={isCopied ? 'Copied!' : `Copy ${tvContract}`}
                              className={`rounded p-1 transition ${
                                isCopied
                                  ? 'bg-emerald-500/20 text-emerald-400'
                                  : 'text-gray-400 hover:bg-gray-800 hover:text-amber-300'
                              }`}
                            >
                              {isCopied ? <Check className="h-3.5 w-3.5" /> : <Copy className="h-3.5 w-3.5" />}
                            </button>
                          </div>
                        </td>
                        <td className="py-2 pr-3 text-gray-300">{t.setup}</td>
                        <td className="py-2 pr-3 text-gray-300">{t.entry_time}</td>
                        <td className="py-2 pr-3 text-right font-mono text-gray-100">{t.entry_price}</td>
                        <td className="py-2 pr-3 text-right font-mono text-gray-400">
                          {t.sl_price} / {t.target_price}
                        </td>
                        <td className="py-2 pr-3 text-gray-300">{t.exit_time}</td>
                        <td className="py-2 pr-3 text-right font-mono text-gray-100">{t.exit_price}</td>
                        <td className="py-2 pr-3 text-gray-300">{t.exit_reason}</td>
                        <td className={`py-2 pr-3 text-right font-mono font-semibold ${t.points >= 0 ? 'text-emerald-400' : 'text-rose-400'}`}>
                          {t.points >= 0 ? '+' : ''}{t.points}
                        </td>
                        <td className={`py-2 text-right font-mono font-bold ${t.pnl >= 0 ? 'text-emerald-400' : 'text-rose-400'}`}>
                          {t.pnl >= 0 ? '+' : ''}₹{t.pnl.toLocaleString('en-IN')}
                        </td>
                      </tr>
                      );
                    })
                  )}
                </tbody>
              </table>
            </div>
          </div>
        </>
      )}
    </div>
  );
};
