"""ID generation helpers. Not cryptographically sensitive -- used purely as
opaque, prefixed, sortable-enough identifiers for cases/receipts/etc.
"""
import time
import uuid


def generate_id(prefix: str) -> str:
    return f"{prefix}_{int(time.time())}{uuid.uuid4().hex[:16]}"
