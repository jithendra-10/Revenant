"""Columns that are encrypted in the database and plain in Python."""
import json

from sqlalchemy import Text
from sqlalchemy.types import TypeDecorator

from app import crypto


class EncryptedText(TypeDecorator):
    """`context` is "table.column" (see crypto.encrypt)."""

    impl = Text
    cache_ok = True

    class Comparator(TypeDecorator.Comparator):
        def operate(self, op, *other, **kwargs):
            if other and other[0] is None:
                return super().operate(op, *other, **kwargs)
            # It would silently find nothing: equal values are encrypted differently.
            raise TypeError("An encrypted column cannot be searched. Use its lookup key column")

    comparator_factory = Comparator

    def __init__(self, context: str):
        super().__init__()
        self.context = context

    def process_bind_param(self, value, dialect):
        return None if value is None else crypto.encrypt(self._dump(value), self.context)

    def process_result_value(self, value, dialect):
        return None if value is None else self._load(crypto.decrypt(value, self.context))

    @staticmethod
    def _dump(value) -> str:
        return value

    @staticmethod
    def _load(text: str):
        return text


class EncryptedJSON(EncryptedText):
    cache_ok = True

    @staticmethod
    def _dump(value) -> str:
        return json.dumps(value)

    @staticmethod
    def _load(text: str):
        return json.loads(text)
