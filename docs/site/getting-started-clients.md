---
type: index
title: "Configure your MCP client"
description: "Register Godot Editor MCP in OpenCode V2, Claude Code, Cursor, Codex, Gemini CLI, VS Code, or any MCP host — stdio or HTTP."
created: 2026-09-19
updated: 2026-12-24
---

# Configure your MCP client

## Generate the config

The server ships a small setup CLI. It prints (or with `--write` merges into)
the client's current MCP config without clobbering other servers:

```bash
godot-editor-mcp config --client claude-code --project /path/to/game --write
godot-editor-mcp config --client cursor --project /path/to/game --write
godot-editor-mcp config --client vscode --project /path/to/game --write
godot-editor-mcp config --client codex --write
godot-editor-mcp config --client gemini --write
godot-editor-mcp config --client opencode --project /path/to/game --write
```

Without `--write` it prints the merged config. An existing `godot-mcp` entry is
refused unless you pass `--force`. The OpenCode output uses the V2 `mcp.servers`
shape.

Then check the whole install:

```bash
godot-editor-mcp doctor --project /path/to/game
```

It checks Python/uv, the Godot binary and version, the addon's presence and
version match, that the plugin is enabled, and that the bridge listener is
reachable — with a `fix:` line for every failure and a non-zero exit, so it also
works in CI.

## OpenCode V2 (stdio — the default path)

OpenCode V2 config lives in `opencode.json(c)` or `.opencode/opencode.json(c)` in
the project, or globally in `~/.config/opencode/opencode.json(c)`. Servers belong
under **`mcp.servers`** (names directly under `mcp` are the deprecated V1 shape):

```jsonc
{
  "$schema": "https://opencode.ai/config.json",
  "mcp": {
    "servers": {
      "godot": {
        "type": "local",
        "command": ["uv", "run", "--directory", "/path/to/godot-mcp", "godot-editor-mcp"]
      }
    }
  }
}
```

Or with a PyPI install:

```jsonc
{
  "$schema": "https://opencode.ai/config.json",
  "mcp": {
    "servers": {
      "godot": {
        "type": "local",
        "command": ["godot-editor-mcp"]
      }
    }
  }
}
```

OpenCode watches config files and reloads MCP servers live — no restart is needed.
V2 exposes MCP tools through **Code Mode** by default (`tools.<server>.<tool>`); set
`"codemode": false` in the server entry if you want every tool on the provider's
native tool list instead.

## OpenCode V2 (HTTP — shared service)

When the server runs as a long-lived HTTP service (several clients, one editor):

```jsonc
{
  "$schema": "https://opencode.ai/config.json",
  "mcp": {
    "servers": {
      "godot": {
        "type": "remote",
        "url": "http://127.0.0.1:9090/mcp",
        "oauth": false
      }
    }
  }
}
```

With a token (non-loopback / Docker):

```jsonc
{
  "$schema": "https://opencode.ai/config.json",
  "mcp": {
    "servers": {
      "godot": {
        "type": "remote",
        "url": "http://<host>:9090/mcp",
        "oauth": false,
        "headers": { "Authorization": "Bearer {env:GODOT_MCP_AUTH_TOKEN}" }
      }
    }
  }
}
```

`oauth: false` is required because Godot Editor MCP authenticates with a static
bearer token (or none on loopback), not OAuth. Store secrets in environment
variables with `{env:NAME}` — OpenCode does not expand `$NAME` in JSON strings.

