"""Keeps customer data out of logs and other free text."""
import logging
import re
import traceback

_EMAIL = re.compile(r"[\w.+%-]+@[\w-]+(?:\.[\w-]+)+")
# International numbers, and Indian mobile numbers without the country code.
_PHONE = re.compile(r"(?<![\w.])(?:\+\d[\d -]{7,16}\d|[6-9]\d{9})(?!\w)")


def redact(text: str) -> str:
    return _PHONE.sub("[phone]", _EMAIL.sub("[email]", text))


def redact_all(value):
    """The same for every string inside a JSON value."""
    if isinstance(value, str):
        return redact(value) if type(value) is str else value  # an enum has no customer data
    if isinstance(value, dict):
        return {k: redact_all(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [redact_all(v) for v in value]
    return value


def install_log_redaction() -> None:
    """For every logger in this process, whatever handlers it has. It also
    covers tracebacks, which often quote the data that caused the error."""
    make = logging.getLogRecordFactory()
    if getattr(make, "redacts", False):
        return

    def factory(*args, **kwargs):
        record = make(*args, **kwargs)
        if isinstance(record.args, tuple):  # kept apart, because uvicorn's formatter needs them
            record.args = tuple(
                redact(str(a)) if isinstance(a, (str, BaseException)) else a for a in record.args
            )
        record.msg = redact(str(record.msg))
        if record.exc_info and record.exc_info[0]:
            record.exc_text = redact("".join(traceback.format_exception(*record.exc_info)).rstrip())
        return record

    factory.redacts = True
    logging.setLogRecordFactory(factory)
