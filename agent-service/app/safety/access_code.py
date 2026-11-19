"""The access code that guards costly endpoints (plan section 3.8)."""

import secrets


def access_code_matches(given: str, expected: str) -> bool:
    """Constant-time comparison; an empty expected code never matches."""
    if not expected:
        return False
    return secrets.compare_digest(given.encode(), expected.encode())
