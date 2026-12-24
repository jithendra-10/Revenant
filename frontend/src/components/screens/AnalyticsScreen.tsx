import React from 'react';
import { EvaluationMetrics } from '../../types';
import { formatINR, formatLabel, formatPercent } from '../../lib/formatters';
import { Bar, BarChart, CartesianGrid, Legend, ResponsiveContainer, Tooltip, XAxis, YAxis } from 'recharts';

interface AnalyticsScreenProps {
  evaluation: EvaluationMetrics;
}

const PANEL = 'p-4 rounded-lg bg-[#0E131F] border border-slate-800 space-y-3';
const HEADING = 'text-sm font-bold text-white';
const TOOLTIP = {
  contentStyle: { backgroundColor: '#090D16', borderColor: '#334155', borderRadius: '6px', fontSize: 12 },
  cursor: { fill: '#1E293B55' },
};
const AXIS = { stroke: '#94A3B8', fontSize: 10, tickLine: false };

export const AnalyticsScreen: React.FC<AnalyticsScreenProps> = ({ evaluation }) => {
  const { model, strategies } = evaluation;
  const revenant = strategies.find((s) => s.policy === 'revenant_hybrid');

  const recovery = strategies.map((s) => ({ name: s.name, rate: +(s.recovery_rate * 100).toFixed(1) }));
  const calibration = model.calibration.map((b) => ({
    name: `${b.bucket} (${b.cases})`,
    predicted: +(b.predicted * 100).toFixed(1),
    actual: +(b.actual * 100).toFixed(1),
  }));

  const modelStats: Array<[string, string, string]> = [
    ['Precision', formatPercent(model.precision), 'Of the cases predicted to recover, how many did'],
    ['Recall', formatPercent(model.recall), 'Of the cases that recovered, how many were predicted'],
    ['F1', model.f1.toFixed(3), 'Precision and recall combined'],
    ['Brier score', model.brier_score.toFixed(3), `Lower is better. The hand-set weights had ${model.hand_set_brier_score.toFixed(3)}`],
  ];

  return (
    <div id="analytics-screen" className="space-y-5">
      <div className="pb-3 border-b border-slate-800/80">
        <h1 className="text-xl font-bold text-white tracking-tight">Analytics</h1>
        <p className="text-xs text-slate-400 mt-0.5">
          Offline simulation of {evaluation.cases} synthetic payment failures (seed {evaluation.seed}).
        </p>
      </div>

      <p id="synthetic-note" className="p-3 rounded-md bg-amber-950/30 border border-amber-800/70 text-amber-200 text-xs">
        These are not real customers. {evaluation.note}
      </p>

      <section className={PANEL}>
        <h2 className={HEADING}>Strategies compared</h2>
        <div className="overflow-x-auto">
          <table className="w-full text-left text-xs font-mono">
            <thead className="text-slate-400 uppercase border-b border-slate-800 text-[10px]">
              <tr>
                {['Strategy', 'Recovery rate', 'Net recovered', 'Contacts', 'Sent for approval', 'Safety violations'].map((h) => (
                  <th key={h} className="py-2.5 px-3">{h}</th>
                ))}
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-800/70 text-slate-300">
              {strategies.map((s) => (
                <tr key={s.policy} className={s === revenant ? 'bg-slate-800/60 font-semibold text-white' : ''}>
                  <td className="py-2.5 px-3">{s.name}</td>
                  <td className="py-2.5 px-3">{formatPercent(s.recovery_rate)}</td>
                  <td className="py-2.5 px-3">{formatINR(s.net_recovered)}</td>
                  <td className="py-2.5 px-3">{s.contacts}</td>
                  <td className="py-2.5 px-3">{formatPercent(s.escalation_rate)}</td>
                  <td
                    className={`py-2.5 px-3 ${s.safety_violations ? 'text-rose-300' : 'text-emerald-300'}`}
                    title={Object.entries(s.violations_by_type).map(([k, v]) => `${formatLabel(k)}: ${v}`).join('\n')}
                  >
                    {s.safety_violations}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
        <p className="text-[11px] text-slate-500">
          Violations are counted by the same rules the safety gate enforces, so zero is expected for Revenant.
        </p>
      </section>

      <div className="grid grid-cols-1 lg:grid-cols-2 gap-4">
        <section className={PANEL}>
          <h2 className={HEADING}>Recovery rate (%)</h2>
          <div className="h-64">
            <ResponsiveContainer width="100%" height="100%">
              <BarChart data={recovery} layout="vertical" margin={{ left: 40, right: 20 }}>
                <CartesianGrid horizontal={false} stroke="#1E293B" />
                <XAxis type="number" domain={[0, 100]} {...AXIS} />
                <YAxis type="category" dataKey="name" width={110} {...AXIS} />
                <Tooltip {...TOOLTIP} />
                <Bar dataKey="rate" name="Recovery rate (%)" fill="#6366F1" radius={[0, 3, 3, 0]} isAnimationActive={false} />
              </BarChart>
            </ResponsiveContainer>
          </div>
        </section>

        <section className={PANEL}>
          <h2 className={HEADING}>Predicted and actual recovery (%)</h2>
          <div className="h-64">
            <ResponsiveContainer width="100%" height="100%">
              <BarChart data={calibration} margin={{ left: -15 }}>
                <CartesianGrid vertical={false} stroke="#1E293B" />
                <XAxis dataKey="name" {...AXIS} />
                <YAxis domain={[0, 100]} {...AXIS} />
                <Tooltip {...TOOLTIP} />
                <Legend wrapperStyle={{ fontSize: 11 }} />
                <Bar dataKey="predicted" name="Predicted" fill="#64748B" radius={[3, 3, 0, 0]} isAnimationActive={false} />
                <Bar dataKey="actual" name="Actual" fill="#10B981" radius={[3, 3, 0, 0]} isAnimationActive={false} />
              </BarChart>
            </ResponsiveContainer>
          </div>
          <p className="text-[11px] text-slate-500">Cases grouped by score, with the number in each group. A good score has bars of equal height.</p>
        </section>
      </div>

      <section className={PANEL}>
        <h2 className={HEADING}>Recovery score quality</h2>
        <div className="grid grid-cols-2 lg:grid-cols-4 gap-3">
          {modelStats.map(([label, value, hint]) => (
            <div key={label} className="p-3 rounded-md bg-[#090D16] border border-slate-800/80">
              <div className="text-[11px] text-slate-400">{label}</div>
              <div className="text-lg font-bold text-white font-mono mt-0.5">{value}</div>
              <div className="text-[10px] text-slate-500 mt-1">{hint}</div>
            </div>
          ))}
        </div>
        <p className="text-[11px] text-slate-500">
          {model.model_version}:{' '}
          {model.trained_on
            ? `trained on ${model.trained_on.cases.toLocaleString('en-IN')} synthetic cases, none of them among the ones here.`
            : 'a formula with hand-set weights, not a trained model.'}{' '}
          Scored on {model.evaluated_cases} unpaid cases.
        </p>
      </section>
    </div>
  );
};
