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
| `destructive` | Deletes/overwrites; maybe irreversible | `dry_run`, plus `consent: str` (token approval), the guard elicitation, or `confirm: bool = True` when no approval is configured | wrapped (captures prior state) |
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

Required for every destructive tool **when no approval is configured**. The
refusal is a structured precondition, so an agent can react:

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
and there is exactly one agent-facing flow:

For a destructive call, the flow is always the same: preview with
`dry_run=True`, call `godot_describe_tool(tool, args)` with the exact
arguments, then follow its `hint`. A `consent_required: true` result means pass
its `token` as `consent`; a `false` result means approve the elicitation if the
client asks (guard approval), or pass `confirm=True` when no approval is
configured.

Token approval is enabled by `GODOT_MCP_CONSENT_SECRET` or
`GODOT_MCP_APPROVAL_WEBHOOK`; guard approval by `GODOT_MCP_APPROVAL_REQUIRE`
with no webhook; with none of them, `confirm` is the accident guard.

A consent token is an HMAC over the exact `(tool, canonical args)`, expires
(120s), and is single-use. The webhook is consulted when the token is minted,
so the approved args are the executed args and the call does not ask twice. A
missing, changed, expired or replayed token returns `CONSENT_MISMATCH` with a
`next_call` to `godot_describe_tool`.

The guard's elicitation is bound to the exact call (tool, args, safety class),
expires and is single-use; a denial, expiry or binding mismatch is
`APPROVAL_DENIED`. `dry_run=True` never needs approval. `confirm=True` is
accepted in every mode but is only *required* when no approval is configured.
`GODOT_MCP_CONSENT_SECRET` both enables token approval and pins the HMAC key
across restarts; unset with no webhook, no token is minted and a random
per-process key is irrelevant.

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
opt-in **approval stage** (`GODOT_MCP_CONSENT_SECRET`/`GODOT_MCP_APPROVAL_WEBHOOK`
for token approval, or the elicitation guard with
`GODOT_MCP_APPROVAL_REQUIRE`). `mutating`/`destructive` calls are routed to it,
plus `runtime` tools flagged `writes_disk`/`executes_code` (`export_project`,
`evaluate_expression`). With a webhook configured an unreachable webhook **fails
closed** — it denies — by default (#638); set `GODOT_MCP_APPROVAL_FAIL_OPEN=true`
to opt into fail-open.