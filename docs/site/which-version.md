---
type: index
title: "Which version?"
description: "Stable vs beta: Godot versions, tool surfaces, install commands, and how to tell what you are running."
created: 2026-12-09
updated: 2026-12-09
---

# Which version?

Two channels ship from two branches. **Pick stable unless you are on Godot 4.8.**

| | Stable | Beta |
|---|---|---|
| **Version** | `2026.11.04` | `2026.11.04b2` |
| **Branch** | `stable` | `main` |
| **Godot** | 4.4 floor, validated on 4.7 | 4.4 floor, verified against 4.8-beta2 |
| **Surface** | 201 tools across 29 categories | 208 tools across 29 categories |
| **Adds** | the shared agent harness and the full stable feature set | the 4.8-only surface: engine support reporting, scene metadata, physics read-back, VisualShader groups |
| **Server** | `pip install godot-editor-mcp` | `pip install --pre godot-editor-mcp` |

`pip install` and `uvx godot-editor-mcp` resolve **stable**. The beta is opt-in and
is only published as a pre-release.

## Install the matching addon

The addon and server versions must match. Each tag ships its own
`godot_mcp_addon.zip`:

```bash
# stable — always the latest stable release
curl -L -o godot_mcp_addon.zip \
  https://github.com/hybridindie/godot-mcp/releases/latest/download/godot_mcp_addon.zip

# beta — pinned to the beta tag
curl -L -o godot_mcp_addon.zip \
  https://github.com/hybridindie/godot-mcp/releases/download/2026.11.04b2/godot_mcp_addon.zip

unzip godot_mcp_addon.zip -d /path/to/your/project/
```

## Which should I use?

- **Godot 4.4–4.7 → stable.** It is the validated target, and the beta's extra tools
  refuse to enable on older editors anyway.
- **Godot 4.8 → beta.** The 4.8-only surface is what tracks the engine; expect churn
  between betas.
- **Not sure → stable**, then switch when you move the project to 4.8-stable.

## What the docs describe

This site is built from **`main`** — the beta line — so its tool tables describe the
208-tool beta surface. On stable, expect **201 tools**: the difference is the 4.8-only
tools, which the stable addon does not ship.

`main` can also be a step ahead of the published beta. The published beta
`2026.11.04b2` was verified against Godot 4.8-beta2; `main` now verifies against
4.8-beta3, and those fixes reach you in the next beta. When a page and your server
disagree, the live inventory wins — see below.

## How to tell what you are running

- `godot_health_check` → the server `version`.
- `godot_get_server_info` → the enabled toolsets and their tools (the live surface).
- The addon dock shows the **server version** once the handshake lands.

If the dock and the server disagree, or the addon refuses the handshake, reinstall the
matching addon for the server version you run.

Related: [Install the server](getting-started-install.md) ·
[Install the addon](getting-started-addon.md) · [Skills](reference-skills.md) ·
[Changelog](changelog.md)
