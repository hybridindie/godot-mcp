# ADR 0002: Approval modes — one operator choice, not four env vars

- **Status:** Proposed (2026-12-08, #903)
- **Depends on:** ADR 0001 (one call-policy pipeline, one approval mechanism)
- **Related:** #878 (pipeline), #968/#972 (one approval flow), #759 (consent token),
  #153 (webhook), #346 (guard), #760 (VCS backstop), #636/#909 (`res://` containment),
  #881 (listing budget), #880 (resource subscriptions)

## Context

ADR 0001 collapsed four overlapping approval mechanisms into one agent-facing
flow: the consent token is the approval when token approval is configured; the
webhook and the guard elicitation are backends of that stage; `confirm=True`
remains only as the no-config accident guard.

It did not decide **when** approval is required. Today that falls out of which
environment variables happen to be set:

| Configuration | Mutating | Destructive | `runtime` writes/executes |
|---|---|---|---|
| nothing | runs | `confirm=True` | runs (no `confirm` on `evaluate_expression`) |
| `GODOT_MCP_APPROVAL_REQUIRE=1` | guard asks | guard asks | guard asks |
| `GODOT_MCP_CONSENT_SECRET` | runs | consent token | runs |
| `GODOT_MCP_APPROVAL_WEBHOOK` | webhook asks | consent token (webhook at mint) | webhook asks |

An operator cannot state a posture ("ask me about commands, let edits through"),
and the agent cannot tell from `godot_get_server_info` how much friction to
expect. This ADR adds one operator-chosen mode over the single mechanism ADR 0001
already built.

## Decision

### 1. One enum: `ApprovalMode`

```text
ask | default | auto | yolo
```

The mode decides **which safety classes reach the approval stage**, and whether
the approval must be a real human (`ask`/`auto`) or may be the agent's own
`confirm` (`default`). The mechanism (token → webhook → guard → confirm) is
unchanged from ADR 0001; the mode does not add a fifth layer.

| Class | `ask` | `default` | `auto` | `yolo` |
|---|---|---|---|---|
| `read_only` | runs | runs | runs | runs |
| `mutating` | **human asks** | runs | runs | runs |
| `destructive` | **human asks + token** | `confirm=True` | **human asks** | runs |
| `runtime` `writes_disk` / `executes_code` | **human asks** | `confirm=True` | **human asks** | runs |

- `default` is the zero-config status quo: `confirm` is the accident guard.
- `auto` ≈ Claude's `acceptEdits`: reversible edits flow, destructive and
  code-running calls still ask.
- `ask` ≈ Claude's `default`: every state-changing class asks.
- `yolo` ≈ `bypassPermissions`: no server-side prompts and `confirm` not
  required (see §4 for what it still refuses).
- `dry_run=True` never needs approval in any mode.
- `confirm=True` is accepted in every mode. It is *required* only in `default`
  (and only where the tool declares it).

When the mode asks and no webhook/consent secret is configured, the **guard
elicitation** is the backend — so `ask`/`auto` are real human gates without extra
configuration. A client that cannot fulfil elicitation fails closed (the call is
not executed), which is the correct default.

### 2. Only the operator sets the mode

Precedence: CLI flag `--approval-mode` > `GODOT_MCP_APPROVAL_MODE` > a future
project file (`.godot-mcp.toml`) > `default`.

- No tool, resource, prompt, or `next_call` can read or change the mode. It is
  never a tool argument.
- `godot_get_server_info` **reports** the mode; it does not set it.
- The addon dock shows a badge in v1 (`ASK` / `DEFAULT` / `AUTO` / `YOLO`, `YOLO`
  visually distinct). A dock-side switch is **out of scope for v1**; if added
  later, a switch to a *less* restrictive mode requires the editor window to be
  focused (a human present) and is logged.

### 3. Allow/deny rules are operator policy, evaluated before the mode

Two glob lists, operator-set (`GODOT_MCP_APPROVAL_ALLOW`, `_DENY`, later the
project file), matched against tool names:

```text
GODOT_MCP_APPROVAL_DENY="godot_vcs_restore,godot_*_delete_*"
GODOT_MCP_APPROVAL_ALLOW="godot_scene_edit_*"
```

- **Deny wins** over allow and over every mode, including `yolo`. A denied call
  returns the structured `PRECONDITION_FAILED` family with
  `required="denied_by_policy"` and a hint naming the rule — never a silent drop
  and never a stack trace.
- **Allow only relaxes approval**; it can never bypass a hard invariant (§4).
  An allow match behaves like `auto` for that tool regardless of mode.
- Deny can block `read_only` tools too (useful for hiding a dangerous surface).
- v1 is env-only. A project file adds one more precedence layer later; it is
  still operator-owned, never model-writable.

### 4. What `yolo` still refuses (hard invariants, not approval)

`yolo` removes *asks*, not *safety*. These always apply in every mode:

- `res://` containment and path validation (`#909`, `#636`).
- Toolset gating, undeclared-argument and readiness gates.
- Undo capture and result validation.
- The recoverability backstop: before the first `destructive` call in a session
  whose tool result has no undo entry (`reversible_by` absent), `yolo` takes
  **one VCS snapshot per session** when the project is a git work tree. If no
  snapshot can be taken, the call is refused with
  `PRECONDITION_FAILED`, `required="recoverable"`, rather than losing work
  silently. `default`/`auto`/`ask` keep their existing per-tool undo/VCS
  behavior; the backstop only tightens `yolo`.

`yolo` does **not** auto-snapshot every call (cost), and it does not weaken the
client's own permission prompts (§5).

### 5. Compose with the client's permissions; never weaken them

The server mode and a client's own permission system compose. The server can
only add friction relative to the client; `yolo` stops *server* prompts and
nothing else. Claude Code/OpenCode still apply their own per-call policy and
still read `destructiveHint`. The server must not infer or mirror the client's
mode.

### 6. Visibility

- `godot_get_server_info` gains an `approval` block:
  `{mode, source, token_approval, webhook, guard, allow, deny, snapshot_backstop}`.
  `source` names where the mode came from (`cli` / `env` / `project_file` /
  `default`) so "why is this asking?" is answerable.
- Every approval decision logs the tool, safety class, mode and mechanism.
- A `yolo` auto-approval is recorded on the change receipt (`approved_by:
  "mode:yolo"`), so the decision is visible after the fact.

### 7. Backwards compatibility

An unset `GODOT_MCP_APPROVAL_MODE` maps the legacy configuration to the closest
effective mode, so no existing setup changes behavior:

| Legacy config | Effective mode |
|---|---|
| `GODOT_MCP_APPROVAL_REQUIRE=1` (no webhook) | `ask` |
| `GODOT_MCP_APPROVAL_WEBHOOK` set | `ask` |
| `GODOT_MCP_CONSENT_SECRET` only | `auto` |
| nothing | `default` |

An explicit `GODOT_MCP_APPROVAL_MODE` wins over the mapping. The legacy vars keep
their mechanism roles (webhook URL, consent key, guard opt-in); they stop being
the *policy*.

## Consequences

**Positive:** one stated posture for a session; a matrix the docs, skills and
tests can pin; `ask`/`auto` become real human gates out of the box (guard
fallback); `yolo` is explicit, visible and still recoverable; the agent can read
the mode instead of guessing from env vars.

**Negative:** one more config surface and a 4×4 matrix to test; the guard
fallback means `ask`/`auto` depend on client elicitation support (fails closed);
`runtime` tools without `confirm` (e.g. `evaluate_expression`) must gain one so
`default` can gate them uniformly.

**Risks:** a `yolo` session with no git project can do nothing irreversible
(the backstop refuses) — an operator who genuinely wants that must initialize a
repository or opt out explicitly (a separate, loud setting, not the mode). The
mode must never become tool-writable; a contract test pins that.

## Migration

1. Config + surface: `ApprovalMode`, `--approval-mode`, `GODOT_MCP_APPROVAL_MODE`,
   legacy mapping, `get_server_info.approval`, dock badge.
2. Pipeline: mode-aware `gate_consent_stage`/`gate_approval_stage` (guard
   fallback for `ask`/`auto`), allow/deny globs, `confirm` on gated `runtime`
   tools; contract tests for the full matrix and "mode is not tool-writable".
3. `yolo` recoverability backstop (one VCS snapshot per session; refuse when
   unrecoverable) with a test for a non-git project.
4. Docs: `reference-safety-classes.md`, `reference-env-vars.md`, the skills'
   approval reference, and `docs/tool-contracts.md`.
