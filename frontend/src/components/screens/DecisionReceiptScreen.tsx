import React from 'react';
import { CaseDetail, RecoveryCase } from '../../types';
import { downloadFile, formatDateTime, formatMoney, formatLabel, formatPercent, PIPELINE_LABELS, PROVIDER_LABELS } from '../../lib/formatters';
import { SafetyGateList } from '../common/SafetyGateList';
import { narrativeFallback } from './CaseIntelligenceModal';
import { Download } from 'lucide-react';

interface DecisionReceiptScreenProps {
  cases: RecoveryCase[];
  selectedCaseId: string | null;
  detail: CaseDetail | null;
  onSelectCaseId: (id: string) => void;
}

const Section: React.FC<{ title: string; children: React.ReactNode }> = ({ title, children }) => (
  <section className="space-y-1.5">
    <h3 className="text-slate-400 text-[11px] font-semibold">{title}</h3>
    {children}
  </section>
);

const Facts: React.FC<{ items: Array<[string, string]> }> = ({ items }) => (
  <dl className="p-3.5 rounded-md bg-[#090D16] border border-slate-800 grid grid-cols-2 sm:grid-cols-4 gap-3 text-xs">
    {items.map(([label, value]) => (
      <div key={label}>
        <dt className="text-slate-500 text-[10px]">{label}</dt>
        <dd className="font-mono text-slate-200 break-words">{value}</dd>
      </div>
    ))}
  </dl>
);

export const DecisionReceiptScreen: React.FC<DecisionReceiptScreenProps> = ({
  cases,
  selectedCaseId,
  detail,
  onSelectCaseId,
}) => {
  const receipt = detail?.receipt;

  return (
    <div id="decision-receipt-screen" className="space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-4 pb-3 border-b border-slate-800/80">
        <div>
          <h1 className="text-xl font-bold text-white tracking-tight">Decisions</h1>
          <p className="text-xs text-slate-400 mt-0.5">What was decided for each case, and why.</p>
        </div>
        {cases.length > 0 && (
          <div className="flex items-center gap-2 text-xs">
            <select
              aria-label="Case"
              value={selectedCaseId ?? ''}
              onChange={(e) => onSelectCaseId(e.target.value)}
              className="bg-[#090D16] border border-slate-700 rounded-md px-2.5 py-1.5 text-slate-200 font-mono cursor-pointer"
            >
              {!cases.some((c) => c.id === selectedCaseId) && <option value={selectedCaseId ?? ''}>{selectedCaseId ?? 'Choose a case'}</option>}
              {cases.map((c) => (
                <option key={c.id} value={c.id}>
                  {c.id} · {PIPELINE_LABELS[c.pipeline]} · {formatMoney(c.amount, c.currency)}
                </option>
              ))}
            </select>
            <button
              disabled={!receipt}
              onClick={() => receipt && downloadFile(`receipt_${receipt.receipt_id}.json`, JSON.stringify(receipt, null, 2), 'application/json')}
              className="flex items-center gap-1.5 px-3 py-1.5 bg-slate-800 hover:bg-slate-700 disabled:opacity-40 text-slate-200 rounded-md border border-slate-700"
            >
              <Download className="w-3.5 h-3.5" />
              Download JSON
            </button>
          </div>
        )}
      </div>

      {cases.length === 0 && <p className="text-xs text-slate-400">No cases yet. Use "Simulate event" at the top to create one.</p>}
      {selectedCaseId && !detail && <p className="text-xs text-slate-400">Loading…</p>}
      {detail && !receipt && (
        <p className="text-xs text-slate-400">
          No action was proposed for {detail.id} ({formatLabel(detail.status)}), so it has no receipt.
        </p>
      )}

      {detail && receipt && (
        <article className="max-w-4xl rounded-lg bg-[#0E131F] border border-slate-800 p-6 space-y-5">
          <header className="pb-4 border-b border-slate-800">
            <h2 className="text-sm font-bold text-white font-mono">{receipt.receipt_id}</h2>
            <p className="text-slate-500 text-[11px] mt-0.5">Written {formatDateTime(receipt.generated_at)}</p>
          </header>

          <Section title="Case">
            <Facts
              items={[
                ['Case', detail.id],
                ['Pipeline', PIPELINE_LABELS[detail.pipeline]],
                ['Provider', PROVIDER_LABELS[detail.provider]],
                ['Amount', formatMoney(detail.amount, detail.currency)],
                ['Status now', formatLabel(detail.status)],
              ]}
            />
          </Section>

          <Section title="Decision">
            <Facts
              items={[
                ['Cause', formatLabel(receipt.failure_category)],
                ['Recovery score', formatPercent(receipt.recoverability_score, 0)],
                ['Action', formatLabel(receipt.proposed_action)],
                ['Expected net value', formatMoney(detail.expected_net_value, detail.currency)],
              ]}
            />
            {receipt.alternatives_considered.map((alt) => (
              <p key={alt.action} className="text-xs text-slate-400">
                Also considered: {formatLabel(alt.action)}, worth {formatMoney(alt.expected_net_value, detail.currency)}
              </p>
            ))}
          </Section>

          <SafetyGateList checks={receipt.policy_checks} />

          <Section title="AI explanation">
            <p className="p-3.5 rounded-md bg-[#090D16] border border-slate-800 text-slate-300 text-xs leading-relaxed whitespace-pre-line">
              {receipt.narrative ?? narrativeFallback(receipt.failure_reason)}
            </p>
          </Section>

          <Section title="Versions">
            <Facts
              items={[
                ['Scoring', receipt.model_version ?? '—'],
                ['Policy', receipt.policy_version ?? '—'],
                ['Prompt', receipt.prompt_version],
                ['LLM', receipt.status === 'OK' ? receipt.llm_model ?? '—' : 'Not used'],
              ]}
            />
          </Section>
        </article>
      )}
    </div>
  );
};
