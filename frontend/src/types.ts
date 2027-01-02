export type UnderlyingSymbol = string;

export type TradeMode = 'PAPER' | 'LIVE';

export interface BacktestSummary {
  initial_capital: number;
  final_capital: number;
  net_pnl: number;
  net_pnl_pct: number;
  win_rate: number;
  profit_factor: number;
  max_drawdown: number;
  max_drawdown_pct: number;
  total_trades: number;
  winning_trades: number;
  losing_trades: number;
  avg_daily_pnl: number;
  trading_days: number;
}

export interface EquityPoint {
  date: string;
  equity: number;
  daily_pnl: number;
  drawdown: number;
}

export interface MonthlyPnlPoint {
  month: string;
  pnl: number;
}

export interface BacktestTrade {
  id: number;
  date: string;
  side: 'CE' | 'PE';
  option_symbol?: string;
  atm_strike?: number;
  option_strike_label?: string;
  option_data_source?: string;
  trigger_setup: string;
  gap_pct: number;
  gap_type: string;
  entry_time: string;
  entry_ts: number;
  entry_spot: number;
  sl_spot: number;
  trailing_sl_spot: number;
  target_spot: number;
  option_entry?: number;
  option_sl?: number;
  option_target?: number;
  option_exit?: number;
  sl_method?: string;
  sl_points?: number;
  target_points?: number;
  exit_time: string;
  exit_ts: number;
  exit_spot: number;
  exit_reason: string;
  lot_size: number;
  gross_pnl: number;
  costs: number;
  net_pnl: number;
}

export interface BacktestResponse {
  id?: number;
  run_id?: number;
  created_at?: string;
  underlying: string;
  data_source: string;
  params: BacktestParams;
  summary: BacktestSummary;
  equity_curve: EquityPoint[];
  monthly_pnl: MonthlyPnlPoint[];
  trades: BacktestTrade[];
}

export interface BacktestParams {
  underlying: string;
  capital: number;
  max_trades_per_day: number;
  max_daily_loss_pct: number;
  risk_per_trade_pct: number;
  risk_reward_ratio: number;
  lot_size: number;
  atm_delta: number;
  round_trip_cost: number;
  strategy_id?: 'AG_VWAP_PA' | 'CANDLE_8_V2' | 'OPTION_VWAP_V4' | 'OPTION_VWAP_V5';
  start_date?: string | null;
  end_date?: string | null;
}

export interface CandlePoint {
  time: number;
  time_str: string;
  open: number;
  high: number;
  low: number;
  close: number;
  volume: number;
  vwap: number;
  ema_13: number;
  ema_50: number;
  ema_200: number;
  stoch_k: number;
  stoch_d: number;
  pa_pattern: string;
  signal_ce: boolean;
  signal_pe: boolean;
  gap_pct: number;
  gap_type: string;
}

export interface OptionCandlePoint {
  time: number;
  time_str: string;
  open: number;
  high: number;
  low: number;
  close: number;
  volume: number;
  vwap: number;
  ema_5: number;
  ema_13: number;
}

export interface PatternMarker {
  time: number;
  date: string;
  time_str: string;
  bias: 'BULLISH' | 'BEARISH';
  name: string;
  price: number;
}

export interface ConfirmedPatternSignal {
  time: number;
  date: string;
  time_str: string;
  side: 'CALL' | 'PUT';
  pattern: string;
  entry: number;
  sl: number;
  target: number;
}

export interface DayCandlesResponse {
  date: string;
  underlying: string;
  gap_pct: number;
  gap_type: string;
  candles: CandlePoint[];
  trades: BacktestTrade[];
  option_symbol?: string | null;
  option_strike_label?: string | null;
  option_data_source?: string | null;
  option_candles?: OptionCandlePoint[];
  candlestick_patterns?: {
    patterns: PatternMarker[];
    confirmed_signals: ConfirmedPatternSignal[];
  };
}

export interface FyersStatus {
  has_credentials: boolean;
  has_token: boolean;
  app_id: string;
  redirect_uri: string;
  profile_name: string | null;
  token_updated_at: string | null;
  active_nifty_futures?: string;
}

export interface LiveTrade {
  id: number;
  created_at: string;
  mode: TradeMode;
  underlying: string;
  option_symbol: string;
  side: 'CE' | 'PE';
  trigger_setup: string;
  entry_time: string;
  entry_spot: number;
  entry_option_price: number;
  sl_spot: number;
  target_spot: number;
  trailing_sl_spot: number;
  exit_time: string | null;
  exit_spot: number | null;
  exit_option_price: number | null;
  exit_reason: string | null;
  qty: number;
  net_pnl: number;
  status: 'OPEN' | 'CLOSED';
  order_id: string | null;
}

export interface DbStats {
  db_mode: 'TURSO_CLOUD' | 'LOCAL_SQLITE' | string;
  cached_option_days: number;
  scanned_spot_days: number;
  cached_expiries: number;
}

export interface DbImportResult {
  db_mode: string;
  imported_option_days: number;
  imported_spot_days: number;
  imported_expiries: number;
  stats: DbStats;
}

