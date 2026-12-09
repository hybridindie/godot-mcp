"""HTTP bearer-token verification (#226/#882).

FastMCP's ``StaticTokenVerifier`` is explicitly dev-grade and looks the token up
in a plain dict, which is not constant-time. This subclass keeps the same
configuration and claim surface but compares every candidate with
``hmac.compare_digest``, so a remote client cannot use response timing to probe
the token.

It is still a **single shared secret**. Transport encryption and the explicit
operator decision remain the protection; multi-user or Internet-facing
deployments should use a FastMCP JWT/OAuth provider instead.
"""

from __future__ import annotations

import hmac

from fastmcp.server.auth import AccessToken
from fastmcp.server.auth.providers.jwt import StaticTokenVerifier


class ConstantTimeStaticTokenVerifier(StaticTokenVerifier):
    """Static token auth with a constant-time comparison (#882)."""

    async def verify_token(self, token: str) -> AccessToken | None:
        token_bytes = token.encode("utf-8", "surrogatepass")
        matched: str | None = None
        # Compare every candidate: a break would leak the matching position.
        for candidate in self.tokens:
            if hmac.compare_digest(token_bytes, candidate.encode("utf-8", "surrogatepass")):
                matched = candidate
        if matched is None:
            return None
        return await super().verify_token(matched)


__all__ = ["ConstantTimeStaticTokenVerifier"]
