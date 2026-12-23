import React, { useState } from 'react';
import { LedgerEntry } from '../../types';
import { downloadFile, formatDateTime, formatINR, formatLabel, formatMoney, PROVIDER_LABELS, toCSV } from '../../lib/formatters';
import { PipelineBadge } from '../common/StatusBadge';
import {
  Download,
  ShieldCheck,
} from 'lucide-react';

const MONEY_STATES: Record<LedgerEntry['money_state'], string> = {
  KEPT: 'Kept',
  PARTLY_REFUNDED: 'Partly refunded',
  REFUNDED: 'Refunded',
  DISPUTED: 'In dispute',
  CHARGED_BACK: 'Charged back',
};

interface RecoveryLedgerScreenProps {
  ledgerEntries: LedgerEntry[];
  onSelectCaseId: (caseId: string) => void;
  /** Balances, reconciliation and queued work. */
  children: React.ReactNode;
}

export const RecoveryLedgerScreen: React.FC<RecoveryLedgerScreenProps> = ({
  ledgerEntries,
  onSelectCaseId,
  children,
}) => {
  const [pipelineFilter, setPipelineFilter] = useState<string>('ALL');
  const [searchQuery, setSearchQuery] = useState<string>('');

  const filteredEntries = ledgerEntries.filter((entry) => {
    if (pipelineFilter !== 'ALL' && entry.pipeline !== pipelineFilter) return false;
    if (searchQuery.trim()) {
      const q = searchQuery.toLowerCase();
      const matchesCase = entry.case_id.toLowerCase().includes(q);
      const matchesRef = entry.payment_ref?.toLowerCase().includes(q);
      if (!matchesCase && !matchesRef) return false;
    }
    return true;
  });

  const grossRecovered = filteredEntries.reduce((sum, e) => sum + (e.recovered_amount_inr ?? 0), 0);
  const original = filteredEntries.reduce((sum, e) => sum + (e.original_amount_inr ?? 0), 0);
  const simulatedCount = filteredEntries.filter((e) => e.status === 'SIMULATED').length;
  const netRecovered = filteredEntries.reduce((sum, e) => sum + (e.net_amount_inr ?? 0), 0);
  const tiles: Array<[string, string, string]> = [
    ['Recovered', formatINR(grossRecovered), `Of ${formatINR(original)} owed on these cases`],
    ['Left after refunds and disputes', formatINR(netRecovered), `${formatINR(grossRecovered - netRecovered)} given back, held or lost`],
    ['Confirmed payments', String(filteredEntries.length - simulatedCount), 'Reported by the payment provider'],
    ['Simulated payments', String(simulatedCount), 'From the demo, not real money'],
  ];

  const exportCSV = () =>
    downloadFile(
      `revenant_ledger_${Date.now()}.csv`,
      toCSV([
        ['Ledger ID', 'Case ID', 'Provider', 'Pipeline', 'Payment', 'Currency', 'Original', 'Recovered', 'Refunded', 'Disputed', 'Net', 'Time', 'Action', 'Source', 'Status', 'Money'],
        ...filteredEntries.map((e) => [
          e.id, e.case_id, e.provider, e.pipeline, e.payment_ref, e.currency, e.original_amount, e.recovered_amount,
          e.refunded_amount, e.disputed_amount, e.net_amount,
          e.recovery_timestamp, e.action_taken, e.verification_source, e.status, e.money_state,
        ]),
      ]),
      'text/csv',
    );

  return (
    <div id="recovery-ledger-screen" className="space-y-6 animate-in fade-in duration-200">
      {/* Header */}
      <div className="flex flex-wrap items-center justify-between gap-4 pb-1 border-b border-slate-800/80">
        <div>
          <h1 className="text-xl font-bold text-white tracking-tight">Recovery Ledger</h1>
          <p className="text-xs text-slate-400 mt-0.5">
            Payments received after a recovery action, and what was given back since.
          </p>
        </div>

        <button
          onClick={exportCSV}
          className="flex items-center gap-1.5 px-3 py-1.5 bg-slate-800 hover:bg-slate-700 text-slate-200 font-semibold rounded-md transition text-xs border border-slate-700 font-mono"
        >
          <Download className="w-3.5 h-3.5" />
          <span>Export Ledger (CSV)</span>
        </button>
      </div>

      <div className="grid grid-cols-2 xl:grid-cols-4 gap-3">
        {tiles.map(([label, value, hint]) => (
          <div key={label} className="p-3.5 rounded-lg bg-[#0E131F] border border-slate-800">
            <div className="text-[11px] font-semibold text-slate-400">{label}</div>
            <div className="text-xl font-bold text-white font-mono mt-1">{value}</div>
            <div className="text-[10px] text-slate-500 mt-1">{hint}</div>
          </div>
        ))}
      </div>

      {/* Filters Bar */}
      <div className="flex items-center justify-between gap-3 text-xs font-mono">
        <div className="flex items-center gap-2.5">
          <select
            value={pipelineFilter}
            onChange={(e) => setPipelineFilter(e.target.value)}
            className="bg-[#0E131F] border border-slate-800 rounded-md px-2.5 py-1.5 text-slate-200 focus:outline-none focus:border-slate-600 cursor-pointer text-xs"
          >
            <option value="ALL">All Pipelines</option>
            <option value="PAYMENT_FAILURE">Payment Failure</option>
            <option value="CHECKOUT_ABANDONMENT">Checkout Abandonment</option>
            <option value="MANDATE_FAILURE">Mandate Failure</option>
          </select>

          <input
            type="text"
            placeholder="Search Case ID or Ref..."
            value={searchQuery}
            onChange={(e) => setSearchQuery(e.target.value)}
            className="bg-[#0E131F] border border-slate-800 rounded-md px-3 py-1.5 text-slate-200 focus:outline-none focus:border-slate-600 placeholder:text-slate-600 w-64 text-xs font-sans"
          />
        </div>

        <div className="text-[11px] text-slate-500 font-mono">
          Showing {filteredEntries.length} financial records
        </div>
      </div>

      {/* Ledger Table */}
      <div className="rounded-lg border border-slate-800 bg-[#0E131F] overflow-hidden shadow-lg">
        <div className="overflow-x-auto">
          <table className="w-full text-left text-xs font-mono">
            <thead className="bg-[#090D16] text-slate-400 uppercase tracking-wider font-semibold border-b border-slate-800 text-[10px]">
              <tr>
                <th className="py-2.5 px-3.5">DATE</th>
                <th className="py-2.5 px-3">CASE</th>
                <th className="py-2.5 px-3">PROVIDER</th>
                <th className="py-2.5 px-3">PIPELINE</th>
                <th className="py-2.5 px-3">ORIGINAL</th>
                <th className="py-2.5 px-3">RECOVERED</th>
                <th className="py-2.5 px-3">LEFT</th>
                <th className="py-2.5 px-3">ACTION</th>
                <th className="py-2.5 px-3">CONFIRMATION</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-800/80">
              {filteredEntries.length === 0 && (
                <tr>
                  <td colSpan={9} className="py-10 text-center text-slate-500">No payments recovered yet.</td>
                </tr>
              )}
              {filteredEntries.map((entry) => {

                return (
                  <tr
                    key={entry.id}
                    className="hover:bg-slate-800/40 transition-colors cursor-pointer"
                    onClick={() => onSelectCaseId(entry.case_id)}
                  >
                    <td className="py-2.5 px-3.5 text-slate-400 text-[11px] whitespace-nowrap">
                      {formatDateTime(entry.recovery_timestamp)}
                    </td>

                    <td className="py-2.5 px-3 font-bold text-indigo-400 text-[11px]">
                      {entry.case_id}
                    </td>

                    <td className="py-2.5 px-3 text-slate-300">{PROVIDER_LABELS[entry.provider]}</td>

                    <td className="py-2.5 px-3">
                      <PipelineBadge pipeline={entry.pipeline} size="sm" />
                    </td>

                    <td className="py-2.5 px-3 text-slate-400">
                      {formatMoney(entry.original_amount, entry.currency)}
                    </td>

                    <td className="py-2.5 px-3 font-bold text-emerald-400">
                      {formatMoney(entry.recovered_amount, entry.currency)}
                    </td>

                    <td className="py-2.5 px-3 whitespace-nowrap">
                      <span className="text-slate-100">{formatMoney(entry.net_amount, entry.currency)}</span>
                      {entry.money_state !== 'KEPT' && (
                        <span className="block text-[10px] text-amber-300">{MONEY_STATES[entry.money_state]}</span>
                      )}
                    </td>

                    <td className="py-2.5 px-3 text-slate-200 text-[11px]">
                      {formatLabel(entry.action_taken)}
                    </td>

                    <td className="py-2.5 px-3">
                      {entry.status === 'VERIFIED' ? (
                        <span className="text-[10px] font-bold text-emerald-400 px-2 py-0.5 rounded bg-emerald-950/80 border border-emerald-800 inline-flex items-center gap-1">
                          <ShieldCheck className="w-3 h-3" />
                          <span>VERIFIED</span>
                        </span>
                      ) : (
                        <span className="text-[10px] font-bold text-amber-300 px-2 py-0.5 rounded bg-amber-950/80 border border-amber-800 inline-flex items-center gap-1">
                          <span>SIMULATED</span>
                        </span>
                      )}
                    </td>

                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      </div>

      {children}
    </div>
  );
};

