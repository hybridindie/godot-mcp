---
type: index
title: "Troubleshooting"
description: "Symptom first: the editor is not connected, a tool is missing, an edit did not save, the editor is busy, or an approval was denied."
created: 2026-12-09
updated: 2026-12-31
---

# Troubleshooting

Find the symptom, run the one check that confirms it, then follow the fix. Every
failure returns a structured `error` + `hint`, so the message usually names the next
step — start there. The full code tables are in [Errors & recovery](reference-errors.md).

| Symptom | Jump to |
|---------|---------|
| "bridge is not connected", no reply at all | [The editor is not connected](#the-editor-is-not-connected) |
| "unknown tool", or a tool you expect is missing | [A tool is missing or gated](#a-tool-is-missing-or-gated) |
| The change is in the editor but not on disk | [The edit did not save](#the-edit-did-not-save) |
| The parse check says OK but the script still fails | [A stale parse result](#the-parse-result-is-stale) |
| A batch stopped partway, or undo does nothing | [A batch stopped partway](#a-batch-stopped-partway) |
| "editor is busy", timeouts | [The editor is busy](#the-editor-is-busy) |
| It keeps asking, or refused with `APPROVAL_DENIED` | [Approvals](#approvals) |
| Version mismatch, dock shows `(unknown)` | [Version mismatch](#version-mismatch) |
| Two editors fight over one bridge | [Two editors, one bridge](#two-editors-one-bridge) |
| Play mode works but live inspection does not | [The runtime probe](#the-runtime-probe-is-missing) |

## The editor is not connected

Run `godot_health_check`. `bridge_connected: false` means nothing can reach the editor.

1. Is Godot open on the project, with **Godot Editor MCP - Addon** enabled? The dock dot
   is green only when the addon has dialled the server.
2. Does the dock show the same bridge URL the server listens on? Default
   `ws://127.0.0.1:9080`; both sides read `GODOT_MCP_BRIDGE_URL`.
3. Did the server fail to bind? The `BRIDGE_DISCONNECTED` hint names the bind cause and
   the port to change, rather than blaming the editor (#883).

The addon connects out and retries with backoff, so either side can start first.

## A tool is missing or gated

`unknown tool` is almost always **gating**, not a bug. Only `core` + `inspection` are on
by default; the agent enables the rest:

```text
godot_list_toolsets()                  # what exists and what is enabled
godot_enable_toolset("scene_edit")     # enable a toolset, a bundle, or a list
```

A **version-gated** toolset refuses to enable on an older editor (`PRECONDITION_FAILED`
with `required=godot_version`); the 4.8-only tools report `UNSUPPORTED` on 4.4–4.7 —
see [Which version?](which-version.md).

## The edit did not save

A change can show in the editor and still be lost on save when it lands inside an
**instanced scene**. The result says so: `persisted: false`, with a hint naming the
owning scene. Check `undoable` too — it is `false` for writes the undo stack cannot
restore, and for very large batches. Read the result before reporting done:
[persistence truth](architecture/persistence.md) and [verify your work](guides-verify.md).

## The parse result is stale

A script parse check that raced an in-flight filesystem scan returns
`rescan_pending: true`. That is not a pass — re-run the check once the scan finishes.
`godot_health_check` shows the editor's `editor_status`.

## A batch stopped partway

Batch results do not pretend to be all-or-nothing. `aborted_at` names the item that
stopped it and `skipped_count` says how many never ran; over 20 nodes the batch reports
`undoable: false` (undo is not tracked across that many), so use version control or
smaller batches.

## The editor is busy

`EDITOR_BUSY` means the call was refused because the editor is importing, showing a
modal, or otherwise busy (#762). Nothing ran. Wait, then retry — `godot_health_check`
reports when the editor is `ready`. A `TIMEOUT` with a readiness `reason` is the same
condition on a call that was already in flight.

## Approvals

- **It keeps asking.** The mode is `ask` or `auto`; `auto` still asks before
  destruction on purpose. See [approvals in one minute](architecture/safety.md#approvals-in-one-minute).
- **`APPROVAL_DENIED`.** The webhook or guard denied it, the token expired (120s),
  or it was bound to different args. Call `godot_describe_tool` with the exact
  arguments and use the returned `token`; do not reuse it for other args.
- **`[required=confirm]`.** Under `default` with no approval configured, or when an
  overwrite-capable file writer would replace an existing file without confirmation:
  preview with `dry_run`, then pass `confirm=True`.
- **`CONSENT_MISMATCH`.** Token approval is on and the token is missing, expired,
  replayed, or bound to other args.

## Version mismatch

The addon and server must match. Compare `godot_health_check().version` with
`godot_get_server_info()`, and with the version the dock shows. If the dock shows
`(unknown)` for the server or the approval mode, it is talking to an older server —
reinstall the matching addon. Release and matching addon zips: [Which version?](which-version.md).

## Two editors, one bridge

One server serves one editor. A second editor takes the bridge over and the first gets a
`PEER_REPLACED` notice: its dock turns purple and stops reconnecting (#593). Close the
extra editor, or run a second server on its own bridge port. Running several clients
against one editor is fine — see [remote & multi-client](getting-started-openwebui.md).

## The runtime probe is missing

Live input, property monitoring, and paused-frame inspection need the probe autoload in
**your game's project** (`[required=runtime_probe]`). Register `MCPRuntimeProbe` as an
autoload; it no-ops outside a debug session and is safe to leave enabled.

## Still stuck

```bash
godot-editor-mcp doctor --project /path/to/project   # checklist + a fix per failure
GODOT_MCP_LOG_LEVEL=DEBUG godot-editor-mcp            # structured stderr, one JSON line each
```

Point the assistant at the workflow prompts — `troubleshoot` (symptom → checks →
fix) and `debug_scene` (a failing scene) — and the full [error reference](reference-errors.md).
