import React, { useState } from 'react';
import { CaseDetail, CLOSED_STATUSES, LedgerEntry, RECOVERED_STATUSES } from '../../types';
import { formatMoney, formatDateTime, formatLabel, formatPercent, formatRelativeTime, PROVIDER_LABELS } from '../../lib/formatters';
import { StatusBadge, PipelineBadge } from '../common/StatusBadge';
import { FraudReasons } from '../common/FraudReasons';
import { SafetyGateList } from '../common/SafetyGateList';
import { CheckCircle2, ExternalLink, Layers, Mail, Send, ShieldCheck, X } from 'lucide-react';

interface CaseIntelligenceModalProps {
  caseId: string;
  detail: CaseDetail | null;
  /** The recovered payment, if there is one. */
  payment: LedgerEntry | null;
  demoMode: boolean;
  canOperate: boolean;
  canApprove: boolean;
  onClose: () => void;
  onExecute: (caseId: string) => Promise<void>;
  onReview: (caseId: string) => void;
  onSimulatePayment: (caseId: string) => Promise<void>;
  onSimulateRefund: (caseId: string, half: boolean) => Promise<void>;
  onSimulateDispute: (caseId: string, state: 'OPEN' | 'WON' | 'LOST') => Promise<void>;
  onRecheck: (caseId: string) => Promise<void>;
  onStop: (caseId: string) => Promise<void>;
}

const PANEL = 'p-4 rounded-lg bg-slate-900/90 border border-slate-800';
const HEADING = 'text-xs font-bold text-white uppercase tracking-wider font-mono';
const QUIET_BUTTON =
  'px-3 py-1.5 rounded-md text-xs text-slate-300 hover:text-white hover:bg-slate-800 border border-slate-800 disabled:opacity-50';

const Facts: React.FC<{ title: string; items: Array<[string, string]> }> = ({ title, items }) => (
  <div className={PANEL}>
    <h3 className={`${HEADING} pb-2 border-b border-slate-800`}>{title}</h3>
    <dl className="grid grid-cols-2 gap-3 text-xs font-mono pt-3">
      {items.map(([label, value]) => (
        <div key={label}>
          <dt className="text-slate-500 text-[10px] uppercase">{label}</dt>
          <dd className="text-slate-200 break-words">{value}</dd>
        </div>
      ))}
    </dl>
  </div>
);

