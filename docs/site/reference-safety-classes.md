---
type: index
title: "Safety classes"
description: "The class model, dry_run/confirm semantics, and the class × tool matrix rules."
created: 2026-09-19
updated: 2026-12-31
---

# Safety classes

Every tool carries exactly one safety class in `meta.safety_class`, and the
class determines the required parameters. The authoritative rule text lives in
[`.claude/rules/mcp-tools.md`](https://github.com/hybridindie/godot-mcp/blob/main/.claude/rules/mcp-tools.md);
the machine-checked matrix is [`docs/tool-contracts.md`](https://github.com/hybridindie/godot-mcp/blob/main/docs/tool-contracts.md).

## The model

| Class | Risk | Extra params | UndoRedo |
|-------|------|--------------|----------|
| `read_only` | Never mutates | none | n/a |
| `mutating` | Reversible editor change | `dry_run: bool = False` | wrapped |
| `destructive` | Deletes/overwrites; maybe irreversible | `dry_run`, plus the approval the mode requires: `consent: str` (token approval), the guard elicitation, or `confirm: bool = True` under `default` with no approval configured | wrapped (captures prior state) |
| `runtime` | Controls game execution | varies | varies |

### Overwrite-capable mutating tools

Some file-writing tools can replace an existing project file. They keep
`mutating` as their nominal listing class but carry
`MUTATING_OVERWRITE_CAPABLE` metadata (`overwrite_capable: "true"`):
`create_scene`, `create_theme`, `create_tileset`, `create_mesh_library`,
`create_material_from_textures`, `import_asset`, and `move_resource_file`.

- The call policy escalates them to `destructive` for confirm/consent/approval
  (including `run_commands` entries), and their MCP surface advertises
  `destructiveHint=true` plus the `consent` argument.
- They accept `confirm`: replacing an existing target without it is refused.
- `import_asset` with `overwrite=true` and real `move_resource_file` calls
  require `confirm=True`; in approval modes the server injects `confirm` after
  approval, exactly like other destructive calls.

## `dry_run`

Runs preconditions and returns what *would* happen. Key properties:

- Nothing is sent to the editor (asserted by contract tests — `"cmd_…"` absent
  from the bridge traffic).
- The preview carries the **same persistence verdict** the real run will stamp
  (the `cmd_node_persistence` probe runs the identical rule).
- Batch previews report the projected `undoable` flag.
- A dry-run must never be a containment bypass: the same server-side path
  containment (`res://`-only) applies to the preview's existence probe.

## `confirm`

Required for a destructive tool **when the mode is `default` and no approval is
configured**. `ask`/`auto` never accept bare `confirm` (they ask a human);
`yolo` injects it. The refusal is a structured precondition, so an agent can
react:

```jsonc
{ "error": "PRECONDITION_FAILED",
  "hint": "This call discards unsaved changes. Set confirm=True to proceed.",
  "required": "confirm" }
```

The recommended flow: `dry_run=true` first (read what will be affected), then
the one approval that applies. With token or guard approval the server injects
`confirm=True` after approval, so `confirm` is not a second gate. Destructive
tools that remove state capture that state for undo (e.g. `remove_audio_bus`
restores the whole bus + effects on undo; `delete_resource_file` restores exact
bytes, except a file over the undo byte cap (`GODOT_MCP_UNDO_MAX_BYTES`, default
16 MiB), which reports `undoable: false` with a VCS hint).

## One approval flow (#968)

`confirm` is self-set, so it guards against accidents, not against an agent that
has decided to do something destructive. Real oversight is the approval stage,
whose friction the operator's mode sets (ADR 0002); there is exactly one
agent-facing flow. Read `godot_get_server_info().approval` at session start
(`mode`, `confirm_required`, `token_required`, `asks_mutating`,
`asks_destructive`).

For a destructive call, the flow is always the same: preview with
`dry_run=True`, call `godot_describe_tool(tool, args)` with the exact
arguments, then follow its `hint`. A `consent_required: true` result means pass
its `token` as `consent`; a `false` result means approve the elicitation if the
client asks (guard approval), or pass `confirm=True` when `confirm_required` is
true.

Token approval is enabled by `GODOT_MCP_CONSENT_SECRET` or
`GODOT_MCP_APPROVAL_WEBHOOK`; guard approval by `GODOT_MCP_APPROVAL_REQUIRE`
or by the `ask`/`auto` modes, which force it. With none of them, `confirm` is
the accident guard under `default`. Under `yolo` no approval is needed: the
server injects `confirm`, stamps `auto_approved: true` on the receipt, and
audits the bypass — every non-approval gate still runs.

A consent token is an HMAC over the exact `(tool, canonical args)`, expires
(120s), and is single-use. The webhook is consulted when the token is minted,
so the approved args are the executed args and the call does not ask twice.
Only a webhook-minted token pre-clears; a consent secret alone is not a human
and never pre-clears an enabled guard, so `ask`/`auto` still ask after the
token. A missing, changed, expired or replayed token returns `CONSENT_MISMATCH`
with a `next_call` to `godot_describe_tool`.

The guard's elicitation is bound to the exact call (tool, args, safety class),
expires and is single-use; a denial, expiry or binding mismatch is
`APPROVAL_DENIED`. `dry_run=True` never needs approval. `confirm=True` is
accepted in every mode but is only *required* under `default` with no approval
configured; `ask`/`auto` ask instead, and `yolo` injects it.
`GODOT_MCP_CONSENT_SECRET` both enables token approval and pins the HMAC key
across restarts; unset with no webhook, no token is minted and a random
per-process key is irrelevant.

## Where the classes come from

The class is metadata on the tool registration; `mcp_server/safety.py` owns
`MUTATING` / `READ_ONLY` / `DESTRUCTIVE` / `RUNTIME` /
`MUTATING_OVERWRITE_CAPABLE` constants and the `enforce_preconditions`
decorator that checks them. The addon never decides whether an action is
allowed — it honors the flags defensively (e.g. the add-on-side `confirm`
checks on `cmd_delete_node` and overwrite-capable file writers).

## The matrix rules

The full class × tool matrix is machine-checked (`docs/tool-contracts.md` +
tests). Invariants:

- No mutating/destructive tool lacks `dry_run`.
- No destructive tool lacks `confirm`.
- No tool merges classes (delete is never folded into a fat "node" tool — the
  gate would be buried).
- Read-only tools never mutate — a `read_only` tool that writes is a bug the
  contract tests catch.

## `godot_undo`

Every UndoRedo-wrapped mutation is reversible by the human's own undo stack;
`godot_undo` (always-on `core`) steps back one action. The documented
exception: batch sets above 20 nodes bypass the stack for performance — and
the result says so via `undoable: false` (the scene is still marked dirty, #643).
Undo/redo file callbacks re-check project containment; a refused callback is
logged and returned as a structured `INTERNAL_ERROR` from `godot_undo` /
`godot_redo` (never a silent no-op).

## Approval & the fail-closed default

`confirm` is an *accident guard* the agent sets itself; real human oversight is
the **approval stage**, whose friction the operator's mode sets (ADR 0002):
`ask`/`auto` ask, `default` keeps the pre-mode behavior, and `yolo` auto-approves
and audits. The backends are `GODOT_MCP_CONSENT_SECRET`/`GODOT_MCP_APPROVAL_WEBHOOK`
for token approval and the elicitation guard (`GODOT_MCP_APPROVAL_REQUIRE` or the
forced modes). `mutating`/`destructive` calls are routed to it when the mode says
so, plus `runtime` tools flagged `writes_disk`/`executes_code` (`export_project`,
`evaluate_expression`, and project-executing runtime tools such as `run_and_capture`,
`run_tests`, `play_scene`, `debug_workflow`, `validate_project`, `validate_shader`).
With a webhook configured an unreachable webhook **fails
closed** — it denies — by default (#638); set `GODOT_MCP_APPROVAL_FAIL_OPEN=true`
to opt into fail-open.