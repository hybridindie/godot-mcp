---
type: index
title: "Errors & recovery"
description: "The stable error-code enum and the recovery table — every failure names its fix."
created: 2026-09-19
updated: 2026-12-31
---

# Errors & recovery

Errors are structured data an agent can act on. Never a stack trace, never
silent, and every failure names a fix.

::: tip Starting from a symptom?
[**Troubleshooting**](troubleshooting.md) walks the common ones — bridge down, a gated
tool, an edit that did not save, a busy editor, a denied approval — in the order you
would check them.
:::

## The error-code enum

The `ErrorCode` enum (`mcp_server/models/envelope.py`) has **sixteen** members.
Ten can cross the bridge from the addon:

| Code | Meaning | Typical cause |
|------|---------|---------------|
| `PRECONDITION_FAILED` | a required state is missing | no scene open, missing `confirm`, toolset version gate |
| `RESOURCE_NOT_FOUND` | a node/scene/script/resource path does not exist | typo'd path; use `get_scene_tree` / `get_filesystem_tree` first |
| `VALIDATION_ERROR` | parameters are malformed or refused | unknown ProjectSettings key, dimension mismatch, bad enum value |
| `BRIDGE_DISCONNECTED` | Godot is not reachable | editor closed / addon disabled / bridge URL wrong, or the server could not bind the bridge port (the hint names the bind cause and the port fix, #883) |
| `TIMEOUT` | the request outlived its timeout (may carry a readiness `reason`) | a capture that never landed; a stalled editor |
| `INTERNAL_ERROR` | a handler failed without producing a response | a GDScript error inside the addon (see the editor's Output panel) |
| `APPROVAL_DENIED` | the webhook or guard denied the call (the `ask`/`auto` modes or a configured backend), or its approval expired/was replayed/was bound to other args | retry with a fresh approval; do not send different args under an old one |
| `PEER_REPLACED` | a server **notice** to the editor that a second editor took over the bridge (not a tool failure) | two editors pointed at one server; the replaced dock shows purple and stops reconnecting (#593) |
| `UNSUPPORTED` | the capability exists but this Godot version cannot provide it | paused-frame stack/eval not exposed to debugger plugins on 4.7 (#677); upgrade or use a supported path |
| `RESPONSE_TOO_LARGE` | an addon reply exceeded the outbound buffer and was dropped | an oversized payload from the editor; narrow the request (#647) |

Six are **server-side** decisions that never reach the bridge (the server rejects
before dispatching, or bounds the payload locally):

| Code | Meaning | Typical cause |
|------|---------|---------------|
| `PARAM_ERROR` | a path parameter rejected server-side before the bridge call | a script/resource path that isn't `res://`-contained (`res://../…`, `res:///abs`) |
| `OUTPUT_LIMIT` | a result payload would exceed the 25k character cap | an oversized `snapshot_subtree` — narrow with `max_depth` |
| `DOWNLOAD_FAILED` | fetching a remote asset failed | a bad URL, an HTTP error status, or a transport failure in `import_asset` |
| `UNDECLARED_PARAMETER` | an argument the tool does not declare (#757) | the `hint` lists the accepted names; `next_call` renames a near-miss |
| `CONSENT_MISMATCH` | token approval is configured, and the consent token is missing, expired, replayed, or bound to different args (#759/#968). A consent secret alone is not a human: it does not satisfy an enabled guard. | call `godot_describe_tool` with the exact args, then pass its `token` as `consent` |
| `EDITOR_BUSY` | a mutating call was refused because the editor is importing, showing a modal, or busy (#762) | wait for the editor to finish, then retry; `godot_health_check` shows `editor_status` |

## The recovery table

| Error / symptom | Fix |
|-----------------|-----|
| `unknown tool` | the toolset isn't enabled → `godot_enable_toolset(...)`; or you mixed a server-side tool with an editor tool |
| `[required=active_scene]` | `godot_scene_edit_open_scene(path)` or `create_scene` |
| `[required=confirm]` | only under `default` with no approval configured, or refusing an overwrite without confirmation → `dry_run` first, then `confirm=True` |
| `[required=consent]` | token approval is configured → `godot_describe_tool(tool, args)` and pass its `token` as `consent` |
| `[required=editor_ready]` | the editor is importing/modal/busy — retry when `godot_health_check` reports `ready` |
| `[required=bridge_connected]` | open Godot with the addon; check the status dock |
| `[required=runtime_probe]` | register `MCPRuntimeProbe` as an autoload |
| `[required=play_session]` | `godot_runtime_play_scene(scene_path=…)` before inspecting or injecting input |
| `[required=game_not_breaked]` | the game is frozen at a debugger break → `godot_debugger_continue_execution` |
| `[required=godot_version]` | the toolset needs Godot 4.4+ → upgrade the editor |
| `[required=godot_bin]` | install Godot or set `GODOT_MCP_GODOT_BIN` (or `GODOT_BIN` on CI) |
| `[required=project_dir]` | set `GODOT_MCP_PROJECT_DIR` or open the project in Godot |
| `[required=toolset]` | `godot_enable_toolset(category=…)` for the tool you are calling |
| `[required=tool_lookup]` | the server could not resolve the tool to evaluate its policy gates → retry; check the server log if persistent |
| `[required=containment]` | an undo/redo file callback was refused outside project containment → check the project files and paths before continuing |
| `[required=human_approval]` | the guard (`ask`/`auto` or a configured backend) denied, or the approval expired/was replayed → call again for a fresh approval |
| `VALIDATION_ERROR: Unknown ProjectSettings key … did you mean …` | use the suggested key (e.g. `application/run/main_scene`, not `application/config/main_scene`) |
| `persisted: false` + `hint` | act on the hint (e.g. `godot_scene_edit_set_editable_children`) or retarget |
| `rescan_pending: true` | re-run the parse check once; the editor's scan hadn't flushed |
| `NON-ZERO EXIT` on a real crash | read `errors[]` from the run; fix and re-verify |
| `RUN TIMED OUT` | if the game never self-quits, pass `expected_timeout=true` to `godot_debug_workflow` |

## Which error wins

`tools/call` runs one ordered pipeline (ADR 0001): coercion → toolset →
undeclared argument → readiness → consent/approval → invoke → result validation
→ receipt. A call that can never run is refused before any approval prompt, so
a missing toolset or a misspelled parameter always wins over `CONSENT_MISMATCH`
or `APPROVAL_DENIED`.

## Design rules

1. **Failures are data.** `{ok: false, error, hint}` crosses the envelope;
   the server shapes the same structure into a `ToolError` for the client.
2. **`hint` is for recovery** — written for an agent with no human in the
   loop. A hint that restates the code is a bug.
3. **Preconditions carry `required`** — the machine-checkable name of what to
   satisfy. Errors may also carry `next_call` (a fully-formed follow-up call) in
   the result's `structuredContent` so recovery is executable, not prose (#757).
4. **No partial success.** A result never reads as success when the effect
   half-failed: `aborted_at`, `undoable`, `persisted`, and `rescan_pending`
   exist so the agent never has to guess.
5. **No invented codes.** Clients match on the enum; a new code is an additive
   contract change.

The envelope-level rules are pinned by contract tests against a fake addon
peer — a shape change without a contract-test update is a drift bug.