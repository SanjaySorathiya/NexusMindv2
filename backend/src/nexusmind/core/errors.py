"""Application errors. Raise these from any layer. The API turns them into JSON.

The response shape matches the old Express server: `{ "error": str, "details"?: ... }`.
"""

from typing import Any


class AppError(Exception):
    """Base class. Carries the HTTP status, a safe message and optional details."""

    status_code: int = 500
    default_message: str = "Internal server error"

    def __init__(
        self,
        message: str | None = None,
        *,
        status_code: int | None = None,
        details: Any = None,
    ) -> None:
        self.message = message or self.default_message
        if status_code is not None:
            self.status_code = status_code
        self.details = details
        super().__init__(self.message)


class BadRequestError(AppError):
    status_code = 400
    default_message = "Bad request"


class UnauthorizedError(AppError):
    status_code = 401
    default_message = "Unauthorized"


class NotFoundError(AppError):
    status_code = 404
    default_message = "Not found"


class ConflictError(AppError):
    status_code = 409
    default_message = "Conflict"


class ContentPolicyError(AppError):
    status_code = 400
    default_message = "Message flagged by content policy"

    def __init__(self, categories: list[str]) -> None:
        super().__init__(details={"categories": categories})


class SafetyUnavailableError(AppError):
    status_code = 503
    default_message = "The safety check is not available. Please retry."


class QuotaExceededError(AppError):
    status_code = 402
    default_message = "Token quota exceeded"

    def __init__(self, *, usage: int, limit: int) -> None:
        super().__init__(details={"usage": usage, "limit": limit})
