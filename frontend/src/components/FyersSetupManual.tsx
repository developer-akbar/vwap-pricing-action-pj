import React, { useEffect, useRef, useState } from 'react';
import {
  BookOpen,
  CheckCircle2,
  Database,
  ExternalLink,
  KeyRound,
  Link2,
  ShieldCheck,
  Upload,
  Zap,
} from 'lucide-react';
import { api } from '../api';
import type { DbStats, FyersStatus } from '../types';

interface Props {
  onStatusUpdated: (s: FyersStatus) => void;
}

export const FyersSetupManual: React.FC<Props> = ({ onStatusUpdated }) => {
  const [tab, setTab] = useState<'FYERS' | 'RULEBOOK'>('FYERS');
  const [appId, setAppId] = useState('');
  const [secretKey, setSecretKey] = useState('');
  const [redirectUri, setRedirectUri] = useState('http://127.0.0.1:8000/api/fyers/callback');
  const [authCode, setAuthCode] = useState('');
  const [loginUrl, setLoginUrl] = useState('');
  const [msg, setMsg] = useState<{ ok: boolean; text: string } | null>(null);
  const [busy, setBusy] = useState(false);
  const [dbStats, setDbStats] = useState<DbStats | null>(null);
  const [dbUploading, setDbUploading] = useState(false);
  const [dbMsg, setDbMsg] = useState<{ ok: boolean; text: string } | null>(null);
  const fileInputRef = useRef<HTMLInputElement | null>(null);

  const loadDbStats = () => {
    api.getDbStats().then(setDbStats).catch(() => {});
  };

  useEffect(() => {
    api.getFyersStatus().then((st) => {
      if (st.app_id) setAppId(st.app_id);
      if (st.redirect_uri) setRedirectUri(st.redirect_uri);
      onStatusUpdated(st);
    });
    loadDbStats();
  }, []);

  const handleDbUpload = async (e: React.ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0];
    if (!file) return;
    setDbUploading(true);
    setDbMsg(null);
    try {
      const res = await api.importSqliteDb(file);
      setDbStats(res.stats);
      setDbMsg({
        ok: true,
        text: `Restored ${res.imported_option_days} option days, ${res.imported_spot_days} scanned spot days, and ${res.imported_expiries} expiries into ${res.db_mode}!`,
      });
    } catch (err: unknown) {
      setDbMsg({ ok: false, text: err instanceof Error ? err.message : 'Upload failed' });
    } finally {
      setDbUploading(false);
      if (fileInputRef.current) fileInputRef.current.value = '';
    }
  };

  const handleGenerateLogin = async () => {
    setBusy(true);
    setMsg(null);
    try {
      const res = await api.generateFyersLoginUrl(appId, secretKey, redirectUri);
      setLoginUrl(res.login_url);
      setMsg({ ok: true, text: 'Login link generated. Open it, sign in to Fyers, and paste auth_code below.' });
    } catch (e: unknown) {
      setMsg({ ok: false, text: e instanceof Error ? e.message : 'Failed to generate login URL' });
    } finally {
      setBusy(false);
    }
  };

  const handleExchangeToken = async () => {
    setBusy(true);
    setMsg(null);
    try {
      const res = await api.exchangeFyersToken(authCode);
      const st = await api.getFyersStatus();
      onStatusUpdated(st);
      setMsg({
        ok: true,
        text: `Connected to Fyers API v3${res.profile_name ? ` as ${res.profile_name}` : ''}!`,
      });
    } catch (e: unknown) {
      setMsg({ ok: false, text: e instanceof Error ? e.message : 'Token exchange failed' });
    } finally {
      setBusy(false);
    }
  };

  const handleTestConnection = async () => {
    setBusy(true);
    setMsg(null);
    try {
      const res = await api.testFyersConnection();
      const st = await api.getFyersStatus();
      onStatusUpdated(st);
      setMsg({ ok: res.connected, text: res.message });
    } catch (e: unknown) {
      setMsg({ ok: false, text: e instanceof Error ? e.message : 'Connection test failed' });
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="space-y-5">
      <div className="flex gap-2 border-b border-gray-800 pb-3">
        <button
          onClick={() => setTab('FYERS')}
          className={`inline-flex items-center gap-2 rounded-lg px-4 py-2 text-xs font-semibold transition ${
            tab === 'FYERS' ? 'bg-emerald-500 text-gray-950' : 'bg-[#111827] text-gray-300 hover:text-white'
          }`}
        >
          <KeyRound className="h-4 w-4" />
          Tab A: Fyers API v3 Connection
        </button>
        <button
          onClick={() => setTab('RULEBOOK')}
          className={`inline-flex items-center gap-2 rounded-lg px-4 py-2 text-xs font-semibold transition ${
            tab === 'RULEBOOK' ? 'bg-amber-500 text-gray-950' : 'bg-[#111827] text-gray-300 hover:text-white'
          }`}
        >
          <BookOpen className="h-4 w-4" />
          Tab B: Strategy Rulebook
        </button>
      </div>

      {tab === 'FYERS' ? (
        <div className="grid grid-cols-1 gap-5 lg:grid-cols-12">
          <div className="space-y-4 rounded-xl border border-gray-800 bg-[#111827] p-5 lg:col-span-7">
            <h3 className="text-sm font-semibold text-gray-100">Fyers OAuth v3 Setup Wizard</h3>
            <div className="space-y-3 text-xs">
              <div>
                <label className="mb-1 block text-gray-400">Fyers App ID (Client ID)</label>
                <input
                  type="text"
                  placeholder="e.g. XXXXXXXX-100"
                  value={appId}
                  onChange={(e) => setAppId(e.target.value)}
                  className="w-full rounded-lg border border-gray-700 bg-[#0B0F19] px-3 py-2 text-gray-100 focus:border-emerald-500 focus:outline-none"
                />
              </div>
              <div>
                <label className="mb-1 block text-gray-400">Secret Key</label>
                <input
                  type="password"
                  placeholder="Enter Fyers App Secret Key"
                  value={secretKey}
                  onChange={(e) => setSecretKey(e.target.value)}
                  className="w-full rounded-lg border border-gray-700 bg-[#0B0F19] px-3 py-2 text-gray-100 focus:border-emerald-500 focus:outline-none"
                />
              </div>
              <div>
                <label className="mb-1 block text-gray-400">Redirect URI</label>
                <input
                  type="text"
                  value={redirectUri}
                  onChange={(e) => setRedirectUri(e.target.value)}
                  className="w-full rounded-lg border border-gray-700 bg-[#0B0F19] px-3 py-2 text-gray-100 focus:border-emerald-500 focus:outline-none"
                />
              </div>
              <div className="flex flex-wrap gap-2 pt-1">
                <button
                  onClick={handleGenerateLogin}
                  disabled={busy || !appId || !secretKey}
                  className="inline-flex items-center gap-2 rounded-lg bg-emerald-500 px-4 py-2 font-semibold text-gray-950 transition hover:bg-emerald-400 disabled:opacity-50"
                >
                  <Link2 className="h-4 w-4" />
                  Generate Login Link
                </button>
                <button
                  onClick={handleTestConnection}
                  disabled={busy}
                  className="inline-flex items-center gap-2 rounded-lg border border-gray-700 bg-[#0B0F19] px-4 py-2 font-medium text-gray-200 transition hover:border-cyan-500/60"
                >
                  <Zap className="h-4 w-4 text-cyan-400" />
                  Test Connection
                </button>
              </div>
            </div>

            {loginUrl && (
              <div className="rounded-lg border border-amber-500/30 bg-amber-500/10 p-3 text-xs">
                <div className="mb-1 font-semibold text-amber-400">Step 2: Authorize in Fyers</div>
                <a
                  href={loginUrl}
                  target="_blank"
                  rel="noreferrer"
                  className="inline-flex items-center gap-1.5 text-cyan-400 underline break-all"
                >
                  Open Fyers Login Portal <ExternalLink className="h-3.5 w-3.5" />
                </a>
              </div>
            )}

            <div className="space-y-2 border-t border-gray-800 pt-4 text-xs">
              <label className="block text-gray-400">Step 3: Paste auth_code from Redirect URL</label>
              <div className="flex gap-2">
                <input
                  type="text"
                  placeholder="Paste auth_code here..."
                  value={authCode}
                  onChange={(e) => setAuthCode(e.target.value)}
                  className="flex-1 rounded-lg border border-gray-700 bg-[#0B0F19] px-3 py-2 text-gray-100 focus:border-emerald-500 focus:outline-none"
                />
                <button
                  onClick={handleExchangeToken}
                  disabled={busy || !authCode}
                  className="rounded-lg bg-cyan-500 px-4 py-2 font-semibold text-gray-950 transition hover:bg-cyan-400 disabled:opacity-50"
                >
                  Save Daily Token
                </button>
              </div>
            </div>

            {msg && (
              <div
                className={`rounded-lg border p-3 text-xs ${
                  msg.ok
                    ? 'border-emerald-500/40 bg-emerald-500/10 text-emerald-300'
                    : 'border-rose-500/40 bg-rose-500/10 text-rose-300'
                }`}
              >
                {msg.text}
              </div>
            )}
          </div>

          <div className="space-y-3 rounded-xl border border-gray-800 bg-[#111827] p-5 text-xs text-gray-300 lg:col-span-5">
            <h3 className="text-sm font-semibold text-gray-100">How Fyers Integration Works</h3>
            <p className="text-gray-400">
              No Fyers token yet? The studio automatically runs on the built-in 1-year 5-minute IST
              synthetic dataset so you can backtest and inspect charts immediately.
            </p>
            <ul className="space-y-2 pt-2">
              <li className="flex items-start gap-2">
                <CheckCircle2 className="mt-0.5 h-4 w-4 shrink-0 text-emerald-400" />
                <span>1-Year Historical Backtester fetches 60-day chunks with 1.3s rate-limit delay.</span>
              </li>
              <li className="flex items-start gap-2">
                <CheckCircle2 className="mt-0.5 h-4 w-4 shrink-0 text-emerald-400" />
                <span>Index spot symbols with 0 volume automatically use (High - Low) as VWAP proxy.</span>
              </li>
              <li className="flex items-start gap-2">
                <CheckCircle2 className="mt-0.5 h-4 w-4 shrink-0 text-emerald-400" />
                <span>Live mode resolves weekly ATM strikes via fyers.optionchain() and places INTRADAY market orders.</span>
              </li>
            </ul>

            {/* Cloud & Local Database Sync (pj_algo.db) */}
            <div className="mt-4 space-y-3 rounded-xl border border-gray-800 bg-[#0B0F19] p-4">
              <div className="flex items-center justify-between">
                <div className="flex items-center gap-2 font-semibold text-gray-100">
                  <Database className="h-4 w-4 text-cyan-400" />
                  <span>Cloud &amp; Local Database Sync (pj_algo.db)</span>
                </div>
                {dbStats && (
                  <span
                    className={`rounded px-2 py-0.5 text-[10px] font-bold ${
                      dbStats.db_mode === 'TURSO_CLOUD'
                        ? 'bg-emerald-500/20 text-emerald-300'
                        : 'bg-slate-800 text-cyan-300'
                    }`}
                  >
                    {dbStats.db_mode}
                  </span>
                )}
              </div>

              {dbStats && (
                <div className="grid grid-cols-3 gap-2 text-center font-mono text-[11px]">
                  <div className="rounded-lg bg-[#111827] p-2">
                    <div className="text-[10px] text-gray-400">Option Days</div>
                    <div className="font-bold text-white">{dbStats.cached_option_days}</div>
                  </div>
                  <div className="rounded-lg bg-[#111827] p-2">
                    <div className="text-[10px] text-gray-400">Spot Days</div>
                    <div className="font-bold text-white">{dbStats.scanned_spot_days}</div>
                  </div>
                  <div className="rounded-lg bg-[#111827] p-2">
                    <div className="text-[10px] text-gray-400">Expiries</div>
                    <div className="font-bold text-white">{dbStats.cached_expiries}</div>
                  </div>
                </div>
              )}

              <input
                ref={fileInputRef}
                type="file"
                accept=".db,.sqlite,.sqlite3"
                onChange={handleDbUpload}
                className="hidden"
              />
              <button
                type="button"
                disabled={dbUploading}
                onClick={() => fileInputRef.current?.click()}
                className="inline-flex w-full items-center justify-center gap-2 rounded-lg border border-cyan-500/40 bg-cyan-500/15 px-3 py-2 text-xs font-semibold text-cyan-300 transition hover:bg-cyan-500/25 disabled:opacity-50"
              >
                <Upload className="h-3.5 w-3.5" />
                {dbUploading ? 'Uploading & Merging Cache...' : 'Upload pj_algo.db Cache'}
              </button>

              {dbMsg && (
                <div
                  className={`rounded-lg border p-2.5 text-[11px] ${
                    dbMsg.ok
                      ? 'border-emerald-500/40 bg-emerald-500/10 text-emerald-300'
                      : 'border-rose-500/40 bg-rose-500/10 text-rose-300'
                  }`}
                >
                  {dbMsg.text}
                </div>
              )}
            </div>
          </div>
        </div>
      ) : (
        <div className="grid grid-cols-1 gap-4 md:grid-cols-2">
          <div className="rounded-xl border border-gray-800 bg-[#111827] p-5">
            <h3 className="mb-2 text-sm font-semibold text-amber-400">1. Intraday VWAP &amp; Gap Theory</h3>
            <ul className="space-y-2 text-xs text-gray-300">
              <li>• VWAP resets daily at 09:15 IST. Spot index feeds use candle range (H - L) as volume proxy.</li>
              <li>• Gap-Up (&ge; +0.20%), Gap-Down (&le; -0.20%), or Flat compared to prior day 15:25 close.</li>
              <li>• Entry Window: Strictly 09:25 IST to 14:45 IST on 5-minute candle closes.</li>
            </ul>
          </div>
          <div className="rounded-xl border border-gray-800 bg-[#111827] p-5">
            <h3 className="mb-2 text-sm font-semibold text-emerald-400">2. Big Bar &amp; Wick Bar Triggers</h3>
            <ul className="space-y-2 text-xs text-gray-300">
              <li>• Big Bar: Candle body &gt; 1.5x 10-period average body and close in top/bottom 35% of range.</li>
              <li>• Hammer (lower wick &ge; 2x body) &amp; Shooting Star (upper wick &ge; 2x body).</li>
              <li>• Bullish &amp; Bearish Engulfing patterns within 0.15% of VWAP or VWAP reclaim/breakdown.</li>
            </ul>
          </div>
          <div className="rounded-xl border border-gray-800 bg-[#111827] p-5">
            <h3 className="mb-2 text-sm font-semibold text-cyan-400">3. EMA Roles &amp; Stochastic (14, 3, 3)</h3>
            <ul className="space-y-2 text-xs text-gray-300">
              <li>• 13 EMA (Cyan): Dynamic trailing stop-loss once 1:1 RR is achieved.</li>
              <li>• 50 EMA (Orange): Intraday trend &amp; pullback reference.</li>
              <li>• 200 EMA (Purple): Major institutional trend bias.</li>
              <li>• Stochastic Filter: BUY CE requires %K &lt; 75 &amp; %K &gt; %D; BUY PE requires %K &gt; 25 &amp; %K &lt; %D.</li>
            </ul>
          </div>
          <div className="rounded-xl border border-gray-800 bg-[#111827] p-5">
            <div className="mb-2 flex items-center gap-2">
              <ShieldCheck className="h-4 w-4 text-rose-400" />
              <h3 className="text-sm font-semibold text-rose-400">4. 2% Daily Risk Management Checklist</h3>
            </div>
            <ul className="space-y-2 text-xs text-gray-300">
              <li>• Max Trades/Day: 2 • Risk/Trade: 1% (₹1,000) • Max Daily Loss: 2% (₹2,000).</li>
              <li>• Default Target: 1:2 Risk-to-Reward with ₹65 round-trip brokerage/slippage.</li>
              <li>• Trailing SL moves to breakeven / 13 EMA at 1:1 RR. Mandatory EOD exit at 15:15 IST.</li>
            </ul>
          </div>
        </div>
      )}
    </div>
  );
};
