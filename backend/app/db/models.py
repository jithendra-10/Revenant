"""SQLAlchemy ORM models (spec sections 7, 20, 24, 25).

Amounts are always stored in the smallest currency unit (paise, cents) and are
never treated as authoritative if they arrive from the frontend or an LLM --
only server-side, provider-verified values may be written here.
"""
from datetime import datetime, timezone

from sqlalchemy import JSON, Boolean, DateTime, Float, ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship, validates

from app.crypto import email_key
from app.db.session import Base
from app.db.types import EncryptedJSON, EncryptedText
from app.utils.ids import generate_id


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class QueueFields:
    """Columns of a table that is also a work queue (see services/work_queue.py)."""

    status: Mapped[str] = mapped_column(String, nullable=False, index=True)
    attempts: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    next_attempt_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # A worker that stops without finishing loses its claim at this time.
    locked_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class CustomerEmailFields:
    """The email is encrypted, so rows are found by a key made from it. The key
    is always set together with the email."""

    customer_email_key: Mapped[str | None] = mapped_column(String, nullable=True, index=True)

    @validates("customer_email")
    def _set_email_key(self, _name: str, value: str | None) -> str | None:
        self.customer_email_key = email_key(value)
        return value


class RecoveryCase(CustomerEmailFields, Base):
    __tablename__ = "recovery_cases"
    # Every update checks and raises `version`. If two requests change one case
    # at the same time, the second fails (StaleDataError) and nothing it did is
    # saved.
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    __mapper_args__ = {"version_id_col": version}

    # What the case is about, so the database refuses a second case for it.
    dedupe_key: Mapped[str | None] = mapped_column(String, nullable=True, unique=True)

    id: Mapped[str] = mapped_column(String, primary_key=True, default=lambda: generate_id("case"))

    pipeline: Mapped[str] = mapped_column(String, nullable=False)
    status: Mapped[str] = mapped_column(String, nullable=False)
    provider: Mapped[str] = mapped_column(String, nullable=False)  # payment, order and link ids belong to it

    merchant_id: Mapped[str] = mapped_column(String, nullable=False, default="demo_merchant")
    customer_id: Mapped[str | None] = mapped_column(String, nullable=True)
    customer_email: Mapped[str | None] = mapped_column(EncryptedText("recovery_cases.customer_email"), nullable=True)
    customer_phone: Mapped[str | None] = mapped_column(EncryptedText("recovery_cases.customer_phone"), nullable=True)

    payment_id: Mapped[str | None] = mapped_column(String, nullable=True, index=True)
    order_id: Mapped[str | None] = mapped_column(String, nullable=True, index=True)
    subscription_id: Mapped[str | None] = mapped_column(String, nullable=True, index=True)
    invoice_id: Mapped[str | None] = mapped_column(String, nullable=True)  # the unpaid subscription invoice

    amount: Mapped[int] = mapped_column(Integer, nullable=False)  # smallest unit of `currency`
    currency: Mapped[str] = mapped_column(String, nullable=False, default="INR")

    payment_method: Mapped[str | None] = mapped_column(String, nullable=True)
    failure_code: Mapped[str | None] = mapped_column(String, nullable=True)
    failure_source: Mapped[str | None] = mapped_column(String, nullable=True)
    failure_step: Mapped[str | None] = mapped_column(String, nullable=True)
    failure_reason: Mapped[str | None] = mapped_column(String, nullable=True)
    failure_category: Mapped[str | None] = mapped_column(String, nullable=True)

    recoverability_score: Mapped[float | None] = mapped_column(Float, nullable=True)
    confidence: Mapped[float | None] = mapped_column(Float, nullable=True)
    expected_net_value: Mapped[float | None] = mapped_column(Float, nullable=True)
    recommended_action: Mapped[str | None] = mapped_column(String, nullable=True)
    alternatives_considered: Mapped[list | None] = mapped_column(JSON, nullable=True)

    approval_required: Mapped[bool] = mapped_column(Boolean, default=False)
    active_action_id: Mapped[str | None] = mapped_column(String, nullable=True)
    active_payment_link_id: Mapped[str | None] = mapped_column(String, nullable=True)

    contact_count: Mapped[int] = mapped_column(Integer, default=0)
    attempt_count: Mapped[int] = mapped_column(Integer, default=0)
    opt_out: Mapped[bool] = mapped_column(Boolean, default=False)
    dispute_flag: Mapped[bool] = mapped_column(Boolean, default=False)

    # Set by services/fraud.py. No level means the case is from before that check.
    fraud_level: Mapped[str | None] = mapped_column(String, nullable=True)
    fraud_reasons: Mapped[list | None] = mapped_column(JSON, nullable=True)

    source_event_id: Mapped[str | None] = mapped_column(String, nullable=True, index=True)

    model_version: Mapped[str | None] = mapped_column(String, nullable=True)
    policy_version: Mapped[str | None] = mapped_column(String, nullable=True, default="v1")
    demo_data: Mapped[bool] = mapped_column(Boolean, default=True)

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow
    )
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # The age limit counts from here when the case had to wait for the provider.
    clock_from: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class EventStore(QueueFields, Base):
    """Every webhook once, and the queue it is processed from (FR-1, FR-3)."""

    __tablename__ = "event_store"
    # Two providers may use the same event id.
    __table_args__ = (UniqueConstraint("provider", "event_id", name="uq_event_store_provider_event"),)

    id: Mapped[str] = mapped_column(String, primary_key=True, default=lambda: generate_id("evt"))
    provider: Mapped[str] = mapped_column(String, nullable=False)
    event_id: Mapped[str] = mapped_column(String, nullable=False)
    event_type: Mapped[str] = mapped_column(String, nullable=False)
    payload: Mapped[dict] = mapped_column(EncryptedJSON("event_store.payload"), nullable=False)
    case_id: Mapped[str | None] = mapped_column(String, nullable=True)
    # The provider's event in our own format; the worker needs nothing else.
    normalized: Mapped[dict | None] = mapped_column(EncryptedJSON("event_store.normalized"), nullable=True)
    received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class AuditLog(Base):
    """Append-only. Never update or delete a row (spec section 24): it breaks the
    chain in db/audit_chain.py, which numbers and seals the rows."""

    __tablename__ = "audit_log"

    id: Mapped[str] = mapped_column(String, primary_key=True, default=lambda: generate_id("audit"))
    case_id: Mapped[str | None] = mapped_column(String, nullable=True, index=True)
    event_type: Mapped[str] = mapped_column(String, nullable=False)
    actor: Mapped[str] = mapped_column(String, nullable=False, default="system")
    correlation_id: Mapped[str | None] = mapped_column(String, nullable=True)
    before_state: Mapped[str | None] = mapped_column(String, nullable=True)
    after_state: Mapped[str | None] = mapped_column(String, nullable=True)
    event_metadata: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    result: Mapped[str | None] = mapped_column(String, nullable=True)
    timestamp: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    # Set right before the commit. A row without them did not come from this app.
    seq: Mapped[int | None] = mapped_column(Integer, nullable=True, unique=True)
    hash: Mapped[str | None] = mapped_column(String, nullable=True)


