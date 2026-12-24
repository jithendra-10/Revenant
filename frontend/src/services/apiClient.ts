/**
 * The only way the console reads or changes data. Every failure is thrown so
 * the UI can show it; there is no sample data to fall back to.
 */
import {
  Account,
  AuditEvent,
  AuditVerification,
  CaseDetail,
  CurrencyBalance,
  DemoScenario,
  EvaluationMetrics,
  KPISummary,
  LedgerEntry,
  Monitoring,
  PipelineSummary,
  PolicySettings,
  ProviderName,
  ReconciliationRun,
  RecoveryCase,
  Role,
  Session,
  SignedInUser,
  WorkItem,
} from '../types';

const metaEnv = (import.meta as any).env || {};
// The same host as this page, because the browser keeps the session cookie to one site.
// "/" means that the backend itself serves this page.
export const API_BASE_URL: string = (metaEnv.VITE_API_BASE_URL || `http://${window.location.hostname}:8000`).replace(/\/$/, '');

export class ApiError extends Error {
  /** `status` is null when the backend could not be reached at all. */
  constructor(message: string, readonly status: number | null) {
    super(message);
  }
}

async function request<T>(path: string, body?: unknown, method = 'POST'): Promise<T> {
  let res: Response;
  try {
    res = await fetch(`${API_BASE_URL}${path}`, body === undefined
      ? { credentials: 'include' }
      : { method, credentials: 'include', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
  } catch {
    throw new ApiError(`Cannot reach the backend at ${API_BASE_URL}.`, null);
  }
  const json = await res.json().catch(() => null);
  if (!res.ok) {
    throw new ApiError(json?.detail?.error?.message ?? `The backend returned an error (${res.status}).`, res.status);
  }
  return json.data as T;
}

const id = encodeURIComponent;

/** Demo amounts, in the smallest unit of the currency each provider mostly handles. */
const INR = { PAYMENT_FAILURE: 480000, CHECKOUT_ABANDONMENT: 420000, MANDATE_FAILURE: 299900, HIGH_VALUE: 1850000, CARD_TESTING: 9900 };
const USD = { PAYMENT_FAILURE: 4800, CHECKOUT_ABANDONMENT: 4200, MANDATE_FAILURE: 2999, HIGH_VALUE: 18500, CARD_TESTING: 110 };

export const demoMoney = (provider: ProviderName, scenario: DemoScenario) =>
  provider === 'razorpay' ? { amount: INR[scenario], currency: 'INR' } : { amount: USD[scenario], currency: 'USD' };

/** For the demo currencies, which all have two decimals. */
export const minorUnits = (amount: number) => Math.round(amount * 100);

export const apiClient = {
  getSession: () => request<Session>('/auth/session'),
  signIn: (username: string, password: string) => request<SignedInUser>('/auth/login', { username, password }),
  signOut: () => request<null>('/auth/logout', {}),
  changePassword: (current_password: string, new_password: string) =>
    request<null>('/auth/password', { current_password, new_password }),
  /** Demo only: any role, without a password. */
  signInToDemo: (role: Role) => request<SignedInUser>('/demo/login', { role }),

  getAccounts: () => request<Account[]>('/users'),
  createAccount: (username: string, role: Role, password: string) => request<Account>('/users', { username, role, password }),
  changeAccount: (accountId: string, change: { role?: Role; is_active?: boolean; password?: string }) =>
    request<Account>(`/users/${id(accountId)}`, change, 'PATCH'),
  verifyAudit: () => request<AuditVerification>('/audit/verification'),

  getCases: () => request<RecoveryCase[]>('/cases'),
  getCase: (caseId: string) => request<CaseDetail>(`/cases/${id(caseId)}`),
  getLedger: () => request<LedgerEntry[]>('/ledger'),
  getBalances: () => request<CurrencyBalance[]>('/ledger/balances'),
  getReconciliation: () => request<ReconciliationRun | null>('/reconciliation'),
  runReconciliation: () => request<ReconciliationRun>('/reconciliation', {}),
  getQueue: () => request<WorkItem[]>('/queue'),
  retryWork: (item: WorkItem) => request<WorkItem>(`/queue/${item.kind}/${id(item.id)}/retry`, {}),
  getAudit: () => request<AuditEvent[]>('/audit'),
  getSummary: () => request<KPISummary>('/metrics/summary'),
  getPipelines: () => request<PipelineSummary[]>('/metrics/pipelines'),
  getEvaluation: () => request<EvaluationMetrics>('/metrics/evaluation'),
  getMonitoring: () => request<Monitoring>('/monitoring'),
  getSettings: () => request<PolicySettings>('/settings'),

  /** Returns the reason if the safety gate blocked the action. */
  async execute(caseId: string): Promise<string | null> {
    const res = await request<{ execution: { block_reason?: string } }>(`/cases/${id(caseId)}/execute`, {});
    return res.execution.block_reason ?? null;
  },
  recheck: (caseId: string) => request<RecoveryCase>(`/cases/${id(caseId)}/recheck`, {}),
  stop: (caseId: string, reason: string) => request<RecoveryCase>(`/cases/${id(caseId)}/stop`, { reason }),
  approve: (caseId: string, note: string) => request<unknown>(`/approvals/${id(caseId)}/approve`, { note }),
  reject: (caseId: string, reason: string) => request<unknown>(`/approvals/${id(caseId)}/reject`, { reason }),

  /** Demo only: the customer pays. */
  simulatePayment: (caseId: string) => request<unknown>(`/demo/cases/${id(caseId)}/pay`, {}),

  /** Demo only. Without an amount (smallest unit), all that is left is refunded. */
  simulateRefund: (caseId: string, amount?: number) => request<unknown>(`/demo/cases/${id(caseId)}/refund`, { amount }),
  simulateDispute: (caseId: string, state: 'OPEN' | 'WON' | 'LOST') =>
    request<unknown>(`/demo/cases/${id(caseId)}/dispute`, { state }),

  /** Demo only: creates a case and returns its id. */
  async simulateScenario(provider: ProviderName, scenario: DemoScenario): Promise<string> {
    const event = { provider, ...demoMoney(provider, scenario) };
    if (scenario === 'CHECKOUT_ABANDONMENT') {
      const order = await request<{ order_id: string }>('/demo/orders/create', event);
      await request('/demo/scanner/run', { force: true });
      const cases = await this.getCases();
      const created = cases.find((c) => c.reference_ids.order_id === order.order_id);
      if (!created) throw new ApiError('The scan did not create a case for the new order.', null);
      return created.id;
    }
    if (scenario === 'CARD_TESTING') {
      return (await request<{ case_id: string }>('/demo/fraud/card_testing', event)).case_id;
    }
    const res = scenario === 'MANDATE_FAILURE'
      ? await request<{ case_id: string }>('/demo/mandates/fail', {
          ...event,
          error_reason: 'insufficient_balance',
        })
      : await request<{ case_id: string }>('/demo/events/replay', event);
    return res.case_id;
  },

  /** Demo only: sends one event twice and returns the status of the second. */
  async simulateDuplicateWebhook(provider: ProviderName): Promise<string> {
    const event_id = `evt_demo_dup_${Date.now()}`;
    await request('/demo/webhook/duplicate', { provider, event_id });
    return (await request<{ status: string }>('/demo/webhook/duplicate', { provider, event_id })).status;
  },
};
