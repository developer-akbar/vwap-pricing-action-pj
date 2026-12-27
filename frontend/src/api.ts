import type {
  BacktestParams,
  BacktestResponse,
  DayCandlesResponse,
  ExpiredBacktestResponse,
  ExpiredContractItem,
  ExpiredQuota,
  FyersStatus,
  ScanTradingDaysResponse,
  ScannedTradingDay,
  LiveHeaderResponse,
  ScannerStatus,
  TradeMode,
} from './types';

const API_BASE = '/api';

async function request<T>(path: string, options?: RequestInit): Promise<T> {
  const res = await fetch(`${API_BASE}${path}`, {
    headers: { 'Content-Type': 'application/json' },
    ...options,
  });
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

  runExpiredBatchBacktest: (payload: {
    underlying: string;
    resolution: string;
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
};
