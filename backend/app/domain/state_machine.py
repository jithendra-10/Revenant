"""Legal case-state transitions (spec section 8). Any transition not listed
here is a domain error and must be rejected + audited, never silently applied.
"""
from app.domain.enums import CaseStatus, TERMINAL_STATUSES

VALID_TRANSITIONS: dict[CaseStatus, set[CaseStatus]] = {
    CaseStatus.DETECTED: {CaseStatus.ENRICHED, CaseStatus.SUPPRESSED, CaseStatus.STOPPED},
    CaseStatus.ENRICHED: {
        CaseStatus.DIAGNOSED,
        CaseStatus.SUPPRESSED,
        CaseStatus.STOPPED,
    },
    CaseStatus.DIAGNOSED: {
        CaseStatus.ACTION_PROPOSED,
        CaseStatus.SUPPRESSED,
        CaseStatus.STOPPED,
        CaseStatus.ESCALATED,
    },
    CaseStatus.ACTION_PROPOSED: {
        CaseStatus.APPROVAL_REQUIRED,
        CaseStatus.ACTION_EXECUTED,
        CaseStatus.ESCALATED,
        CaseStatus.SUPPRESSED,
        CaseStatus.STOPPED,
        CaseStatus.EXPIRED,
    },
    CaseStatus.APPROVAL_REQUIRED: {
        CaseStatus.ACTION_APPROVED,
        CaseStatus.STOPPED,
        CaseStatus.ESCALATED,
    },
    CaseStatus.ACTION_APPROVED: {
        CaseStatus.ACTION_EXECUTED,
        CaseStatus.STOPPED,
        CaseStatus.ESCALATED,  # fraud signs that came up while it waited
    },
    CaseStatus.ACTION_EXECUTED: {
        CaseStatus.PAYMENT_PENDING,
        CaseStatus.RECOVERED,
        CaseStatus.STOPPED,
        CaseStatus.EXPIRED,
        CaseStatus.ESCALATED,  # the action failed for good
        CaseStatus.ACTION_PROPOSED,  # taken back, for example during a dispute
    },
    CaseStatus.PAYMENT_PENDING: {
        CaseStatus.RECOVERED,
        CaseStatus.EXPIRED,
        CaseStatus.ABANDONED_UNRECOVERED,
        CaseStatus.MANDATE_RECOVERED,
        CaseStatus.STOPPED,
        CaseStatus.ACTION_PROPOSED,  # that action did not work out; try the next
        CaseStatus.ESCALATED,  # fraud signs that came up later
    },
    CaseStatus.ESCALATED: {
        CaseStatus.ACTION_PROPOSED,
        CaseStatus.STOPPED,
        CaseStatus.SUPPRESSED,
    },
    # Terminal states have no outbound transitions.
    CaseStatus.RECOVERED: set(),
    CaseStatus.EXPIRED: set(),
    CaseStatus.SUPPRESSED: set(),
    CaseStatus.STOPPED: set(),
    CaseStatus.ABANDONED_UNRECOVERED: set(),
    CaseStatus.MANDATE_RECOVERED: set(),
}


class IllegalTransitionError(Exception):
    def __init__(self, from_status: CaseStatus, to_status: CaseStatus):
        self.from_status = from_status
        self.to_status = to_status
        super().__init__(f"Illegal transition: {from_status.value} -> {to_status.value}")


def assert_valid_transition(from_status: CaseStatus, to_status: CaseStatus) -> None:
    if from_status in TERMINAL_STATUSES:
        raise IllegalTransitionError(from_status, to_status)
    if to_status not in VALID_TRANSITIONS.get(from_status, set()):
        raise IllegalTransitionError(from_status, to_status)


def can_transition(from_status: CaseStatus, to_status: CaseStatus) -> bool:
    try:
        assert_valid_transition(from_status, to_status)
        return True
    except IllegalTransitionError:
        return False
