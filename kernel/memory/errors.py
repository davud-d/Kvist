# -*- coding: utf-8 -*-
"""Memory errors: each says what went wrong in words the model and the person can act on.

A message never quotes the refused content, so an error cannot carry a secret
into a log or a prompt.
"""
from __future__ import annotations


class MemoryStoreError(ValueError):
    code = "memory_error"
    retryable = False

    def public(self) -> dict[str, object]:
        return {"code": self.code, "message": str(self), "retryable": self.retryable}


class MemoryPermissionError(MemoryStoreError):
    code = "permission"


class MemoryPrivacyError(MemoryStoreError):
    code = "privacy"


class MemoryValidationError(MemoryStoreError):
    code = "validation"


class MemoryConflictError(MemoryStoreError):
    code = "conflict"
    retryable = True


class MemoryNotFound(MemoryStoreError):
    code = "not_found"


class MemoryQuotaExceeded(MemoryStoreError):
    code = "quota"


class MemoryStorageError(MemoryStoreError):
    code = "storage"


class MemoryForeignError(MemoryStorageError):
    """The workspace's database is not the one Kvist made here; it is not read."""

    code = "foreign"


class MemoryProviderError(MemoryStoreError):
    """The model did not answer; ``reason`` is the provider's side of it, for a sentence of one's own."""

    code = "provider"
    retryable = True

    def __init__(self, message: str, reason: str = "") -> None:
        super().__init__(message)
        self.reason = reason


class MemoryBusyError(MemoryStorageError):
    code = "busy"
    retryable = True
