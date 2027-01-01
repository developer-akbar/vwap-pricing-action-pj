import type { IChartApi, ISeriesApi, SeriesType, UTCTimestamp } from 'lightweight-charts';

export interface PositionBoxSpec {
  entryTs: number;
  exitTs: number;
  entryPrice: number;
  slPrice: number;
  targetPrice: number;
  points?: number;
  pnl?: number;
  exitReason?: string;
}

/**
 * Attach a synchronized <canvas> overlay onto a lightweight-charts container
 * to render TradingView-style green Profit & red Stop-Loss boxes with labels.
 */
export function attachPositionBoxOverlay(
  chart: IChartApi,
  series: ISeriesApi<SeriesType>,
  container: HTMLElement,
  boxes: PositionBoxSpec[]
): () => void {
  if (boxes.length === 0) return () => {};

  const prevPos = container.style.position;
  if (!prevPos || prevPos === 'static') {
    container.style.position = 'relative';
  }

  const canvas = document.createElement('canvas');
  canvas.style.position = 'absolute';
  canvas.style.inset = '0';
  canvas.style.width = '100%';
  canvas.style.height = '100%';
  canvas.style.pointerEvents = 'none';
  canvas.style.zIndex = '10';
  container.appendChild(canvas);

  const draw = () => {
    const dpr = window.devicePixelRatio || 1;
    const w = container.clientWidth;
    const h = container.clientHeight;
    if (w <= 0 || h <= 0) return;

    if (canvas.width !== Math.floor(w * dpr) || canvas.height !== Math.floor(h * dpr)) {
      canvas.width = Math.floor(w * dpr);
      canvas.height = Math.floor(h * dpr);
    }

    const ctx = canvas.getContext('2d');
    if (!ctx) return;
    ctx.save();
    ctx.scale(dpr, dpr);
    ctx.clearRect(0, 0, w, h);

    const ts = chart.timeScale();

    for (const b of boxes) {
      if (
        !Number.isFinite(b.entryTs) ||
        !Number.isFinite(b.exitTs) ||
        !Number.isFinite(b.entryPrice) ||
        !Number.isFinite(b.slPrice) ||
        !Number.isFinite(b.targetPrice)
      ) {
        continue;
      }

      const x1Raw = ts.timeToCoordinate(b.entryTs as UTCTimestamp);
      const x2Raw = ts.timeToCoordinate(b.exitTs as UTCTimestamp);
      if (x1Raw === null && x2Raw === null) continue;

      const x1 = x1Raw !== null ? Number(x1Raw) : Math.max(0, Number(x2Raw) - 24);
      const x2 = x2Raw !== null ? Number(x2Raw) : Math.min(w - 60, x1 + 40);
      const left = Math.min(x1, x2);
      const boxW = Math.max(18, Math.abs(x2 - x1));

      const yEntry = series.priceToCoordinate(b.entryPrice);
      const yTp = series.priceToCoordinate(b.targetPrice);
      const ySl = series.priceToCoordinate(b.slPrice);
      if (yEntry === null || yTp === null || ySl === null) continue;

      const yE = Number(yEntry);
      const yT = Number(yTp);
      const yS = Number(ySl);

      // Profit Zone (Entry -> Target)
      const profTop = Math.min(yE, yT);
      const profH = Math.max(2, Math.abs(yE - yT));
      ctx.fillStyle = 'rgba(16, 185, 129, 0.16)';
      ctx.fillRect(left, profTop, boxW, profH);
      ctx.strokeStyle = 'rgba(16, 185, 129, 0.65)';
      ctx.lineWidth = 1;
      ctx.strokeRect(left, profTop, boxW, profH);

      // Stop-Loss Zone (SL -> Entry)
      const slTop = Math.min(yE, yS);
      const slH = Math.max(2, Math.abs(yS - yE));
      ctx.fillStyle = 'rgba(244, 63, 94, 0.16)';
      ctx.fillRect(left, slTop, boxW, slH);
      ctx.strokeStyle = 'rgba(244, 63, 94, 0.65)';
      ctx.lineWidth = 1;
      ctx.strokeRect(left, slTop, boxW, slH);

      // Entry dashed divider
      ctx.beginPath();
      ctx.setLineDash([4, 3]);
      ctx.strokeStyle = 'rgba(56, 189, 248, 0.85)';
      ctx.moveTo(left, yE);
      ctx.lineTo(left + boxW, yE);
      ctx.stroke();
      ctx.setLineDash([]);

      // Price tags & floating outcome badge
      ctx.font = 'bold 10px ui-monospace, SFMono-Regular, Menlo, monospace';
      const drawTag = (text: string, x: number, y: number, bg: string) => {
        const padX = 5;
        const tw = ctx.measureText(text).width + padX * 2;
        const th = 15;
        const clampedX = Math.min(Math.max(4, x), Math.max(4, w - tw - 68));
        const clampedY = Math.min(Math.max(4, y - th / 2), h - th - 4);
        ctx.fillStyle = bg;
        ctx.fillRect(clampedX, clampedY, tw, th);
        ctx.fillStyle = '#F9FAFB';
        ctx.fillText(text, clampedX + padX, clampedY + 11);
      };

      drawTag(`TARGET ${b.targetPrice}`, left + 4, yT, 'rgba(5, 150, 105, 0.90)');
      drawTag(`ENTRY ${b.entryPrice}`, left + 4, yE, 'rgba(2, 132, 199, 0.90)');
      drawTag(`SL ${b.slPrice}`, left + 4, yS, 'rgba(225, 29, 72, 0.90)');

      if (b.exitReason || b.points !== undefined) {
        const pts = b.points ?? 0;
        const sign = pts >= 0 ? '+' : '';
        const pnlStr = b.pnl !== undefined ? ` | ${b.pnl >= 0 ? '+' : '-'}₹${Math.abs(Math.round(b.pnl)).toLocaleString('en-IN')}` : '';
        const badge = `${b.exitReason ?? 'EXIT'} ${sign}${pts} pts${pnlStr}`;
        const badgeBg = pts > 0 ? 'rgba(16, 185, 129, 0.92)' : pts === 0 ? 'rgba(107, 114, 128, 0.92)' : 'rgba(244, 63, 94, 0.92)';
        drawTag(badge, left + boxW + 6, yT - 10, badgeBg);
      }
    }

    ctx.restore();
  };

  const rafDraw = () => requestAnimationFrame(draw);
  const ts = chart.timeScale();
  ts.subscribeVisibleTimeRangeChange(rafDraw);
  ts.subscribeVisibleLogicalRangeChange(rafDraw);

  const ro = new ResizeObserver(rafDraw);
  ro.observe(container);
  rafDraw();

  return () => {
    ts.unsubscribeVisibleTimeRangeChange(rafDraw);
    ts.unsubscribeVisibleLogicalRangeChange(rafDraw);
    ro.disconnect();
    if (canvas.parentNode === container) {
      container.removeChild(canvas);
    }
  };
}
