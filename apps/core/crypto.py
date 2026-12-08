"""Shared cryptographic utilities.

Placed in apps.core (the lowest-level app with no upward dependencies) so
that any app — including apps.albums and apps.api — can import from here
without creating circular dependencies.
"""

import hashlib


def sha256_hex(value: str) -> str:
    """Return the SHA-256 hex digest of a UTF-8 encoded string."""
    return hashlib.sha256(value.encode()).hexdigest()
