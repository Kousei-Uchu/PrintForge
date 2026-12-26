"""Application exception hierarchy."""
from __future__ import annotations


class ForgeError(Exception):
    """Base class for expected, reportable Forge errors."""

    code = "forge_error"


class ConfigError(ForgeError):
    code = "config_error"


class PermissionDeniedError(ForgeError):
    code = "permission_denied"


class ScanAlreadyRunningError(ForgeError):
    code = "scan_already_running"


class ScanCancelled(ForgeError):
    code = "scan_cancelled"


class ArchiveLimitExceeded(ForgeError):
    code = "archive_limit_exceeded"


class EntrySizeExceeded(ForgeError):
    code = "entry_size_exceeded"


class NotFoundError(ForgeError):
    code = "not_found"


class InvalidOperationError(ForgeError):
    code = "invalid_operation"
