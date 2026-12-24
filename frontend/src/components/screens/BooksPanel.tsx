import React, { useState } from 'react';
import { CurrencyBalance, ReconciliationRun, WorkItem } from '../../types';
import { formatDateTime, formatLabel, formatMoney, PROVIDER_LABELS } from '../../lib/formatters';
import { CheckCircle2, Scale } from 'lucide-react';

interface BooksPanelProps {
  balances: CurrencyBalance[];
  reconciliation: ReconciliationRun | null;
  queue: WorkItem[];
  canOperate: boolean;
  onReconcile: () => Promise<void>;
  onRetry: (item: WorkItem) => Promise<void>;
  onSelectCaseId: (caseId: string) => void;
}

const PANEL = 'rounded-lg border border-slate-800 bg-[#0E131F] p-4 space-y-3 text-xs';
const HEADING = 'text-sm font-bold text-white';
const BUTTON =
  'px-3 py-1.5 rounded-md bg-slate-800 hover:bg-slate-700 border border-slate-700 text-slate-200 font-semibold disabled:opacity-50';

export const BooksPanel: React.FC<BooksPanelProps> = ({
  balances,
  reconciliation,
  queue,
  canOperate,
  onReconcile,
  onRetry,
  onSelectCaseId,
}) => {
  const [busy, setBusy] = useState(false);
  const act = async (action: () => Promise<void>) => {
    setBusy(true);
    await action();
    setBusy(false);
  };
  const failed = queue.filter((item) => item.status === 'failed');
  const waiting = queue.filter((item) => item.status !== 'failed');

  return (
    <div className="grid grid-cols-1 xl:grid-cols-2 gap-5 items-start">
      <section id="reconciliation-panel" className={PANEL}>
        <div className="flex items-center justify-between gap-3">
          <h2 className={HEADING}>Check with the providers</h2>
          {canOperate && (
            <button id="btn-reconcile" disabled={busy} onClick={() => act(onReconcile)} className={BUTTON}>
              Check now
            </button>
          )}
        </div>
        {!reconciliation && <p className="text-slate-400">Not checked yet. It also runs by itself once a day.</p>}
        {reconciliation && (
          <p className="text-slate-400">
            {formatDateTime(reconciliation.started_at)}: {reconciliation.checked} checked
            {reconciliation.not_checked > 0 && `, ${reconciliation.not_checked} could not be checked`}.
          </p>
        )}
        {reconciliation?.issues.length === 0 && (
          <p className="flex items-center gap-2 text-emerald-300">
            <CheckCircle2 className="w-3.5 h-3.5" /> No differences found.
          </p>
        )}
        <ul className="space-y-2">
          {reconciliation?.issues.map((issue, index) => (
            <li key={index} className="p-3 rounded-md bg-amber-950/30 border border-amber-900 space-y-1">
              <div className="font-semibold text-amber-200">
                {formatLabel(issue.kind)}
                {issue.provider && ` (${PROVIDER_LABELS[issue.provider]})`}
              </div>
              <div className="text-slate-300">{issue.detail}</div>
              {issue.currency && (
                <div className="font-mono text-slate-400">
                  Ours {formatMoney(issue.ours, issue.currency)}, theirs {formatMoney(issue.theirs, issue.currency)}
                </div>
              )}
              {issue.case_id && (
                <button onClick={() => onSelectCaseId(issue.case_id!)} className="font-mono text-indigo-400 hover:text-indigo-300 break-all text-left">
                  {issue.case_id}
                </button>
              )}
            </li>
          ))}
        </ul>
      </section>

      <section id="balances-panel" className={PANEL}>
        <h2 className={HEADING}>Account balances</h2>
        {balances.length === 0 && <p className="text-slate-400">No money has moved yet.</p>}
        {balances.map(({ currency, accounts, balanced }) => (
          <div key={currency} className="space-y-1">
            <div className="flex items-center justify-between">
              <span className="font-bold text-slate-200">{currency}</span>
              <span className={`flex items-center gap-1.5 ${balanced ? 'text-emerald-300' : 'text-rose-300 font-bold'}`}>
                <Scale className="w-3.5 h-3.5" /> {balanced ? 'Balanced' : 'Does not balance'}
              </span>
            </div>
            <table className="w-full font-mono">
              <tbody className="divide-y divide-slate-800/60">
                {accounts.map(({ account, balance }) => (
                  <tr key={account}>
                    <td className="py-1.5 text-slate-400">{formatLabel(account)}</td>
                    <td className="py-1.5 text-right text-slate-200">{formatMoney(balance, currency)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        ))}
      </section>

      <section id="queue-panel" className={`${PANEL} xl:col-span-2`}>
        <h2 className={HEADING}>Queued work</h2>
        <p className="text-slate-400">
          {waiting.length} waiting, {failed.length} failed and need a person.
        </p>
        {queue.length > 0 && (
          <ul className="divide-y divide-slate-800/80 max-h-72 overflow-y-auto">
            {[...failed, ...waiting].map((item) => (
              <li key={item.id} className="py-2 flex flex-wrap items-center justify-between gap-3">
                <div>
                  <span className="text-slate-200">{formatLabel(item.name.replace(/\./g, ' '))}</span>
                  <span className="text-slate-500">
                    {item.last_error && ` · ${/^[A-Z_]+$/.test(item.last_error) ? formatLabel(item.last_error) : item.last_error}`}
                    {item.next_attempt_at && ` · next try ${formatDateTime(item.next_attempt_at)}`}
                  </span>
                </div>
                {canOperate && item.status === 'failed' && (
                  <button disabled={busy} onClick={() => act(() => onRetry(item))} className={BUTTON}>
                    Try again
                  </button>
                )}
              </li>
            ))}
          </ul>
        )}
      </section>
    </div>
  );
};
