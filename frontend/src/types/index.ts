/**
 * Shapes returned by the backend (backend/app/api/serializers.py, metrics.py).
 * Amounts are in the row's own currency (rupees, dollars); `*_inr` is the same
 * value in rupees, and null if the currency has no reference rate. `null` means "not known": show it as such, never
 * replace it with a made-up value.
 */

export type PipelineType = 'PAYMENT_FAILURE' | 'CHECKOUT_ABANDONMENT' | 'MANDATE_FAILURE';

export type ProviderName = 'razorpay' | 'stripe' | 'paypal';

/** Same names as CaseStatus in backend/app/domain/enums.py. */
export type CaseStatus =
  | 'DETECTED'
  | 'ENRICHED'
  | 'DIAGNOSED'
  | 'ACTION_PROPOSED'
  | 'APPROVAL_REQUIRED'
  | 'ACTION_APPROVED'
  | 'ACTION_EXECUTED'
  | 'PAYMENT_PENDING'
  | 'RECOVERED'
  | 'MANDATE_RECOVERED'
  | 'ESCALATED'
  | 'SUPPRESSED'
  | 'STOPPED'
  | 'EXPIRED'
  | 'ABANDONED_UNRECOVERED';

export const RECOVERED_STATUSES: CaseStatus[] = ['RECOVERED', 'MANDATE_RECOVERED'];
export const CLOSED_STATUSES: CaseStatus[] = [
  ...RECOVERED_STATUSES,
  'SUPPRESSED',
  'STOPPED',
  'EXPIRED',
  'ABANDONED_UNRECOVERED',
];

export type ConfidenceLevel = 'HIGH' | 'MEDIUM' | 'LOW' | 'UNKNOWN';

export interface SafetyCheck {
  id: string;
  name: string;
  status: 'PASSED' | 'BLOCKED' | 'WARNING';
  reason: string | null;
}

export interface DecisionReceipt {
  receipt_id: string;
  case_id: string;
  generated_at: string;
  /** Whether the AI explanation was written. The decision itself never depends on it. */
  status: 'OK' | 'GENERATION_FAILED';
  failure_reason: string | null;
  llm_model: string | null;
  prompt_version: string;
  policy_version: string | null;
  model_version: string | null;
  evidence_snapshot: Record<string, unknown>;
  recoverability_score: number | null;
  failure_category: string | null;
  proposed_action: string | null;
  alternatives_considered: Array<{
    action: string;
    expected_net_value: number | null;
    recovery_probability: number | null;
  }>;
  policy_checks: SafetyCheck[];
  approval_required: boolean;
  narrative: string | null;
  email_draft: { subject: string | null; body: string } | null;
  voice_script_hinglish: string | null;
}

export interface CaseActionRecord {
  id: string;
  action_type: string;
  status: string;
  external_ref: string | null;
  subject: string | null;
  script: string | null;
  link_url: string | null;
  note: string | null;
  created_at: string;
}

export interface RecoveryCase {
  id: string;
  provider: ProviderName;
  pipeline: PipelineType;
  status: CaseStatus;
  amount: number;
  currency: string;
  amount_inr: number | null;
  customer: {
    masked_email: string | null;
    masked_phone: string | null;
    opted_out: boolean;
    disputed: boolean;
  };
  payment_method: string | null;
  reference_ids: {
    payment_id: string | null;
    order_id: string | null;
    subscription_id: string | null;
  };
  recoverability: number | null;
  confidence: ConfidenceLevel;
  failure_category: string | null;
  failure_reason: string | null;
  recommended_action: string | null;
  expected_net_value: number | null;
  expected_net_value_inr: number | null;
  approval_required: boolean;
  /** Null for cases from before the fraud check existed. */
  fraud_level: 'LOW' | 'MEDIUM' | 'HIGH' | null;
  fraud_reasons: Array<{ code: string; level: 'MEDIUM' | 'HIGH'; detail: string }>;
  active_payment_link_id: string | null;
  contact_count: number;
  max_contacts: number;
  attempt_count: number;
  model_version: string | null;
  decision_id: string | null;
  demo_data: boolean;
  created_at: string;
  updated_at: string;
}

/** GET /cases/{id} adds what the list leaves out. */
export interface CaseDetail extends RecoveryCase {
  history: AuditEvent[];
  actions: CaseActionRecord[];
  receipt: DecisionReceipt | null;
}

export interface LedgerEntry {
  id: string;
  case_id: string;
  provider: ProviderName;
  pipeline: PipelineType;
  payment_ref: string | null;
  currency: string;
  original_amount: number;
  recovered_amount: number;
  original_amount_inr: number | null;
  recovered_amount_inr: number | null;
  refunded_amount: number;
  /** Held back by an open dispute, or lost in one. */
  disputed_amount: number;
  /** What is left after refunds and disputes. */
  net_amount: number;
  net_amount_inr: number | null;
  recovery_percentage: number | null;
  recovery_timestamp: string;
  action_taken: string | null;
  verification_source: string;
  status: 'SIMULATED' | 'VERIFIED';
  money_state: 'KEPT' | 'PARTLY_REFUNDED' | 'REFUNDED' | 'DISPUTED' | 'CHARGED_BACK';
}

/** GET /ledger/balances: each currency must add up to zero. */
export interface CurrencyBalance {
  currency: string;
  accounts: Array<{ account: string; balance: number }>;
  balanced: boolean;
}

