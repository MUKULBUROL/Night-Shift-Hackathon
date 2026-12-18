"""Canonical error codes and domain exceptions."""

from __future__ import annotations

from enum import StrEnum
from typing import Any

from packages.domain.logging import redact_mapping, redact_secrets


class ErrorCode(StrEnum):
    """Canonical error codes aligned with LLD §7 and API_SPECIFICATION §1.4."""

    GITHUB_PERMISSION_DENIED = "GITHUB_PERMISSION_DENIED"
    REPOSITORY_UNSUPPORTED = "REPOSITORY_UNSUPPORTED"
    ANALYSIS_TIMEOUT = "ANALYSIS_TIMEOUT"
    SANDBOX_PROVISION_FAILED = "SANDBOX_PROVISION_FAILED"
    POLICY_BLOCKED = "POLICY_BLOCKED"
    VERIFICATION_FAILED = "VERIFICATION_FAILED"
    VERIFICATION_INCOMPLETE = "VERIFICATION_INCOMPLETE"
    PR_PUBLICATION_FAILED = "PR_PUBLICATION_FAILED"
    RATE_LIMITED = "RATE_LIMITED"
    BUDGET_EXCEEDED = "BUDGET_EXCEEDED"
    INVALID_WEBHOOK_SIGNATURE = "INVALID_WEBHOOK_SIGNATURE"
    INVALID_MODEL_OUTPUT = "INVALID_MODEL_OUTPUT"
    SECRET_DETECTED = "SECRET_DETECTED"  # noqa: S105
    UNAUTHORIZED = "UNAUTHORIZED"
    FORBIDDEN = "FORBIDDEN"
    NOT_FOUND = "NOT_FOUND"
    CONFLICT = "CONFLICT"
    VALIDATION_ERROR = "VALIDATION_ERROR"
    SERVICE_UNAVAILABLE = "SERVICE_UNAVAILABLE"
    INTERNAL_ERROR = "INTERNAL_ERROR"


class CaretakerError(Exception):
    """Base application error carrying canonical HTTP and retry metadata."""

    def __init__(
        self,
        code: ErrorCode,
        message: str,
        *,
        status_code: int = 400,
        retryable: bool = False,
        details: dict[str, Any] | None = None,
    ) -> None:
        safe_message = redact_secrets(message)
        super().__init__(safe_message)
        self.code = code
        self.message = safe_message
        self.status_code = status_code
        self.retryable = retryable
        self.details = redact_mapping(details or {})


class UnauthorizedError(CaretakerError):
    """Raised when authentication credentials are missing or invalid."""

    def __init__(
        self,
        message: str = "Authentication required.",
        *,
        code: ErrorCode = ErrorCode.UNAUTHORIZED,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(code, message, status_code=401, retryable=False, details=details)


class ForbiddenError(CaretakerError):
    """Raised when an authenticated actor lacks workspace or role permission."""

    def __init__(
        self,
        message: str = "You do not have permission to access this resource.",
        *,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(
            ErrorCode.FORBIDDEN, message, status_code=403, retryable=False, details=details
        )


class NotFoundError(CaretakerError):
    """Raised when a workspace-scoped resource does not exist."""

    def __init__(
        self,
        message: str = "Resource not found.",
        *,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(
            ErrorCode.NOT_FOUND, message, status_code=404, retryable=False, details=details
        )


class ConflictError(CaretakerError):
    """Raised on optimistic lock mismatch or duplicate state conflict."""

    def __init__(
        self,
        message: str = "Resource conflict.",
        *,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(
            ErrorCode.CONFLICT, message, status_code=409, retryable=False, details=details
        )


class PolicyBlockedError(CaretakerError):
    """Raised when deterministic autonomy/exclusion rules block an operation."""

    def __init__(
        self,
        message: str,
        *,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(
            ErrorCode.POLICY_BLOCKED, message, status_code=422, retryable=False, details=details
        )


class ValidationDomainError(CaretakerError):
    """Raised on domain-level validation failures."""

    def __init__(
        self,
        message: str,
        *,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(
            ErrorCode.VALIDATION_ERROR, message, status_code=422, retryable=False, details=details
        )


class RateLimitedError(CaretakerError):
    """Raised when an upstream API or workspace quota rate limit is reached."""

    def __init__(
        self,
        message: str = "Rate limit exceeded.",
        *,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(
            ErrorCode.RATE_LIMITED, message, status_code=429, retryable=True, details=details
        )
