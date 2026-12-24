import React from 'react';
import { RecoveryCase } from '../../types';
import { formatINR, formatMoney, formatLabel, formatPercent, formatRelativeTime } from '../../lib/formatters';
import { ShieldCheck } from 'lucide-react';

interface ApprovalCenterScreenProps {
  cases: RecoveryCase[];
  approvalThreshold: number;
  canApprove: boolean;
  onReview: (caseId: string) => void;
  onSelectCase: (caseId: string) => void;
}

export const ApprovalCenterScreen: React.FC<ApprovalCenterScreenProps> = ({
  cases,
  approvalThreshold,
  canApprove,
  onReview,
  onSelectCase,
}) => {
  const pending = cases.filter((c) => c.status === 'APPROVAL_REQUIRED');

  return (
    <div id="approval-center-screen" className="space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-4 pb-3 border-b border-slate-800/80">
        <div>
          <h1 className="text-xl font-bold text-white tracking-tight">Approvals</h1>
          <p className="text-xs text-slate-400 mt-0.5">Actions above {formatINR(approvalThreshold)}, or with a medium fraud risk, wait here for {canApprove ? 'you or another approver' : 'an approver. Your role cannot approve'}.</p>
        </div>
        <div className="px-3 py-1.5 rounded-md bg-[#090D16] border border-slate-800 font-mono text-xs text-slate-400">
          Pending value:{' '}
          <span className="font-bold text-amber-400 text-sm">{formatINR(pending.reduce((sum, c) => sum + (c.amount_inr ?? 0), 0))}</span>
        </div>
      </div>

      {pending.length === 0 ? (
        <div className="p-10 rounded-lg border border-slate-800 bg-[#0E131F] text-center space-y-2">
          <ShieldCheck className="w-6 h-6 text-emerald-400 mx-auto" />
          <h3 className="text-sm font-semibold text-slate-200">Nothing is waiting for approval</h3>
        </div>
      ) : (
        <div className="rounded-lg border border-slate-800 bg-[#0E131F] overflow-x-auto">
          <table className="w-full text-left text-xs">
            <thead className="bg-[#090D16] text-slate-400 uppercase border-b border-slate-800 text-[10px] font-mono">
              <tr>
                {['Case', 'Amount', 'Proposed action', 'Cause', 'Recovery score', 'Waiting', ''].map((h) => (
                  <th key={h} className="py-2.5 px-3">{h}</th>
                ))}
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-800/80 font-mono">
              {pending.map((c) => (
                <tr
                  key={c.id}
                  id={`approval-row-${c.id}`}
                  onClick={() => onSelectCase(c.id)}
                  className="hover:bg-slate-800/40 cursor-pointer"
                >
                  <td className="py-2.5 px-3 font-bold text-white text-[11px]">{c.id}</td>
                  <td className="py-2.5 px-3 font-bold text-amber-300">{formatMoney(c.amount, c.currency)}</td>
                  <td className="py-2.5 px-3 text-slate-200">{formatLabel(c.recommended_action)}</td>
                  <td className="py-2.5 px-3 text-slate-300">{formatLabel(c.failure_category)}</td>
                  <td className="py-2.5 px-3 text-slate-200">{formatPercent(c.recoverability, 0)}</td>
                  <td className="py-2.5 px-3 text-slate-400">{formatRelativeTime(c.updated_at)}</td>
                  <td className="py-2.5 px-3 text-right">
                    {canApprove && (
                      <button
                        onClick={(e) => {
                          e.stopPropagation();
                          onReview(c.id);
                        }}
                        className="px-3 py-1 rounded bg-amber-600 hover:bg-amber-500 text-white font-semibold"
                      >
                        Review
                      </button>
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
};
