"""Sign-in for the server, so each person sees only their own tasks."""

from __future__ import annotations

from typing import Any

from midflight.config import Settings


class AuthConfigError(ValueError):
    """Raised when MIDFLIGHT_AUTH is set but its settings are missing."""


def make_auth(settings: Settings) -> Any | None:
    """Build the OAuth provider named by MIDFLIGHT_AUTH, or None for no sign-in.

    github: a GitHub OAuth app. google: a Google OAuth client. entra: a Microsoft
    Entra ID app registration (MIDFLIGHT_AUTH_TENANT_ID too). Each needs
    MIDFLIGHT_AUTH_CLIENT_ID, MIDFLIGHT_AUTH_CLIENT_SECRET and MIDFLIGHT_BASE_URL,
    the server's public https address.
    """
    kind = settings.auth
    if not kind:
        return None
    missing = [
        name
        for name, value in (
            ("MIDFLIGHT_AUTH_CLIENT_ID", settings.auth_client_id),
            ("MIDFLIGHT_AUTH_CLIENT_SECRET", settings.auth_client_secret),
            ("MIDFLIGHT_BASE_URL", settings.base_url),
        )
        if not value
    ]
    if kind == "entra" and not settings.auth_tenant_id:
        missing.append("MIDFLIGHT_AUTH_TENANT_ID")
    if missing:
        raise AuthConfigError(f"MIDFLIGHT_AUTH={kind} needs {', '.join(missing)}")
    common: dict[str, Any] = {
        "client_id": settings.auth_client_id,
        "client_secret": settings.auth_client_secret,
        "base_url": settings.base_url,
    }
    if kind == "github":
        from fastmcp.server.auth.providers.github import GitHubProvider

        return GitHubProvider(**common)
    if kind == "google":
        from fastmcp.server.auth.providers.google import GoogleProvider

        return GoogleProvider(**common, required_scopes=["openid", "email"])
    if kind == "entra":
        from fastmcp.server.auth.providers.azure import AzureProvider

        return AzureProvider(
            **common, tenant_id=settings.auth_tenant_id, required_scopes=["User.Read"]
        )
    raise AuthConfigError(f"MIDFLIGHT_AUTH must be github, google or entra, not {kind!r}")
