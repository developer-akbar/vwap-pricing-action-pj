import type {
  BacktestParams,
  BacktestResponse,
  Class7PrepareStatus,
  Class7RunResponse,
  Class7ScanResponse,
  DayCandlesResponse,
  DbImportResult,
  DbStats,
  ExpiredBacktestResponse,
  ExpiredContractItem,
  ExpiredQuota,
  Fib916PrepareStatus,
  FyersStatus,
  ScanTradingDaysResponse,
  ScannedTradingDay,
  LiveHeaderResponse,
  ScannerStatus,
  TradeMode,
} from './types';

const envApiBase = (import.meta as unknown as { env?: Record<string, string> }).env?.VITE_API_BASE_URL;
const API_BASE = envApiBase ? `${envApiBase.replace(/\/$/, '')}/api` : '/api';

export const APP_PIN_STORAGE_KEY = 'ak_algo_pin';

function getAuthHeaders(extra?: HeadersInit): Record<string, string> {
  const headers: Record<string, string> = {};
  if (extra && !(extra instanceof Headers) && !Array.isArray(extra)) {
    Object.assign(headers, extra);
  }
  const pin = typeof window !== 'undefined' ? window.localStorage.getItem(APP_PIN_STORAGE_KEY) : null;
  if (pin) {
    headers['X-App-Pin'] = pin;
  }
  return headers;
}

async function request<T>(path: string, options?: RequestInit): Promise<T> {
  const res = await fetch(`${API_BASE}${path}`, {
    ...options,
    headers: getAuthHeaders({ 'Content-Type': 'application/json', ...(options?.headers as Record<string, string> | undefined) }),
  });
  if (res.status === 401 && typeof window !== 'undefined') {
    window.dispatchEvent(new CustomEvent('ak-algo-unauthorized'));
  }
  if (!res.ok) {
    const err = await res.json().catch(() => ({ detail: res.statusText }));
    throw new Error(err.detail || `Request failed: ${res.status}`);
  }
  return res.json() as Promise<T>;
}