export const CaseIntelligenceModal: React.FC<CaseIntelligenceModalProps> = ({
  caseId,
  detail,
  payment,
  demoMode,
  canOperate,
  canApprove,
  onClose,
  onExecute,
  onReview,
  onSimulatePayment,
  onSimulateRefund,
  onSimulateDispute,
  onRecheck,
  onStop,
}) => {
  const [tab, setTab] = useState<'DECISION' | 'ACTIONS' | 'HISTORY'>('DECISION');
  const [busy, setBusy] = useState(false);

  const act = async (fn: (caseId: string) => Promise<void>) => {
    setBusy(true);
    await fn(caseId);
    setBusy(false);
  };

  const tabs = [
    { id: 'DECISION', label: 'Decision', Icon: ShieldCheck },
    { id: 'ACTIONS', label: `Actions taken (${detail?.actions.length ?? 0})`, Icon: Mail },
    { id: 'HISTORY', label: 'History', Icon: Layers },
  ] as const;

  return (
    <div id="case-intelligence-modal-overlay" className="fixed inset-0 z-40 bg-black/80 flex items-center justify-center p-2 sm:p-4">
      <div
        role="dialog"
        aria-modal="true"
        aria-label={`Case ${caseId}`}
        className="w-full max-w-5xl bg-[#0E131F] border border-slate-700 rounded-lg shadow-2xl overflow-hidden flex flex-col max-h-[92vh]"
      >
        <div className="px-5 py-3.5 bg-[#090D16] border-b border-slate-800 flex items-start justify-between gap-3">
          <div>
            <div className="flex flex-wrap items-center gap-2">
              <h2 className="text-sm font-bold text-white font-mono">{caseId}</h2>
              {detail && <PipelineBadge pipeline={detail.pipeline} size="sm" />}
              {detail && <StatusBadge status={detail.status} size="sm" />}
            </div>
            {detail && (
              <p className="text-[11px] text-slate-400 font-mono mt-1">
                {formatMoney(detail.amount, detail.currency)} · {PROVIDER_LABELS[detail.provider]} · created {formatRelativeTime(detail.created_at)}
              </p>
            )}
          </div>
          <button onClick={onClose} aria-label="Close" className="p-1.5 rounded-md text-slate-400 hover:text-slate-200 hover:bg-slate-800">
            <X className="w-4 h-4" />
          </button>
        </div>

        <div className="px-5 bg-[#090D16]/50 border-b border-slate-800 flex items-center gap-4 text-xs font-mono">
          {tabs.map(({ id, label, Icon }) => (
            <button
              key={id}
              onClick={() => setTab(id)}
              className={`py-2 border-b-2 flex items-center gap-1.5 ${
                tab === id ? 'border-indigo-400 text-indigo-300 font-semibold' : 'border-transparent text-slate-400 hover:text-slate-200'
              }`}
            >
              <Icon className="w-3.5 h-3.5" />
              <span>{label}</span>
            </button>
          ))}
        </div>

        <div className="p-5 overflow-y-auto space-y-4 flex-1">
          {!detail && <p className="text-xs text-slate-400 font-mono">Loading case…</p>}
          {detail && tab === 'DECISION' && <DecisionTab detail={detail} />}
          {detail && tab === 'ACTIONS' && <ActionsTab detail={detail} />}
          {detail && tab === 'HISTORY' && (
            <ol className="border-l-2 border-slate-800 ml-2 pl-4 space-y-2.5">
              {detail.history.map((h) => (
                <li key={h.id} className="p-3 rounded-md bg-[#090D16] border border-slate-800 text-xs">
                  <div className="flex items-center justify-between gap-3">
                    <span className="font-semibold text-white">{formatLabel(h.event_type)}</span>
                    <span className="text-[10px] font-mono text-slate-500">{formatDateTime(h.timestamp)}</span>
                  </div>
                  <p className="text-slate-300 text-[11px] mt-1">{h.details}</p>
                  <p className="text-slate-500 text-[10px] font-mono mt-1">By {h.actor}</p>
                </li>
              ))}
            </ol>
          )}
        </div>

        {detail && (
          <div className="px-5 py-3.5 bg-[#090D16] border-t border-slate-800 flex flex-wrap items-center justify-between gap-3">
            <div className="flex items-center gap-2">
              {canOperate && !CLOSED_STATUSES.includes(detail.status) && (
                <>
                  <button disabled={busy} onClick={() => act(onRecheck)} className={QUIET_BUTTON}>Recheck payment</button>
                  <button id="btn-stop-case" disabled={busy} onClick={() => act(onStop)} className={QUIET_BUTTON}>Stop recovery</button>
                </>
              )}
              {RECOVERED_STATUSES.includes(detail.status) && (
                <span className="flex items-center gap-2 text-xs text-emerald-300 font-semibold">
                  <CheckCircle2 className="w-3.5 h-3.5" />
                  {detail.demo_data ? 'Recovered (simulated payment)' : 'Recovered'}
                  {payment && payment.money_state !== 'KEPT' && (
                    <span className="text-amber-300">
                      {formatLabel(payment.money_state)}: {formatMoney(payment.net_amount, payment.currency)} left
                    </span>
                  )}
                </span>
              )}
            </div>

            <div className="flex items-center gap-2">
              {detail.status === 'APPROVAL_REQUIRED' && !canApprove && (
                <span className="text-xs text-amber-300">Waiting for an approver</span>
              )}
              {detail.status === 'APPROVAL_REQUIRED' && canApprove && (
                <button
                  id="btn-open-approval-modal"
                  onClick={() => onReview(caseId)}
                  className="px-4 py-1.5 rounded-md bg-amber-600 hover:bg-amber-500 text-white font-semibold text-xs flex items-center gap-1.5"
                >
                  <ShieldCheck className="w-4 h-4" />
                  Review approval
                </button>
              )}
              {canOperate && ['ACTION_PROPOSED', 'ACTION_APPROVED'].includes(detail.status) && (
                <button
                  id="btn-execute-recovery"
                  disabled={busy}
                  onClick={() => act(onExecute)}
                  className="px-4 py-1.5 rounded-md bg-indigo-600 hover:bg-indigo-500 disabled:opacity-50 text-white font-semibold text-xs flex items-center gap-1.5"
                >
                  <Send className="w-3.5 h-3.5" />
                  Try action again
                </button>
              )}
              {demoMode && detail.status === 'PAYMENT_PENDING' && (
                <button
                  id="btn-simulate-capture-detail"
                  disabled={busy}
                  onClick={() => act(onSimulatePayment)}
                  className="px-4 py-1.5 rounded-md bg-emerald-600 hover:bg-emerald-500 disabled:opacity-50 text-white font-semibold text-xs flex items-center gap-1.5"
                >
                  <CheckCircle2 className="w-3.5 h-3.5" />
                  Simulate customer payment
                </button>
              )}
              {demoMode && payment && payment.net_amount > 0 && (
                <>
                  <button disabled={busy} onClick={() => act((id) => onSimulateRefund(id, true))} className={QUIET_BUTTON}>Simulate half refund</button>
                  <button disabled={busy} onClick={() => act((id) => onSimulateRefund(id, false))} className={QUIET_BUTTON}>Simulate full refund</button>
                  <button disabled={busy} onClick={() => act((id) => onSimulateDispute(id, 'OPEN'))} className={QUIET_BUTTON}>Simulate dispute</button>
                </>
              )}
              {demoMode && payment?.money_state === 'DISPUTED' && (
                <>
                  <button disabled={busy} onClick={() => act((id) => onSimulateDispute(id, 'WON'))} className={QUIET_BUTTON}>Win dispute</button>
                  <button disabled={busy} onClick={() => act((id) => onSimulateDispute(id, 'LOST'))} className={QUIET_BUTTON}>Lose dispute</button>
                </>
              )}
              <button onClick={onClose} className={QUIET_BUTTON}>Close</button>
            </div>
          </div>
        )}
      </div>
    </div>
  );
};