export interface LiveHeaderQuoteItem {
  symbol: string;
  label: string;
  ltp: number;
  change: number;
  change_pct: number;
}

export interface LiveHeaderResponse {
  items: LiveHeaderQuoteItem[];
  is_market_hours: boolean;
  data_source: string;
  updated_at: string;
}

export interface V5CopilotState {
  session_date: string;
  data_source: string;
  morning_bias: 'CALL' | 'PUT' | 'NEUTRAL' | 'WAITING' | string;
  bias_badge: string;
  breakout_time: string | null;
  futures_ltp: number;
  futures_vwap: number;
  futures_vwap_side: 'ABOVE' | 'BELOW' | string;
  morning_spot_open: number;
  atm_strike: number;
  option_side: 'CE' | 'PE' | string;
  opt_fyers_symbol: string;
  opt_tv_symbol: string;
  opt_ltp: number;
  opt_vwap: number;
  opt_atr: number;
  opt_rsi: number;
  setup_type: string;
  checks: {
    futures_vwap_side: boolean;
    option_vwap_cut: boolean;
    body_min_40: boolean;
    close_top_40: boolean;
    atr_rsi_guard: boolean;
    in_v5_window: boolean;
  };
  v5_signal_active: boolean;
  entry_price: number;
  sl_price: number;
  risk_pts: number;
  be_level: number;
  target_price: number;
  lot_size: number;
  risk_inr: number;
  reward_inr: number;
  trades_today: number;
  max_trades_per_day: number;
  stop_after_first_win: boolean;
  won_today: boolean;
  done_for_today: boolean;
}

export interface ScannerStatus {
  timestamp: string;
  underlying: string;
  mode: TradeMode;
  spot: number;
  prev_spot: number;
  volume: number;
  eff_volume: number;
  vwap_source: string;
  is_market_hours: boolean;
  vwap: number;
  vwap_relation: 'ABOVE' | 'BELOW';
  vwap_distance_pct: number;
  ema_13: number;
  ema_50: number;
  ema_200: number;
  stoch_k: number;
  stoch_d: number;
  stoch_cross: 'BULLISH' | 'BEARISH';
  pa_pattern: string;
  signal_ce: boolean;
  signal_pe: boolean;
  action_taken: string;
  daily_trade_count: number;
  max_trades_per_day: number;
  stop_after_first_win?: boolean;
  daily_pnl: number;
  daily_loss_limit: number;
  open_positions: LiveTrade[];
  recent_trades: LiveTrade[];
  v5_copilot?: V5CopilotState;
}

export interface ExpiredQuota {
  date: string;
  used: number;
  limit: number;
  remaining: number;
  warning: boolean;
}

export interface ExpiredContractItem {
  symbol: string;
  option_type: 'CE' | 'PE' | string;
  strike: number | null;
}

export interface ExpiredCandlePoint {
  time: number;
  timestamp: string;
  date: string;
  time_str: string;
  open: number;
  high: number;
  low: number;
  close: number;
  volume: number;
  oi: number | null;
  iv: number | null;
  delta: number | null;
  gamma: number | null;
  theta: number | null;
  vega: number | null;
  opt_vwap: number;
  opt_ema: number;
  opt_atr: number;
  opt_rsi: number;
  signal_buy: boolean;
  marker_type: string | null;
  marker_price: number | null;
}

export interface ExpiredTradeRow {
  expiry_date: string;
  option_symbol: string;
  ce_symbol?: string | null;
  pe_symbol?: string | null;
  strike: number | null;
  option_type: string;
  date: string;
  setup: string;
  sim_mode?: string;
  bias_source?: string;
  entry_time: string;
  trigger_time?: string;
  entry_ts: number;
  entry_price: number;
  target_miss_min?: number | null;
  target_miss_max?: number | null;
  original_sl?: number;
  sl_price: number;
  target_price: number;
  exit_time: string;
  exit_ts: number;
  exit_price: number;
  exit_reason: string;
  points: number;
  gross_points?: number;
  gross_pnl?: number;
  costs_rs?: number;
  net_points?: number;
  net_pnl?: number;
  lot_size: number;
  pnl: number;
}

export interface ExpiredContractResult {
  symbol: string;
  ce_symbol?: string | null;
  pe_symbol?: string | null;
  date?: string;
  expiry_date: string;
  strike: number | null;
  option_type: string;
  from_cache: boolean;
  candle_count: number;
  trade_count: number;
  gross_pnl?: number;
  costs_rs?: number;
  net_pnl?: number;
  candles: ExpiredCandlePoint[];
  trades: ExpiredTradeRow[];
}

export interface SetupBreakdownItem {
  setup: string;
  trades: number;
  wins: number;
  losses: number;
  win_rate: number;
  net_points: number;
  net_pnl: number;
}

