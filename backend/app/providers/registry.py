"""Picks the adapter for a provider name. In demo mode every provider is
available and talks to its simulated server instead of the internet."""
import secrets
import threading

import httpx

from app.config import Settings, get_settings
from app.providers.base import PaymentProvider
from app.providers.paypal import PayPalProvider
from app.providers.razorpay import RazorpayProvider
from app.providers.simulated import SimulatedPayPal, SimulatedProvider, SimulatedRazorpay, SimulatedStripe
from app.providers.stripe import StripeProvider

PROVIDER_NAMES = ("razorpay", "stripe", "paypal")

_providers: dict[str, PaymentProvider] = {}
_simulators: dict[str, SimulatedProvider] = {}
_lock = threading.RLock()  # requests run in several threads


class UnknownProviderError(Exception):
    def __init__(self, name: str):
        super().__init__(f"Payment provider '{name}' is unknown or has no keys set")


def _webhook_secret(name: str, settings: Settings) -> str:
    return {
        "razorpay": settings.razorpay_webhook_secret,
        "stripe": settings.stripe_webhook_secret,
        "paypal": settings.paypal_webhook_id,
    }[name]


def _build(name: str, settings: Settings, *, secret: str, transport: httpx.BaseTransport | None) -> PaymentProvider:
    if name == "razorpay":
        return RazorpayProvider(
            key_id=settings.razorpay_key_id,
            key_secret=settings.razorpay_key_secret,
            webhook_secret=secret,
            transport=transport,
        )
    if name == "stripe":
        return StripeProvider(
            secret_key=settings.stripe_secret_key,
            webhook_secret=secret,
            return_url=settings.payment_return_url,
            transport=transport,
        )
    return PayPalProvider(
        client_id=settings.paypal_client_id,
        client_secret=settings.paypal_client_secret,
        webhook_id=secret,
        base_url=settings.paypal_base_url,
        transport=transport,
    )


def available_providers(settings: Settings | None = None) -> list[str]:
    settings = settings or get_settings()
    if settings.demo_mode:
        return list(PROVIDER_NAMES)
    keys = {
        "razorpay": settings.razorpay_key_id,
        "stripe": settings.stripe_secret_key,
        "paypal": settings.paypal_client_id,
    }
    return [name for name in PROVIDER_NAMES if keys[name]]


def get_provider(name: str) -> PaymentProvider:
    settings = get_settings()
    if name not in available_providers(settings):
        raise UnknownProviderError(name)
    with _lock:
        if name not in _providers:
            simulator = get_simulator(name) if settings.demo_mode else None
            secret = simulator.secret if simulator else _webhook_secret(name, settings)
            transport = simulator.transport if simulator else None
            _providers[name] = _build(name, settings, secret=secret, transport=transport)
        return _providers[name]


def get_simulator(name: str) -> SimulatedProvider:
    settings = get_settings()
    if not settings.demo_mode or name not in PROVIDER_NAMES:
        raise UnknownProviderError(name)
    with _lock:
        if name not in _simulators:
            # With no secret set, a random one still rejects events from outside.
            secret = _webhook_secret(name, settings) or secrets.token_hex(16)
            simulator = {"razorpay": SimulatedRazorpay, "stripe": SimulatedStripe, "paypal": SimulatedPayPal}[name]
            _simulators[name] = simulator(secret)
        return _simulators[name]


def reset() -> None:
    """Forget everything, for tests."""
    _providers.clear()
    _simulators.clear()
