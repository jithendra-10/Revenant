import React from 'react';
import { SafetyCheck } from '../../types';
import { formatLabel } from '../../lib/formatters';
import { CheckCircle2, XCircle, AlertTriangle, ShieldCheck, ShieldAlert } from 'lucide-react';

interface SafetyGateListProps {
  checks: SafetyCheck[];
}

/** The checks recorded with the decision: those that passed, then the one that stopped it, if any. */
export const SafetyGateList: React.FC<SafetyGateListProps> = ({ checks }) => {
  const passed = checks.filter((c) => c.status === 'PASSED').length;
  const stopped = checks.find((c) => c.status !== 'PASSED');

  return (
    <div id="safety-gate-component" className="rounded-lg border border-slate-800 bg-slate-900/60 p-4">
      <div className="flex items-center justify-between pb-3 border-b border-slate-800/80 mb-3">
        <div className="flex items-center gap-2">
          {stopped ? <ShieldAlert className="w-5 h-5 text-amber-400" /> : <ShieldCheck className="w-5 h-5 text-emerald-400" />}
          <div>
            <h4 className="text-sm font-semibold text-slate-200">Safety gate</h4>
            <p className="text-xs text-slate-400">Fixed rules, checked when the action was proposed. The gate stops at the first failure.</p>
          </div>
        </div>
        <span
          className={`px-2.5 py-1 rounded-full text-xs font-mono font-semibold border ${
            stopped
              ? 'bg-amber-500/10 text-amber-300 border-amber-500/30'
              : 'bg-emerald-500/10 text-emerald-300 border-emerald-500/30'
          }`}
        >
          {stopped ? stopped.name : `All ${passed} passed`}
        </span>
      </div>

      <div className="grid grid-cols-1 md:grid-cols-2 gap-2.5">
        {checks.map((check) => (
          <div
            key={check.id}
            className={`flex items-start gap-2.5 p-2.5 rounded-md border ${
              check.status === 'PASSED'
                ? 'bg-slate-950/40 border-slate-800/80'
                : check.status === 'BLOCKED'
                ? 'bg-rose-950/20 border-rose-800/40'
                : 'bg-amber-950/20 border-amber-800/40'
            }`}
          >
            {check.status === 'PASSED' && <CheckCircle2 className="w-4 h-4 mt-0.5 shrink-0 text-emerald-400" />}
            {check.status === 'BLOCKED' && <XCircle className="w-4 h-4 mt-0.5 shrink-0 text-rose-400" />}
            {check.status === 'WARNING' && <AlertTriangle className="w-4 h-4 mt-0.5 shrink-0 text-amber-400" />}
            <div>
              <div className="text-xs font-semibold text-slate-200">{check.name}</div>
              {check.reason && (
                <p className="text-xs text-slate-400 mt-0.5">
                  {check.status === 'PASSED' ? check.reason : formatLabel(check.reason)}
                </p>
              )}
            </div>
          </div>
        ))}
      </div>
    </div>
  );
};