export interface ExpiredBacktestResponse {
  summary: {
    total_trades: number;
    winning_trades: number;
    losing_trades: number;
    win_rate: number;
    gross_points?: number;
    gross_pnl?: number;
    total_costs?: number;
    net_points: number;
    net_pnl: number;
    max_drawdown: number;
    profit_factor: number;
    contracts_tested: number;
    cache_hits: number;
    api_calls: number;
    skipped_due_to_batch_limit?: number;
    no_data_count?: number;
    ambiguous_count?: number;
    incomplete_count?: number;
  };
  applied_settings?: Record<string, unknown>;
  skip_summary?: Record<string, number>;
  day_statuses?: Array<{
    date: string;
    expiry_date?: string;
    status: string;
    reason: string;
    ce_symbol?: string | null;
    pe_symbol?: string | null;
    bias_source?: string;
    sim_mode?: string;
  }>;
  quota_reconciliation?: Record<string, number>;
  setup_breakdown?: SetupBreakdownItem[];
  quota: ExpiredQuota;
  contracts: ExpiredContractResult[];
  trades: ExpiredTradeRow[];
}

export interface ScannedTradingDay {
  date: string;
  expiry_date: string;
  is_active?: boolean;
  spot_open: number;
  breakout_time?: string | null;
  breakout_spot?: number;
  atm_strike: number;
  ce_strike?: number;
  pe_strike?: number;
  spot_bias: 'CALL' | 'PUT' | 'NEUTRAL';
  bias_source?: string;
  ce_symbol: string | null;
  pe_symbol: string | null;
  ce_cached: boolean;
  pe_cached: boolean;
}

export interface ScanTradingDaysResponse {
  underlying: string;
  resolution: string;
  days: ScannedTradingDay[];
  quota: ExpiredQuota;
}

export interface Fib916PrepareStatus {
  job_id: string | null;
  status: 'IDLE' | 'RUNNING' | 'PAUSED' | 'COMPLETED' | 'CANCELLED' | 'FAILED';
  underlying: string;
  total_sessions: number;
  total_contracts: number;
  completed_contracts: number;
  progress_pct: number;
  current_date: string | null;
  api_calls: number;
  cache_hits: number;
  retries: number;
  failed_contracts: Array<{
    date: string;
    expiry_date: string;
    strike: number;
    side: string;
    reason: string;
    symbol?: string | null;
  }>;
  elapsed_sec: number;
  eta_sec: number | null;
  error: string | null;
  updated_cache_keys?: string[];
}

export interface Class7ScannedDay {
  date: string;
  expiry_date: string;
  spot_open: number;
  atm_strike: number;
  ce_strike: number | null;
  ce_symbol: string | null;
  ce_premium_0915: number | null;
  ce_cached: boolean;
  ce_status: string;
  pe_strike: number | null;
  pe_symbol: string | null;
  pe_premium_0915: number | null;
  pe_cached: boolean;
  pe_status: string;
}

export interface Class7ScanResponse {
  underlying: string;
  selection_mode: string;
  premium_threshold: number;
  available_thresholds: Record<string, number>;
  days: Class7ScannedDay[];
}

export interface Class7Trade {
  date: string;
  expiry_date: string;
  strike: number | null;
  ce_strike: number | null;
  pe_strike: number | null;
  option_type: 'CE' | 'PE' | string;
  option_symbol: string | null;
  ce_symbol: string | null;
  pe_symbol: string | null;
  first_open: number;
  first_high: number;
  first_low: number;
  first_close: number;
  range: number;
  fib_base: number;
  fib_width: number;
  trigger_price: number;
  entry_time: string;
  entry_ts: number;
  entry_price: number;
  sl_price: number;
  t1_price: number;
  t2_price: number;
  t3_price: number;
  target_price: number;
  exit_time: string;
  exit_ts: number;
  exit_price: number;
  exit_reason: string;
  target_missed_pts: number | null;
  lot_size: number;
  investment: number;
  gross_pnl: number;
  costs_rs: number;
  net_pnl: number;
}

export interface Class7Summary {
  trades: number;
  wins: number;
  losses: number;
  win_rate: number;
  gross_pnl: number;
  total_costs: number;
  net_pnl: number;
  max_drawdown: number;
  profit_factor: number;
  expectancy: number;
  avg_win: number;
  avg_loss: number;
  max_consecutive_losses: number;
  min_investment: number;
  avg_investment: number;
  median_investment: number;
  max_investment: number;
  p90_investment: number;
  trades_gt_15000: number;
  trades_gt_20000: number;
}

export interface Class7RunResponse {
  summary: Class7Summary;
  monthly: Array<Class7Summary & { month: string }>;
  target_comparison: Array<Class7Summary & { label: string; target_mult: number }>;
  skip_summary: Record<string, number>;
  day_statuses: Array<{ date: string; expiry_date: string; status: string; reason: string }>;
  trades: Class7Trade[];
}

export interface Class7PrepareStatus {
  job_id: string | null;
  status: 'IDLE' | 'RUNNING' | 'COMPLETED' | 'FAILED';
  selection_mode: string;
  premium_threshold: number;
  total_dates: number;
  completed_dates: number;
  progress_pct: number;
  current_date: string | null;
  api_calls: number;
  cache_hits: number;
  retries: number;
  failed_contracts: Array<{ date: string; expiry_date: string; strike: number; side: string; reason: string }>;
  elapsed_sec: number;
  eta_sec: number | null;
  error: string | null;
}
