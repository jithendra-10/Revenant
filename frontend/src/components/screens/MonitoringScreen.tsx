import React, { useEffect, useState } from 'react';
import { Bar, BarChart, CartesianGrid, Legend, ResponsiveContainer, Tooltip, XAxis, YAxis } from 'recharts';
import { Monitoring } from '../../types';
import { apiClient } from '../../services/apiClient';
import { formatDateTime } from '../../lib/formatters';

const PANEL = 'p-4 rounded-lg bg-[#0E131F] border border-slate-800 space-y-3';
const HEADING = 'text-sm font-bold text-white';
const REFRESH_MS = 4000;

const seconds = (value: number | null) => (value === null ? '—' : value < 1 ? `${Math.round(value * 1000)} ms` : `${value.toFixed(1)} s`);
const ms = (value: number | null) => (value === null ? '—' : `${value < 10 ? value.toFixed(1) : Math.round(value)} ms`);
const clock = (at: string) => new Date(at).toLocaleTimeString('en-IN', { hour: '2-digit', minute: '2-digit', hour12: false });

export const MonitoringScreen: React.FC = () => {
  const [data, setData] = useState<Monitoring | null>(null);
  const [failed, setFailed] = useState(false);

  useEffect(() => {
    let timer: number;
    let stopped = false;
    const load = async () => {
      try {
        const next = await apiClient.getMonitoring();
        if (!stopped) setData(next);
        setFailed(false);
      } catch {
        setFailed(true); // the banner at the top says why
      }
      if (!stopped) timer = window.setTimeout(load, REFRESH_MS);
    };
    load();
    return () => {
      stopped = true;
      window.clearTimeout(timer);
    };
  }, []);

  if (!data) return <p className="p-10 text-center text-xs text-slate-400 font-mono">{failed ? 'No data.' : 'Loading…'}</p>;

  const { queues, requests, webhooks_last_hour: webhooks } = data;
  const both = (key: 'pending' | 'running' | 'failed') => queues.events[key] + queues.actions[key];
  const oldest = Math.max(queues.events.oldest_due_seconds, queues.actions.oldest_due_seconds);
  const errors = requests.routes.reduce((sum, r) => sum + r.server_errors, 0);
  const total = requests.routes.reduce((sum, r) => sum + r.requests, 0);

  const tiles: Array<[string, string, string, boolean]> = [
    ['Failed work', `${both('failed')}`, 'Needs a person. Retry it on the Ledger page', both('failed') > 0],
    ['Waiting work', `${both('pending') + both('running')}`, `The oldest that could start waits ${seconds(oldest)}`, oldest > 60],
    ['Webhook to result', seconds(webhooks.p95_seconds), `95% are faster (last hour, ${webhooks.sample} webhooks)`, false],
    ['Server errors', `${errors}`, `In ${total.toLocaleString('en-IN')} requests since the start`, errors > 0],
  ];

  return (
    <div id="monitoring-screen" className="space-y-5">
      <div className="pb-3 border-b border-slate-800/80">
        <h1 className="text-xl font-bold text-white tracking-tight">Monitoring</h1>
        <p className="text-xs text-slate-400 mt-0.5">Backend process running since {formatDateTime(requests.started_at)}.</p>
      </div>

      <div className="grid grid-cols-2 lg:grid-cols-4 gap-3">
        {tiles.map(([label, value, hint, bad]) => (
          <div key={label} className={`p-3 rounded-md bg-[#0E131F] border ${bad ? 'border-rose-700' : 'border-slate-800'}`}>
            <div className="text-[11px] text-slate-400">{label}</div>
            <div className={`text-lg font-bold font-mono mt-0.5 ${bad ? 'text-rose-300' : 'text-white'}`}>{value}</div>
            <div className="text-[10px] text-slate-500 mt-1">{hint}</div>
          </div>
        ))}
      </div>

      <section className={PANEL}>
        <h2 className={HEADING}>Requests per minute</h2>
        <div className="h-52">
          <ResponsiveContainer width="100%" height="100%">
            <BarChart
              data={requests.per_minute.map((m) => ({ at: clock(m.at), ok: m.requests - m.errors, errors: m.errors }))}
              margin={{ left: -15 }}
            >
              <CartesianGrid vertical={false} stroke="#1E293B" />
              <XAxis dataKey="at" stroke="#94A3B8" fontSize={10} tickLine={false} minTickGap={24} />
              <YAxis allowDecimals={false} stroke="#94A3B8" fontSize={10} tickLine={false} />
              <Tooltip
                contentStyle={{ backgroundColor: '#090D16', borderColor: '#334155', borderRadius: '6px', fontSize: 12 }}
                cursor={{ fill: '#1E293B55' }}
              />
              <Legend wrapperStyle={{ fontSize: 11 }} />
              <Bar dataKey="ok" name="Answered" stackId="all" fill="#6366F1" maxBarSize={28} isAnimationActive={false} />
              <Bar dataKey="errors" name="Server errors" stackId="all" fill="#F43F5E" maxBarSize={28} isAnimationActive={false} />
            </BarChart>
          </ResponsiveContainer>
        </div>
      </section>

      <section className={PANEL}>
        <h2 className={HEADING}>Routes</h2>
        <div className="overflow-x-auto max-h-96 overflow-y-auto">
          <table className="w-full text-left text-xs font-mono">
            <thead className="text-slate-400 uppercase border-b border-slate-800 text-[10px]">
              <tr>
                {['Route', 'Requests', 'Half faster than', '95% faster than', 'Refused', 'Server errors'].map((h) => (
                  <th key={h} className="py-2.5 px-3">{h}</th>
                ))}
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-800/70 text-slate-300">
              {requests.routes.map((r) => (
                <tr key={`${r.method} ${r.route}`}>
                  <td className="py-2 px-3">{r.method} {r.route}</td>
                  <td className="py-2 px-3">{r.requests}</td>
                  <td className="py-2 px-3">{ms(r.p50_ms)}</td>
                  <td className="py-2 px-3">{ms(r.p95_ms)}</td>
                  <td className="py-2 px-3">{r.client_errors}</td>
                  <td className={`py-2 px-3 ${r.server_errors ? 'text-rose-300' : ''}`}>{r.server_errors}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
        <p className="text-[11px] text-slate-500">
          Requests are counted by this process since it started. Queued work and webhook times come from the database.
        </p>
      </section>
    </div>
  );
};
