"""How often do the fraud rules stop an attack, and how often do they get in the
way of a normal customer?

Simulated traffic goes through the real webhook code, pipelines and safety gate
of one provider. The behaviour of customers and attackers below is assumed, not
measured, so the result says how the rules react to such behaviour, not how
common it is.

Run from backend/:  python -m app.evaluation.fraud_simulation stripe
"""
import json
import logging
import os
import random
import sys
from collections import Counter
from dataclasses import dataclass, replace

# Before any app import: a private database, and no message can leave.
if __name__ == "__main__":
    os.environ.update(
        DATABASE_URL="sqlite://", DEMO_MODE="true", RESEND_API_KEY="", LLM_API_KEY="", TTS_PROVIDER="none"
    )

from sqlalchemy import create_engine, select  # noqa: E402
from sqlalchemy.orm import Session  # noqa: E402
from sqlalchemy.pool import StaticPool  # noqa: E402

from app.db.models import ActionRecord, RecoveryCase  # noqa: E402
from app.db.session import Base  # noqa: E402
from app.ingestion.events import process_event, receive_event  # noqa: E402
from app.providers.registry import get_provider, get_simulator  # noqa: E402
from app.providers.simulated import SimulatedFailure  # noqa: E402

START = 1_760_000_000
DAY = 86_400
DAYS = 7
CUSTOMERS = 400  # with at least one failed payment
ATTACKS_PER_KIND = 5
PRICES = [499, 999, 1499, 2499, 4999, 9900]  # popular prices, in cents
RUPEES = 50  # the same prices in paise; with a few rupees no link would be worth sending
# How often a customer tries before giving up or paying.
TRIES = ([1, 2, 3, 4, 5, 7], [65, 20, 9, 4, 1.5, 0.5])
OWN_CARDS = ([1, 2, 3], [60, 32, 8])

ATTACKS = {
    "one_customer_many_cards": "20 cards in 20 minutes with one email",
    "one_card_many_customers": "one card with 15 emails in an hour",
    "all_new_same_amount": "30 new cards and emails in 10 minutes, one amount",
    "all_new_random_amounts": "30 new cards and emails in 10 minutes, random amounts",
    "slow": "6 cards with one email, one every 13 hours",
}


@dataclass(frozen=True)
class Attempt:
    at: int
    who: str  # "customer", or the kind of attack
    group: str  # one customer or one attack
    email: str
    card: str
    amount: int
    phone: str | None = None
    paid: bool = False


def _customers(rng: random.Random) -> list[Attempt]:
    attempts = []
    for number in range(CUSTOMERS):
        group, email = f"c{number}", f"customer{number}@example.com"
        phone = f"+9170{number:08d}"
        household = number - 1 if number % 30 == 29 else number  # some share a card with someone else
        cards = [f"card-{household}-{i}" for i in range(rng.choices(*OWN_CARDS)[0])]
        at = rng.randrange(DAYS * DAY)
        amount = rng.choice(PRICES) if rng.random() < 0.7 else rng.randrange(300, 10_000)
        card = cards[0]
        for _ in range(rng.choices(*TRIES)[0]):
            attempts.append(Attempt(at, "customer", group, email, card, amount, phone))
            at += rng.randrange(20, 600)
            if rng.random() < 0.35:
                card = rng.choice(cards)
    for number in range(CUSTOMERS * 3):  # payments that work at once
        attempts.append(
            Attempt(
                rng.randrange(DAYS * DAY), "customer", f"p{number}", f"payer{number}@example.com", f"p{number}",
                rng.choice(PRICES), paid=True,
            )
        )  # fmt: skip
    return attempts


