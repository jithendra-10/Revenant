import React, { useState, useMemo } from 'react';
import { RecoveryCase, RECOVERED_STATUSES } from '../../types';
import {
  downloadFile,
  formatINR,
  formatLabel,
  formatMoney,
  formatPercent,
  formatRelativeTime,
  PROVIDER_LABELS,
  toCSV,
} from '../../lib/formatters';
import { StatusBadge, PipelineBadge } from '../common/StatusBadge';
import {
  Filter,
  Download,
  ArrowUpDown,
} from 'lucide-react';

interface RecoveryQueueScreenProps {
  cases: RecoveryCase[];
  approvalThreshold: number;
  onSelectCase: (caseId: string) => void;
  searchQuery: string;
}

export const RecoveryQueueScreen: React.FC<RecoveryQueueScreenProps> = ({
  cases,
  approvalThreshold,
  onSelectCase,
  searchQuery,
}) => {
  const [activeTab, setActiveTab] = useState<string>('ALL');
  const [selectedProvider, setSelectedProvider] = useState<string>('ALL');
  const [selectedMethod, setSelectedMethod] = useState<string>('ALL');
  const [selectedFailureCategory, setSelectedFailureCategory] = useState<string>('ALL');
  const [selectedAction, setSelectedAction] = useState<string>('ALL');
  const [amountRange, setAmountRange] = useState<string>('ALL');
  const [sortBy, setSortBy] = useState<'EV' | 'AMOUNT' | 'SCORE' | 'AGE'>('EV');

  const tabs = [
    { id: 'ALL', label: 'All Cases', count: cases.length },
    {
      id: 'PAYMENT_FAILURE',
      label: 'Payment Failure',
      count: cases.filter((c) => c.pipeline === 'PAYMENT_FAILURE').length,
    },
    {
      id: 'CHECKOUT_ABANDONMENT',
      label: 'Checkout Abandonment',
      count: cases.filter((c) => c.pipeline === 'CHECKOUT_ABANDONMENT').length,
    },
    {
      id: 'MANDATE_FAILURE',
      label: 'Mandate Failure',
      count: cases.filter((c) => c.pipeline === 'MANDATE_FAILURE').length,
    },
    {
      id: 'APPROVAL_REQUIRED',
      label: 'Approval Required',
      count: cases.filter((c) => c.status === 'APPROVAL_REQUIRED').length,
    },
    {
      id: 'IN_PROGRESS',
      label: 'Waiting for payment',
      count: cases.filter((c) => ['ACTION_EXECUTED', 'PAYMENT_PENDING'].includes(c.status)).length,
    },
    {
      id: 'RECOVERED',
      label: 'Recovered',
      count: cases.filter((c) => RECOVERED_STATUSES.includes(c.status)).length,
    },
    {
      id: 'SUPPRESSED',
      label: 'No action needed',
      count: cases.filter((c) => c.status === 'SUPPRESSED').length,
    },
  ];

  const filteredCases = useMemo(() => {
    return cases.filter((c) => {
      // Tab filter
      if (activeTab === 'PAYMENT_FAILURE' && c.pipeline !== 'PAYMENT_FAILURE') return false;
      if (activeTab === 'CHECKOUT_ABANDONMENT' && c.pipeline !== 'CHECKOUT_ABANDONMENT') return false;
      if (activeTab === 'MANDATE_FAILURE' && c.pipeline !== 'MANDATE_FAILURE') return false;
      if (activeTab === 'APPROVAL_REQUIRED' && c.status !== 'APPROVAL_REQUIRED') return false;
      if (activeTab === 'IN_PROGRESS' && !['ACTION_EXECUTED', 'PAYMENT_PENDING'].includes(c.status)) return false;
      if (activeTab === 'RECOVERED' && !RECOVERED_STATUSES.includes(c.status)) return false;
      if (activeTab === 'SUPPRESSED' && c.status !== 'SUPPRESSED') return false;

      // Provider
      if (selectedProvider !== 'ALL' && c.provider !== selectedProvider) return false;

      // Payment method
      if (selectedMethod !== 'ALL' && c.payment_method !== selectedMethod) return false;

      // Failure Category
      if (selectedFailureCategory !== 'ALL' && c.failure_category !== selectedFailureCategory) return false;

      // Recommended action
      if (selectedAction !== 'ALL' && c.recommended_action !== selectedAction) return false;

      // Amount Range
      // No rupee rate means it always needs approval.
      const needsApproval = c.amount_inr == null || c.amount_inr > approvalThreshold;
      if (amountRange === 'AUTOMATIC' && needsApproval) return false;
      if (amountRange === 'APPROVAL' && !needsApproval) return false;

      // Search Query
      if (searchQuery.trim()) {
        const q = searchQuery.toLowerCase();
        const fields = [c.id, c.customer.masked_email, ...Object.values(c.reference_ids)];
        if (!fields.some((f) => f?.toLowerCase().includes(q))) return false;
      }

      return true;
    });
  }, [
    cases,
    activeTab,
    selectedProvider,
    selectedMethod,
    selectedFailureCategory,
    selectedAction,
    amountRange,
    approvalThreshold,
    searchQuery,
  ]);

  const sortedCases = useMemo(() => {
    return [...filteredCases].sort((a, b) => {
      if (sortBy === 'EV') return (b.expected_net_value_inr ?? 0) - (a.expected_net_value_inr ?? 0);
      if (sortBy === 'AMOUNT') return (b.amount_inr ?? 0) - (a.amount_inr ?? 0);
      if (sortBy === 'SCORE') return (b.recoverability ?? 0) - (a.recoverability ?? 0);
      if (sortBy === 'AGE') return new Date(b.created_at).getTime() - new Date(a.created_at).getTime();
      return 0;
    });
  }, [filteredCases, sortBy]);

  // Offer only the values that are present, so no filter is a dead end.
  const distinct = (pick: (c: RecoveryCase) => string | null): string[] =>
    Array.from(new Set<string>(cases.map(pick).filter((v) => v !== null))).sort();
  const providers = distinct((c) => c.provider);
  const methods = distinct((c) => c.payment_method);
  const causes = distinct((c) => c.failure_category);
  const actions = distinct((c) => c.recommended_action);

  const exportCSV = () =>
    downloadFile(
      `revenant_cases_${Date.now()}.csv`,
      toCSV([
        ['Case ID', 'Provider', 'Pipeline', 'Customer', 'Currency', 'Amount', 'Score', 'Expected value', 'Cause', 'Action', 'Status', 'Created at'],
        ...sortedCases.map((c) => [
          c.id, c.provider, c.pipeline, c.customer.masked_email, c.currency, c.amount, c.recoverability, c.expected_net_value,
          c.failure_category, c.recommended_action, c.status, c.created_at,
        ]),
      ]),
      'text/csv',
    );

  return (
    <div id="recovery-queue-screen" className="space-y-4 animate-in fade-in duration-150">
      {/* Primary Pipeline Tabs */}
      <div className="flex items-center gap-1 overflow-x-auto pb-1 border-b border-slate-800 scrollbar-none">
        {tabs.map((tab) => {
          const isActive = activeTab === tab.id;
          return (
            <button
              key={tab.id}
              id={`tab-queue-${tab.id.toLowerCase()}`}
              onClick={() => setActiveTab(tab.id)}
              className={`px-3 py-1.5 rounded-md text-xs font-medium whitespace-nowrap transition-colors flex items-center gap-2 ${
                isActive
                  ? 'bg-slate-800 text-white font-semibold shadow-xs'
                  : 'bg-transparent text-slate-400 hover:text-slate-200 hover:bg-slate-800/40'
              }`}
            >
              <span>{tab.label}</span>
              <span
                className={`text-[10px] font-mono px-1.5 py-0.2 rounded ${
                  isActive ? 'bg-slate-700 text-white' : 'bg-slate-800/80 text-slate-400'
                }`}
              >
                {tab.count}
              </span>
            </button>
          );
        })}
      </div>

      {/* Filter Bar & Controls */}
      <div className="p-3 rounded-lg bg-[#0E131F] border border-slate-800 flex flex-wrap items-center justify-between gap-3 text-xs">
        <div className="flex flex-wrap items-center gap-2">
          <div className="flex items-center gap-1.5 text-slate-500 font-semibold text-[10px] uppercase font-mono">
            <Filter className="w-3.5 h-3.5" />
            <span>Filters:</span>
          </div>

          {/* Provider */}
          <select
            value={selectedProvider}
            onChange={(e) => setSelectedProvider(e.target.value)}
            className="bg-slate-900 border border-slate-800 rounded-md px-2 py-1 text-slate-300 focus:outline-none focus:border-slate-600 cursor-pointer text-xs font-medium"
          >
            <option value="ALL">Provider: All</option>
            {providers.map((v) => (
              <option key={v} value={v}>{PROVIDER_LABELS[v]}</option>
            ))}
          </select>

          {/* Payment Method Selector */}
          <select
            value={selectedMethod}
            onChange={(e) => setSelectedMethod(e.target.value)}
            className="bg-slate-900 border border-slate-800 rounded-md px-2 py-1 text-slate-300 focus:outline-none focus:border-slate-600 cursor-pointer text-xs font-medium"
          >
            <option value="ALL">Method: All</option>
            {methods.map((v) => (
              <option key={v} value={v}>{v}</option>
            ))}
          </select>

          {/* Failure Category Selector */}
          <select
            value={selectedFailureCategory}
            onChange={(e) => setSelectedFailureCategory(e.target.value)}
            className="bg-slate-900 border border-slate-800 rounded-md px-2 py-1 text-slate-300 focus:outline-none focus:border-slate-600 cursor-pointer text-xs font-medium"
          >
            <option value="ALL">Cause: All</option>
            {causes.map((v) => (
              <option key={v} value={v}>{formatLabel(v)}</option>
            ))}
          </select>

          {/* Recommended Action */}
          <select
            value={selectedAction}
            onChange={(e) => setSelectedAction(e.target.value)}
            className="bg-slate-900 border border-slate-800 rounded-md px-2 py-1 text-slate-300 focus:outline-none focus:border-slate-600 cursor-pointer text-xs font-medium"
          >
            <option value="ALL">Action: All</option>
            {actions.map((v) => (
              <option key={v} value={v}>{formatLabel(v)}</option>
            ))}
          </select>

          {/* Amount range */}
          <select
            value={amountRange}
            onChange={(e) => setAmountRange(e.target.value)}
            className="bg-slate-900 border border-slate-800 rounded-md px-2 py-1 text-slate-300 focus:outline-none focus:border-slate-600 cursor-pointer text-xs font-medium"
          >
            <option value="ALL">Amount: All</option>
            <option value="AUTOMATIC">Up to {formatINR(approvalThreshold)}</option>
            <option value="APPROVAL">Above {formatINR(approvalThreshold)} (needs approval)</option>
          </select>
        </div>

        {/* Right side Sort & Export */}
        <div className="flex items-center gap-2">
          <div className="flex items-center gap-1 bg-slate-900 border border-slate-800 rounded-md px-2 py-1">
            <ArrowUpDown className="w-3 h-3 text-slate-500" />
            <span className="text-slate-500 text-[10px] uppercase font-mono">Sort:</span>
            <select
              value={sortBy}
              onChange={(e) => setSortBy(e.target.value as any)}
              className="bg-transparent text-slate-200 font-medium focus:outline-none cursor-pointer text-xs"
            >
              <option value="EV" className="bg-slate-900">Expected Value (EV)</option>
              <option value="AMOUNT" className="bg-slate-900">Amount (High to Low)</option>
              <option value="SCORE" className="bg-slate-900">Recoverability %</option>
              <option value="AGE" className="bg-slate-900">Most Recent</option>
            </select>
          </div>

          <button
            onClick={exportCSV}
            className="flex items-center gap-1 px-2.5 py-1 bg-slate-800 hover:bg-slate-700 text-slate-200 font-medium rounded-md transition text-xs border border-slate-700"
          >
            <Download className="w-3 h-3 text-slate-400" />
            <span>Export CSV</span>
          </button>
        </div>
      </div>

      {/* Main Table */}
      <div className="rounded-lg border border-slate-800 bg-[#0E131F] overflow-hidden">
        <div className="overflow-x-auto">
          <table className="w-full text-left text-xs">
            <thead className="bg-[#090D16] text-slate-400 uppercase tracking-wider font-semibold border-b border-slate-800 text-[10px] font-mono">
              <tr>
                <th className="py-2.5 px-3.5">Case ID</th>
                <th className="py-2.5 px-3">Provider</th>
                <th className="py-2.5 px-3">Pipeline</th>
                <th className="py-2.5 px-3">Customer Identifier</th>
                <th className="py-2.5 px-3">Amount</th>
                <th className="py-2.5 px-3">Recoverability</th>
                <th className="py-2.5 px-3">Expected Net</th>
                <th className="py-2.5 px-3">Root Cause Diagnosis</th>
                <th className="py-2.5 px-3">Proposed Action</th>
                <th className="py-2.5 px-3">State</th>
                <th className="py-2.5 px-3.5 text-right">Age</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-800/60 font-sans">
              {sortedCases.length === 0 ? (
                <tr>
                  <td colSpan={11} className="py-12 text-center text-slate-500 font-mono text-xs">
                    No cases match the selected filters or search criteria.
                  </td>
                </tr>
              ) : (
                sortedCases.map((c) => (
                  <tr
                    key={c.id}
                    id={`queue-row-${c.id}`}
                    onClick={() => onSelectCase(c.id)}
                    className="hover:bg-slate-800/40 cursor-pointer transition-colors group"
                  >
                    <td className="py-2.5 px-3.5 font-mono font-semibold text-slate-200 group-hover:text-indigo-400 transition">
                      {c.id}
                    </td>

                    <td className="py-2.5 px-3 text-slate-300">{PROVIDER_LABELS[c.provider]}</td>

                    <td className="py-2.5 px-3">
                      <PipelineBadge pipeline={c.pipeline} size="sm" />
                    </td>

                    <td className="py-2.5 px-3">
                      <div className="text-[11px] font-mono text-slate-300 truncate max-w-[160px]">
                        {c.customer.masked_email ?? c.customer.masked_phone ?? '—'}
                      </div>
                    </td>

                    <td className="py-2.5 px-3 font-mono font-semibold text-white">
                      {formatMoney(c.amount, c.currency)}
                    </td>

                    <td className="py-2.5 px-3">
                      <div className="flex items-center gap-2">
                        <span className="font-mono font-semibold text-slate-200 text-xs">
                          {formatPercent(c.recoverability, 0)}
                        </span>
                      </div>
                    </td>

                    <td className="py-2.5 px-3 font-mono font-semibold text-emerald-400">
                      {formatMoney(c.expected_net_value, c.currency)}
                    </td>

                    <td className="py-2.5 px-3">
                      <span className="text-[10px] text-slate-300 font-mono block truncate max-w-[140px]">
                        {formatLabel(c.failure_category)}
                      </span>
                      <span className="text-[10px] text-slate-500 font-mono truncate block max-w-[140px]">
                        {c.payment_method ?? '—'}
                      </span>
                    </td>

                    <td className="py-2.5 px-3">
                      <span className="px-2 py-0.5 rounded bg-slate-900 text-slate-200 border border-slate-700 text-[10px] font-mono whitespace-nowrap">
                        {formatLabel(c.recommended_action)}
                      </span>
                    </td>

                    <td className="py-2.5 px-3">
                      <StatusBadge status={c.status} size="sm" />
                    </td>

                    <td className="py-2.5 px-3.5 text-right text-slate-500 text-[10px] font-mono whitespace-nowrap">
                      {formatRelativeTime(c.created_at)}
                    </td>

                  </tr>
                ))
              )}
            </tbody>
          </table>
        </div>
      </div>
    </div>
  );
};
