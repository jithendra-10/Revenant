"""The one interface the rest of the app uses to talk to a payment provider.

Adapters turn each provider's webhooks and API answers into the records below.
Amounts are whole numbers in the smallest currency unit, currency codes are
upper case.
"""
from __future__ import annotations

import logging
from abc import ABC, abstractmethod
from dataclasses import asdict, dataclass
from enum import Enum
from typing import Any, Mapping

import httpx

logger = logging.getLogger(__name__)


class EventKind(str, Enum):
    PAYMENT_FAILED = "PAYMENT_FAILED"
    PAYMENT_CAPTURED = "PAYMENT_CAPTURED"
    SUBSCRIPTION_CHARGE_FAILED = "SUBSCRIPTION_CHARGE_FAILED"
    SUBSCRIPTION_CHARGED = "SUBSCRIPTION_CHARGED"
    SUBSCRIPTION_STOPPED = "SUBSCRIPTION_STOPPED"  # the provider will not charge it again
    REFUNDED = "REFUNDED"
    REFUND_FAILED = "REFUND_FAILED"
    DISPUTE = "DISPUTE"  # opened or changed; see dispute_state
    OTHER = "OTHER"  # authentic, but nothing for us to do


class PaymentStatus(str, Enum):
    FAILED = "failed"
    PENDING = "pending"
    CAPTURED = "captured"  # the customer paid, even if it was refunded later


class SubscriptionStatus(str, Enum):
    ACTIVE = "active"
    PAST_DUE = "past_due"  # a charge failed and the provider may still retry
    HALTED = "halted"  # the provider has stopped retrying
    PAUSED = "paused"
    CANCELLED = "cancelled"
    EXPIRED = "expired"


class DisputeState(str, Enum):
    INQUIRY = "INQUIRY"  # the bank or customer is asking; no money has moved
    OPEN = "OPEN"  # the disputed money is taken or held back
    WON = "WON"
    LOST = "LOST"
    CLOSED = "CLOSED"  # ended without a decision against us


class LinkState(str, Enum):
    CANCELLED = "cancelled"
    PAID = "paid"  # too late to cancel
    CLOSED = "closed"  # it had expired, or the provider does not know it


@dataclass(frozen=True)
class Failure:
    """`code` is the provider's own. `reason` is a word root_cause.py knows."""

    code: str | None = None
    reason: str | None = None
    source: str | None = None  # customer | bank | gateway | business
    step: str | None = None


@dataclass(frozen=True)
class PaymentEvent:
    provider: str
    event_id: str
    event_type: str  # the provider's own name, for the audit log
    kind: EventKind
    payment_id: str | None = None
    order_id: str | None = None
    subscription_id: str | None = None
    case_id: str | None = None  # set when the payment came through our own link
    amount: int | None = None
    currency: str | None = None
    payment_method: str | None = None
    failure: Failure = Failure()
    customer_email: str | None = None
    customer_phone: str | None = None
    invoice_id: str | None = None  # the subscription invoice this charge is for
    reference_id: str | None = None  # the refund or dispute itself
    subscription_status: SubscriptionStatus | None = None
    dispute_state: DisputeState | None = None
    # What was used to pay, if the provider lets us recognise it: a card or UPI id.
    instrument: str | None = None
    occurred_at: int | None = None  # epoch seconds, by the provider's clock

    def to_json(self) -> dict:
        return {key: value.value if isinstance(value, Enum) else value for key, value in asdict(self).items()}

    @classmethod
    def from_json(cls, data: dict) -> PaymentEvent:
        enums = {"kind": EventKind, "subscription_status": SubscriptionStatus, "dispute_state": DisputeState}
        fields = {key: enums[key](value) if key in enums and value else value for key, value in data.items()}
        return cls(**{**fields, "failure": Failure(**fields["failure"])})


@dataclass(frozen=True)
class PaymentRecord:
    id: str
    status: PaymentStatus
    amount: int
    currency: str
    refunded: int | None = 0  # None: partly refunded, but the provider does not say how much
    order_id: str | None = None
    method: str | None = None
    failure: Failure = Failure()
    customer_email: str | None = None
    customer_phone: str | None = None
    instrument: str | None = None


@dataclass(frozen=True)
class OrderRecord:
    id: str
    paid: bool
    amount: int
    currency: str
    customer_email: str | None = None


@dataclass(frozen=True)
class SubscriptionRecord:
    id: str
    status: SubscriptionStatus
    last_charge_paid: bool
    last_payment_id: str | None = None
    amount: int | None = None  # of the last charge
    currency: str | None = None
    method: str | None = None
    failure: Failure = Failure()