const DecisionTab: React.FC<{ detail: CaseDetail }> = ({ detail }) => {
  const { receipt } = detail;
  const refs = detail.reference_ids;
  return (
    <>
      <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
        <Facts
          title="Payment"
          items={[
            ['Amount', formatMoney(detail.amount, detail.currency)],
            ['Provider', PROVIDER_LABELS[detail.provider]],
            ['Method', detail.payment_method ?? '—'],
            ['Failure reason', formatLabel(detail.failure_reason)],
            ['Reference', refs.payment_id ?? refs.subscription_id ?? refs.order_id ?? '—'],
            ['Customer', detail.customer.masked_email ?? detail.customer.masked_phone ?? '—'],
            ['Contacted', `${detail.contact_count} of ${detail.max_contacts} times`],
            ['Fraud risk', formatLabel(detail.fraud_level)],
            ['Dispute', detail.customer.disputed ? 'Yes: recovery is paused' : 'None'],
          ]}
        />
        <Facts
          title="Recommendation"
          items={[
            ['Action', formatLabel(detail.recommended_action)],
            ['Cause', formatLabel(detail.failure_category)],
            ['Recovery score', formatPercent(detail.recoverability, 0)],
            ['Confidence', formatLabel(detail.confidence)],
            ['Expected net value', formatMoney(detail.expected_net_value, detail.currency)],
            ['Scored by', detail.model_version ?? '—'],
          ]}
        />
      </div>

      <FraudReasons caseData={detail} />

      {receipt && receipt.alternatives_considered.length > 0 && (
        <div className={PANEL}>
          <h3 className={HEADING}>Options compared</h3>
          <table className="w-full text-left text-xs font-mono mt-2">
            <thead className="text-slate-500 text-[10px] uppercase">
              <tr>
                <th className="py-1.5">Action</th>
                <th className="py-1.5">Expected net value</th>
                <th className="py-1.5">Result</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-800/60 text-slate-300">
              <tr className="text-white font-semibold">
                <td className="py-2">{formatLabel(receipt.proposed_action)}</td>
                <td className="py-2 text-emerald-400">{formatMoney(detail.expected_net_value, detail.currency)}</td>
                <td className="py-2">Chosen: highest value</td>
              </tr>
              {receipt.alternatives_considered.map((alt) => (
                <tr key={alt.action}>
                  <td className="py-2">{formatLabel(alt.action)}</td>
                  <td className="py-2">{formatMoney(alt.expected_net_value, detail.currency)}</td>
                  <td className="py-2 text-slate-400">Not chosen</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}

      {receipt ? (
        <SafetyGateList checks={receipt.policy_checks} />
      ) : (
        <p className="text-xs text-slate-400">No action was proposed for this case, so there is no decision receipt.</p>
      )}

      {receipt && (
        <div className={PANEL}>
          <h3 className={HEADING}>AI explanation</h3>
          <p className="text-xs text-slate-300 leading-relaxed whitespace-pre-line mt-2">
            {receipt.narrative ?? narrativeFallback(receipt.failure_reason)}
          </p>
        </div>
      )}
    </>
  );
};

export const narrativeFallback = (reason: string | null) =>
  reason === 'LLM_NOT_CONFIGURED'
    ? 'Not written: no LLM key is set. The decision above does not depend on it.'
    : 'Not written: the LLM call failed. The decision above does not depend on it.';

const ActionsTab: React.FC<{ detail: CaseDetail }> = ({ detail }) => (
  <>
    {detail.actions.length === 0 && <p className="text-xs text-slate-400">No action has been taken on this case.</p>}
    {detail.actions.map((a) => (
      <div key={a.id} className={PANEL}>
        <div className="flex items-center justify-between gap-3 text-xs">
          <span className="font-semibold text-white">{formatLabel(a.action_type)}</span>
          <span className="font-mono text-[10px] text-slate-400">
            {formatLabel(a.status)} · {formatDateTime(a.created_at)}
          </span>
        </div>
        {a.subject && <p className="text-xs text-slate-300 mt-2">Subject: {a.subject}</p>}
        {a.script && <p className="text-xs text-slate-300 mt-2">{a.script}</p>}
        {a.link_url && (
          <p className="text-xs text-indigo-300 font-mono mt-2 flex items-center gap-1.5">
            <ExternalLink className="w-3 h-3" />
            {a.link_url}
          </p>
        )}
        {a.note && <p className="text-[11px] text-slate-500 mt-2">{a.note}</p>}
      </div>
    ))}
    {detail.receipt?.email_draft && (
      <div className={PANEL}>
        <h3 className={HEADING}>AI email draft (not sent)</h3>
        <p className="text-xs text-slate-200 mt-2 font-semibold">{detail.receipt.email_draft.subject}</p>
        <p className="text-xs text-slate-300 mt-1 whitespace-pre-line">{detail.receipt.email_draft.body}</p>
      </div>
    )}
  </>
);
