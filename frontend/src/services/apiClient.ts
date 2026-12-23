/**
 * The only way the console reads or changes data. Every failure is thrown so
 * the UI can show it; there is no sample data to fall back to.
 */
import {
  AuditEvent,
  CaseDetail,
  DemoScenario,
  EvaluationMetrics,
  KPISummary,
  LedgerEntry,
  PipelineSummary,
  PolicySettings,
  RecoveryCase,
} from '../types';

const metaEnv = (import.meta as any).env || {};
export const API_BASE_URL: string = (metaEnv.VITE_API_BASE_URL || 'http://localhost:8000').replace(/\/$/, '');

export class ApiError extends Error {
  /** `status` is null when the backend could not be reached at all. */
  constructor(message: string, readonly status: number | null) {
    super(message);
  }
}

async function request<T>(path: string, body?: unknown): Promise<T> {
  let res: Response;
  try {
    res = await fetch(`${API_BASE_URL}${path}`, body === undefined
      ? undefined
      : { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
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

export const apiClient = {
  getCases: () => request<RecoveryCase[]>('/cases'),
  getCase: (caseId: string) => request<CaseDetail>(`/cases/${id(caseId)}`),
  getLedger: () => request<LedgerEntry[]>('/ledger'),
  getAudit: () => request<AuditEvent[]>('/audit'),
  getSummary: () => request<KPISummary>('/metrics/summary'),
  getPipelines: () => request<PipelineSummary[]>('/metrics/pipelines'),
  getEvaluation: () => request<EvaluationMetrics>('/metrics/evaluation'),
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

  /** Demo only: creates a case and returns its id. Request amounts are in paise. */
  async simulateScenario(scenario: DemoScenario): Promise<string> {
    if (scenario === 'CHECKOUT_ABANDONMENT') {
      const order = await request<{ order_id: string }>('/demo/orders/create', { amount: 420000 });
      await request('/demo/scanner/run', { force: true });
      const cases = await this.getCases();
      const created = cases.find((c) => c.reference_ids.order_id === order.order_id);
      if (!created) throw new ApiError('The scan did not create a case for the new order.', null);
      return created.id;
    }
    const res = scenario === 'MANDATE_FAILURE'
      ? await request<{ case_id: string }>('/demo/mandates/fail', {
          amount: 299900,
          error_code: 'BAD_REQUEST_ERROR',
          error_reason: 'insufficient_balance',
        })
      : await request<{ case_id: string }>('/demo/events/replay', {
          amount: scenario === 'HIGH_VALUE' ? 1850000 : 480000,
        });
    return res.case_id;
  },

  /** Demo only: sends one event twice and returns the status of the second. */
  async simulateDuplicateWebhook(): Promise<string> {
    const event_id = `evt_demo_dup_${Date.now()}`;
    await request('/demo/webhook/duplicate', { event_id });
    return (await request<{ status: string }>('/demo/webhook/duplicate', { event_id })).status;
  },
};
