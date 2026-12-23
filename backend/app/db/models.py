"""SQLAlchemy ORM models (spec sections 7, 20, 24, 25).

Amounts are always stored in the smallest currency unit (paise, cents) and are
never treated as authoritative if they arrive from the frontend or an LLM --
only server-side, provider-verified values may be written here.
"""
from datetime import datetime, timezone

from sqlalchemy import JSON, Boolean, DateTime, Float, ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.db.session import Base
from app.utils.ids import generate_id


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class RecoveryCase(Base):
    __tablename__ = "recovery_cases"

    id: Mapped[str] = mapped_column(String, primary_key=True, default=lambda: generate_id("case"))

    pipeline: Mapped[str] = mapped_column(String, nullable=False)
    status: Mapped[str] = mapped_column(String, nullable=False)
    provider: Mapped[str] = mapped_column(String, nullable=False)  # payment, order and link ids belong to it

    merchant_id: Mapped[str] = mapped_column(String, nullable=False, default="demo_merchant")
    customer_id: Mapped[str | None] = mapped_column(String, nullable=True)
    customer_email: Mapped[str | None] = mapped_column(String, nullable=True)
    customer_phone: Mapped[str | None] = mapped_column(String, nullable=True)

    payment_id: Mapped[str | None] = mapped_column(String, nullable=True, index=True)
    order_id: Mapped[str | None] = mapped_column(String, nullable=True, index=True)
    subscription_id: Mapped[str | None] = mapped_column(String, nullable=True, index=True)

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

    source_event_id: Mapped[str | None] = mapped_column(String, nullable=True, index=True)

    model_version: Mapped[str | None] = mapped_column(String, nullable=True)
    policy_version: Mapped[str | None] = mapped_column(String, nullable=True, default="v1")
    demo_data: Mapped[bool] = mapped_column(Boolean, default=True)

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow
    )
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class EventStore(Base):
    """Idempotency + raw webhook audit record (FR-1, FR-3)."""

    __tablename__ = "event_store"
    # Two providers may use the same event id.
    __table_args__ = (UniqueConstraint("provider", "event_id", name="uq_event_store_provider_event"),)

    id: Mapped[str] = mapped_column(String, primary_key=True, default=lambda: generate_id("evt"))
    provider: Mapped[str] = mapped_column(String, nullable=False)
    event_id: Mapped[str] = mapped_column(String, nullable=False)
    event_type: Mapped[str] = mapped_column(String, nullable=False)
    payload: Mapped[dict] = mapped_column(JSON, nullable=False)
    case_id: Mapped[str | None] = mapped_column(String, nullable=True)
    processed: Mapped[bool] = mapped_column(Boolean, default=False)
    received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class AuditLog(Base):
    """Append-only. Never update or delete a row (spec section 24)."""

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
    prompt_version: Mapped[str] = mapped_column(String, default="v1.3")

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


class ActionRecord(Base):
    """History of every attempted action execution (link, email, voice, retry)."""

    __tablename__ = "action_records"

    id: Mapped[str] = mapped_column(String, primary_key=True, default=lambda: generate_id("act"))
    case_id: Mapped[str] = mapped_column(String, nullable=False, index=True)
    action_type: Mapped[str] = mapped_column(String, nullable=False)
    status: Mapped[str] = mapped_column(String, nullable=False)  # created|sent|failed|delivered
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
    customer_email: Mapped[str | None] = mapped_column(String, nullable=True)
    customer_phone: Mapped[str | None] = mapped_column(String, nullable=True)
    # PENDING | CASE_CREATED | SKIPPED_PAID | HANDED_OFF_TO_A
    scan_status: Mapped[str] = mapped_column(String, default="PENDING")
    case_id: Mapped[str | None] = mapped_column(String, nullable=True)
    demo_data: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
