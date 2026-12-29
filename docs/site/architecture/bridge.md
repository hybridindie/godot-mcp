---
type: index
title: "Bridge & transport"
description: "The WebSocket contract — connection direction, backoff, timeouts, and configuration."
created: 2026-09-19
updated: 2026-12-08
---

# Bridge & transport

## Topology

The **server listens**, the **editor connects out** (#276). Both are
configurable via the same env var, `GODOT_MCP_BRIDGE_URL`
(default `ws://127.0.0.1:9080`) — never hard-coded in library code.

```mermaid
sequenceDiagram
    participant E as Godot addon
    participant S as MCP server (listener)
    Note over S: serve() binds :9080 — before, during, or after Godot launches
    E->>S: WebSocket connect (dials out)
    Note over E,S: transport up; server initiates everything from here
    S->>E: {id, command: "cmd_ping", params: {}}
    S-->>E: {id, ok: true, result: {pong: true}}
    Note over E,S: editor closes / restarts
    E-->>S: (connection lost)
    Note over E: exponential backoff ~500 ms → capped
    E->>S: reconnects
```

Why the editor dials:

- The editor is the party that comes and goes; the server is a headless
  service (often spawned per session by the MCP client, or a long-lived Docker
  service).
- Launch order never matters: the server may bind the port before Godot exists.
- Reconnection with exponential backoff (start ~500 ms, capped) lives on the
  addon side — the only party with enough knowledge to survive restarts.

## Framing & lifecycle

- **Framing:** one JSON object per WebSocket text message, UTF-8. No headers.
- **One active peer:** a new addon connection replaces the old one (a stale
  editor can't ghost the bridge).
- **Replaced-editor probe (#702):** after a `PEER_REPLACED` notice the addon
  stops normal reconnects and probes `/probe` with a slow backoff (5 s → 30 s).
  While another editor owns the bridge, the server answers
  `{ok: true, busy: true}` and closes the probe **without displacing** the
  active peer; when the bridge is free, it answers `busy: false` and adopts the
  same connection, so the two editors cannot flip-flop.
- **Auth is opt-in (#538)**: localhost-only by default — the zero-config path
  has no handshake. Set `GODOT_MCP_BRIDGE_TOKEN` on both sides for
  shared/remote-editor setups: the addon authenticates as its first message, a
  mismatch is refused at the handshake, tokens are never logged. Separately, a
  non-loopback HTTP bind requires `GODOT_MCP_AUTH_TOKEN` **and** TLS — native
  cert/key or the explicit proxy opt-out (#226/#882) — a fail-fast guard refuses
  to start otherwise.
- **`cmd_ping` → `{pong: true}`** is the health check, both directions.
- **Server→addon pushes:** besides commands the addon answers, the server sends
  a few fire-and-forget control messages the addon consumes without a waiter —
  `cmd_server_hello` (server version, #521) and `cmd_toolsets_update` (the
  enabled toolset set, #592, so the dock's *Toolsets* row mirrors the server).
  A replaced peer also receives a `PEER_REPLACED` notice before its link closes (#593).
- **Addon→server controls:** the addon also sends fire-and-forget control
  messages the server consumes without a reply — `cmd_editor_status` (heartbeat,
  #762), `cmd_peer_hello` (identity, #537), `cmd_project_tools_changed` (#802),
  `cmd_set_approval_mode` (#978), and `cmd_resource_changed` (#880, a coalesced
  scene/selection/history notice that becomes a `ResourceUpdated` event).

## Threat model

Loopback is reachable by more than the editor, so the listeners are hardened by
default (#636):

- **A browser page.** WebSockets are exempt from the same-origin policy, and DNS
  rebinding lets an attacker's hostname resolve to `127.0.0.1`. The bridge
  therefore accepts only **Origin-less** handshakes (`origins=[None]`) — the
  Godot addon's `WebSocketPeer` sends no `Origin`, so a page is refused at the
  handshake; the HTTP transport's Host/Origin guard is likewise on by default
  (`GODOT_MCP_HTTP_HOST_ORIGIN_PROTECTION=auto`; foreign `Host` → `421`, foreign
  `Origin` → `403`).
- **Another local process.** Any local process can connect. The bridge is
  localhost-only by default; for shared/remote setups the opt-in token (#538) is
  the gate, and a bad/missing token is refused **before** it can displace the
  authenticated editor (#635). A non-loopback `GODOT_MCP_BRIDGE_URL` is an
  explicit operator choice on a trusted network (the server does not refuse it
  automatically); always set `GODOT_MCP_BRIDGE_TOKEN` on both sides when binding
  off-loopback. A non-loopback HTTP bind still requires `GODOT_MCP_AUTH_TOKEN`
  **and** TLS (#226/#882).

## Timeouts, everywhere

A request that outlives its timeout resolves to a `TIMEOUT` envelope — it does
not hang the agent. Concretely:

| Timeout | Where | Value |
|---------|-------|-------|
| Bridge request | `Bridge.send(command, timeout=…)` | per-call; tool defaults vary (3–30 s) |
| Toolset enable's version fetch | `_fetch_godot_version` | 3 s, best-effort |
| HTTP transport | `GODOT_MCP_HTTP_*` via httpx client | tool-call bound (#422) |
| Readiness polls | `poll_ready(…, timeout_ms)` | per-tool (`timeout_ms` param) |
| Reconnect backoff | addon `mcp_bridge.gd` | ~500 ms start, capped |

A send with **no connected peer** resolves to `BRIDGE_DISCONNECTED`
immediately — it does not wait for an editor that isn't coming. When the
listener never bound, that hint names the bind cause and the fix (#883) instead
of telling you to open an editor that cannot connect.

## Multiple sessions

One server process owns one bridge listener and one editor peer. Two supported
shapes:

- **Several MCP clients, one editor:** run one server over HTTP
  (`GODOT_MCP_TRANSPORT=http`) and point every client at it. Toolset and
  approval-mode state are server-global (the protocol is sessionless), and the
  clients share the one editor.
- **Two editors:** run one server per editor, each with its own port. Set the
  same `GODOT_MCP_BRIDGE_URL` on that server and in that editor's environment:

```bash
# Session B: server + editor on 9081
GODOT_MCP_BRIDGE_URL=ws://127.0.0.1:9081 uv run godot-editor-mcp
GODOT_MCP_BRIDGE_URL=ws://127.0.0.1:9081 godot --editor --path ./game-b
```

A second server that cannot bind the default port still starts (so the client
gets a server); `godot_health_check` reports `bridge_bind_error`, and every
bridge-backed call returns `BRIDGE_DISCONNECTED` carrying the bind cause and
this port fix.

## Concurrency model

- **Id correlation is concurrency-safe**: many in-flight commands, each
  resolved to its own waiter keyed by `id`. No shared mutable state across
  requests.
- **Single-writer semantics**: one editor per bridge. A second connection
  *replaces* the first (documented; the server is single-user local by design).
- The server is **sessionless** by design (MCP `2026-07-28` shape): no
  per-session state, works on every transport, and `enable_toolset` writes a
  server-global set shared by all clients (see [gating](gating.md)).
- No blocking sync I/O inside async handlers; no import-time sockets.

## Configuration

| Env var | Default | Meaning |
|---------|---------|---------|
| `GODOT_MCP_BRIDGE_URL` | `ws://127.0.0.1:9080` | bridge listen/connect URL (both sides) |
| `GODOT_MCP_TRANSPORT` | `stdio` | `stdio` or `http` |
| `GODOT_MCP_HTTP_HOST` / `_PORT` | `127.0.0.1:9090` | HTTP bind |
| `GODOT_MCP_AUTH_TOKEN` | unset | Bearer token — **required** for non-loopback HTTP binds (#226), together with TLS |
| `GODOT_MCP_HTTP_TLS_CERT` / `_KEY` | unset | native TLS cert/key for a non-loopback HTTP bind (#882); or `GODOT_MCP_HTTP_ALLOW_INSECURE=true` behind a trusted TLS proxy |
| `GODOT_MCP_HTTP_HOST_ORIGIN_PROTECTION` | `auto` | HTTP Host/Origin (DNS-rebinding) guard (#636) — `auto` protects loopback, `false` opts out |
| `GODOT_MCP_BRIDGE_TOKEN` | unset | opt-in shared secret for the bridge handshake (#538) — set on both sides; the addon authenticates as its first message; a mismatch is refused at the handshake; never logged |
| `GODOT_MCP_PROJECT_DIR` | unset | explicit project dir (else the connected editor's) |

The full table lives in [env-vars](../reference-env-vars.md).

## Testing the seam

The bridge is the seam most worth testing, so it gets two layers:

1. **Fake addon connection** (`tests/fakes.py`): an in-memory transport that
   validates real envelope shapes, correlating `id`s, and canned responses —
   the entire contract suite runs with no sockets and no editor.
2. **Live e2e** (`tests/integration/test_*_e2e.py`): a real editor on a
   self-hosted runner; ephemeral per-run bridge ports (#444) so concurrent
   jobs can't contend; the addon's reconnect behavior is exercised by
   dedicated tests (#276).

The bridge inversion was itself landed with a red-first e2e: the old
"addon-hosts" topology hung on every server restart; the "server-listens"
topology survives any restart order.