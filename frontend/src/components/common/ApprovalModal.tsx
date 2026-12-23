import React, { useState } from 'react';
import { RecoveryCase } from '../../types';
import { formatINR, formatMoney, formatLabel, formatPercent } from '../../lib/formatters';
import { FraudReasons } from './FraudReasons';
import { ShieldAlert, CheckCircle, XCircle, X } from 'lucide-react';

interface ApprovalModalProps {
  caseData: RecoveryCase;
  approvalThreshold: number;
  username: string;
  onClose: () => void;
  onApprove: (caseId: string, note: string) => void;
  onReject: (caseId: string, reason: string) => void;
}

const Fact: React.FC<{ label: string; value: string }> = ({ label, value }) => (
  <div className="p-2.5 rounded-md bg-[#090D16] border border-slate-800">
    <div className="text-[10px] text-slate-500 uppercase font-mono">{label}</div>
    <div className="text-xs font-semibold text-white font-mono mt-0.5 break-words">{value}</div>
  </div>
);

export const ApprovalModal: React.FC<ApprovalModalProps> = ({
  caseData,
  approvalThreshold,
  username,
  onClose,
  onApprove,
  onReject,
}) => {
  const [decision, setDecision] = useState<'APPROVE' | 'REJECT'>('APPROVE');
  const [note, setNote] = useState('');
  const isWaiting = caseData.status === 'APPROVAL_REQUIRED';
  const isAboveLimit = caseData.amount_inr == null || caseData.amount_inr > approvalThreshold;
  const canSubmit = isWaiting && note.trim() !== '';

  const confirm = () => {
    if (decision === 'APPROVE') onApprove(caseData.id, note.trim());
    else onReject(caseData.id, note.trim());
    onClose();
  };

  return (
    <div id="approval-modal-overlay" className="fixed inset-0 z-50 bg-black/80 flex items-center justify-center p-4 overflow-y-auto">
      <div
        role="dialog"
        aria-modal="true"
        aria-labelledby="approval-title"
        className="w-full max-w-2xl bg-[#0E131F] border border-slate-700 rounded-lg shadow-2xl my-8"
      >
        <div className="px-5 py-3.5 bg-[#090D16] border-b border-slate-800 flex items-center justify-between rounded-t-lg">
          <div className="flex items-center gap-3">
            <ShieldAlert className="w-5 h-5 text-amber-300" />
            <div>
              <h3 id="approval-title" className="text-sm font-semibold text-white">Review recovery action</h3>
              <p className="text-[11px] text-slate-400 font-mono">{caseData.id}</p>
            </div>
          </div>
          <button onClick={onClose} aria-label="Close" className="text-slate-400 hover:text-slate-200 p-1.5 rounded-md hover:bg-slate-800">
            <X className="w-4 h-4" />
          </button>
        </div>

        <div className="p-5 space-y-4">
          {(isAboveLimit || !isWaiting) && (
          <p className="p-3 rounded-md bg-amber-950/30 border border-amber-800/80 text-amber-200 text-xs">
            {isWaiting
              ? caseData.amount_inr == null
                ? `This case is for ${formatMoney(caseData.amount, caseData.currency)}. There is no rupee rate for ${caseData.currency}, so a person must approve it.`
                : `This case is for ${formatMoney(caseData.amount, caseData.currency)}${
                    caseData.currency === 'INR' ? '' : ` (about ${formatINR(caseData.amount_inr)})`
                  }. Amounts above ${formatINR(approvalThreshold)} need a person to approve them.`
              : `This case is no longer waiting for approval (${formatLabel(caseData.status)}).`}
          </p>
          )}
          <FraudReasons caseData={caseData} />

          <div className="grid grid-cols-2 sm:grid-cols-4 gap-2.5">
            <Fact label="Expected net" value={formatMoney(caseData.expected_net_value, caseData.currency)} />
            <Fact label="Recovery score" value={formatPercent(caseData.recoverability, 0)} />
            <Fact label="Cause" value={formatLabel(caseData.failure_category)} />
            <Fact label="Proposed action" value={formatLabel(caseData.recommended_action)} />
          </div>

          <div className="grid grid-cols-2 gap-2">
            {([
              ['APPROVE', 'Approve', 'Carry out the action now', CheckCircle, 'border-emerald-500/80 bg-emerald-950/40', 'text-emerald-400'],
              ['REJECT', 'Reject', 'Stop recovery for this case', XCircle, 'border-rose-500/80 bg-rose-950/40', 'text-rose-400'],
            ] as const).map(([value, title, hint, Icon, active, tint]) => (
              <button
                key={value}
                type="button"
                aria-pressed={decision === value}
                onClick={() => setDecision(value)}
                className={`p-2.5 rounded-md border text-left flex items-center gap-2 ${
                  decision === value ? active : 'bg-[#090D16] border-slate-800'
                }`}
              >
                <Icon className={`w-4 h-4 ${decision === value ? tint : 'text-slate-500'}`} />
                <span>
                  <span className="block text-xs font-semibold text-slate-200">{title}</span>
                  <span className="block text-[10px] text-slate-400">{hint}</span>
                </span>
              </button>
            ))}
          </div>

          <label className="block space-y-1">
            <span className="text-[11px] font-medium text-slate-300">Reason (saved in the audit log)</span>
            <textarea
              id="approval-note"
              value={note}
              onChange={(e) => setNote(e.target.value)}
              rows={2}
              className="w-full bg-[#090D16] border border-slate-800 rounded-md p-2 text-xs text-slate-200 focus:outline-none focus:border-slate-600 resize-none"
            />
          </label>
        </div>

        <div className="px-5 py-3 bg-[#090D16] border-t border-slate-800 flex items-center justify-between rounded-b-lg">
          <span className="text-[10px] text-slate-500">Recorded as {username}.</span>
          <div className="flex items-center gap-2">
            <button onClick={onClose} className="px-3 py-1.5 rounded-md text-xs text-slate-400 hover:text-slate-200 hover:bg-slate-800">
              Cancel
            </button>
            <button
              id="btn-confirm-approval-decision"
              onClick={confirm}
              disabled={!canSubmit}
              className={`px-4 py-1.5 rounded-md text-xs font-semibold text-white disabled:opacity-40 disabled:cursor-not-allowed ${
                decision === 'APPROVE' ? 'bg-emerald-600 hover:bg-emerald-500' : 'bg-rose-600 hover:bg-rose-500'
              }`}
            >
              {decision === 'APPROVE' ? 'Approve action' : 'Reject action'}
            </button>
          </div>
        </div>
      </div>
    </div>
  );
};
