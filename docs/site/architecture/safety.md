---
type: index
title: "The safety model"
description: "Safety classes, preconditions, dry_run/confirm, and why safety lives in the server."
created: 2026-09-19
updated: 2026-12-31
---

# The safety model

Every tool carries a **safety class** that determines its risk and required
parameters. The class is metadata on the tool (`meta.safety_class`), and every
class change is pinned by contract tests.

## Approvals in one minute

The class says *what* a call can do; a separate **operator** setting says *who
must say yes first*. The agent can never change this setting.

| Mode | `mutating` calls | `destructive` calls |
|------|------------------|---------------------|
| `ask` | ask | ask |
| `default` (default) | run | token if configured, else `confirm=True` |
| `auto` | run | ask |
| `yolo` | run | run — audited (`auto_approved: true`) |

Set it once with `GODOT_MCP_APPROVAL_MODE` or `--approval-mode`; the dock can
change it for the current session. Gating, preconditions, `dry_run`, and path
containment stay on in every mode.

**Which mode?** `ask` to see every edit; `default` for normal work; `auto` for
long autonomous sessions that still stop at destruction; `yolo` only with
version control as the backstop.

## The classes

| Class | Risk | Extra params | Examples |
|-------|------|--------------|----------|
| `read_only` | None | none | `get_scene_tree`, `scripts_read`, `shader_validate` |
| `mutating` | Reversible/additive change (UndoRedo) | `dry_run: bool = False` | `create_node`, `set_node_property`, `attach_script`, `set_resource_property` |
| `destructive` | Removes/overwrites existing data, or an irreversible disk/project write | `dry_run` **and** `confirm: bool = True` | `delete_node`, `reload_scene`, `close_scene`, `remove_audio_bus`, `delete_resource_file`, `create_resource`, `set_setting`, `cross_scene_set_property`, `register_autoload`/`unregister_autoload`, `disconnect_signal` |
| `runtime` | Controls/side-effects game execution | varies | `play_scene`, `run_and_capture`, `export_project`, `monitor_property`, `stop_recording`, `rescan_filesystem`, `evaluate_expression` |

### Classification rule

