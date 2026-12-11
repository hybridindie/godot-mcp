---
type: index
title: "Glossary"
description: "The words this documentation uses — MCP, toolset, addon, bridge, envelope, honesty fields — in one place."
created: 2026-12-09
updated: 2026-12-09
---

# Glossary

Short definitions of the terms used across these docs. Each links to the page that
explains it in depth.

| Term | Meaning |
|------|---------|
| **MCP** | Model Context Protocol — the standard an AI client uses to discover and call a server's tools, prompts, and resources. |
| **Server** | The Python `godot-editor-mcp` process. It speaks MCP to the client and owns safety, gating, and typing. It holds no Godot logic. |
| **Addon** | The GDScript `EditorPlugin` inside Godot. It dials the server, calls the Godot Editor API, and shows the [status dock](architecture/addon.md). The only layer that touches Godot. |
| **Bridge** | The WebSocket link between the server and the addon. The editor connects out; the server initiates every command. See [bridge & transport](architecture/bridge.md). |
| **Tool** | One callable action, named `godot_<toolset>_<action>` (the toolset prefix is the gate). See [the gating model](architecture/gating.md). |
| **Toolset** | A group of tools with one gate — the same thing as a **category**. The tool argument is `category`. `core` is always on; `inspection` is the only other one on by default. See [toolsets](reference-toolsets.md). |
| **Bundle** | A named preset over toolsets — `author`, `playtest`, or `ship` — so a whole phase is one `enable_toolset` call. Not a separate gate. |
| **Prompt** | A step-numbered workflow template (e.g. `build_scene`, `troubleshoot`) the client renders for guidance. It orchestrates tools; it does not run anything. See [prompts & resources](reference-prompts.md). |
| **Resource** | A read-only `godot://` snapshot (project info, scene tree, selected node) a host can fetch. Mutations never go through resources. |
| **Envelope** | The versioned JSON shape on the wire: `{id, command, params}` out, `{id, ok, result, error, hint}` back. See [the envelope](architecture/envelope.md). |
| **Safety class** | Metadata on every tool — `read_only`, `mutating`, `destructive`, or `runtime` — that sets its risk and required `dry_run`/`confirm`/`consent`. See [safety classes](reference-safety-classes.md). |
| **Approval mode** | The operator's setting (`ask`, `default`, `auto`, `yolo`) for which calls need a human first. The agent cannot change it. See [approvals](architecture/safety.md#approvals-in-one-minute). |
| **dry_run** | Preview: run preconditions and report what *would* happen, with no editor side effect. |
| **confirm** | The self-set accident guard required for some destructive calls. It is not human oversight — the approval mode is. |
| **Honesty fields** | Result fields that separate "looks done" from "is done": `persisted`, `undoable`, `aborted_at`, `skipped_count`, `rescan_pending`, `auto_approved`. See [persistence truth](architecture/persistence.md). |
| **`persisted`** | Whether a save will really keep the change (a node edited inside an instanced scene may not). |
| **`undoable`** | Whether Godot's undo stack can restore the change; very large batches report `false`. |
| **`rescan_pending`** | A parse/result check raced an in-flight filesystem scan — re-run it; it is not a pass. |
| **Runtime probe** | An optional autoload in *your game* that lets the agent inspect and drive a running game. Safe outside a debug session. |
| **Contract version** | The version of the tool/result contract, separate from the build version; additive changes do not bump it. See [the contract](reference-contract.md). |
| **Godot Editor MCP** | The product. Product name, repo (`godot-mcp`), MCP server ID (`godot-mcp`), and CLI (`godot-editor-mcp`) differ on purpose — see [concepts](concepts.md#naming-godot-editor-mcp). |
