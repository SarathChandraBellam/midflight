"""Who a task belongs to."""

from __future__ import annotations

from fastmcp.server.dependencies import get_access_token

ANONYMOUS = "anonymous"


def current_owner() -> str:
    """Return the signed-in caller's subject, or "anonymous" on a server without sign-in.

    A task's log is readable only by the owner who started it.
    """
    try:
        token = get_access_token()
    except RuntimeError:
        return ANONYMOUS
    if token is None:
        return ANONYMOUS
    subject = token.claims.get("sub")
    return str(subject) if subject else token.client_id
