import React from 'react';
import { DemoScenario, PipelineSummary, PipelineType } from '../../types';
import { formatINR, formatLabel, formatPercent, PIPELINE_LABELS } from '../../lib/formatters';
import { ArrowRight, CreditCard, Play, Repeat, ShoppingCart } from 'lucide-react';

interface PipelinesScreenProps {
  pipelines: PipelineSummary[];
  demoMode: boolean;
  onTriggerDemo: (scenario: DemoScenario) => void;
}

const FLOWS: Record<PipelineType, { Icon: React.ElementType; trigger: string; steps: string[] }> = {
  PAYMENT_FAILURE: {
    Icon: CreditCard,
    trigger: 'Starts from a payment.failed webhook.',
    steps: ['Check still unpaid', 'Score', 'Find cause', 'Choose action', 'Safety gate', 'Link, wait or other method', 'Payment confirmed'],
  },
  CHECKOUT_ABANDONMENT: {
    Icon: ShoppingCart,
    trigger: 'Starts from a scan every 15 minutes for orders unpaid after 30 minutes.',
    steps: ['Scan orders', 'Check still unpaid', 'Score', 'Safety gate', 'Link and email', 'Payment confirmed'],
  },
  MANDATE_FAILURE: {
    Icon: Repeat,
    trigger: 'Starts from a failed subscription charge.',
    steps: ['Check subscription', 'Score', 'Find cause', 'Choose action', 'Safety gate', 'Retry or link', 'Charge confirmed'],
  },
};

export const PipelinesScreen: React.FC<PipelinesScreenProps> = ({ pipelines, demoMode, onTriggerDemo }) => (
  <div id="pipelines-screen" className="space-y-6">
    <div className="pb-3 border-b border-slate-800/80">
      <h1 className="text-xl font-bold text-white tracking-tight">Pipelines</h1>
      <p className="text-xs text-slate-400 mt-0.5">The three recovery flows and how each is doing.</p>
    </div>

    {pipelines.map((p) => {
      const { Icon, trigger, steps } = FLOWS[p.pipeline];
      const stats: Array<[string, string]> = [
        ['Open cases', String(p.open_cases)],
        ['At risk', formatINR(p.at_risk_amount)],
        ['Recovered', formatINR(p.recovered_amount)],
        ['Recovery rate', p.total_cases ? formatPercent(p.recovery_rate) : '—'],
        ['Most common cause', formatLabel(p.top_reason)],
        ['Average time to recover', p.avg_recovery_minutes == null ? '—' : `${p.avg_recovery_minutes} min`],
      ];
      return (
        <section key={p.pipeline} className="p-5 rounded-lg bg-[#0E131F] border border-slate-800 space-y-4">
          <div className="flex flex-wrap items-center justify-between gap-3">
            <div className="flex items-center gap-3">
              <Icon className="w-5 h-5 text-indigo-400" />
              <div>
                <h2 className="text-sm font-semibold text-white">{PIPELINE_LABELS[p.pipeline]}</h2>
                <p className="text-xs text-slate-400 mt-0.5">{trigger}</p>
              </div>
            </div>
            {demoMode && (
              <button
                id={`btn-simulate-${p.pipeline}`}
                onClick={() => onTriggerDemo(p.pipeline)}
                className="px-3 py-1.5 rounded-md bg-indigo-600 hover:bg-indigo-500 text-white text-xs font-semibold flex items-center gap-1.5"
              >
                <Play className="w-3 h-3" />
                Simulate
              </button>
            )}
          </div>

          <dl className="grid grid-cols-2 md:grid-cols-3 xl:grid-cols-6 gap-3 text-xs">
            {stats.map(([label, value]) => (
              <div key={label}>
                <dt className="text-slate-500 text-[10px]">{label}</dt>
                <dd className="text-white font-semibold font-mono mt-0.5">{value}</dd>
              </div>
            ))}
          </dl>

          <ol className="flex flex-wrap items-center gap-1.5 text-[11px]">
            {steps.map((step, i) => (
              <li key={step} className="flex items-center gap-1.5">
                <span
                  className={`px-2.5 py-1.5 rounded border ${
                    step === 'Safety gate' ? 'bg-emerald-950/40 border-emerald-800 text-emerald-300' : 'bg-[#090D16] border-slate-800 text-slate-200'
                  }`}
                >
                  {step}
                </span>
                {i < steps.length - 1 && <ArrowRight className="w-3 h-3 text-slate-600" />}
              </li>
            ))}
          </ol>
        </section>
      );
    })}
  </div>
);
