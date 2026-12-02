---
type: index
title: "Safety classes"
description: "The class model, dry_run/confirm semantics, and the class × tool matrix rules."
created: 2026-09-19
updated: 2026-09-23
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
| `destructive` | Deletes/overwrites; maybe irreversible | `dry_run` **and** (`confirm: bool = True`, or `consent: str` when approval is configured) | wrapped (captures prior state) |
| `runtime` | Controls game execution | varies | varies |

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

Required for every destructive tool, without exception. The refusal is a
structured precondition, so an agent can react:

```jsonc
{ "error": "PRECONDITION_FAILED",
  "hint": "This call discards unsaved changes. Set confirm=True to proceed.",
  "required": "confirm" }
```

The recommended flow: `dry_run=true` first (read what will be affected), then
`confirm=true` when the preview is acceptable. Destructive tools that remove
state capture that state for undo (e.g. `remove_audio_bus` restores the whole
bus + effects on undo; `delete_resource_file` restores exact bytes, except a file over the undo byte cap (`GODOT_MCP_UNDO_MAX_BYTES`, default 16 MiB), which reports `undoable: false` with a VCS hint).

## Consent tokens (#759)

`confirm` is self-set, so it guards against accidents, not against an agent that
has decided to do something destructive. When a **webhook approval gate** is
configured, `godot_describe_tool(tool, args)` validates the call and mints a
short-lived HMAC token bound to the exact `(tool, canonical args)` pair. Send it
as `consent=<token>` on the destructive call: the server verifies the tool, args,
expiry and one-time use, then injects `confirm=True`. Any change (different arg,
expired token, replay) returns `CONSENT_MISMATCH` with a `next_call` to
`godot_describe_tool`.

The webhook is consulted at describe time, so the approved args are the executed
args; the call itself is precleared and does not ask twice. With no webhook, the
elicitation guard (`GODOT_MCP_APPROVAL_REQUIRE`) is itself the approval and stays
token-optional; `confirm=True` remains the accident guard.

`GODOT_MCP_CONSENT_SECRET` pins the HMAC key; unset, a random per-process key is
used (tokens do not survive a restart — fine for a short-lived local token).

## Where the classes come from

The class is metadata on the tool registration; `mcp_server/safety.py` owns
`MUTATING` / `READ_ONLY` / `DESTRUCTIVE` / `RUNTIME` constants and the
`enforce_preconditions` decorator that checks them. The addon never decides
whether an action is allowed — it honors the flags defensively (e.g. the
add-on-side `confirm` check on `cmd_delete_node`).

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

## Approval & the fail-closed default

`confirm` is an *accident guard* the agent sets itself; real human oversight is the
opt-in **approval gate** (`GODOT_MCP_APPROVAL_WEBHOOK`, or the elicitation guard with
`GODOT_MCP_APPROVAL_REQUIRE`). `mutating`/`destructive` calls are routed to it, plus
`runtime` tools flagged `writes_disk`/`executes_code` (`export_project`,
`evaluate_expression`). With a webhook configured an unreachable webhook now **fails
closed** — it denies — by default (#638); set `GODOT_MCP_APPROVAL_FAIL_OPEN=true` to
opt into fail-open.