@dataclass(frozen=True)
class PaymentLink:
    id: str
    url: str
    expires_at: int | None  # epoch seconds; None if this provider's links do not expire


@dataclass(frozen=True)
class RetryResult:
    # requested | declined | scheduled_by_provider | not_sent
    status: str
    reason: str | None = None


@dataclass(frozen=True)
class DisputeRecord:
    id: str
    state: DisputeState
    amount: int


@dataclass(frozen=True)
class SettleResult:
    # settled | already_settled | not_needed
    status: str
    reason: str | None = None


class ProviderError(Exception):
    """The provider refused a request or could not be reached."""

    def __init__(self, provider: str, message: str, *, status: int | None = None, body: Any = None):
        super().__init__(f"{provider}: {message}")
        self.status = status
        self.body = body


class MalformedEventError(Exception):
    """An authentic webhook without the fields every event must have."""


class PaymentProvider(ABC):
    name: str
    max_link_seconds: int | None = None  # the longest a payment link can last
    # False: the provider cannot be told that an invoice was paid another way.
    # Then a link is safe only once the provider has stopped charging by itself.
    can_settle_subscription = True

    def __init__(self, base_url: str, *, transport: httpx.BaseTransport | None = None, **client_options: Any):
        self._http = httpx.Client(base_url=base_url, timeout=15.0, transport=transport, **client_options)

    # --- webhooks ---------------------------------------------------------

    @abstractmethod
    def verify_webhook(self, raw_body: bytes, headers: Mapping[str, str]) -> bool: ...

    @abstractmethod
    def parse_event(self, raw_body: bytes, headers: Mapping[str, str]) -> PaymentEvent:
        """Only call this after verify_webhook returned True."""

    # --- reads: None means the provider does not know the id ----------------

    @abstractmethod
    def fetch_payment(self, payment_id: str) -> PaymentRecord | None: ...

    @abstractmethod
    def fetch_order(self, order_id: str) -> OrderRecord | None: ...

    @abstractmethod
    def find_payments_for_order(self, order_id: str) -> list[PaymentRecord]: ...

    @abstractmethod
    def fetch_subscription(self, subscription_id: str) -> SubscriptionRecord | None: ...

    @abstractmethod
    def is_subscription_charge(self, payment_id: str) -> bool:
        """Some providers report a failed subscription charge twice: as a
        payment and as a subscription. The payment copy must be ignored."""

    @abstractmethod
    def fetch_link_payment(self, link_id: str) -> PaymentRecord | None:
        """The payment made through one of our links, if there is one."""

    @abstractmethod
    def fetch_disputes(self, payment_id: str) -> list[DisputeRecord]: ...

    def charged_payment_id(self, payment_id: str | None) -> str | None:
        """The payment behind a subscription charge event, by the id that
        refunds and disputes will use. None if no money moved."""
        return payment_id

    # --- writes: safe to repeat with the same idempotency_key ----------------

    @abstractmethod
    def create_order(self, *, amount: int, currency: str, reference: str) -> OrderRecord: ...

    @abstractmethod
    def create_payment_link(
        self, *, amount: int, currency: str, description: str, expires_at: int, case_id: str, idempotency_key: str
    ) -> PaymentLink:
        """A link that can be paid once, and whose payment event carries case_id."""

    @abstractmethod
    def retry_subscription(self, subscription_id: str, *, max_amount: int, idempotency_key: str) -> RetryResult:
        """Charge the failed amount again, but never more than max_amount."""

    @abstractmethod
    def cancel_payment_link(self, link_id: str) -> LinkState: ...

    @abstractmethod
    def settle_subscription(
        self, subscription_id: str, *, invoice_id: str | None, amount: int, currency: str, idempotency_key: str
    ) -> SettleResult:
        """The customer paid `amount` through our link, so the provider must
        not collect it again."""

    # --- shared by the adapters ---------------------------------------------

    def _request(self, method: str, path: str, **kwargs: Any) -> Any:
        try:
            response = self._http.request(method, path, **kwargs)
        except httpx.HTTPError as exc:
            raise ProviderError(self.name, f"could not be reached ({type(exc).__name__})") from exc
        try:
            body = response.json() if response.content else {}
        except ValueError:
            body = {}
        if response.is_error:
            raise ProviderError(
                self.name, f"{method} request refused ({response.status_code})", status=response.status_code, body=body
            )
        return body

    def _get(self, path: str, **params: Any) -> Any | None:
        try:
            return self._request("GET", path, params=params)
        except ProviderError as exc:
            if self._is_not_found(exc):
                return None
            raise

    def _is_not_found(self, exc: ProviderError) -> bool:
        return exc.status == 404
