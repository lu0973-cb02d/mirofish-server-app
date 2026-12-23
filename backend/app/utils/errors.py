"""Exceptions that carry a sentence for the user."""

from typing import Any


class Explained(Exception):
    """Its message is already written for the user."""


class Refused(Explained):
    """The request cannot be carried out now. The API answers with ``status`` and the message."""

    def __init__(self, message: str, status: int = 409, **details: Any):
        super().__init__(message)
        self.status, self.details = status, details
