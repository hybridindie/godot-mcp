# ADR 0003: Remote HTTP transport auth and encryption

- **Status:** Accepted (2026-12-09, #882)
- **Related:** #226 (token gate), #636 (Host/Origin hardening), #538 (bridge token)
- **Supersedes:** the token-only rule for non-loopback HTTP binds

## Context

The HTTP transport is loopback-only by default. A non-loopback bind exposes the
whole code-executing surface — `write_script`, `run_and_capture`, `export_project`
— to anything that can reach the port. #226 already requires a bearer token for
that bind, but two gaps remain:

- **The token travels in cleartext.** Unless the operator adds TLS, every request
  carries the bearer token over plain HTTP; on a shared or untrusted network that
  is a credential leak, not just a missing nicety.
- **The verifier is dev-grade.** FastMCP's `StaticTokenVerifier` is documented for
  testing, stores tokens in plain text, and uses a plain dict lookup — not a
  constant-time comparison.

Docker and reverse-proxy deployments legitimately bind non-loopback, and the
server cannot tell whether a trusted proxy is terminating TLS in front of it.

## Decision

### 1. A non-loopback HTTP bind needs a token **and** transport encryption

At startup, a non-loopback HTTP bind requires:

1. `GODOT_MCP_AUTH_TOKEN` (the existing #226 rule), **and**
2. one of:
   - native TLS — `GODOT_MCP_HTTP_TLS_CERT` + `GODOT_MCP_HTTP_TLS_KEY`, passed to
     uvicorn; or
   - an explicit `GODOT_MCP_HTTP_ALLOW_INSECURE=true` declaration for a trusted
     TLS-terminating proxy (or an operator who knowingly accepts the risk).

Anything else fails fast with an actionable message naming both fixes and the
loopback alternative. A half-configured cert/key pair is a configuration error.

Loopback (`127.0.0.1` / `localhost` / `::1`) is unchanged — no token, no TLS —
because only local processes can reach it. `stdio` is never gated.

### 2. The insecure opt-out is honest, not a proxy proof

The server cannot verify that a proxy exists. `GODOT_MCP_HTTP_ALLOW_INSECURE`
therefore says exactly what it permits: a non-loopback bind without server-side
TLS. It logs a warning at startup, and the docs scope it to a trusted
TLS-terminating proxy. A separate "behind a proxy" flag would be equally
unverifiable and less honest.

### 3. The static token is one shared secret, compared in constant time

`ConstantTimeStaticTokenVerifier` preserves FastMCP's static-token config and
claim behaviour but compares every candidate with `hmac.compare_digest`, so a
remote client cannot use response timing to probe the token. It handles
non-ASCII bearer values without raising. This removes a timing oracle; it does
not make the token multi-user auth, rotation, or a substitute for TLS.

### 4. Static token now; JWT/OAuth is the multi-user path

The static token is the supported single-operator path: one secret, one server,
behind TLS. For multi-user or Internet-facing deployments, the docs point at
FastMCP's JWT/OAuth providers as the verifier to swap in; that is a code follow-up
if demand appears, not part of this decision.

Host/Origin protection (#636) and the bridge token (#538) remain separate layers:
they gate *which* requests/peers reach the server, not *who* the bearer is.

## Consequences

**Positive**

- A remote bind can no longer silently send a bearer token over plain HTTP.
- Existing remote/Docker setups fail loudly with the exact fix, rather than
  leaking the token until someone notices.
- Native TLS removes the need for an external proxy in the simple single-host
  case; the proxy path remains supported and explicit.

**Negative / risks**

- Existing non-loopback plaintext setups must add TLS or the opt-out; this is a
  deliberate breaking hardening, called out in the changelog.
- The opt-out can be set carelessly; the docs must be blunt about its scope.
- Native TLS depends on readable cert/key files; uvicorn reports a bad pair at
  bind, and the startup guard only checks that both are configured.
- Constant-time comparison is a narrow hardening: token entropy, rotation and TLS
  remain the operator's responsibility.

## Rejected alternatives

- **Warn only.** Container logs are easy to miss; the default would still send a
  credential in cleartext. A security posture cannot depend on a log line.
- **A separate "behind a proxy" flag.** Unverifiable and functionally identical to
  the opt-out, but it would imply a verification that does not exist.
- **Remove the static token.** Breaks the single-operator quickstart and the
  existing client configs; a shared secret over TLS is adequate for that model.
- **Wire JWT/OAuth now.** Needs an issuer, audience, key discovery and a
  multi-user model — a different deployment shape, not a hardening of this one.
- **A custom TLS terminator.** Uvicorn already accepts a cert/key pair; adding a
  second TLS stack would be more code and more failure modes.

## Migration

1. `GODOT_MCP_HTTP_TLS_CERT` / `_KEY` — native TLS; both required together.
2. `GODOT_MCP_HTTP_ALLOW_INSECURE=true` — only behind a trusted TLS proxy (or
   with informed consent); the server logs a warning.
3. Docker examples publish to `127.0.0.1` and use the opt-out for the
   container-internal `0.0.0.0` bind, or mount a cert/key for remote access.
4. The docs (env vars, install, clients, safety) and the changelog state the new
   requirement; a release note calls out the breaking change for plaintext
   remote setups.
