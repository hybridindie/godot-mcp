---
type: index
title: "Install the MCP server"
description: "Three ways to run godot-editor-mcp — PyPI, Docker, or from source."
created: 2026-09-19
updated: 2026-12-09
---

# Install the MCP server

::: info For developers
This is the manual setup path. Rather not touch a terminal? → **[For creators](for-creators.md)** has your assistant do it.
:::

## Option A: PyPI (recommended)

```bash
uv tool install godot-editor-mcp    # or: pip install godot-editor-mcp
godot-editor-mcp                    # starts the MCP server over stdio
```

That installs the **stable** channel (`2026.11.04`, Godot 4.7 validated).
For the **beta** channel — `2026.11.04b2`, verified against **Godot 4.8-beta2**
and adding the 4.8-only surface — opt in explicitly:

```bash
uv tool install --pre godot-editor-mcp   # or: pip install --pre godot-editor-mcp
```

Both channels keep the Godot 4.4 floor; the 4.8-only tools report
`UNSUPPORTED` on 4.4–4.7. Which one, and the matching addon: **[Which version?](which-version.md)**.

## Option B: Docker

```bash
docker run -d -p 127.0.0.1:9090:9090 -p 127.0.0.1:9080:9080 \
  -e GODOT_MCP_AUTH_TOKEN=$(openssl rand -hex 32) \
  -e GODOT_MCP_HTTP_ALLOW_INSECURE=true \
  ghcr.io/hybridindie/godot-mcp:latest
```

Docker binds `0.0.0.0` inside the container, so the server sees a non-loopback
bind: it needs a bearer token (#226) **and** transport encryption (#882). The
example publishes the ports to `127.0.0.1` only and sets the explicit insecure
opt-out for that loopback-published container. For a remote host, mount a
certificate/key and set `GODOT_MCP_HTTP_TLS_CERT/KEY` (or publish the port behind
a trusted TLS proxy) and drop the opt-out.

## Option C: From source (development)

```bash
git clone https://github.com/hybridindie/godot-mcp
cd godot-mcp
uv sync
uv run godot-editor-mcp   # stdio mode (default)
```

## Choose a transport

| Transport | Use case | How |
|-----------|----------|-----|
| `stdio` (default) | A single local agent | the client spawns `godot-editor-mcp` itself |
| `http` | Shared service; several clients on one editor; remote/web UIs | `GODOT_MCP_TRANSPORT=http` or `scripts/serve-http.sh` |

::: tip Service mode for multiple clients
The bridge to the editor is a single connection — one server process owns
it at a time. To give **several** clients (OpenCode, Claude, OpenWebUI, an
eval harness) the same live editor, run **one** HTTP service and point
every client at `http://<host>:9090/mcp`:

```bash
GODOT_MCP_TRANSPORT=http GODOT_MCP_HTTP_HOST=0.0.0.0 GODOT_MCP_AUTH_TOKEN=<token> \
  GODOT_MCP_HTTP_TLS_CERT=/etc/ssl/godot-mcp.crt \
  GODOT_MCP_HTTP_TLS_KEY=/etc/ssl/godot-mcp.key \
  uv run godot-editor-mcp
```

A non-loopback HTTP bind **requires** a `GODOT_MCP_AUTH_TOKEN` **and** TLS —
native cert/key above, or `GODOT_MCP_HTTP_ALLOW_INSECURE=true` when a trusted
proxy terminates TLS — and the server refuses to start otherwise (#226/#882).
A loopback bind (the default, for clients on the same machine) needs neither.
:::

## Verify

```bash
GODOT_MCP_BRIDGE_URL=ws://127.0.0.1:9080 uv run godot-editor-mcp
# logs are JSON on stderr; the MCP protocol is on stdout
```

The server binds the bridge listener immediately — before Godot exists.
Next: [install the addon](getting-started-addon.md).