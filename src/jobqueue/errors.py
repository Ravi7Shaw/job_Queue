"""Error types shared by the API, the repository and the worker."""

from __future__ import annotations


class ApiError(Exception):
    """An error returned to a client in the standard error envelope."""

    def __init__(
        self, status: int, code: str, message: str, retry_after: int | None = None
    ) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.retry_after = retry_after


class PermanentError(Exception):
    """A handler failure that will never succeed on retry (dead immediately)."""


class RetryableError(Exception):
    """A handler failure that may succeed on retry."""

    def __init__(self, message: str, retry_after: int | None = None) -> None:
        super().__init__(message)
        self.retry_after = retry_after


class LeaseLost(Exception):
    """This worker no longer holds the lease on its job. It must not write."""


class Cancelled(Exception):
    """The job was cancelled while running. The worker records cancellation."""


class Abandon(Exception):
    """Shutdown grace period ended. The worker releases its lease."""