class RecoveryLedger(Base):
    """Records only verified outcomes -- never a link-created or email-sent event."""

    __tablename__ = "recovery_ledger"

    id: Mapped[str] = mapped_column(String, primary_key=True, default=lambda: generate_id("ledger"))
    case_id: Mapped[str] = mapped_column(String, nullable=False, index=True)
    provider: Mapped[str] = mapped_column(String, nullable=False)
    payment_id: Mapped[str | None] = mapped_column(String, nullable=True)
    pipeline: Mapped[str] = mapped_column(String, nullable=False)
    original_amount: Mapped[int] = mapped_column(Integer, nullable=False)
    recovered_amount: Mapped[int] = mapped_column(Integer, nullable=False)
    currency: Mapped[str] = mapped_column(String, default="INR")
    action: Mapped[str | None] = mapped_column(String, nullable=True)
    verified_by: Mapped[str] = mapped_column(String, nullable=False)  # e.g. stripe_webhook, stripe_api
    verified_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    verification_event_id: Mapped[str | None] = mapped_column(String, nullable=True)
    demo_data: Mapped[bool] = mapped_column(Boolean, default=True)
    simulated: Mapped[bool] = mapped_column(Boolean, default=False)


class DecisionReceipt(Base):
    """LLM-generated explanation. Structured fields are always deterministic;
    only `narrative` / `email_draft_*` / `voice_script_hinglish` come from the LLM.
    """

    __tablename__ = "decision_receipts"

    id: Mapped[str] = mapped_column(String, primary_key=True, default=lambda: generate_id("rcpt"))
    case_id: Mapped[str] = mapped_column(String, nullable=False, index=True)
    generated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    llm_model: Mapped[str | None] = mapped_column(String, nullable=True)
    prompt_version: Mapped[str] = mapped_column(String, default="v1.4")

    evidence_snapshot: Mapped[dict] = mapped_column(JSON, nullable=False)
    recoverability_score: Mapped[float | None] = mapped_column(Float, nullable=True)
    model_version: Mapped[str | None] = mapped_column(String, nullable=True)
    policy_version: Mapped[str | None] = mapped_column(String, nullable=True)
    failure_category: Mapped[str | None] = mapped_column(String, nullable=True)
    proposed_action: Mapped[str | None] = mapped_column(String, nullable=True)
    alternatives_considered: Mapped[list | None] = mapped_column(JSON, nullable=True)
    policy_checks: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    approval_required: Mapped[bool] = mapped_column(Boolean, default=False)

    narrative: Mapped[str | None] = mapped_column(Text, nullable=True)
    email_draft_subject: Mapped[str | None] = mapped_column(String, nullable=True)
    email_draft_body: Mapped[str | None] = mapped_column(Text, nullable=True)
    voice_script_hinglish: Mapped[str | None] = mapped_column(Text, nullable=True)

    execution_result: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    outcome: Mapped[dict | None] = mapped_column(JSON, nullable=True)

    status: Mapped[str] = mapped_column(String, default="OK")
    failure_reason: Mapped[str | None] = mapped_column(String, nullable=True)


