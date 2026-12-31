---
type: index
title: "Which version?"
description: "Godot support, the current release, the matching addon, and how to tell what you are running."
created: 2026-12-09
updated: 2026-12-31
---

# Which version?

Godot **4.8** shipped on 2026-12-10, and the current release supports it.

| | Current release |
|---|---|
| **Version** | `2026.12.31` |
| **Godot** | 4.4 floor, validated on **4.8** |
| **Surface** | 208 tools across 29 categories |
| **Includes** | the full 4.8 surface (engine support reporting, physics read-back, VisualShader groups), the MCP Skills extension (`skills/list`, `skills/get`, `skill://` resources), double-click input simulation/recording, and the `2026.12.31` security-hardening follow-up (overwrite confirm/approval, containment, VCS, and fail-closed fixes) |
| **Server** | `pip install godot-editor-mcp` |

`pip install` and `uvx godot-editor-mcp` resolve the current release. There is no
beta or prerelease channel to opt into: the prerelease channel existed only for the
Godot 4.8 betas and is retired now that 4.8 is stable.

## Install the matching addon

The addon and server versions must match. Each tag ships its own
`godot_mcp_addon.zip`:

```bash
# always the latest release
curl -L -o godot_mcp_addon.zip \
  https://github.com/hybridindie/godot-mcp/releases/latest/download/godot_mcp_addon.zip

unzip godot_mcp_addon.zip -d /path/to/your/project/
```

## Which Godot version?

- **Godot 4.4–4.7 → supported.** The floor is 4.4; the 4.8-only tools report
  `UNSUPPORTED` there.
- **Godot 4.8 → validated.** This is the validated target.
- **Newer than 4.8 → not validated.** `godot_health_check` reports `newer` and warns.

## What the docs describe

This site is built from **`main`** — the development line — and describes the
**208-tool 4.8 surface**, which the current release (`2026.12.31`) ships too. `main`
can still be a step ahead of the release (fixes and features merged after the tag),
so when a page and your server disagree, the live inventory wins — see below.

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
