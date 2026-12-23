import React, { useState } from 'react';
import { AuditEvent, AuditVerification } from '../../types';
import { apiClient } from '../../services/apiClient';
import { downloadFile, formatDateTime, toCSV } from '../../lib/formatters';
import { ChevronDown, ChevronRight, Download, Filter, ShieldAlert, ShieldCheck } from 'lucide-react';

interface AuditLogScreenProps {
  auditEvents: AuditEvent[];
  onSelectCaseId: (caseId: string) => void;
}

export const AuditLogScreen: React.FC<AuditLogScreenProps> = ({
  auditEvents,
  onSelectCaseId,
}) => {
  const [eventTypeFilter, setEventTypeFilter] = useState<string>('ALL');
  const [actorFilter, setActorFilter] = useState<string>('ALL');
  const [searchQuery, setSearchQuery] = useState<string>('');
  const [expandedEventId, setExpandedEventId] = useState<string | null>(null);

  const [verification, setVerification] = useState<AuditVerification | null>(null);
  const [verifyError, setVerifyError] = useState<string | null>(null);
  const [isVerifying, setIsVerifying] = useState(false);

  const verify = async () => {
    setIsVerifying(true);
    setVerification(null);
    setVerifyError(null);
    try {
      setVerification(await apiClient.verifyAudit());
    } catch (err) {
      setVerifyError(err instanceof Error ? err.message : 'Something went wrong.');
    }
    setIsVerifying(false);
  };

  const filteredEvents = auditEvents.filter((ev) => {
    if (eventTypeFilter !== 'ALL' && ev.event_type !== eventTypeFilter) return false;
    if (actorFilter !== 'ALL' && ev.actor !== actorFilter) return false;
    if (searchQuery.trim()) {
      const q = searchQuery.toLowerCase();
      const matchesCase = ev.case_id?.toLowerCase().includes(q);
      const matchesType = ev.event_type.toLowerCase().includes(q);
      const matchesDetails = ev.details.toLowerCase().includes(q);
      if (!matchesCase && !matchesType && !matchesDetails) return false;
    }
    return true;
  });

  // Offer only the values that are present, so no filter is a dead end.
  const eventTypes = Array.from(new Set<string>(auditEvents.map((ev) => ev.event_type))).sort();
  const actors = Array.from(new Set<string>(auditEvents.map((ev) => ev.actor))).sort();

  const exportCSV = () =>
    downloadFile(
      `revenant_audit_log_${Date.now()}.csv`,
      toCSV([
        ['Event ID', 'Time', 'Event type', 'Actor', 'Case ID', 'Result', 'Details'],
        ...filteredEvents.map((ev) => [ev.id, ev.timestamp, ev.event_type, ev.actor, ev.case_id, ev.result, ev.details]),
      ]),
      'text/csv',
    );

  const getResultBadge = (result: string) => {
    switch (result) {
      case 'SUCCESS':
        return 'bg-emerald-500/10 text-emerald-400 border-emerald-500/30';
      case 'FAILED':
      case 'FLAGGED':
      case 'DELAYED':
        return 'bg-amber-500/10 text-amber-300 border-amber-500/30';
      case 'BLOCKED':
      case 'SUPPRESSED':
        return 'bg-slate-800 text-slate-300 border-slate-700';
      default:
        return 'bg-slate-800 text-slate-300 border-slate-700';
    }
  };

  return (
    <div id="audit-log-screen" className="space-y-6 animate-in fade-in duration-200">
      {/* Header Bar */}
      <div className="flex flex-wrap items-center justify-between gap-4 pb-1 border-b border-slate-800/80">
        <div>
          <h1 className="text-xl font-bold text-white tracking-tight">Audit Log</h1>
          <p className="text-xs text-slate-400 mt-0.5">
            Every event and decision, newest first (latest 500).
          </p>
        </div>

        <div className="flex items-center gap-2">
          <button
            id="btn-verify-audit"
            onClick={verify}
            disabled={isVerifying}
            className="flex items-center gap-1.5 px-3 py-1.5 bg-slate-800 hover:bg-slate-700 text-slate-200 font-semibold rounded-md transition text-xs border border-slate-700 font-mono disabled:opacity-50"
          >
            <ShieldCheck className="w-3.5 h-3.5" />
            <span>Check for changes</span>
          </button>
          <button
            onClick={exportCSV}
            className="flex items-center gap-1.5 px-3 py-1.5 bg-slate-800 hover:bg-slate-700 text-slate-200 font-semibold rounded-md transition text-xs border border-slate-700 font-mono"
          >
            <Download className="w-3.5 h-3.5" />
            <span>Export Audit Log (CSV)</span>
          </button>
        </div>
      </div>

      {verification && (
        <p
          id="audit-verification"
          role="status"
          className={`flex items-center gap-2 p-3 rounded-md border text-xs ${
            verification.intact
              ? 'bg-emerald-950/40 border-emerald-900 text-emerald-200'
              : 'bg-rose-950/60 border-rose-800 text-rose-100'
          }`}
        >
          {verification.intact ? <ShieldCheck className="w-4 h-4 shrink-0" /> : <ShieldAlert className="w-4 h-4 shrink-0" />}
          {verification.intact
            ? `All ${verification.checked} entries are unchanged since they were written.`
            : `The log was tampered with. ${verification.problem}. The ${verification.checked} entries before that are fine.`}
        </p>
      )}
      {verifyError && <p role="alert" className="text-xs text-rose-300">{verifyError}</p>}

      {/* Filters Bar */}
      <div className="p-3 rounded-lg bg-[#0E131F] border border-slate-800 flex flex-wrap items-center justify-between gap-3 text-xs font-mono">
        <div className="flex flex-wrap items-center gap-2.5">
          <div className="flex items-center gap-1.5 text-slate-500 font-mono text-[10px] uppercase">
            <Filter className="w-3.5 h-3.5" />
            <span>Filter:</span>
          </div>

          <select
            value={eventTypeFilter}
            onChange={(e) => setEventTypeFilter(e.target.value)}
            className="bg-[#090D16] border border-slate-800 rounded-md px-2.5 py-1 text-slate-200 focus:outline-none focus:border-slate-600 cursor-pointer font-mono text-xs"
          >
            <option value="ALL">Event Type: All</option>
            {eventTypes.map((v) => (
              <option key={v} value={v}>{v}</option>
            ))}
          </select>

          <select
            value={actorFilter}
            onChange={(e) => setActorFilter(e.target.value)}
            className="bg-[#090D16] border border-slate-800 rounded-md px-2.5 py-1 text-slate-200 focus:outline-none focus:border-slate-600 cursor-pointer text-xs"
          >
            <option value="ALL">Actor: All</option>
            {actors.map((v) => (
              <option key={v} value={v}>{v}</option>
            ))}
          </select>

          <input
            type="text"
            placeholder="Search case, event or text"
            value={searchQuery}
            onChange={(e) => setSearchQuery(e.target.value)}
            className="bg-[#090D16] border border-slate-800 rounded-md px-2.5 py-1 text-slate-200 focus:outline-none focus:border-slate-600 w-60 placeholder:text-slate-600 text-xs font-sans"
          />
        </div>

        <span className="text-[11px] text-slate-500 font-mono">
          {filteredEvents.length} events
        </span>
      </div>

      {/* Events Table */}
      <div className="rounded-lg border border-slate-800 bg-[#0E131F] overflow-hidden shadow-xl">
        <div className="overflow-x-auto">
          <table className="w-full text-left text-xs">
            <thead className="bg-[#090D16] text-slate-400 uppercase tracking-wider font-semibold border-b border-slate-800 text-[10px] font-mono">
              <tr>
                <th className="py-2.5 px-3.5">Event ID</th>
                <th className="py-2.5 px-3">Timestamp</th>
                <th className="py-2.5 px-3">Event Type</th>
                <th className="py-2.5 px-3">Actor / Origin</th>
                <th className="py-2.5 px-3">Case ID</th>
                <th className="py-2.5 px-3">Result</th>
                <th className="py-2.5 px-3.5">Details</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-800/70 font-sans">
              {filteredEvents.map((ev) => {
                const isExpanded = expandedEventId === ev.id;

                return (
                  <React.Fragment key={ev.id}>
                    <tr
                      id={`audit-row-${ev.id}`}
                      onClick={() => setExpandedEventId(isExpanded ? null : ev.id)}
                      className="hover:bg-slate-800/40 cursor-pointer transition-colors"
                    >
                      <td className="py-2.5 px-3.5 font-mono text-slate-400 font-semibold flex items-center gap-1.5 text-[11px]">
                        {isExpanded ? (
                          <ChevronDown className="w-3.5 h-3.5 text-indigo-400" />
                        ) : (
                          <ChevronRight className="w-3.5 h-3.5 text-slate-500" />
                        )}
                        <span>{ev.id}</span>
                      </td>

                      <td className="py-2.5 px-3 font-mono text-slate-300 text-[11px] whitespace-nowrap">
                        {formatDateTime(ev.timestamp)}
                      </td>

                      <td className="py-2.5 px-3">
                        <span className="font-mono px-1.5 py-0.5 rounded bg-[#090D16] text-indigo-300 border border-slate-800 text-[10px]">
                          {ev.event_type}
                        </span>
                      </td>

                      <td className="py-2.5 px-3 text-slate-300 font-medium whitespace-nowrap text-xs">
                        {ev.actor}
                      </td>

                      <td className="py-2.5 px-3 font-mono">
                        {ev.case_id ? (
                          <button
                            onClick={(e) => {
                              e.stopPropagation();
                              onSelectCaseId(ev.case_id!);
                            }}
                            className="text-indigo-400 hover:underline font-bold text-[11px]"
                          >
                            {ev.case_id}
                          </button>
                        ) : (
                          <span className="text-slate-600 text-xs">—</span>
                        )}
                      </td>


                      <td className="py-2.5 px-3">
                        <span
                          className={`font-mono text-[10px] px-2 py-0.5 rounded border uppercase font-semibold ${getResultBadge(
                            ev.result
                          )}`}
                        >
                          {ev.result}
                        </span>
                      </td>

                      <td className="py-2.5 px-3.5 text-slate-300 text-xs truncate max-w-xs font-mono text-[11px]">
                        {ev.details}
                      </td>
                    </tr>

                    {isExpanded && (
                      <tr className="bg-[#090D16]/90">
                        <td colSpan={7} className="p-3.5 border-b border-slate-800">
                          <div className="p-3 rounded-md bg-[#0E131F] border border-slate-800 space-y-2 text-xs">
                            <div className="flex items-center justify-between text-slate-400 font-mono text-[11px]">
                              <span>Full Event Payload & Metadata:</span>
                            </div>
                            <pre className="p-2.5 rounded bg-[#090D16] text-indigo-300 font-mono text-[11px] overflow-x-auto border border-slate-800/80">
                              {JSON.stringify(
                                {
                                  event_id: ev.id,
                                  number: ev.seq,
                                  timestamp: ev.timestamp,
                                  event_type: ev.event_type,
                                  actor: ev.actor,
                                  case_id: ev.case_id,
                                  result: ev.result,
                                  details: ev.details,
                                  metadata: ev.metadata,
                                },
                                null,
                                2
                              )}
                            </pre>
                          </div>
                        </td>
                      </tr>
                    )}
                  </React.Fragment>
                );
              })}
            </tbody>
          </table>
        </div>
      </div>
    </div>
  );
};
