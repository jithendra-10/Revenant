import React from 'react';
import { AuditEvent, CLOSED_STATUSES, KPISummary, NavigationTab, PipelineSummary, RecoveryCase } from '../../types';
import { formatDateTime, formatINR, formatMoney, formatLabel, formatPercent, formatRelativeTime, PIPELINE_LABELS } from '../../lib/formatters';
import { StatusBadge, PipelineBadge } from '../common/StatusBadge';
import { RefreshCw } from 'lucide-react';

interface OverviewScreenProps {
  metrics: KPISummary;
  pipelines: PipelineSummary[];
  cases: RecoveryCase[];
  recentEvents: AuditEvent[];
  loadedAt: string;
  onRefresh: () => void;
  onSelectCase: (caseId: string) => void;
  onNavigateToTab: (tab: NavigationTab) => void;
}

/** Not errors: these services have no key, as in the public demo. The audit log keeps the exact entry. */
const SWITCHED_OFF: Record<string, [string, string]> = {
  LLM_NOT_CONFIGURED: ['AI explanation skipped', 'AI text is switched off'],
  'RESEND_API_KEY not configured': ['Email simulated', 'Not sent: email is switched off'],
};

export const OverviewScreen: React.FC<OverviewScreenProps> = ({
  metrics,
  pipelines,
  cases,
  recentEvents,
  loadedAt,
  onRefresh,
  onSelectCase,
  onNavigateToTab,
}) => {
  const priority = cases
    .filter((c) => !CLOSED_STATUSES.includes(c.status))
    .sort((a, b) => (b.expected_net_value_inr ?? 0) - (a.expected_net_value_inr ?? 0))
    .slice(0, 7);

  const tiles: Array<[string, string, string]> = [
    ['At risk', formatINR(metrics.at_risk_amount), `${metrics.open_cases} open cases${
      metrics.cases_without_inr_rate ? `, not counting ${metrics.cases_without_inr_rate} with no rupee rate` : ''
    }`],
    ['Expected recovery', formatINR(metrics.expected_recovery), 'From open cases'],
    ['Recovered', formatINR(metrics.net_recovered_amount), `${metrics.recovered_cases} cases${
      metrics.net_recovered_amount < metrics.gross_recovered_amount
        ? `, after ${formatINR(metrics.gross_recovered_amount - metrics.net_recovered_amount)} refunded or disputed`
        : ''
    }`],
    ['Recovery rate', formatPercent(metrics.recovery_rate), `Of ${metrics.total_cases} cases`],
    ['Handled automatically', formatPercent(metrics.automation_rate), `${metrics.safety_gate_blocks} actions held or blocked`],
  ];

  return (
    <div id="overview-screen" className="space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-4 pb-3 border-b border-slate-800/80">
        <h1 className="text-xl font-bold text-white tracking-tight">Overview</h1>
        <div className="flex items-center gap-3 font-mono text-xs text-slate-400">
          <span>Updated {formatDateTime(loadedAt)}</span>
          <button onClick={onRefresh} aria-label="Refresh" className="p-1.5 rounded-md bg-slate-900 border border-slate-800 text-slate-300 hover:bg-slate-800">
            <RefreshCw className="w-3.5 h-3.5" />
          </button>
        </div>
      </div>

      <div className="grid grid-cols-2 md:grid-cols-3 xl:grid-cols-5 gap-3">
        {tiles.map(([label, value, hint]) => (
          <div key={label} className="p-3.5 rounded-lg bg-[#0E131F] border border-slate-800">
            <div className="text-[11px] font-semibold text-slate-400">{label}</div>
            <div className="text-xl font-bold text-white font-mono mt-2">{value}</div>
            <div className="text-[10px] text-slate-400 mt-1">{hint}</div>
          </div>
        ))}
      </div>

      <div className="grid grid-cols-1 xl:grid-cols-3 gap-5">
        <section className="xl:col-span-2 space-y-3">
          <div className="flex items-center justify-between">
            <h2 className="text-sm font-bold text-white">Open cases by expected value</h2>
            <button onClick={() => onNavigateToTab('QUEUE')} className="text-xs text-indigo-400 hover:text-indigo-300">
              View all
            </button>
          </div>
          <div className="rounded-lg border border-slate-800 bg-[#0E131F] overflow-x-auto">
            <table className="w-full text-left text-xs">
              <thead className="bg-[#090D16] text-slate-400 uppercase border-b border-slate-800 text-[10px] font-mono">
                <tr>
                  {['Case', 'Pipeline', 'Amount', 'Score', 'Expected', 'Action', 'Status'].map((h) => (
                    <th key={h} className="py-2.5 px-3">{h}</th>
                  ))}
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-800/60">
                {priority.length === 0 && (
                  <tr>
                    <td colSpan={7} className="py-10 text-center text-slate-500">No open cases.</td>
                  </tr>
                )}
                {priority.map((c) => (
                  <tr key={c.id} id={`case-row-${c.id}`} onClick={() => onSelectCase(c.id)} className="hover:bg-slate-800/50 cursor-pointer">
                    <td className="py-2.5 px-3 font-mono font-bold text-slate-100 text-[11px] whitespace-nowrap" title={c.id}>…{c.id.slice(-8)}</td>
                    <td className="py-2.5 px-3"><PipelineBadge pipeline={c.pipeline} size="sm" /></td>
                    <td className="py-2.5 px-3 font-mono text-white">{formatMoney(c.amount, c.currency)}</td>
                    <td className="py-2.5 px-3 font-mono text-slate-200">{formatPercent(c.recoverability, 0)}</td>
                    <td className="py-2.5 px-3 font-mono text-emerald-400">{formatMoney(c.expected_net_value, c.currency)}</td>
                    <td className="py-2.5 px-3 text-slate-300">{formatLabel(c.recommended_action)}</td>
                    <td className="py-2.5 px-3"><StatusBadge status={c.status} size="sm" /></td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </section>

        <section className="space-y-3">
          <h2 className="text-sm font-bold text-white">Recent activity</h2>
          <div className="rounded-lg border border-slate-800 bg-[#0E131F] p-3.5 space-y-2 max-h-[380px] overflow-y-auto">
            {recentEvents.length === 0 && <p className="text-xs text-slate-500">Nothing yet.</p>}
            {recentEvents.slice(0, 8).map((ev) => (
              <div key={ev.id} className="p-2.5 rounded bg-slate-900/60 border border-slate-800/80 text-xs space-y-1">
                <div className="flex items-center justify-between text-[10px] text-slate-400">
                  <span>{SWITCHED_OFF[ev.details]?.[0] ?? formatLabel(ev.event_type)}</span>
                  <span>{formatRelativeTime(ev.timestamp)}</span>
                </div>
                <div className="text-slate-200 text-[11px] break-words">{SWITCHED_OFF[ev.details]?.[1] ?? ev.details}</div>
              </div>
            ))}
          </div>
        </section>
      </div>

      <section className="space-y-3">
        <h2 className="text-sm font-bold text-white">Pipelines</h2>
        <div className="grid grid-cols-1 md:grid-cols-3 gap-3.5">
          {pipelines.map((p) => (
            <button
              key={p.pipeline}
              onClick={() => onNavigateToTab('PIPELINES')}
              className="p-4 rounded-lg bg-[#0E131F] border border-slate-800 hover:border-slate-700 text-left"
            >
              <div className="flex items-center justify-between text-xs">
                <span className="font-bold text-white">{PIPELINE_LABELS[p.pipeline]}</span>
                <span className="text-slate-300">{p.recovered_cases} of {p.total_cases} recovered</span>
              </div>
              <div className="flex items-center justify-between text-xs mt-2 text-slate-400">
                <span>{p.open_cases} open</span>
                <span className="font-mono">{formatINR(p.at_risk_amount)} at risk</span>
              </div>
            </button>
          ))}
        </div>
      </section>
    </div>
  );
};