The class follows the effect, not the verb (issue #638):

- **Reversible, additive editor edit** (UndoRedo restores it) → `mutating`.
- **Removes/overwrites existing data, or writes disk/project state the undo
  stack does not cover** → `destructive`. That includes resource/scene file
  writes (`create_resource`, `cross_scene_set_property`), `ProjectSettings`
  persistence (`set_setting`, `register_autoload`/`unregister_autoload`), and
  breaking a signal connection (`disconnect_signal`) — even where the editor
  happens to undo-track the step, the agent must opt in.
- **Side-effecting observation** (starts/stops a recorder, starts sampling,
  triggers a reimport) → `runtime`, not `read_only`.
- **Overwrite-capable mutating writers** (tools whose `save_path`/target may
  replace an existing file: `create_scene`, `create_theme`, `create_tileset`,
  `create_mesh_library`, `create_material_from_textures`, `import_asset`,
  `move_resource_file`) keep a nominal `mutating` listing but are escalated to
  `destructive` confirm/consent/approval in the call policy (and for
  `run_commands` entries). They accept `confirm`, refuse to replace an existing
  file without it, and require approval/consent wherever destructive calls do.

A contract test (`tests/contract/test_safety_classification.py`) pins the class
of every tool the audit touched, so a misclassification fails CI.

## Approval modes (ADR 0002)

The operator chooses one mode with `GODOT_MCP_APPROVAL_MODE` (or
`--approval-mode`; CLI beats env) — never with a tool call. The mode decides
which calls reach a human; the approval stage below implements it.

| Mode | `read_only` | `mutating` | `destructive`, and `runtime` flagged `writes_disk`/`executes_code` |
|---|---|---|---|
| `ask` | runs | **asks** | **asks**; consent token when token approval is configured |
| `default` | runs | pre-mode behavior (runs, or asks when a backend is configured) | token when configured, else `confirm=True` |
| `auto` | runs | runs | **asks**; never satisfied by bare `confirm` |
| `yolo` | runs | runs | runs; the server injects `confirm=True` and audits the bypass |

`ask` and `auto` force the elicitation guard even when
`GODOT_MCP_APPROVAL_REQUIRE` is unset. An unreachable webhook denies
(`APPROVAL_DENIED`, fail closed).

**The mode changes approval only.** Toolset gating, undeclared arguments,
editor readiness, path containment, preconditions and `dry_run` still run in
every mode. A `yolo` session is not a validation bypass.

### Tokens and the human

- A consent token binds the exact tool and canonical args, expires (120s), and
  is spent only when the tool actually runs.
- A webhook-minted token carries human approval and pre-clears the guard.
- A **consent secret alone is not a human**: it binds the args but never
  pre-clears an enabled guard. Under `ask`/`auto` the guard still asks; under
  `default`, the old shortcut for this case was an approval bypass and is fixed
  (ADR 0002).

### `yolo`

`yolo` turns approval off and records the decision. The server injects
`confirm=True`, logs one audit line per gated call (`tool`, class, args digest)
and stamps `auto_approved: true` on the receipt. **Git is the only backstop for
non-undoable writes** — the VCS snapshot proposed in #760 is not shipped — so do
not use `yolo` on a project without version control.

### The dock

The dock shows the active mode (`YOLO` prominently) and lets the operator change
it. A loosening (`default` → `auto` → `yolo`) needs the editor focused; that is
a stray-click guard, not a security boundary (the server re-checks the flag). A
dock change is session-only: a restart returns to the env/CLI mode. An older
server/addon shows `(unknown)` rather than guessing.

### The client's own permissions

MCP clients already prompt per call and read `destructiveHint`. Annotations stay
truthful in every mode, so `yolo` does not silence the client's own permission
prompt; the operator must relax that separately. `ask`/`auto` can prompt twice
when the client also prompts — resolve that with the client's allowlist.

`GODOT_MCP_APPROVAL_REQUIRE` is deprecated: `true` maps to `ask` for one release;
an explicit mode wins.

Two knobs do the work:

- **`dry_run=True`** runs preconditions and returns what *would* happen. For
  most mutations the preview carries the same persistence verdict the real run
  will stamp — the tool sends the read-only `cmd_node_persistence` probe, and
  the addon answers with the same rule the real handler applies (preview and
  real run always agree).
- **`confirm=True`** is the no-approval accident guard: it is required for a
  destructive tool only under `default` with no token approval configured.
  Without it:
  `PRECONDITION_FAILED: This call discards unsaved changes. Set confirm=True
  to proceed. [required=confirm]`. The server enforces this; the addon honors
  the flag defensively too.

**What `confirm` does and does not protect against.** `confirm` is an *accident
guard*: the agent sets it itself, so it stops a tool being called by reflex
without deliberation — it is **not** human oversight. Real human-in-the-loop
oversight is the **approval stage**, whose friction the mode sets (see
[Approval modes](#approval-modes-adr-0002)): token approval
(`GODOT_MCP_CONSENT_SECRET`/`GODOT_MCP_APPROVAL_WEBHOOK`) or the elicitation
guard (`GODOT_MCP_APPROVAL_REQUIRE`, or the `ask`/`auto` modes).
`mutating`/`destructive` calls — and
`runtime` tools flagged `writes_disk`/`executes_code` (`export_project`,
`evaluate_expression`, and project-executing runtime tools such as
`run_and_capture`, `run_tests`, `play_scene`, `debug_workflow`,
`validate_project`, `validate_shader`) — are routed to it. With a webhook
configured, an **unreachable** webhook now fails **closed** (denies) by default
(issue #638); set `GODOT_MCP_APPROVAL_FAIL_OPEN=true` to opt into fail-open.

## Preconditions

Checked **before** any side effect, and failing with a structured error —
never a Python exception:

| Precondition | Required token | Recovered by |
|--------------|----------------|--------------|
| `require_bridge_connected` | `bridge_connected` | open Godot + enable the addon |
| `require_active_scene` | `active_scene` | `open_scene` / `create_scene` |
| `require_node_exists(path)` | — (`RESOURCE_NOT_FOUND`) | `get_scene_tree` to find real paths |
| `require_godot_binary` | `godot_bin` | install Godot / set `GODOT_MCP_GODOT_BIN` |
| toolset version gate | `godot_version` | upgrade the editor |
| toolset gate | `toolset` | `godot_enable_toolset(category=…)` |
| project dir required | `project_dir` | set `GODOT_MCP_PROJECT_DIR` or open a project |
| runtime play session | `play_session` | `godot_runtime_play_scene(scene_path=…)` |
| runtime probe | `runtime_probe` | register `MCPRuntimeProbe` as an autoload |
| game-not-break gate (input sim) | `game_not_breaked` | `godot_debugger_continue_execution` |
| human approval gate | `human_approval` | use `ask`/`auto`, or configure a webhook/guard, then approve |
| consent token (token approval) | `consent` | `godot_describe_tool(tool, args)` → pass `token` as `consent`; not required under `yolo` |
| editor readiness | `editor_ready` | wait for import/modal to finish; check `editor_status` |
| destructive confirm (`default`, no approval configured) | `confirm` | preview with `dry_run`, then retry with `confirm=True` |

Unexpected tool-lookup failures fail closed: the call is refused with
`INTERNAL_ERROR` (`required=tool_lookup`) rather than skipping the policy gates.
Undo/redo callbacks that refuse an out-of-project file operation return a
structured `INTERNAL_ERROR` (`required=containment`) from the history command
instead of silently doing nothing.

## Where safety lives, and why

All safety logic lives in `mcp_server/safety.py` — **never** in the addon.

Reasoning:

- The addon is the only layer that touches Godot, but it is the *least*
  trustworthy layer: it runs inside the editor process, next to user code, and
  is version-coupled to Godot. Keeping it a dumb, auditable executor means a
  corrupted addon cannot bypass the `confirm` gate.
- The server owns the classes/params once, and the same rules apply across
  stdio, HTTP, and Docker — a safety decision made in GDScript would only
  protect Godot clients.
- The split makes the surface reviewable: `safety.py` (one file) is where an
  auditor reads the whole permission model.

The classes apply **in every transport mode**; transport-level auth is a second,
separate layer that gates *who can connect at all*: a non-loopback HTTP bind
requires `GODOT_MCP_AUTH_TOKEN` **and** TLS — native cert/key or an explicit
`GODOT_MCP_HTTP_ALLOW_INSECURE=true` behind a trusted TLS proxy (#882) — while
loopback needs neither. The static token is compared in constant time; it is a
single shared secret, not multi-user auth. Listener hardening (#636) is the
third: the bridge refuses browser-`Origin` WebSocket handshakes and the HTTP
transport's Host/Origin guard is on by default, so a visited web page (WebSocket
same-origin exemption, DNS rebinding) can't reach the code-executing tools —
while a *local* process still only needs the bridge/token, since loopback is
single-user by design.

### Batch tools don't bypass the gates

A macro/batch tool is a convenience, not a privilege escalation. `run_commands`
resolves each sub-command back to the tool that backs it and enforces that
tool's policy per entry (#634): a sub-command from a disabled toolset is
refused, a destructive entry needs `confirm=True`, params go through the path
preflight, and an unknown `cmd_*` is refused — a batch containing a delete or an
overwrite-capable writer is presented to the approval gate as `destructive`,
not as the outer tool's `mutating` class. Overwrite-capable writers also require
the batch's outer `confirm` and receive it in their addon params. Under `yolo`
the batch is auto-approved with `confirm` injected, exactly like any other gated
call.

### Path containment

Every file-path parameter is a `ResPath` (a contained `res://` path) — the
server rejects a missing scheme, an absolute filesystem path, a `res://../`
escape, backslashes, NUL bytes, colons (Windows drives/ADS), and
trailing-dot/space components at the schema boundary, before the bridge
round-trip (#637). The addon's
own `begins_with("res://")` check is not trusted for this. `run_commands`
sub-commands, which bypass the argument schema, are re-checked by the same
preflight predicate. Node paths (`Player/Gun`) are not `res://` paths and are
exempt. `export_project`'s `output_path` is confined to the project dir: a target
outside it is refused unless `confirm=True`.

### Link and hardlink policy

The project filesystem policy is strict and fail-closed (#1054, #1055, #1058,
#1059):

- **Links are never followed.** VCS snapshot and restore reject every symlink or
  Windows junction in the project tree (internal, external, broken and cyclic)
  with a path-specific error before staging or writing; restore validates every
  snapshot target and existing component, including for `dry_run`. The static
  analysis scan skips links instead of following them, indexes each real file
  once under its canonical `res://` path in deterministic order, and never
  enters a junction or loop. Windows junction detection works on Python 3.11
  via reparse-point `lstat` metadata and `Path.is_junction()` on 3.12+.
- **Hardlinked regular files (`st_nlink > 1`) are rejected** (and skipped by
  analysis) because a hardlink can alias content reachable outside the project
  even though its path canonicalizes inside. The Python containment helper
  refuses them for both reads and writes. Godot's `FileAccess` cannot expose
  `st_nlink`, so addon-side operations carry that residual limitation; every
  Python path that touches the project filesystem applies the policy.
### Scene save containment and verification (#1056-#1064)

Every scene save (`save_scene`, `save_all_scenes`, the composite tools with
`save=True`, and `extract_scene` with `save_current=True`/its new prefab) runs
the shared addon guard (`mcp_save_guard.gd` for the save transaction/report,
`mcp_save_paths.gd` for containment and the project-wide link scan). The link
scan is cached for one command dispatch so multi-scene saves do not re-walk the
project for every tab, and is fresh on every new command. Before the first write
it checks:

- the scene target — must be a regular contained `res://` file (missing,
  directory, escaping, and any symlinked/junction path component are refused;
  links are refused **inside and outside** the project);
- every resource that may be written with the scene — resources referenced by
  the edited tree (scripts, instanced scenes, `Resource` properties) and
  `ext_resource` paths in text scenes. Any external/escaping/symlinked target
  refuses the whole operation before any write (including every scene in
  `save_all_scenes`, which validates all targets first and saves nothing when
  one is refused).

After the write each saved scene target is checked again: if it now resolves
outside the project (or is no longer contained), the call returns an error
stating that a file **may have been written outside** the project.
`save_scene`/composite/extract verify the file is a regular file and, when an
edit was expected, that it changed (or that the editor no longer reports it
dirty); `saved: true` is never returned for a refused or failed write, and the
error names the scene and states what edit remains unsaved. `extract_scene`
applies the post-write check to the new prefab too. `save_all_scenes` counts
only scenes actually saved and confirmed (clean skipped scenes are excluded) and
names saved/unsaved scenes on failure; open scenes without a path are refused.

**Residual TOCTOU risk (#1064).** Godot's file API takes paths, not directory
handles, so no platform lets the addon pin a write to the directory checked
before the save. Prevention during the write is **not** implemented;
post-save re-check is detection only (it cannot undo an external write):

| Platform | Before save | During save | Not covered |
|----------|-------------|-------------|-------------|
| Linux / macOS | lexical containment + symlink component check (`DirAccess.is_link`) | no prevention; a directory swapped to a symlink and still linked after the write is detected after the save | swap reversed before the second check, resources redirected then restored, editor `@tool`/plugin code writing files, temp files left by a crash |
| Windows | lexical containment + `DirAccess.is_link` (symlinks and Junctions/reparse points refused) | no prevention; same post-save detection. Godot safe-save writes temp+replace by path, so each step is redirectable | same as above (a held-open file can block a swap in some setups, but no lock/protection files are used) |

Unsaved-content reporting (#1062) is best-effort: scripts are read from
`ScriptEditor.get_unsaved_files()`, resources referenced by the saved scene from
`EditorInterface.is_object_edited()`, and dirty scenes from
`get_unsaved_scenes()` (4.7+). Godot exposes no complete list of unsaved
resources, so save results report `unsaved_scripts`/`unsaved_resources` and a
hint when detected, without claiming that unrelated changes were saved. On
Godot 4.4-4.6 `get_unsaved_scenes()` is unavailable: `save_all_scenes` then
counts scenes whose file changed (clean untouched scenes are still excluded),
and cannot distinguish a clean scene from a dirty scene whose write silently
produced identical bytes.

## Honesty as safety

The most dangerous failure mode is a result that reads like success but isn't.
The persistence system exists for exactly that:

- Structural edits stamp `persisted` with a `reason` +
  actionable `hint` (see [persistence](persistence.md)).
- Batch sets above 20 nodes report `undoable: false`.
- `run_commands` reports `aborted_at` / `skipped_count` / an unsaved-scene
  hint.
- Parse checks report `rescan_pending` when they raced an importer scan.
- Timeout kills are distinguished from crashes.
- A `TIMEOUT` on a **mutating** command carries `may_have_applied: true` + a hint
  to re-read state: the editor drains commands serially, so a timed-out mutation
  can still run after the agent gave up (#644).

These fields are contract-pinned; skills and evals treat them as ground truth.
The rule of thumb in the codebase: **a result never reads as success when the
effect half-failed.**

## UndoRedo

Every create/rename/delete/set operation registers with
`EditorUndoRedoManager` — the human's undo stack covers agent actions. The
documented exceptions report themselves: batch sets above 20 nodes bypass the
stack for performance (`undoable: false` in the result), and
`set_setting`/file-only resource authors are not undo-tracked (their contracts
say so).