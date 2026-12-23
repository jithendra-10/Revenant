"""Where a customer probably is, for quiet hours.

Payment providers do not say. The phone number's country code is the best sign,
then the currency. Countries with several time zones list the ones at both ends:
a message is held back while it is quiet hours in any of them.
"""
from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

_US = ("America/New_York", "America/Los_Angeles")

_BY_DIALLING_CODE = {
    "1": _US,  # also Canada
    "27": ("Africa/Johannesburg",),
    "31": ("Europe/Amsterdam",),
    "33": ("Europe/Paris",),
    "34": ("Europe/Madrid",),
    "353": ("Europe/Dublin",),
    "39": ("Europe/Rome",),
    "44": ("Europe/London",),
    "49": ("Europe/Berlin",),
    "55": ("America/Sao_Paulo", "America/Manaus"),
    "60": ("Asia/Kuala_Lumpur",),
    "61": ("Australia/Sydney", "Australia/Perth"),
    "62": ("Asia/Jakarta", "Asia/Jayapura"),
    "63": ("Asia/Manila",),
    "65": ("Asia/Singapore",),
    "81": ("Asia/Tokyo",),
    "880": ("Asia/Dhaka",),
    "91": ("Asia/Kolkata",),
    "94": ("Asia/Colombo",),
    "966": ("Asia/Riyadh",),
    "971": ("Asia/Dubai",),
}
_BY_CURRENCY = {
    "INR": ("Asia/Kolkata",),
    "USD": _US,
    "EUR": ("Europe/Athens", "Europe/Lisbon"),
    "GBP": ("Europe/London",),
}


def customer_zones(phone: str | None, currency: str, default: str) -> tuple[str, ...]:
    if phone and phone.startswith("+"):
        digits = "".join(c for c in phone if c.isdigit())
        for length in (3, 2, 1):
            if digits[:length] in _BY_DIALLING_CODE:
                return _BY_DIALLING_CODE[digits[:length]]
    return _BY_CURRENCY.get(currency, (default,))


def _parse(value: str) -> time:
    hour, minute = (int(part) for part in value.split(":"))
    return time(hour, minute)


def _quiet_until(now: datetime, zone: str, start: time, end: time) -> datetime | None:
    local = now.astimezone(ZoneInfo(zone))
    current = local.time()
    # The window may pass midnight (22:00 to 08:00).
    quiet = current >= start or current < end if start > end else start <= current < end
    if not quiet:
        return None
    until = local.replace(hour=end.hour, minute=end.minute, second=0, microsecond=0)
    if until <= local:
        until += timedelta(days=1)
    return until.astimezone(now.tzinfo)


def quiet_until(now: datetime, zones: tuple[str, ...], start: str, end: str) -> datetime | None:
    """When a message may go out, or None if it may go out now."""
    start_time, end_time = _parse(start), _parse(end)
    allowed_at = now
    for _ in range(8):  # one zone's morning can be another zone's night
        waits = [t for z in zones if (t := _quiet_until(allowed_at, z, start_time, end_time))]
        if not waits:
            break
        allowed_at = max(waits)
    return allowed_at if allowed_at > now else None