A non-loopback server must also terminate TLS — native cert/key
(`GODOT_MCP_HTTP_TLS_CERT/KEY`) or a trusted TLS proxy with
`GODOT_MCP_HTTP_ALLOW_INSECURE=true`. The token alone is refused (#882).

Resource subscriptions ride the same `2026-07-28` `subscriptions/listen` stream:
a client that consumes `notifications/resources/updated` gets scene/selection
updates without polling. Claude Code refreshes its tool/prompt/resource lists on
`list_changed` notifications, but does not consume `notifications/resources/updated`
updates; keep using `godot_read_resource` (or the normal tools) there.

## Other clients

Any MCP client works the same way — the server speaks standard MCP over stdio
or Streamable HTTP:

- **Claude Code**: `claude mcp add godot -- uvx godot-editor-mcp` (or the generated
  `.mcp.json` entry). Current Claude Code versions handle
  `notifications/tools/list_changed`; see the table below.
- **Any MCP client or agent harness**: register the server with the same
  `command` (stdio) or `url` (HTTP) shape in its MCP config. Godot Editor MCP speaks
  standard MCP, so any client that drives MCP tools works — a coding agent, an
  IDE assistant, or your own orchestrator.

::: info Sessions are stateless
Godot Editor MCP serves the sessionless MCP `2026-07-28` protocol shape: no
per-session state, and toolset grants are server-global. A reconnect keeps
the grant — nothing to re-establish.
:::

::: warning Many clients don't refresh their tool list after a toggle
`godot_enable_toolset` opens the gate server-side, but the server can only
*announce* the change: `notifications/tools/list_changed` is a standard MCP
notification (and on the `2026-07-28` protocol the server also serves the
`subscriptions/listen` stream it rides on). Whether the client re-runs `tools/list`
is a **client choice** — the spec never makes re-listing a `MUST`. Several hosts
refresh automatically (see the table below), but many still cache the tool list at
session start and ignore the notification, so the newly-enabled tools never reach
the model. Treat the gate as server state the agent *pulls*, not a push the client
must honor.

**If your client hits this: pre-enable the toolsets at server startup**, so
the *initial* `tools/list` already contains them and no refresh is needed. In
OpenCode V2 the env map is `environment`:

```jsonc
// same MCP entry — add an environment block to the server command
{
  "$schema": "https://opencode.ai/config.json",
  "mcp": {
    "servers": {
      "godot": {
        "type": "local",
        "command": ["godot-editor-mcp"],
        "environment": {
          "GODOT_MCP_DEFAULT_TOOLSETS": "scene_edit,scripts,physics,runtime"
        }
      }
    }
  }
}
```

`GODOT_MCP_DEFAULT_TOOLSETS` takes a comma-separated category list, or
`all` for the full surface. It seeds the enabled set before the client's
first `tools/list`, so the toolsets are present from the start.
`enable_toolset` still works normally at runtime. Other clients call the env map
`env` (Claude Code, Cursor, VS Code) or `env` under `[mcp_servers.<name>]` (Codex).
:::

## Which clients refresh their tool list?

::: info Under the hood
On the sessionless `2026-07-28` protocol there's no standing server→client channel: a
change notification reaches a client only if it opened a `subscriptions/listen` stream.
Whether yours does is the reason this table exists — see
[Toolset gating](architecture/gating.md) for the mechanism.
:::

Surveyed December 2026. **Supports** = receives the change and re-runs
`tools/list` without a reconnect; **partial** = a mechanism exists but is
capability-gated or only some code paths use it; **does not** = caches
`tools/list` at session start.

| Client | Verdict |
|--------|---------|
| OpenCode V2 | **supports** — handles `tools/list_changed` and refreshes its MCP catalog (V2 defaults to Code Mode) |
| Google Gemini CLI | **supports** (refresh path has had bugs) |
| Block Goose | **supports** |
| Cline (VS Code extension) | **supports** |
| VS Code + Copilot Chat | **supports** (dynamic tool discovery; can lag to the next turn) |
| Claude Code (CLI) | **supports** — fetches the updated list on `list_changed` (interactive and `-p`), provided the server advertises `tools.listChanged: true` (see below) |
| Zed | **supports** — reloads the tool list on `notifications/tools/list_changed` without a restart |
| Windsurf / Devin Desktop | **supports** (reported by automated capability survey) |
| Kilo Code | **supports** (reported by automated capability survey) |
| Claude Code Desktop app | **does not** |
| OpenAI Codex CLI | **does not** — `on_tool_list_changed` is logged, not applied ([openai/codex#10105](https://github.com/openai/codex/issues/10105)) |
| Cursor (IDE + CLI) | **does not** |
| Continue | **does not** |
| Roo Code | **does not** |
| Cline (CLI) | **does not** |
| Qwen Code | **does not** |
| LibreChat | **does not** |
| Claude Desktop · Open WebUI · Jan · Msty · Chatbox | **unknown** |
| Python / TypeScript SDK · FastMCP client | **partial** — expose the event / `subscriptions/listen` stream; re-listing is the caller's job |

Transport compounds this: **stdio is the best-tested path**, while
Streamable-HTTP has seen more refresh regressions. The local stdio default is
the safer configuration.

### The advertisement gotcha

A capable client (Claude Code's CLI) subscribes only when the server's
handshake advertises `capabilities.tools.listChanged: true`. On the
`2026-07-28` sessionless protocol MCP derives that flag from whether the server
serves a `subscriptions/listen` stream. Godot Editor MCP now serves it — it registers
the mcp SDK's `ListenHandler` on FastMCP's low-level server, the same wiring
mcp's own `MCPServer` uses — so the modern `server/discover` advertises
`tools.listChanged: true` and a subscribing client receives
`notifications/tools/list_changed` after `godot_enable_toolset`
([#620](https://github.com/hybridindie/godot-mcp/issues/620)). Clients that
ignore the notification or never open a listen stream still need the pre-load
workaround above. Claude Code holds that stream open and refreshes prompts and
resources too; if the stream keeps closing, reconnect the server from `/mcp` to
pick up changes sooner.

Beyond the push, `godot_enable_toolset` returns the enabled tools' names,
descriptions, and input schemas
([#621](https://github.com/hybridindie/godot-mcp/issues/621)), so the agent can
use them even when its registry never refreshes.

## Sanity check

Just ask your assistant, in plain language: *"is Godot connected, and what's available?"*
It calls `godot_health_check` and `godot_get_server_info` for you — **you never type these
yourself.** If it reports `bridge_connected: false`, open Godot with the addon enabled,
check the status dock, then ask again. If `bridge_bind_error` is set, another server
may own the bridge port: run one server per editor, or give this pair its own
`GODOT_MCP_BRIDGE_URL` (see [multiple sessions](architecture/bridge.md#multiple-sessions)).

Next: [your first session](getting-started-first-session.md).