def _attack(kind: str, number: int, rng: random.Random) -> list[Attempt]:
    group = f"{kind}-{number}"
    start = rng.randrange((DAYS - 4) * DAY)
    amount = rng.choice(PRICES[:3])

    def attempt(i: int, gap: int, *, same_email=False, same_card=False, any_amount=False) -> Attempt:
        return Attempt(
            start + i * gap, kind, group,
            email=f"{group}@example.net" if same_email else f"{group}-{i}@example.net",
            card=group if same_card else f"{group}-{i}",
            amount=rng.randrange(100, 2000) if any_amount else amount,
        )  # fmt: skip

    match kind:
        case "one_customer_many_cards":
            return [attempt(i, 60, same_email=True) for i in range(20)]
        case "one_card_many_customers":
            return [attempt(i, 240, same_card=True) for i in range(15)]
        case "all_new_same_amount":
            return [attempt(i, 20) for i in range(30)]
        case "all_new_random_amounts":
            return [attempt(i, 20, any_amount=True) for i in range(30)]
        case "slow":
            return [attempt(i, 13 * 3600, same_email=True) for i in range(6)]
    raise ValueError(kind)


def make_traffic(seed: int) -> list[Attempt]:
    rng = random.Random(seed)
    attempts = _customers(rng)
    for kind in ATTACKS:
        for number in range(ATTACKS_PER_KIND):
            attempts += _attack(kind, number, rng)
    return sorted(attempts, key=lambda a: a.at)


def run(provider_name: str, *, seed: int = 42) -> dict:
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    simulator, provider = get_simulator(provider_name), get_provider(provider_name)
    cases: dict[str, Attempt] = {}
    with Session(engine) as db:
        for attempt in make_traffic(seed):
            amount = attempt.amount * (RUPEES if simulator.default_currency == "INR" else 1)
            details = {"amount": amount, "currency": simulator.default_currency, "email": attempt.email}
            if attempt.paid:
                webhook = simulator.pay(**details)
            else:
                # A failure that normally gets a link, so nothing but the fraud
                # check stands between the attacker and the link.
                failure = SimulatedFailure("otp_not_completed")
                webhook = simulator.fail_payment(
                    failure, **details, method="card", phone=attempt.phone, card=attempt.card
                )
            event = provider.parse_event(webhook.body, webhook.headers)
            stored, _ = receive_event(db, replace(event, occurred_at=START + attempt.at), payload={})
            process_event(db, stored.id)
            if stored.status != "done":
                raise RuntimeError(stored.last_error)
            if stored.case_id:
                cases[stored.case_id] = attempt
        return _report(db, provider_name, seed, cases)


def _report(db: Session, provider_name: str, seed: int, cases: dict[str, Attempt]) -> dict:
    db.expire_all()
    rows = {case.id: case for case in db.scalars(select(RecoveryCase))}
    linked = set(db.scalars(select(ActionRecord.case_id).where(ActionRecord.external_ref.is_not(None),
                                                               ActionRecord.action_type == "CREATE_PAYMENT_LINK")))  # fmt: skip
    attacks = {}
    for kind, description in ATTACKS.items():
        mine = [rows[case_id] for case_id, attempt in cases.items() if attempt.who == kind]
        attacks[kind] = {
            "description": description,
            "attempts": len(mine),
            "got_a_link_at_first": sum(c.id in linked for c in mine),
            "link_still_open": sum(bool(c.active_payment_link_id) for c in mine),
            "levels": dict(Counter(c.fraud_level for c in mine)),
        }
    worst: dict[str, str] = {}
    order = ["LOW", "MEDIUM", "HIGH"]
    for case_id, attempt in cases.items():
        if attempt.who == "customer":
            worst[attempt.group] = max(worst.get(attempt.group, "LOW"), rows[case_id].fraud_level, key=order.index)
    levels = Counter(worst.values())
    # Without the fraud check every one of these attacks gets its links. If one
    # that the rules call harmless got none, something else stopped it and the
    # result would say nothing about the rules.
    assert attacks["slow"]["got_a_link_at_first"] == attacks["slow"]["attempts"]
    return {
        "provider": provider_name,
        "seed": seed,
        "normal_customers": {"total": len(worst), "sent_to_review": levels["MEDIUM"], "blocked": levels["HIGH"]},
        "attacks": attacks,
    }


if __name__ == "__main__":
    logging.disable(logging.CRITICAL)
    print(json.dumps(run(sys.argv[1] if len(sys.argv) > 1 else "stripe"), indent=2))