/** GET /reconciliation: the last comparison with the payment providers. */
export interface ReconciliationRun {
  id: string;
  started_at: string;
  checked: number;
  not_checked: number;
  issues: Array<{
    kind: string;
    detail: string;
    provider: ProviderName | null;
    case_id: string | null;
    payment_id: string | null;
    currency: string | null;
    ours: number | null;
    theirs: number | null;
  }>;
}

/** GET /queue: work that is waiting, running or has failed for good. */
export interface WorkItem {
  id: string;
  kind: 'event' | 'action';
  name: string;
  case_id: string | null;
  status: 'pending' | 'running' | 'failed';
  attempts: number;
  last_error: string | null;
  next_attempt_at: string | null;
  created_at: string;
}

export type Role = 'viewer' | 'operator' | 'approver' | 'admin';
export type Permission = 'operate' | 'approve' | 'manage_users';

export interface SignedInUser {
  username: string;
  role: Role;
  permissions: Permission[];
  demo: boolean;
}

export interface Session {
  user: SignedInUser | null;
  demo_mode: boolean;
}

export interface Account {
  id: string;
  username: string;
  role: Role;
  is_active: boolean;
  demo: boolean;
  created_at: string;
}

export interface AuditVerification {
  intact: boolean;
  checked: number;
  problem: string | null;
}

export interface AuditEvent {
  id: string;
  seq: number | null;
  timestamp: string;
  event_type: string;
  actor: string;
  case_id: string | null;
  correlation_id: string | null;
  before_state: string | null;
  after_state: string | null;
  result: 'SUCCESS' | 'BLOCKED' | 'FLAGGED' | 'SUPPRESSED' | 'FAILED' | 'DELAYED';
  details: string;
  metadata: Record<string, unknown>;
}

export type NavigationTab =
  | 'LANDING'
  | 'OVERVIEW'
  | 'QUEUE'
  | 'APPROVALS'
  | 'LEDGER'
  | 'ANALYTICS'
  | 'RECEIPTS'
  | 'AUDIT'
  | 'PIPELINES'
  | 'MONITORING'
  | 'SETTINGS';

export type DemoScenario = 'PAYMENT_FAILURE' | 'CHECKOUT_ABANDONMENT' | 'MANDATE_FAILURE' | 'HIGH_VALUE' | 'CARD_TESTING';

/** Totals are in rupees. */
interface CaseStats {
  total_cases: number;
  open_cases: number;
  recovered_cases: number;
  escalated_cases: number;
  approval_required_cases: number;
  at_risk_amount: number;
  expected_recovery: number;
  recovery_rate: number;
  automation_rate: number;
  escalation_rate: number;
}

export interface KPISummary extends CaseStats {
  gross_recovered_amount: number;
  /** After refunds and disputes. */
  net_recovered_amount: number;
  refunded_amount: number;
  disputed_amount: number;
  safety_gate_blocks: number;
  /** Cases in a currency with no reference rate. They are not in the totals. */
  cases_without_inr_rate: number;
}

export interface PipelineSummary extends CaseStats {
  pipeline: PipelineType;
  recovered_amount: number;
  top_reason: string | null;
  avg_recovery_minutes: number | null;
}

/** GET /settings. Read-only: set through backend environment variables. */
export interface PolicySettings {
  approval_threshold_inr: number;
  max_contacts_per_case: number;
  max_contacts_per_customer_24h: number;
  contact_cooldown_minutes: number;
  default_timezone: string;
  quiet_hours_start: string;
  quiet_hours_end: string;
  default_link_expiry_hours: number;
  confidence_abstain_threshold: number;
  trained_abstain_threshold: number;
  confidence_auto_threshold: number;
  max_case_attempts: number;
  case_max_age_hours: number;
  demo_mode: boolean;
  providers: ProviderName[];
  inr_rates: Record<string, number>;
}

/** GET /metrics/evaluation: the offline run on synthetic cases. */
interface QueueState {
  pending: number;
  running: number;
  failed: number;
  oldest_due_seconds: number;
}

export interface Monitoring {
  requests: {
    started_at: string;
    per_minute: Array<{ at: string; requests: number; errors: number }>;
    routes: Array<{
      method: string;
      route: string;
      requests: number;
      client_errors: number;
      server_errors: number;
      p50_ms: number | null;
      p95_ms: number | null;
    }>;
  };
  queues: { events: QueueState; actions: QueueState };
  webhooks_last_hour: { sample: number; p50_seconds: number | null; p95_seconds: number | null };
}

export interface EvaluationMetrics {
  seed: number;
  cases: number;
  data_type: string;
  note: string;
  model: {
    model_version: string;
    evaluated_cases: number;
    precision: number;
    recall: number;
    f1: number;
    brier_score: number;
    hand_set_brier_score: number;
    trained_on: { data_type: string; seed: number; cases: number } | null;
    calibration: Array<{ bucket: string; cases: number; predicted: number; actual: number }>;
  };
  strategies: Array<{
    policy: string;
    name: string;
    recovery_rate: number;
    net_recovered: number;
    contacts: number;
    automation_rate: number;
    escalation_rate: number;
    abstention_rate: number;
    safety_violations: number;
    violations_by_type: Record<string, number>;
  }>;
}
