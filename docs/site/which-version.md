---
type: index
title: "Which version?"
description: "Stable vs beta: Godot versions, tool surfaces, install commands, and how to tell what you are running."
created: 2026-12-09
updated: 2026-12-11
---

# Which version?

Godot **4.8** shipped on 2026-12-10, and the **stable line supports it**. Two channels
still ship from two branches; both now validate on 4.8.

| | Stable | Beta |
|---|---|---|
| **Version** | `2026.12.11` | `2026.12.12b1` |
| **Branch** | `stable` | `main` |
| **Godot** | 4.4 floor, validated on **4.8** | 4.4 floor, validated on **4.8** |
| **Surface** | 208 tools across 29 categories | 208 tools across 29 categories |
| **Includes** | the full 4.8 surface: engine support reporting, scene metadata, physics read-back, VisualShader groups | the same surface, plus fixes and features landed after the stable cut |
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
  https://github.com/hybridindie/godot-mcp/releases/download/2026.12.12b1/godot_mcp_addon.zip

unzip godot_mcp_addon.zip -d /path/to/your/project/
```

## Which should I use?

- **Godot 4.4–4.8 → stable.** 4.8 is the validated target; older editors still work
  (the floor is 4.4), and the 4.8-only tools report `UNSUPPORTED` there.
- **Beta** is for trying the next cut early. It ships the same 4.8 surface as stable
  today, so there is no engine reason to prefer it.
- **Not sure → stable.**

## What the docs describe

This site is built from **`main`** — the beta line — and describes the **208-tool 4.8
surface**, which the stable release now ships too. `main` can still be a step ahead of
the published beta (fixes merged after the last beta tag), so when a page and your
server disagree, the live inventory wins — see below.

## How to tell what you are running

- `godot_health_check` → the server `version` and the attached engine's support status
  (`validated` for 4.8, `supported` for 4.4–4.7, `prerelease`/`newer` above 4.8).
- `godot_get_server_info` → the enabled toolsets and their tools (the live surface).
- The addon dock shows the **server version** once the handshake lands.

If the dock and the server disagree, or the addon refuses the handshake, reinstall the
matching addon for the server version you run.

Related: [Install the server](getting-started-install.md) ·
[Install the addon](getting-started-addon.md) · [Skills](reference-skills.md) ·
[Changelog](changelog.md)
