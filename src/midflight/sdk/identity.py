"""Who a task belongs to."""

from __future__ import annotations

from fastmcp.server.dependencies import get_access_token

ANONYMOUS = "anonymous"

# Claims that name the person, most specific first. The token's client_id is
# left out on purpose: behind an OAuth proxy it names the app (say, Claude),
# which every user shares.
_PERSON_CLAIMS = ("sub", "oid", "login", "preferred_username", "email")


def current_owner() -> str:
    """Return the signed-in caller's subject, or "anonymous" on a server without sign-in.

    A task's log is readable only by the owner who started it. Without sign-in,
    every caller shares the "anonymous" owner, so turn sign-in on for a public server.
    """
    try:
        token = get_access_token()
    except RuntimeError:
        return ANONYMOUS
    if token is None:
        return ANONYMOUS
    for claim in _PERSON_CLAIMS:
        value = token.claims.get(claim)
        if value:
            return f"{claim}:{value}"
    return f"client:{token.client_id}"
