from __future__ import annotations

from typing import Any


class AppError(Exception):
    def __init__(
        self,
        code: str,
        message: str,
        status_code: int = 400,
        details: Any = None,
        headers: dict[str, str] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code
        self.details = details
        self.headers = headers or {}


class NotFoundError(AppError):
    def __init__(self, message: str = "Resource not found.", code: str = "NOT_FOUND") -> None:
        super().__init__(code, message, 404)


class ConflictError(AppError):
    def __init__(self, message: str, details: Any = None, code: str = "CONFLICT") -> None:
        super().__init__(code, message, 409, details)


class ForbiddenError(AppError):
    def __init__(self, message: str = "Insufficient permission.") -> None:
        super().__init__("FORBIDDEN", message, 403)


class UnauthorizedError(AppError):
    def __init__(self, message: str = "Authentication required.") -> None:
        super().__init__("UNAUTHORIZED", message, 401, headers={"WWW-Authenticate": "Bearer"})


class ValidationError(AppError):
    def __init__(self, message: str, details: Any = None, code: str = "VALIDATION_ERROR") -> None:
        super().__init__(code, message, 422, details)


class RateLimitError(AppError):
    def __init__(self, retry_after: int) -> None:
        super().__init__(
            "RATE_LIMITED",
            "Rate limit exceeded. Retry later.",
            429,
            {"retry_after": retry_after},
            {"Retry-After": str(retry_after)},
        )