class ActionRecord(QueueFields, Base):
    """Every action on the outside world: first the intent, then its result.

    The row is committed before the provider is called, and the call carries
    `idempotency_key`, so a crash can neither lose an action nor repeat it.
    """

    __tablename__ = "action_records"

    id: Mapped[str] = mapped_column(String, primary_key=True, default=lambda: generate_id("act"))
    case_id: Mapped[str] = mapped_column(String, nullable=False, index=True)
    action_type: Mapped[str] = mapped_column(String, nullable=False)
    external_ref: Mapped[str | None] = mapped_column(String, nullable=True)
    payload: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    result: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    idempotency_key: Mapped[str | None] = mapped_column(String, nullable=True, unique=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class Approval(Base):
    __tablename__ = "approvals"

    id: Mapped[str] = mapped_column(String, primary_key=True, default=lambda: generate_id("appr"))
    case_id: Mapped[str] = mapped_column(String, nullable=False, index=True)
    actor: Mapped[str] = mapped_column(String, nullable=False)
    decision: Mapped[str] = mapped_column(String, nullable=False)  # approved|rejected
    reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    receipt_id: Mapped[str | None] = mapped_column(String, nullable=True)
    timestamp: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class EvaluationRun(Base):
    """Persisted batch evaluation report (spec sections 20.13, 30, FR-17)."""

    __tablename__ = "evaluation_runs"

    id: Mapped[str] = mapped_column(String, primary_key=True, default=lambda: generate_id("eval"))
    seed: Mapped[int] = mapped_column(Integer, nullable=False)
    batch_size: Mapped[int] = mapped_column(Integer, nullable=False)
    report: Mapped[dict] = mapped_column(JSON, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class TrackedOrder(Base):
    """Local order watchlist for Pipeline B (spec section 7.3). Providers do
    not reliably announce an order that is never paid, so abandonment
    detection is scan-based against orders we already know about.
    """

    __tablename__ = "tracked_orders"
    __table_args__ = (UniqueConstraint("provider", "order_id", name="uq_tracked_orders_provider_order"),)

    id: Mapped[str] = mapped_column(String, primary_key=True, default=lambda: generate_id("torder"))
    provider: Mapped[str] = mapped_column(String, nullable=False)
    order_id: Mapped[str] = mapped_column(String, nullable=False)
    merchant_id: Mapped[str] = mapped_column(String, default="demo_merchant")
    amount: Mapped[int] = mapped_column(Integer, nullable=False)
    currency: Mapped[str] = mapped_column(String, default="INR")
    customer_email: Mapped[str | None] = mapped_column(EncryptedText("tracked_orders.customer_email"), nullable=True)
    customer_phone: Mapped[str | None] = mapped_column(EncryptedText("tracked_orders.customer_phone"), nullable=True)
    # PENDING | CASE_CREATED | SKIPPED_PAID | HANDED_OFF_TO_A
    scan_status: Mapped[str] = mapped_column(String, default="PENDING")
    case_id: Mapped[str | None] = mapped_column(String, nullable=True)
    demo_data: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class CustomerContact(Base):
    """One message to one customer, reserved before it is sent. The numbering
    is unique per customer, so two workers cannot both take the last allowed
    message."""

    __tablename__ = "customer_contacts"
    __table_args__ = (UniqueConstraint("customer_key", "number", name="uq_customer_contacts_number"),)

    id: Mapped[str] = mapped_column(String, primary_key=True, default=lambda: generate_id("contact"))
    customer_key: Mapped[str] = mapped_column(String, nullable=False)
    number: Mapped[int] = mapped_column(Integer, nullable=False)
    action_id: Mapped[str] = mapped_column(String, nullable=False, unique=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class PaymentAttempt(Base):
    """Every payment attempt we hear of, for the fraud rules. The customer and the
    card or UPI id are stored only as keys (see crypto.lookup_key)."""

    __tablename__ = "payment_attempts"

    id: Mapped[str] = mapped_column(String, primary_key=True, default=lambda: generate_id("try"))
    provider: Mapped[str] = mapped_column(String, nullable=False)
    payment_id: Mapped[str] = mapped_column(String, nullable=False, index=True)
    case_id: Mapped[str | None] = mapped_column(String, nullable=True, index=True)
    email_key: Mapped[str | None] = mapped_column(String, nullable=True, index=True)
    phone_key: Mapped[str | None] = mapped_column(String, nullable=True, index=True)
    instrument_key: Mapped[str | None] = mapped_column(String, nullable=True, index=True)
    amount: Mapped[int] = mapped_column(Integer, nullable=False)  # smallest unit of `currency`
    currency: Mapped[str] = mapped_column(String, nullable=False)
    captured: Mapped[bool] = mapped_column(Boolean, nullable=False)
    failure_code: Mapped[str | None] = mapped_column(String, nullable=True)
    failure_reason: Mapped[str | None] = mapped_column(String, nullable=True)
    outage: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)  # failed, but not by the customer
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, index=True)


class LedgerTransaction(Base):
    """One movement of money. Append-only: a correction is a new transaction.
    Only services/books.py writes here."""

    __tablename__ = "ledger_transactions"
    __table_args__ = (UniqueConstraint("provider", "kind", "reference", name="uq_ledger_transactions_reference"),)

    id: Mapped[str] = mapped_column(String, primary_key=True, default=lambda: generate_id("txn"))
    kind: Mapped[str] = mapped_column(String, nullable=False)  # payment | extra_payment | refund | ...
    provider: Mapped[str] = mapped_column(String, nullable=False)
    reference: Mapped[str] = mapped_column(String, nullable=False)  # the provider's payment, refund or dispute id
    case_id: Mapped[str] = mapped_column(String, nullable=False, index=True)
    payment_id: Mapped[str] = mapped_column(String, nullable=False, index=True)
    currency: Mapped[str] = mapped_column(String, nullable=False)
    verified_by: Mapped[str] = mapped_column(String, nullable=False)
    demo_data: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    lines: Mapped[list["LedgerLine"]] = relationship(lazy="selectin")


class LedgerLine(Base):
    """Debits are positive and credits negative, so a transaction adds up to 0."""

    __tablename__ = "ledger_lines"

    id: Mapped[str] = mapped_column(String, primary_key=True, default=lambda: generate_id("line"))
    transaction_id: Mapped[str] = mapped_column(ForeignKey("ledger_transactions.id"), nullable=False, index=True)
    account: Mapped[str] = mapped_column(String, nullable=False)
    amount: Mapped[int] = mapped_column(Integer, nullable=False)  # smallest unit


class Dispute(CustomerEmailFields, Base):
    __tablename__ = "disputes"
    __table_args__ = (UniqueConstraint("provider", "dispute_id", name="uq_disputes_provider_dispute"),)

    id: Mapped[str] = mapped_column(String, primary_key=True, default=lambda: generate_id("disp"))
    provider: Mapped[str] = mapped_column(String, nullable=False)
    dispute_id: Mapped[str] = mapped_column(String, nullable=False)
    payment_id: Mapped[str | None] = mapped_column(String, nullable=True, index=True)
    case_id: Mapped[str | None] = mapped_column(String, nullable=True, index=True)
    customer_email: Mapped[str | None] = mapped_column(EncryptedText("disputes.customer_email"), nullable=True)
    amount: Mapped[int] = mapped_column(Integer, nullable=False)
    currency: Mapped[str] = mapped_column(String, nullable=False)
    state: Mapped[str] = mapped_column(String, nullable=False)  # see DisputeState
    booked_amount: Mapped[int] = mapped_column(Integer, default=0)  # taken out of the provider balance
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class ReconciliationRun(Base):
    """One comparison of our ledger with what the providers say."""

    __tablename__ = "reconciliation_runs"

    id: Mapped[str] = mapped_column(String, primary_key=True, default=lambda: generate_id("recon"))
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    checked: Mapped[int] = mapped_column(Integer, default=0)
    not_checked: Mapped[int] = mapped_column(Integer, default=0)
    issues: Mapped[list] = mapped_column(JSON, default=list)


class User(Base):
    __tablename__ = "users"

    id: Mapped[str] = mapped_column(String, primary_key=True, default=lambda: generate_id("user"))
    username: Mapped[str] = mapped_column(String, nullable=False, unique=True)
    role: Mapped[str] = mapped_column(String, nullable=False)  # see Role
    password_hash: Mapped[str | None] = mapped_column(String, nullable=True)  # none for the demo accounts
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    demo: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)  # only works in demo mode
    failed_logins: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    last_failed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class UserSession(Base):
    __tablename__ = "user_sessions"

    id: Mapped[str] = mapped_column(String, primary_key=True)  # hash of the token in the cookie
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id"), nullable=False, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
