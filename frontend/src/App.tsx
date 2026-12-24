import React, { useCallback, useEffect, useRef, useState } from 'react';
import { AlertTriangle, CheckCircle2, X } from 'lucide-react';
import {
  AuditEvent,
  CaseDetail,
  CurrencyBalance,
  DemoScenario,
  EvaluationMetrics,
  KPISummary,
  LedgerEntry,
  NavigationTab,
  PipelineSummary,
  PolicySettings,
  ProviderName,
  ReconciliationRun,
  RecoveryCase,
  Session,
  SignedInUser,
  WorkItem,
} from './types';
import { apiClient, ApiError, minorUnits } from './services/apiClient';
import { formatDateTime, formatLabel } from './lib/formatters';

import { Sidebar } from './components/layout/Sidebar';
import { TopBar } from './components/layout/TopBar';
import { ApprovalModal } from './components/common/ApprovalModal';

import { ProductLandingScreen } from './components/screens/ProductLandingScreen';
import { OverviewScreen } from './components/screens/OverviewScreen';
import { RecoveryQueueScreen } from './components/screens/RecoveryQueueScreen';
import { CaseIntelligenceModal } from './components/screens/CaseIntelligenceModal';
import { ApprovalCenterScreen } from './components/screens/ApprovalCenterScreen';
import { RecoveryLedgerScreen } from './components/screens/RecoveryLedgerScreen';
import { BooksPanel } from './components/screens/BooksPanel';
import { AnalyticsScreen } from './components/screens/AnalyticsScreen';
import { DecisionReceiptScreen } from './components/screens/DecisionReceiptScreen';
import { AuditLogScreen } from './components/screens/AuditLogScreen';
import { MonitoringScreen } from './components/screens/MonitoringScreen';
import { PipelinesScreen } from './components/screens/PipelinesScreen';
import { SettingsScreen } from './components/screens/SettingsScreen';
import { SignInScreen } from './components/screens/SignInScreen';

interface AppData {
  metrics: KPISummary;
  pipelines: PipelineSummary[];
  cases: RecoveryCase[];
  ledger: LedgerEntry[];
  balances: CurrencyBalance[];
  reconciliation: ReconciliationRun | null;
  queue: WorkItem[];
  audit: AuditEvent[];
  evaluation: EvaluationMetrics;
  settings: PolicySettings;
  loadedAt: string;
}

const POLL_MS = 4000;

const messageOf = (err: unknown) => (err instanceof Error ? err.message : 'Something went wrong.');

/** Shows the sign-in page until somebody is signed in, and again when the session ends. */
export default function App() {
  const [session, setSession] = useState<Session | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (session) return;
    let timer: number;
    let stopped = false;
    const load = async () => {
      try {
        const next = await apiClient.getSession();
        if (!stopped) setSession(next);
        setError(null);
      } catch (err) {
        setError(messageOf(err));
        if (!stopped) timer = window.setTimeout(load, POLL_MS);
      }
    };
    load();
    return () => {
      stopped = true;
      window.clearTimeout(timer);
    };
  }, [session]);

  const endSession = useCallback(() => setSession(null), []);

  if (session?.user) return <Console key={session.user.username} user={session.user} onSessionEnd={endSession} />;
  return (
    <div id="revenant-app" className="min-h-screen bg-[#070A11] text-slate-100 flex flex-col font-sans">
      {error && (
        <div id="backend-error" role="alert" className="px-5 py-2.5 bg-rose-950/80 border-b border-rose-800 text-rose-100 text-xs">
          {error} Retrying automatically. Start the backend as described in the README.
        </div>
      )}
      {session ? (
        <SignInScreen demoMode={session.demo_mode} onSignedIn={(user) => setSession({ ...session, user })} />
      ) : (
        !error && <p className="p-10 text-center text-xs text-slate-400 font-mono">Loading…</p>
      )}
    </div>
  );
}

