"""Shared utilities for the REST API v1."""

import hashlib


def sha256_hex(value: str) -> str:
    """Return the SHA-256 hex digest of a UTF-8 encoded string."""
    return hashlib.sha256(value.encode()).hexdigest()
