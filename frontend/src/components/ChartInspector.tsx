import React, { useEffect, useRef, useState } from 'react';
import {
  CandlestickSeries,
  ColorType,
  LineSeries,
  LineStyle,
  createChart,
  createSeriesMarkers,
  type SeriesMarker,
  type Time,
  type UTCTimestamp,
} from 'lightweight-charts';
import { Calendar, Crosshair, Info } from 'lucide-react';
import { api } from '../api';
import { attachPositionBoxOverlay } from '../utils/positionBoxOverlay';
import type { BacktestTrade, DayCandlesResponse, UnderlyingSymbol } from '../types';

interface Props {
  underlying: UnderlyingSymbol;
  selectedDate: string;
  selectedTrade: BacktestTrade | null;
  availableDates: string[];
  onDateChange: (d: string) => void;
}

type ChartViewMode = 'OPTION' | 'FUTURES';

function formatIstTime(t: Time): string {
  if (typeof t !== 'number' || !Number.isFinite(t)) return '';
  return new Date(t * 1000).toLocaleTimeString('en-IN', {
    timeZone: 'Asia/Kolkata',
    hour: '2-digit',
    minute: '2-digit',
    hour12: false,
  });
}

function isValidEpoch(t: unknown): t is number {
  return typeof t === 'number' && Number.isFinite(t) && t > 0;
}

function sanitizeTimeItems<T extends { time: unknown }>(items: T[]): (T & { time: UTCTimestamp })[] {
  const map = new Map<number, T & { time: UTCTimestamp }>();
  for (const item of items) {
    if (isValidEpoch(item.time)) {
      map.set(item.time, { ...item, time: item.time as UTCTimestamp });
    }
  }
  return Array.from(map.values()).sort((a, b) => Number(a.time) - Number(b.time));
}

function sanitizeLinePoints(items: { time: unknown; value: unknown }[]): { time: UTCTimestamp; value: number }[] {
  const map = new Map<number, { time: UTCTimestamp; value: number }>();
  for (const item of items) {
    if (isValidEpoch(item.time) && typeof item.value === 'number' && Number.isFinite(item.value)) {
      map.set(item.time, { time: item.time as UTCTimestamp, value: item.value });
    }
  }
  return Array.from(map.values()).sort((a, b) => Number(a.time) - Number(b.time));
}

function sanitizeMarkers(markers: SeriesMarker<Time>[]): SeriesMarker<Time>[] {
  return markers
    .filter((m) => isValidEpoch(m.time))
    .sort((a, b) => Number(a.time) - Number(b.time));
}

