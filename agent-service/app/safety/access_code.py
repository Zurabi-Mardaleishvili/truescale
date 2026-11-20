"""The access code that guards costly endpoints (plan section 3.8).

The browser sends it as the x-access-code header (frontend/lib/api.ts).
"""

import secrets
from typing import Annotated

from fastapi import Header, HTTPException, Request


def access_code_matches(given: str, expected: str) -> bool:
    """Constant-time comparison; an empty expected code never matches."""
    if not expected:
        return False
    return secrets.compare_digest(given.encode(), expected.encode())


AccessCodeHeader = Annotated[str, Header(alias="x-access-code")]


def check_access_code(request: Request, given: str) -> None:
    """403 unless `given` matches DEMO_ACCESS_CODE.

    Rate-limited endpoints call this in their body rather than as a dependency:
    slowapi counts a request only when the endpoint itself runs, after every
    dependency, so a failing dependency would let wrong codes go uncounted.
    """
    if not access_code_matches(given, request.app.state.settings.demo_access_code):
        raise HTTPException(status_code=403, detail="Wrong or missing access code.")


def require_access_code(request: Request, x_access_code: AccessCodeHeader = "") -> None:
    """FastAPI dependency for endpoints without a rate limit."""
    check_access_code(request, x_access_code)
