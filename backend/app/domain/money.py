"""Currency helpers. Amounts are stored as whole numbers in the currency's
smallest unit (paise, cents, yen).

The safety limits are set in INR, so other currencies are compared using the
fixed reference rates in INR_RATES. A currency with no rate has no known INR
value: callers must treat it as "needs a person", never as a small amount.
"""
from decimal import ROUND_HALF_UP, Decimal

from app.config import get_settings

_ZERO_DECIMAL = {
    "BIF", "CLP", "DJF", "GNF", "JPY", "KMF", "KRW", "MGA", "PYG", "RWF", "UGX", "VND", "VUV", "XAF", "XOF", "XPF",
}  # fmt: skip
_THREE_DECIMAL = {"BHD", "JOD", "KWD", "OMR", "TND"}
_SYMBOLS = {"INR": "₹", "USD": "$", "EUR": "€", "GBP": "£"}


def decimals(currency: str) -> int:
    return 0 if currency in _ZERO_DECIMAL else 3 if currency in _THREE_DECIMAL else 2


def to_major(minor: float | None, currency: str) -> float | None:
    """480000 INR -> 4800.0"""
    return None if minor is None else round(minor / 10 ** decimals(currency), decimals(currency))


def to_minor(major: str, currency: str) -> int:
    """"48.00" USD -> 4800, without going through a float."""
    return int((Decimal(major) * 10 ** decimals(currency)).to_integral_value(ROUND_HALF_UP))


def format_money(minor: int, currency: str) -> str:
    symbol = _SYMBOLS.get(currency, f"{currency} ")
    return f"{symbol}{minor / 10 ** decimals(currency):,.{decimals(currency)}f}"


def _paise_per_minor(currency: str) -> float | None:
    rate = 1 if currency == "INR" else get_settings().inr_rates.get(currency)
    return None if rate is None else rate * 100 / 10 ** decimals(currency)


def to_inr_paise(minor: float, currency: str) -> float | None:
    factor = _paise_per_minor(currency)
    return None if factor is None else minor * factor


def from_inr_paise(paise: float, currency: str) -> float | None:
    factor = _paise_per_minor(currency)
    return None if factor is None else paise / factor