export const ChartInspector: React.FC<Props> = ({
  underlying,
  selectedDate,
  selectedTrade,
  availableDates,
  onDateChange,
}) => {
  const mainContainerRef = useRef<HTMLDivElement | null>(null);
  const stochContainerRef = useRef<HTMLDivElement | null>(null);
  const [dayData, setDayData] = useState<DayCandlesResponse | null>(null);
  const [loading, setLoading] = useState(false);
  const [chartMode, setChartMode] = useState<ChartViewMode>('OPTION');
  const [show8Patterns, setShow8Patterns] = useState(true);

  useEffect(() => {
    if (!selectedDate) return;
    setLoading(true);
    api
      .getDayCandles(selectedDate, underlying)
      .then((res) => {
        setDayData(res);
        if (res.option_candles && res.option_candles.length > 0) {
          setChartMode('OPTION');
        } else {
          setChartMode('FUTURES');
        }
      })
      .finally(() => setLoading(false));
  }, [selectedDate, underlying]);

  const hasOptionChart = Boolean(dayData?.option_candles && dayData.option_candles.length > 0);
  const activeMode: ChartViewMode = chartMode === 'OPTION' && hasOptionChart ? 'OPTION' : 'FUTURES';

  useEffect(() => {
    if (!dayData || !dayData.candles.length || !mainContainerRef.current || !stochContainerRef.current) {
      return;
    }

    const mainEl = mainContainerRef.current;
    const stochEl = stochContainerRef.current;

    const mainChart = createChart(mainEl, {
      layout: {
        background: { type: ColorType.Solid, color: '#0B0F19' },
        textColor: '#9CA3AF',
      },
      grid: {
        vertLines: { color: '#1F2937' },
        horzLines: { color: '#1F2937' },
      },
      width: mainEl.clientWidth,
      height: 430,
      timeScale: {
        timeVisible: true,
        secondsVisible: false,
        borderColor: '#1F2937',
        tickMarkFormatter: (time: Time) => formatIstTime(time),
      },
      rightPriceScale: {
        borderColor: '#1F2937',
      },
      localization: {
        timeFormatter: (time: Time) => formatIstTime(time),
      },
    });

    const stochChart = createChart(stochEl, {
      layout: {
        background: { type: ColorType.Solid, color: '#0B0F19' },
        textColor: '#9CA3AF',
      },
      grid: {
        vertLines: { color: '#1F2937' },
        horzLines: { color: '#1F2937' },
      },
      width: stochEl.clientWidth,
      height: 165,
      timeScale: {
        timeVisible: true,
        secondsVisible: false,
        borderColor: '#1F2937',
        tickMarkFormatter: (time: Time) => formatIstTime(time),
      },
      rightPriceScale: {
        borderColor: '#1F2937',
      },
      localization: {
        timeFormatter: (time: Time) => formatIstTime(time),
      },
    });

    const candleSeries = mainChart.addSeries(CandlestickSeries, {
      upColor: '#10B981',
      downColor: '#F43F5E',
      borderVisible: false,
      wickUpColor: '#10B981',
      wickDownColor: '#F43F5E',
    });

    let detachBoxes: (() => void) | null = null;
    const activeTrade =
      selectedTrade && selectedTrade.date === dayData.date
        ? selectedTrade
        : dayData.trades[0] ?? null;

    if (activeMode === 'OPTION' && dayData.option_candles?.length) {
      const optCandles = dayData.option_candles;
      const vwapSeries = mainChart.addSeries(LineSeries, {
        color: '#F59E0B',
        lineWidth: 2,
        title: 'Option VWAP',
      });
      const ema5Series = mainChart.addSeries(LineSeries, {
        color: '#06B6D4',
        lineWidth: 1,
        title: '5 EMA',
      });
      const ema13Series = mainChart.addSeries(LineSeries, {
        color: '#F97316',
        lineWidth: 1,
        title: '13 EMA',
      });

      const safeOptCandles = sanitizeTimeItems(
        optCandles.map((c) => ({
          time: c.time,
          open: c.open,
          high: c.high,
          low: c.low,
          close: c.close,
        }))
      );
      if (safeOptCandles.length > 0) {
        candleSeries.setData(safeOptCandles);
        vwapSeries.setData(sanitizeLinePoints(optCandles.map((c) => ({ time: c.time, value: c.vwap }))));
        ema5Series.setData(sanitizeLinePoints(optCandles.map((c) => ({ time: c.time, value: c.ema_5 }))));
        ema13Series.setData(sanitizeLinePoints(optCandles.map((c) => ({ time: c.time, value: c.ema_13 }))));

        const markers: SeriesMarker<Time>[] = [];
        for (const t of dayData.trades) {
          if (isValidEpoch(t.entry_ts)) {
            markers.push({
              time: t.entry_ts as UTCTimestamp,
              position: 'belowBar',
              color: '#10B981',
              shape: 'arrowUp',
              text: `BUY ${t.option_strike_label || t.side} @ ₹${t.option_entry ?? t.entry_spot}`,
            });
          }
          if (isValidEpoch(t.exit_ts)) {
            markers.push({
              time: t.exit_ts as UTCTimestamp,
              position: 'aboveBar',
              color: t.net_pnl >= 0 ? '#10B981' : '#F43F5E',
              shape: 'circle',
              text: `EXIT @ ₹${t.option_exit ?? t.exit_spot} (${t.exit_reason})`,
            });
          }
        }
        const safeMarkers = sanitizeMarkers(markers);
        if (safeMarkers.length > 0) {
          createSeriesMarkers(candleSeries, safeMarkers);
        }
      }

      if (mainContainerRef.current && dayData.trades.length > 0) {
        detachBoxes = attachPositionBoxOverlay(
          mainChart,
          candleSeries,
          mainContainerRef.current,
          dayData.trades.map((t) => ({
            entryTs: t.entry_ts,
            exitTs: t.exit_ts,
            entryPrice: t.option_entry ?? t.entry_spot,
            slPrice: t.option_sl ?? t.sl_spot,
            targetPrice: t.option_target ?? t.target_spot,
            points: t.option_exit != null && t.option_entry != null ? Number((t.option_exit - t.option_entry).toFixed(2)) : undefined,
            pnl: t.net_pnl,
            exitReason: t.exit_reason,
          }))
        );
      }

      if (activeTrade && activeTrade.option_entry != null) {
        candleSeries.createPriceLine({
          price: activeTrade.option_entry,
          color: '#38BDF8',
          lineWidth: 1,
          lineStyle: LineStyle.Dashed,
          axisLabelVisible: true,
          title: `Opt Entry ₹${activeTrade.option_entry}`,
        });
        if (activeTrade.option_sl != null) {
          candleSeries.createPriceLine({
            price: activeTrade.option_sl,
            color: '#F43F5E',
            lineWidth: 1,
            lineStyle: LineStyle.Dotted,
            axisLabelVisible: true,
            title: `Opt SL ₹${activeTrade.option_sl}`,
          });
        }
        if (activeTrade.option_target != null) {
          candleSeries.createPriceLine({
            price: activeTrade.option_target,
            color: '#10B981',
            lineWidth: 1,
            lineStyle: LineStyle.Dotted,
            axisLabelVisible: true,
            title: `Opt Target ₹${activeTrade.option_target}`,
          });
        }
      }
    } else {
      const candles = dayData.candles;
      const vwapSeries = mainChart.addSeries(LineSeries, {
        color: '#F59E0B',
        lineWidth: 2,
        title: 'VWAP',
      });
      const ema13Series = mainChart.addSeries(LineSeries, {
        color: '#06B6D4',
        lineWidth: 1,
        title: '13 EMA',
      });
      const ema50Series = mainChart.addSeries(LineSeries, {
        color: '#F97316',
        lineWidth: 1,
        title: '50 EMA',
      });
      const ema200Series = mainChart.addSeries(LineSeries, {
        color: '#A855F7',
        lineWidth: 1,
        title: '200 EMA',
      });

      const safeFutCandles = sanitizeTimeItems(
        candles.map((c) => ({
          time: c.time,
          open: c.open,
          high: c.high,
          low: c.low,
          close: c.close,
        }))
      );
      if (safeFutCandles.length > 0) {
        candleSeries.setData(safeFutCandles);
        vwapSeries.setData(sanitizeLinePoints(candles.map((c) => ({ time: c.time, value: c.vwap }))));
        ema13Series.setData(sanitizeLinePoints(candles.map((c) => ({ time: c.time, value: c.ema_13 }))));
        ema50Series.setData(sanitizeLinePoints(candles.map((c) => ({ time: c.time, value: c.ema_50 }))));
        ema200Series.setData(sanitizeLinePoints(candles.map((c) => ({ time: c.time, value: c.ema_200 }))));

        const markers: SeriesMarker<Time>[] = [];
        for (const t of dayData.trades) {
          if (isValidEpoch(t.entry_ts)) {
            markers.push({
              time: t.entry_ts as UTCTimestamp,
              position: t.side === 'CE' ? 'belowBar' : 'aboveBar',
              color: t.side === 'CE' ? '#10B981' : '#F43F5E',
              shape: t.side === 'CE' ? 'arrowUp' : 'arrowDown',
              text: `BUY ${t.side} @ ${t.entry_spot}`,
            });
          }
          if (isValidEpoch(t.exit_ts)) {
            markers.push({
              time: t.exit_ts as UTCTimestamp,
              position: t.side === 'CE' ? 'aboveBar' : 'belowBar',
              color: t.net_pnl >= 0 ? '#10B981' : '#F43F5E',
              shape: 'circle',
              text: `EXIT (${t.exit_reason})`,
            });
          }
        }
        if (show8Patterns && dayData.candlestick_patterns) {
          for (const p of dayData.candlestick_patterns.patterns) {
            if (isValidEpoch(p.time)) {
              markers.push({
                time: p.time as UTCTimestamp,
                position: p.bias === 'BULLISH' ? 'belowBar' : 'aboveBar',
                color: p.bias === 'BULLISH' ? '#2DD4BF' : '#FB7185',
                shape: 'circle',
                text: p.name,
              });
            }
          }
          for (const cs of dayData.candlestick_patterns.confirmed_signals) {
            if (isValidEpoch(cs.time)) {
              markers.push({
                time: cs.time as UTCTimestamp,
                position: cs.side === 'CALL' ? 'belowBar' : 'aboveBar',
                color: cs.side === 'CALL' ? '#22C55E' : '#EF4444',
                shape: cs.side === 'CALL' ? 'arrowUp' : 'arrowDown',
                text: `CONFIRMED ${cs.side} (${cs.pattern})`,
              });
            }
          }
        }
        const safeMarkers = sanitizeMarkers(markers);
        if (safeMarkers.length > 0) {
          createSeriesMarkers(candleSeries, safeMarkers);
        }
      }

      if (mainContainerRef.current && dayData.trades.length > 0) {
        detachBoxes = attachPositionBoxOverlay(
          mainChart,
          candleSeries,
          mainContainerRef.current,
          dayData.trades.map((t) => ({
            entryTs: t.entry_ts,
            exitTs: t.exit_ts,
            entryPrice: t.entry_spot,
            slPrice: t.sl_spot,
            targetPrice: t.target_spot,
            points: Number((t.exit_spot - t.entry_spot).toFixed(2)),
            pnl: t.net_pnl,
            exitReason: t.exit_reason,
          }))
        );
      }

      if (activeTrade) {
        candleSeries.createPriceLine({
          price: activeTrade.entry_spot,
          color: '#38BDF8',
          lineWidth: 1,
          lineStyle: LineStyle.Dashed,
          axisLabelVisible: true,
          title: `Fut Entry ${activeTrade.entry_spot}`,
        });
        candleSeries.createPriceLine({
          price: activeTrade.sl_spot,
          color: '#F43F5E',
          lineWidth: 1,
          lineStyle: LineStyle.Dotted,
          axisLabelVisible: true,
          title: `Fut SL ${activeTrade.sl_spot}`,
        });
        candleSeries.createPriceLine({
          price: activeTrade.target_spot,
          color: '#10B981',
          lineWidth: 1,
          lineStyle: LineStyle.Dotted,
          axisLabelVisible: true,
          title: `Fut Target ${activeTrade.target_spot}`,
        });
      }
    }

    // Stochastic (14, 3, 3) sub-pane from Futures trigger series
    const candles = dayData.candles;
    const stochKSeries = stochChart.addSeries(LineSeries, {
      color: '#10B981',
      lineWidth: 2,
      title: '%K',
    });
    const stochDSeries = stochChart.addSeries(LineSeries, {
      color: '#F59E0B',
      lineWidth: 1,
      title: '%D',
    });
    const safeStochK = sanitizeLinePoints(candles.map((c) => ({ time: c.time, value: c.stoch_k })));
    const safeStochD = sanitizeLinePoints(candles.map((c) => ({ time: c.time, value: c.stoch_d })));
    if (safeStochK.length > 0) stochKSeries.setData(safeStochK);
    if (safeStochD.length > 0) stochDSeries.setData(safeStochD);

    stochKSeries.createPriceLine({
      price: 80,
      color: '#F43F5E',
      lineWidth: 1,
      lineStyle: LineStyle.Dashed,
      axisLabelVisible: true,
      title: '80',
    });
    stochKSeries.createPriceLine({
      price: 20,
      color: '#10B981',
      lineWidth: 1,
      lineStyle: LineStyle.Dashed,
      axisLabelVisible: true,
      title: '20',
    });

    mainChart.timeScale().subscribeVisibleLogicalRangeChange((range) => {
      if (range) stochChart.timeScale().setVisibleLogicalRange(range);
    });
    stochChart.timeScale().subscribeVisibleLogicalRangeChange((range) => {
      if (range) mainChart.timeScale().setVisibleLogicalRange(range);
    });

    mainChart.timeScale().fitContent();
    stochChart.timeScale().fitContent();

    const handleResize = () => {
      if (mainContainerRef.current) {
        mainChart.applyOptions({ width: mainContainerRef.current.clientWidth });
      }
      if (stochContainerRef.current) {
        stochChart.applyOptions({ width: stochContainerRef.current.clientWidth });
      }
    };
    window.addEventListener('resize', handleResize);

    return () => {
      window.removeEventListener('resize', handleResize);
      detachBoxes?.();
      mainChart.remove();
      stochChart.remove();
    };
  }, [dayData, selectedTrade, activeMode, show8Patterns]);

  return (
    <div className="space-y-4">
      {/* Toolbar */}
      <div className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-gray-800 bg-[#111827] p-4">
        <div className="flex flex-wrap items-center gap-3">
          <Calendar className="h-4 w-4 text-amber-400" />
          <label className="text-xs font-medium text-gray-400">Trading Session:</label>
          <select
            value={dayData?.date ?? selectedDate}
            onChange={(e) => onDateChange(e.target.value)}
            className="rounded-lg border border-gray-700 bg-[#0B0F19] px-3 py-1.5 text-xs font-mono text-gray-100 focus:border-emerald-500 focus:outline-none"
          >
            {(availableDates.length ? availableDates : [selectedDate]).map((d) => (
              <option key={d} value={d}>
                {d}
              </option>
            ))}
          </select>
          {dayData && (
            <span className="rounded-md bg-gray-800 px-2.5 py-1 text-xs text-gray-200">
              Gap: {dayData.gap_type} ({dayData.gap_pct >= 0 ? '+' : ''}
              {dayData.gap_pct}%)
            </span>
          )}

          {/* Dual-Chart Toggle Pill */}
          <div className="flex rounded-lg border border-gray-700 bg-[#0B0F19] p-0.5 text-xs">
            <button
              onClick={() => setChartMode('OPTION')}
              disabled={!hasOptionChart}
              className={`rounded-md px-3 py-1 font-semibold transition ${
                activeMode === 'OPTION'
                  ? 'bg-emerald-500 text-gray-950'
                  : 'text-gray-400 hover:text-gray-200 disabled:opacity-40'
              }`}
            >
              Option Strike Chart ({dayData?.option_strike_label || 'N/A'})
            </button>
            <button
              onClick={() => setChartMode('FUTURES')}
              className={`rounded-md px-3 py-1 font-semibold transition ${
                activeMode === 'FUTURES'
                  ? 'bg-amber-500 text-gray-950'
                  : 'text-gray-400 hover:text-gray-200'
              }`}
            >
              Nifty Futures Chart
            </button>
          </div>

          <button
            onClick={() => setShow8Patterns((p) => !p)}
            className={`rounded-lg border px-3 py-1.5 text-xs font-semibold transition ${
              show8Patterns
                ? 'border-cyan-500/50 bg-cyan-500/15 text-cyan-300'
                : 'border-gray-700 bg-[#0B0F19] text-gray-400 hover:text-gray-200'
            }`}
          >
            8-Pattern Reversals: {show8Patterns ? 'ON' : 'OFF'}
          </button>
        </div>

        <div className="flex flex-wrap items-center gap-4 text-xs">
          <span className="flex items-center gap-1.5">
            <span className="h-2 w-4 rounded bg-amber-400" /> {activeMode === 'OPTION' ? 'Opt VWAP' : 'VWAP'}
          </span>
          <span className="flex items-center gap-1.5">
            <span className="h-2 w-4 rounded bg-cyan-400" /> {activeMode === 'OPTION' ? '5 EMA' : '13 EMA'}
          </span>
          <span className="flex items-center gap-1.5">
            <span className="h-2 w-4 rounded bg-orange-400" /> {activeMode === 'OPTION' ? '13 EMA' : '50 EMA'}
          </span>
          {activeMode === 'FUTURES' && (
            <span className="flex items-center gap-1.5">
              <span className="h-2 w-4 rounded bg-purple-400" /> 200 EMA
            </span>
          )}
        </div>
      </div>

      {/* Main Chart */}
      <div className="rounded-xl border border-gray-800 bg-[#111827] p-4">
        <div className="mb-2 flex items-center justify-between text-xs text-gray-400">
          <span className="inline-flex items-center gap-1.5 font-semibold text-gray-200">
            <Crosshair className="h-4 w-4 text-emerald-400" />
            {activeMode === 'OPTION'
              ? `5-Minute Option Strike Chart (${dayData?.option_symbol || dayData?.option_strike_label}) • ${dayData?.option_data_source || ''}`
              : `5-Minute IST Candlesticks & Signals (${underlying})`}
          </span>
          {loading && <span className="text-amber-400">Loading candles...</span>}
        </div>
        <div ref={mainContainerRef} className="w-full" />

        <div className="mt-4 border-t border-gray-800 pt-3">
          <div className="mb-1 flex items-center justify-between text-xs text-gray-400">
            <span className="font-semibold text-gray-200">Futures Stochastic Oscillator (14, 3, 3)</span>
            <span>Overbought: 80 • Oversold: 20</span>
          </div>
          <div ref={stochContainerRef} className="w-full" />
        </div>
      </div>

      {/* Day Trades Summary */}
      {dayData && dayData.trades.length > 0 && (
        <div className="rounded-xl border border-gray-800 bg-[#111827] p-4">
          <div className="mb-2 flex items-center gap-2 text-xs font-semibold text-gray-200">
            <Info className="h-4 w-4 text-cyan-400" />
            Trades Executed on {dayData.date}
          </div>
          <div className="grid grid-cols-1 gap-3 md:grid-cols-2">
            {dayData.trades.map((t) => (
              <div
                key={t.id}
                className="flex items-center justify-between rounded-lg border border-gray-800 bg-[#0B0F19] px-3 py-2.5 text-xs"
              >
                <div>
                  <span
                    className={`mr-2 rounded px-1.5 py-0.5 font-bold ${
                      t.side === 'CE' ? 'bg-emerald-500/20 text-emerald-400' : 'bg-rose-500/20 text-rose-400'
                    }`}
                  >
                    {t.option_strike_label || `BUY ${t.side}`}
                  </span>
                  <span className="text-gray-200">{t.trigger_setup}</span>
                  {t.sl_method && (
                    <span className="ml-2 rounded bg-amber-500/15 px-1.5 py-0.5 text-[10px] font-medium text-amber-400">
                      {t.sl_method}
                      {t.sl_points != null && t.target_points != null
                        ? ` (-${t.sl_points} / +${t.target_points} pts)`
                        : ''}
                    </span>
                  )}
                  <div className="mt-1 font-mono text-[11px] text-gray-400">
                    {t.option_entry != null
                      ? `Opt: ₹${t.option_entry} → ₹${t.option_exit} (SL ₹${t.option_sl}, Tgt ₹${t.option_target})`
                      : `${t.entry_time} (${t.entry_spot}) → ${t.exit_time} (${t.exit_spot})`}{' '}
                    • {t.exit_reason}
                  </div>
                </div>
                <div
                  className={`font-mono text-sm font-bold ${
                    t.net_pnl >= 0 ? 'text-emerald-400' : 'text-rose-400'
                  }`}
                >
                  {t.net_pnl >= 0 ? '+' : '-'}₹{Math.abs(t.net_pnl).toFixed(2)}
                </div>
              </div>
            ))}
          </div>
        </div>
      )}
    </div>
  );
};