export const api = {
  getLatestBacktest: () => request<BacktestResponse>('/backtest/latest'),

  runBacktest: (params: BacktestParams) =>
    request<{ status: string; job_id: string }>('/backtest/run', {
      method: 'POST',
      body: JSON.stringify(params),
    }),

  getBacktestProgress: () =>
    request<{
      status: 'idle' | 'running' | 'completed' | 'error';
      percent: number;
      message: string;
      job_id: string | null;
      run_id: number | null;
    }>('/backtest/progress'),

  getDayCandles: (date: string, underlying: string) =>
    request<DayCandlesResponse>(
      `/backtest/day-candles?date=${encodeURIComponent(date)}&underlying=${encodeURIComponent(underlying)}`
    ),

  getFyersStatus: () => request<FyersStatus>('/fyers/status'),

  saveFyersCredentials: (app_id: string, secret_key: string, redirect_uri: string) =>
    request<{ saved: boolean }>('/fyers/credentials', {
      method: 'POST',
      body: JSON.stringify({ app_id, secret_key, redirect_uri }),
    }),

  generateFyersLoginUrl: (app_id: string, secret_key: string, redirect_uri: string) =>
    request<{ login_url: string }>('/fyers/login-url', {
      method: 'POST',
      body: JSON.stringify({ app_id, secret_key, redirect_uri }),
    }),

  exchangeFyersToken: (auth_code: string) =>
    request<{ connected: boolean; profile_name?: string }>('/fyers/exchange-token', {
      method: 'POST',
      body: JSON.stringify({ auth_code }),
    }),

  testFyersConnection: () =>
    request<{ connected: boolean; profile_name?: string; message: string }>('/fyers/test'),

  getLiveHeader: () => request<LiveHeaderResponse>('/market/live-header'),

  getDbStats: () => request<DbStats>('/admin/db/stats'),

  importSqliteDb: async (file: File): Promise<DbImportResult> => {
    const form = new FormData();
    if (typeof CompressionStream !== 'undefined' && !file.name.endsWith('.gz')) {
      const compressedStream = file.stream().pipeThrough(new CompressionStream('gzip'));
      const compressedBlob = await new Response(compressedStream).blob();
      form.append('file', compressedBlob, `${file.name}.gz`);
    } else {
      form.append('file', file);
    }
    const res = await fetch(`${API_BASE}/admin/db/import-sqlite`, {
      method: 'POST',
      headers: getAuthHeaders(),
      body: form,
    });
    if (res.status === 401 && typeof window !== 'undefined') {
      window.dispatchEvent(new CustomEvent('ak-algo-unauthorized'));
    }
    if (!res.ok) {
      const err = await res.json().catch(() => ({ detail: res.statusText }));
      throw new Error(err.detail || `Upload failed: ${res.status}`);
    }
    return res.json() as Promise<DbImportResult>;
  },

  getScannerStatus: (underlying: string, maxTradesPerDay = 2, stopAfterFirstWin = true) =>
    request<ScannerStatus>(
      `/scanner/status?underlying=${encodeURIComponent(underlying)}&max_trades_per_day=${maxTradesPerDay}&stop_after_first_win=${stopAfterFirstWin}`
    ),

  tickScanner: (underlying: string, maxTradesPerDay = 2, stopAfterFirstWin = true) =>
    request<ScannerStatus>(
      `/scanner/tick?underlying=${encodeURIComponent(underlying)}&max_trades_per_day=${maxTradesPerDay}&stop_after_first_win=${stopAfterFirstWin}`,
      {
        method: 'POST',
      }
    ),

  setScannerMode: (mode: TradeMode, underlying: string) =>
    request<{ mode: TradeMode; underlying: string }>('/scanner/mode', {
      method: 'POST',
      body: JSON.stringify({ mode, underlying }),
    }),

  squareOffAll: (underlying: string) =>
    request<{ squared_off_count: number }>(
      `/scanner/square-off?underlying=${encodeURIComponent(underlying)}`,
      { method: 'POST' }
    ),

  exportCsvUrl: `${API_BASE}/backtest/export/csv`,
  exportXlsxUrl: `${API_BASE}/backtest/export/xlsx`,

  getExpiredQuota: () => request<ExpiredQuota>('/expired-bt/quota'),

  getExpiredExpiries: (symbol: string, rangeFrom: string, rangeTo: string) =>
    request<{ symbol: string; expiry_dates: string[] }>(
      `/expired-bt/expiries?symbol=${encodeURIComponent(symbol)}&range_from=${encodeURIComponent(rangeFrom)}&range_to=${encodeURIComponent(rangeTo)}`
    ),

  getExpiredContracts: (symbol: string, expiryDate: string, optionType: string) =>
    request<{ symbol: string; expiry_date: string; contracts: ExpiredContractItem[] }>(
      `/expired-bt/contracts?symbol=${encodeURIComponent(symbol)}&expiry_date=${encodeURIComponent(expiryDate)}&option_type=${encodeURIComponent(optionType)}`
    ),

  runExpiredBacktest: (payload: {
    underlying: string;
    resolution: string;
    contracts: Array<{
      symbol: string;
      expiry_date: string;
      range_from: string;
      range_to: string;
      strike: number | null;
      option_type: string;
    }>;
    params: Record<string, unknown>;
  }) =>
    request<ExpiredBacktestResponse>('/expired-bt/run', {
      method: 'POST',
      body: JSON.stringify(payload),
    }),

  scanExpiredTradingDays: (payload: {
    underlying: string;
    range_from: string;
    range_to: string;
    resolution: string;
    direction_mode?: string;
    strike_offset?: number;
  }) =>
    request<ScanTradingDaysResponse>('/expired-bt/scan-days', {
      method: 'POST',
      body: JSON.stringify(payload),
    }),

  getBackendHealth: () =>
    request<{ status: string; timestamp: string; git_commit?: string; fib916_schema_version?: string }>('/health'),

  runExpiredBatchBacktest: (payload: {
    underlying: string;
    resolution: string;
    strategy_id?: string;
    side_mode: string;
    plan_mode?: 'PRIME' | 'STANDARD';
    skip_neutral_days?: boolean;
    max_uncached_calls: number | null;
    days: ScannedTradingDay[];
    params: Record<string, unknown>;
  }) =>
    request<ExpiredBacktestResponse>('/expired-bt/run-batch', {
      method: 'POST',
      body: JSON.stringify(payload),
    }),

  getFib916ChartCandles: (payload: {
    underlying: string;
    date: string;
    expiry_date: string;
    strike: number;
    option_type: string;
  }) =>
    request<{ candles: import('./types').ExpiredCandlePoint[] }>('/expired-bt/fib916-chart', {
      method: 'POST',
      body: JSON.stringify(payload),
    }),

  startFib916Prepare: (payload: { underlying: string; days: ScannedTradingDay[] }) =>
    request<Fib916PrepareStatus>('/expired-bt/prepare-data/start', {
      method: 'POST',
      body: JSON.stringify(payload),
    }),

  getFib916PrepareStatus: () => request<Fib916PrepareStatus>('/expired-bt/prepare-data/status'),
  pauseFib916Prepare: () => request<Fib916PrepareStatus>('/expired-bt/prepare-data/pause', { method: 'POST' }),
  resumeFib916Prepare: () => request<Fib916PrepareStatus>('/expired-bt/prepare-data/resume', { method: 'POST' }),
  cancelFib916Prepare: () => request<Fib916PrepareStatus>('/expired-bt/prepare-data/cancel', { method: 'POST' }),
  retryFib916PrepareFailed: () => request<Fib916PrepareStatus>('/expired-bt/prepare-data/retry-failed', { method: 'POST' }),

  scanClass7Days: (payload: {
    range_from: string;
    range_to: string;
    selection_mode: 'ATM' | 'PREMIUM' | 'FIXED_ITM';
    premium_threshold: number;
    itm_offset?: number;
  }) =>
    request<Class7ScanResponse>('/class7/scan-days', {
      method: 'POST',
      body: JSON.stringify(payload),
    }),

  runClass7Backtest: (payload: Record<string, unknown>) =>
    request<Class7RunResponse>('/class7/run', {
      method: 'POST',
      body: JSON.stringify(payload),
    }),

  getClass7Chart: (payload: {
    date: string;
    expiry_date: string;
    strike: number;
    option_type: string;
  }) =>
    request<{
      symbol: string;
      candles: Array<{ time: number; open: number; high: number; low: number; close: number; volume: number }>;
    }>('/class7/chart', {
      method: 'POST',
      body: JSON.stringify(payload),
    }),

  startClass7Prepare: (payload: {
    days: unknown[];
    selection_mode: 'ATM' | 'PREMIUM' | 'FIXED_ITM';
    premium_threshold: number;
    itm_offset?: number;
  }) =>
    request<Class7PrepareStatus>('/class7/prepare-data/start', {
      method: 'POST',
      body: JSON.stringify(payload),
    }),

  getClass7PrepareStatus: () => request<Class7PrepareStatus>('/class7/prepare-data/status'),
  retryClass7PrepareFailed: () => request<Class7PrepareStatus>('/class7/prepare-data/retry-failed', { method: 'POST' }),
};
