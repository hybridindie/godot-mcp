# Approvals, readiness and gate order

The current semantics (Epic #889, ADR 0001), verified against
`call_policy.py` (the one ordered stage list) and `approval_middleware.py`
(the guard backend).

## Approval modes

Read the mode once at session start: `godot_get_server_info().approval` returns
`{mode, confirm_required, token_required, asks_mutating, asks_destructive}`.
The operator sets it; no tool can change it.

| Mode | What it means for you |
|------|-----------------------|
| `ask` | Mutating and destructive/gated-runtime calls ask a human (guard or webhook); a consent token is also required when token approval is configured. |
| `default` | Pre-mode behavior: destructive calls need a token when configured, else `confirm=True`. |
| `auto` | Reversible edits run; destructive/gated-runtime calls ask (never bare `confirm`). |
| `yolo` | No approval: the server injects `confirm` and audits the call. Every non-approval gate still runs. |

A call that asks returns an `InputRequiredResult`; the client fulfils it and
re-calls. Do not try to bypass it with `confirm`.

## The destructive flow

For a destructive call the flow is always the same:

1. Preview with `dry_run=True`.
2. Call `godot_describe_tool(tool, args)` with the exact arguments.
3. Follow its `hint`: pass the `token` as `consent` when `consent_required` is
   true; otherwise approve the elicitation if the client asks, or pass
   `confirm=True` only when `confirm_required` is true.

Token approval is enabled by `GODOT_MCP_CONSENT_SECRET` or
`GODOT_MCP_APPROVAL_WEBHOOK`; guard approval by `GODOT_MCP_APPROVAL_REQUIRE` or
the `ask`/`auto` modes. A consent secret alone is not a human: it never
pre-clears an enabled guard.

- A consent token is **bound to** the exact tool and canonical args, **expires
  after 120s**, is **single-use**, and is spent only when the tool runs. A
  changed arg, an expired token or a replay is `CONSENT_MISMATCH` with a
  `next_call` to `godot_describe_tool`.
- A guard approval is **bound to** the exact call: its tool name, arguments and
  safety class. It **expires after 120s** and is **single-use**. A continuation
  after the TTL, a replayed one, or one that names different arguments is denied
  with `APPROVAL_DENIED`.
- `confirm` is accepted in every mode but is only *required* when
  `confirm_required` is true; after token or guard approval the server injects
  it. `yolo` injects it too.
- `dry_run=True` never needs approval. Preview first.

## Readiness: `EDITOR_BUSY`

- `EDITOR_BUSY` means the editor is importing, showing a modal, or running another **mutation**.
  It is not about reads: a pending read never blocks a mutation. A pending read is never
  refused for being in flight.
- While a long command runs, the editor is reported **busy**, not disconnected.
  Wait for `godot_health_check()` to report ready, then retry.
- `TIMEOUT` is different: the command may still have applied. Check
  `may_have_applied` before retrying.

## Gates run first — which error wins

The call-policy pipeline runs one ordered list. A call that can never run is
refused **before any approval** prompt:

1. argument coercion (stringified JSON is repaired)
2. toolset gate → `PRECONDITION_FAILED` (`required: "toolset"`)
3. undeclared argument → `UNDECLARED_PARAMETER`
4. readiness → `EDITOR_BUSY` / `BRIDGE_DISCONNECTED`
5. consent/approval → `CONSENT_MISMATCH` / `APPROVAL_DENIED` when the mode asks
6. invoke → result validation → receipt

So a disabled toolset or a misspelled argument never asks a human. Fix the call
(or follow `next_call`), then retry. Stringified JSON arguments are repaired
before every gate, so `"dry_run": "false"` behaves like `false`. Send native
booleans and objects where you can.
