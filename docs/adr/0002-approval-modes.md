# ADR 0002: Operator approval modes

- **Status:** Accepted (2026-12-08, #903)
- **Supersedes:** the implicit approval-threshold matrix (`GODOT_MCP_APPROVAL_REQUIRE`
  semantics), not the call-policy pipeline
- **Related:** ADR 0001 (call-policy pipeline), #759 (consent token), #346 (guard),
  #153 (webhook), #638 (fail closed), #760 (checkpoints; VCS backstop not shipped),
  #976–#979 (implementation)

## Context

ADR 0001 collapsed four approval mechanisms into one stage: when token approval is
configured, the consent token *is* the approval; the webhook and the guard are
backends of that stage; `confirm=True` is the no-config accident guard. That fixed
the *number* of mechanisms. It did not fix *how much friction a call gets*: that
still falls out of which env vars happen to be set.

Today:

| Configuration | `mutating` | `destructive` |
|---|---|---|
| nothing | runs | `confirm=True` |
| `GODOT_MCP_CONSENT_SECRET` | runs | consent token (no human) |
| `GODOT_MCP_APPROVAL_WEBHOOK` | **asks** | consent token, minted after the webhook approves |
| `GODOT_MCP_APPROVAL_REQUIRE` (no webhook) | **asks** (guard) | **asks** (guard) |

Two consequences. An operator cannot state "trust edits, ask before deletes"
(`auto`) or "this is an unattended eval, run everything" (`yolo`) as one choice.
And an agent has to learn the matrix: the same call asks in one checkout and runs
in another because a variable differs.

This ADR adds one operator-selected mode over the stage. It does **not** add a
fifth mechanism: the token, webhook, guard and `confirm` keep their roles; the mode
decides which of them a call meets and at what class threshold.

## Decision

### 1. One mode knob

`GODOT_MCP_APPROVAL_MODE` (and `--approval-mode` on the server entrypoint; CLI >
env > `default`) takes one of four values. The mode is read at startup, held by the
server as runtime policy, and reported to agents. No tool can change it.

| Mode | `read_only` | `mutating` | `destructive`, and `runtime` flagged `writes_disk` / `executes_code` |
|---|---|---|---|
| `ask` | runs | **asks** | **asks**; consent token when token approval is configured |
| `default` | runs | today: runs, or asks when a backend is configured | today: token when configured, else `confirm=True` |
| `auto` | runs | runs | **asks**; never satisfied by bare `confirm` |
| `yolo` | runs | runs | runs; server injects `confirm=True` and logs the bypass |

"asks" means the stage routes the exact call to the best configured human backend:
the webhook when set, otherwise the elicitation guard. `ask` and `auto` enable the
guard even when `GODOT_MCP_APPROVAL_REQUIRE` is unset. If the configured webhook is
unreachable, the call fails `APPROVAL_DENIED` (fail closed, #638); `ask`/`auto`
never fall back to `confirm`.

`default` keeps the pre-mode thresholds and `confirm` fallback, including one
quirk: with a webhook configured, `default` still asks for `mutating` too,
because `approval_gated` includes it. `auto` is the mode that removes that
prompt. One deliberate exception to pre-mode parity: a self-minted consent
secret no longer pre-clears an explicitly enabled guard (see token rules). The
pre-mode shortcut let a client skip the guard without a human, so #977 closes it.

Token rules:

- `ask`, `auto` and `default` require a consent token for destructive calls when
  token approval is configured (`GODOT_MCP_CONSENT_SECRET` or a webhook), as in
  ADR 0001.
- A consent **secret alone is not a human**. It binds the token to the args but
  mints it without asking anyone, so it satisfies the token requirement and
  never pre-clears an enabled guard in any mode. Only a token minted by the
  webhook pre-clears the human stage.
- `yolo` ignores the token requirement and both human backends.
- `dry_run` never asks and never mints a token, in every mode.

`runtime` tools without `writes_disk`/`executes_code` are not approval-gated by any
mode; readiness still applies.

### 2. The mode changes approval only

It never relaxes the non-approval gates:

- toolset gate, undeclared-argument gate, readiness gate (`EDITOR_BUSY`,
  `BRIDGE_DISCONNECTED`), `dry_run` short-circuit;
- schema path containment (`ResPath`, export output confinement), preconditions,
  and the per-entry policy for `run_commands`;
- transport security: bridge token, HTTP bearer token, Host/Origin protection.
  `yolo` does not make a non-loopback HTTP bind safe and does not disable auth.

The split is deliberate: those gates protect correctness and reachability; the
mode decides only how much *human* friction an already-validated action gets.

### 3. One policy object, no env reads at call time

`ApprovalMode` (`StrEnum`) and `ApprovalPolicy` (mode + backends, with derived
`asks(safety_class, meta)`, `requires_token(safety_class)`, `auto_approves(...)`,
`confirm_required`, and reporting booleans) live in one module. `CallServices`
holds the policy instead of a `token_approval` boolean. The stages consult it in
order:

1. **consent** — skip under `yolo`; verify a token when required; otherwise strip.
2. **approval** — skip under `yolo` (then inject `confirm` and mark the call
   `auto_approved`); otherwise ask if the policy says so, via the webhook or the
   guard.
3. **invoke**.

A token only sets `precleared` when the webhook minted it. With a consent secret
alone, the guard still runs in `ask`/`auto`; this fixes the current shortcut where
a secret could satisfy `GODOT_MCP_APPROVAL_REQUIRE`.

The tool body's `confirm` check is never bypassed except by the server injecting
`confirm=True` for a call the policy approved (after the human in `ask`/`auto`, by
policy in `yolo`). `run_commands`' outer `confirm` covers its destructive
sub-entries, so a destructive batch needs no per-entry rewrite.

### 4. Honest reporting and audit

`godot_get_server_info` gains an `approval` object:

```jsonc
"approval": {
  "mode": "default",
  "confirm_required": true,   // default + no token approval configured
  "token_required": false,    // token approval configured and mode != yolo
  "asks_mutating": false,     // the effective threshold, not just the mode name
  "asks_destructive": false
}
```

The field is the effective policy, so `default` with a webhook reports
`asks_mutating: true`. The startup log names the mode and its source (`cli`, `env`,
`default`).

Under `yolo`, every bypassed approval-gated call logs one structured line (`tool`,
effective safety class, args digest — never raw args) and a mutation receipt
carries `auto_approved: true`. The dock also receives a best-effort
`cmd_policy_event` for its log.

### 5. Interaction with the client's own permissions

MCP clients already prompt per call and read `destructiveHint`. The server does not
detect or override them:

- annotations stay truthful in every mode; `yolo` never flips `destructiveHint`;
- `yolo` means the *server* stops prompting. The client may still prompt; the
  operator relaxes that separately if they want no prompt at all;
- `ask`/`auto` can therefore prompt twice when the client also prompts. The
  operator resolves that with the client's allowlist. The server never suppresses
  a client prompt.

### 6. Dock control and visibility

The dock shows the mode in an "Approval:" row with a prominent `YOLO` badge. The
mode lives in the server and is pushed to the addon on connect and after every
change as `cmd_approval_mode_update` (same best-effort pattern as
`cmd_toolsets_update`, #592).

The dock may change it:

- the dock emits `approval_mode_change_requested(mode)`; the plugin sends the
  addon→server control `cmd_set_approval_mode` via the existing `send_control`
  (#802) — the addon still never originates a `cmd_*` request;
- the server validates the value, applies it, logs `approval_mode_changed` with
  `from` / `to` / `source: dock`, and pushes the new state back;
- **loosening** (`default` → `auto` → `yolo`) requires the editor window focused;
  tightening is always allowed. Both sides check it (the addon before sending, the
  server before applying) and both treat it as a stray-click guard, **not** a
  security boundary: the server cannot verify focus, and an actor able to drive
  the editor already has code execution;
- the change is session-only and not persisted. Restart returns to the env/CLI
  mode. There is no hidden file write, so a machine cannot be left in `yolo`
  unknowingly.

An agent cannot reach this path: it is not a tool, `run_commands` cannot address
it, and the addon sends it only from its own UI signal.

### 7. `GODOT_MCP_APPROVAL_REQUIRE` retires

`approval_require=true` maps to `ask` for one release: the mode wins when both are
set, and startup logs a deprecation hint. `CONSENT_SECRET` and `APPROVAL_WEBHOOK`
remain backend configuration, never modes.

## Consequences

**Positive**

- One stated choice replaces the env-var matrix; "do I need `confirm`?" has one
  answer in `get_server_info`.
- `yolo` is explicit, visible and audited instead of an emergent
  "nothing configured" state.
- `ask`/`auto` make human oversight a first-class choice rather than a side effect
  of a webhook.

**Negative**

- The mode is global per server process; two clients on one HTTP server share it.
  Documented, not solved here.
- A dock change is session-only; an operator who wants it permanently must set the
  env. Deliberate.
- `yolo` is genuinely dangerous in a repository without version control. The VCS
  snapshot backstop proposed in #760 is not shipped, so nothing outside the undo
  stack is recoverable. The docs must say so.

**Risks**

- The pipeline must preserve the `InputRequired` continuation and the per-tool
  `dry_run` short-circuit; contract tests already pin both.
- The batch effective class must be computed before the policy runs (it is, in the
  coercion stage) or a destructive batch would be treated as mutating.
- Token + guard must not double-ask or deadlock; `precleared` is the guard, and it
  now means "the webhook minted this token", not merely "a token verified".

## Rejected alternatives

- **A tool-settable mode** (`godot_set_approval_mode`). The agent would escalate
  itself; the whole point is an operator decision. Rejected.
- **Allow/deny glob lists in v1** (`allow: godot_scene_edit_*`). Useful, but the
  client already allowlists per tool and the four modes cover the friction cases;
  a rule language expands the surface before the modes are proven. Follow-up if
  demand appears.
- **Automatic VCS snapshot under `yolo`** (per call or per session). Depends on the
  unshipped #760 VCS backstop, adds a write to every destructive call, and turns
  "accept everything" into a hidden git workflow. Rejected for v1; git remains the
  documented backstop.
- **A fifth approval layer.** Adding the mode beside the stage would re-create the
  #878 problem. The mode is a setting of the one stage. Rejected.
- **Persisting dock changes to a config file.** Hidden persistent state is how a
  machine ends up in `yolo` unknowingly. Session-only. Rejected.
- **The earlier draft on this branch.** It proposed operator allow/deny glob
  lists, one VCS snapshot per session that *refuses* an unrecoverable `yolo`
  call, and deferring the dock switch to a later release. The operator decision
  for v1 was the other way: no rule language (the client already allowlists), a
  true bypass with an audit trail (git is the documented backstop), and a
  focus-guarded dock control. The glob and snapshot ideas remain sensible
  follow-ups once #760's VCS backstop exists; they are not part of this
  decision.

## Migration

1. **#976** — `ApprovalMode` / `ApprovalPolicy`, `GODOT_MCP_APPROVAL_MODE` +
   `--approval-mode`, `get_server_info` and startup reporting. `default` is
   behaviour-identical.
2. **#977** — the policy in the call-policy stages (`ask`, `auto`, `yolo`), yolo
   audit + receipt flag, `approval_require` deprecation, the decision-matrix tests.
3. **#978** — dock control and badge (`cmd_set_approval_mode`,
   `cmd_approval_mode_update`, `cmd_policy_event`), focus guard.
4. **#979** — env-var reference, safety pages, tool contracts, skills, changelog.