const Console: React.FC<{ user: SignedInUser; onSessionEnd: () => void }> = ({ user, onSessionEnd }) => {
  const canOperate = user.permissions.includes('operate');
  const canApprove = user.permissions.includes('approve');
  const [currentTab, setCurrentTab] = useState<NavigationTab>('OVERVIEW');
  const [searchQuery, setSearchQuery] = useState('');
  const [demoProvider, setDemoProvider] = useState<ProviderName>('razorpay');

  const [data, setData] = useState<AppData | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [notice, setNotice] = useState<{ text: string; isError: boolean } | null>(null);

  // One selected case, shown in the pop-up and on the Decisions screen.
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [detail, setDetail] = useState<CaseDetail | null>(null);
  const [isCaseOpen, setIsCaseOpen] = useState(false);
  const [approvalCaseId, setApprovalCaseId] = useState<string | null>(null);
  const selectedIdRef = useRef<string | null>(null);
  selectedIdRef.current = selectedId;

  const loadDetail = useCallback(async () => {
    const caseId = selectedIdRef.current;
    if (!caseId) return;
    const next = await apiClient.getCase(caseId);
    if (selectedIdRef.current === caseId) setDetail(next); // ignore a late answer for another case
  }, []);

  const loadData = useCallback(async () => {
    try {
      const [metrics, pipelines, cases, ledger, balances, reconciliation, queue, audit, evaluation, settings] = await Promise.all([
        apiClient.getSummary(),
        apiClient.getPipelines(),
        apiClient.getCases(),
        apiClient.getLedger(),
        apiClient.getBalances(),
        apiClient.getReconciliation(),
        apiClient.getQueue(),
        apiClient.getAudit(),
        apiClient.getEvaluation(),
        apiClient.getSettings(),
        loadDetail(),
      ]);
      setData({
        metrics, pipelines, cases, ledger, balances, reconciliation, queue, audit, evaluation, settings,
        loadedAt: new Date().toISOString(),
      });
      setLoadError(null);
    } catch (err) {
      if (err instanceof ApiError && err.status === 401) onSessionEnd();
      else setLoadError(messageOf(err));
    }
  }, [loadDetail, onSessionEnd]);

  useEffect(() => {
    // Wait for each load before scheduling the next, so slow answers never pile up.
    let timer: number;
    let stopped = false;
    const poll = async () => {
      await loadData();
      if (!stopped) timer = window.setTimeout(poll, POLL_MS);
    };
    poll();
    return () => {
      stopped = true;
      window.clearTimeout(timer);
    };
  }, [loadData]);

  useEffect(() => {
    if (!notice) return;
    const timer = window.setTimeout(() => setNotice(null), 6000);
    return () => window.clearTimeout(timer);
  }, [notice]);

  const selectCase = (caseId: string) => {
    if (caseId !== selectedId) setDetail(null);
    setSelectedId(caseId);
    selectedIdRef.current = caseId;
    loadDetail().catch((err) => setNotice({ text: messageOf(err), isError: true }));
  };

  const openCase = (caseId: string) => {
    selectCase(caseId);
    setIsCaseOpen(true);
  };

  const changeTab = (tab: NavigationTab) => {
    setCurrentTab(tab);
    if (tab === 'RECEIPTS' && !selectedId && data?.cases.length) selectCase(data.cases[0].id);
  };

  /** Runs one operator action, reports what happened, and refreshes. */
  const run = async (action: () => Promise<string>) => {
    try {
      setNotice({ text: await action(), isError: false });
    } catch (err) {
      setNotice({ text: messageOf(err), isError: true });
      // Unreachable is already shown by the banner; a refusal is worth a refresh.
      if (err instanceof ApiError && err.status === null) setLoadError(err.message);
    }
    await loadData();
  };

  const execute = (caseId: string) =>
    run(async () => {
      const blocked = await apiClient.execute(caseId);
      if (blocked) throw new Error(`Safety gate blocked the action: ${formatLabel(blocked)}.`);
      return 'Action started.';
    });

  const simulatePayment = (caseId: string) =>
    run(async () => {
      await apiClient.simulatePayment(caseId);
      return 'Simulated payment received. The case is recovered.';
    });

  const ledgerEntryOf = (caseId: string) => data?.ledger.find((entry) => entry.case_id === caseId) ?? null;

  const simulateRefund = (caseId: string, half: boolean) =>
    run(async () => {
      const entry = ledgerEntryOf(caseId);
      await apiClient.simulateRefund(
        caseId,
        half && entry ? Math.max(Math.floor(minorUnits(entry.net_amount) / 2), 1) : undefined,
      );
      return 'Simulated refund booked. The recovered total went down.';
    });

  const DISPUTE_RESULTS = {
    OPEN: 'Dispute opened. The money is held, and recovery is paused for this customer.',
    WON: 'Dispute won. The money is back.',
    LOST: 'Dispute lost. The recovery is reversed.',
  };
  const simulateDispute = (caseId: string, state: keyof typeof DISPUTE_RESULTS) =>
    run(async () => {
      await apiClient.simulateDispute(caseId, state);
      return DISPUTE_RESULTS[state];
    });

  const reconcile = () =>
    run(async () => {
      const result = await apiClient.runReconciliation();
      return result.issues.length ? `${result.issues.length} differences found.` : 'No differences found.';
    });

  const retryWork = (item: WorkItem) =>
    run(async () => {
      const result = await apiClient.retryWork(item);
      if (result.last_error) throw new Error(`It failed again: ${result.last_error}`);
      return 'Done.';
    });

  const triggerDemo = (scenario: DemoScenario) =>
    run(async () => {
      openCase(await apiClient.simulateScenario(demoProvider, scenario));
      return 'Simulated event processed.';
    });

  const testDuplicate = () =>
    run(async () => {
      const status = await apiClient.simulateDuplicateWebhook(demoProvider);
      if (status !== 'duplicate_suppressed') throw new Error(`The duplicate was not ignored (${status}).`);
      return 'The same event was sent twice. The second one was ignored.';
    });

  const payWaitingCase = () => {
    const waiting = data?.cases.find((c) => c.status === 'PAYMENT_PENDING');
    if (waiting) simulatePayment(waiting.id);
    else setNotice({ text: 'No case is waiting for a payment. Simulate a failure first.', isError: true });
  };

  const signOut = async () => {
    try {
      await apiClient.signOut();
      onSessionEnd();
    } catch (err) {
      if (err instanceof ApiError && err.status === 401) onSessionEnd();
      else setNotice({ text: `You are still signed in. ${messageOf(err)}`, isError: true });
    }
  };

  const approvalCase = data?.cases.find((c) => c.id === approvalCaseId) ?? null;

  return (
    <div id="revenant-app" className="min-h-screen bg-[#070A11] text-slate-100 flex flex-col font-sans selection:bg-indigo-500 selection:text-white">
      <TopBar
        currentTab={currentTab}
        demoMode={data?.settings.demo_mode ?? false}
        searchQuery={searchQuery}
        onSearchChange={(q) => {
          setSearchQuery(q);
          if (q) setCurrentTab('QUEUE');
        }}
        providers={data?.settings.providers ?? []}
        demoProvider={demoProvider}
        onDemoProviderChange={setDemoProvider}
        onTriggerDemo={triggerDemo}
        onSimulateCapture={payWaitingCase}
        onTestIdempotency={testDuplicate}
        user={user}
        onSignOut={signOut}
      />

      {loadError && (
        <div id="backend-error" role="alert" className="px-5 py-2.5 bg-rose-950/80 border-b border-rose-800 text-rose-100 text-xs flex items-center gap-2.5">
          <AlertTriangle className="w-4 h-4 shrink-0" />
          <span>
            {loadError} {data ? `Showing data from ${formatDateTime(data.loadedAt)}.` : 'No data to show.'} Retrying automatically.
          </span>
        </div>
      )}

      <div className="flex-1 flex overflow-hidden">
        <Sidebar
          currentTab={currentTab}
          onSelectTab={changeTab}
          demoMode={data?.settings.demo_mode ?? false}
          pendingApprovalsCount={data?.metrics.approval_required_cases ?? 0}
          openCasesCount={data?.metrics.open_cases ?? 0}
        />

        <main className="flex-1 overflow-y-auto p-4 sm:p-6 lg:p-8 space-y-6">
          {!data && (
            <div className="p-10 text-center text-xs text-slate-400 font-mono">
              {loadError ? 'Waiting for the backend. Start it as described in the README.' : 'Loading…'}
            </div>
          )}

          {data && currentTab === 'LANDING' && (
            <ProductLandingScreen evaluation={data.evaluation} settings={data.settings} onNavigateToTab={changeTab} />
          )}
          {data && currentTab === 'OVERVIEW' && (
            <OverviewScreen
              metrics={data.metrics}
              pipelines={data.pipelines}
              cases={data.cases}
              recentEvents={data.audit}
              loadedAt={data.loadedAt}
              onRefresh={loadData}
              onSelectCase={openCase}
              onNavigateToTab={changeTab}
            />
          )}
          {data && currentTab === 'QUEUE' && (
            <RecoveryQueueScreen
              cases={data.cases}
              approvalThreshold={data.settings.approval_threshold_inr}
              onSelectCase={openCase}
              searchQuery={searchQuery}
            />
          )}
          {data && currentTab === 'APPROVALS' && (
            <ApprovalCenterScreen
              cases={data.cases}
              approvalThreshold={data.settings.approval_threshold_inr}
              canApprove={canApprove}
              onReview={setApprovalCaseId}
              onSelectCase={openCase}
            />
          )}
          {data && currentTab === 'LEDGER' && (
            <RecoveryLedgerScreen ledgerEntries={data.ledger} onSelectCaseId={openCase}>
              <BooksPanel
                balances={data.balances}
                reconciliation={data.reconciliation}
                queue={data.queue}
                canOperate={canOperate}
                onReconcile={reconcile}
                onRetry={retryWork}
                onSelectCaseId={openCase}
              />
            </RecoveryLedgerScreen>
          )}
          {data && currentTab === 'ANALYTICS' && <AnalyticsScreen evaluation={data.evaluation} />}
          {data && currentTab === 'RECEIPTS' && (
            <DecisionReceiptScreen
              cases={data.cases}
              selectedCaseId={selectedId}
              detail={detail}
              onSelectCaseId={selectCase}
            />
          )}
          {data && currentTab === 'AUDIT' && <AuditLogScreen auditEvents={data.audit} onSelectCaseId={openCase} />}
          {data && currentTab === 'PIPELINES' && (
            <PipelinesScreen pipelines={data.pipelines} demoMode={data.settings.demo_mode} onTriggerDemo={triggerDemo} />
          )}
          {data && currentTab === 'MONITORING' && <MonitoringScreen />}
          {data && currentTab === 'SETTINGS' && <SettingsScreen settings={data.settings} user={user} />}
        </main>
      </div>

      {isCaseOpen && selectedId && (
        <CaseIntelligenceModal
          caseId={selectedId}
          detail={detail}
          demoMode={data?.settings.demo_mode ?? false}
          canOperate={canOperate}
          canApprove={canApprove}
          onClose={() => setIsCaseOpen(false)}
          onExecute={execute}
          onReview={setApprovalCaseId}
          payment={ledgerEntryOf(selectedId)}
          onSimulatePayment={simulatePayment}
          onSimulateRefund={simulateRefund}
          onSimulateDispute={simulateDispute}
          onRecheck={(caseId) =>
            run(async () => `Checked with the provider. Status: ${formatLabel((await apiClient.recheck(caseId)).status)}.`)
          }
          onStop={(caseId) =>
            run(async () => {
              await apiClient.stop(caseId, 'Stopped in the console');
              return 'Recovery stopped for this case.';
            })
          }
        />
      )}

      {approvalCase && data && (
        <ApprovalModal
          key={approvalCase.id}
          caseData={approvalCase}
          approvalThreshold={data.settings.approval_threshold_inr}
          username={user.username}
          onClose={() => setApprovalCaseId(null)}
          onApprove={(caseId, note) =>
            run(async () => {
              await apiClient.approve(caseId, note);
              return 'Approved. The action was sent for execution.';
            })
          }
          onReject={(caseId, reason) =>
            run(async () => {
              await apiClient.reject(caseId, reason);
              return 'Rejected. Recovery is stopped for this case.';
            })
          }
        />
      )}

      {notice && (
        <div
          id="action-notice"
          role="status"
          className={`fixed top-4 left-1/2 -translate-x-1/2 z-[60] max-w-md px-4 py-3 rounded-lg border text-xs flex items-center gap-2.5 shadow-2xl ${
            notice.isError
              ? 'bg-rose-950 border-rose-800 text-rose-100'
              : 'bg-emerald-950 border-emerald-800 text-emerald-100'
          }`}
        >
          {notice.isError ? <AlertTriangle className="w-4 h-4 shrink-0" /> : <CheckCircle2 className="w-4 h-4 shrink-0" />}
          <span>{notice.text}</span>
          <button onClick={() => setNotice(null)} aria-label="Dismiss" className="ml-1 opacity-70 hover:opacity-100">
            <X className="w-3.5 h-3.5" />
          </button>
        </div>
      )}
    </div>
  );
};
