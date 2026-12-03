# Approvals, readiness and gate order

The current semantics (Epic #889, ADR 0001), verified against
`call_policy.py` (the one ordered stage list) and `approval_middleware.py`
(the guard backend).

## One approval flow

There is exactly one agent-facing approval flow for a **destructive** call:

For a destructive call, the flow is always the same:

1. Preview with `dry_run=True`.
2. Call `godot_describe_tool(tool, args)` with the exact arguments.
3. Follow its `hint`: pass the `token` as `consent` when `consent_required` is
   true; otherwise approve the elicitation if the client asks, or pass
   `confirm=True` when no approval is configured.

Token approval is enabled by `GODOT_MCP_CONSENT_SECRET` or
`GODOT_MCP_APPROVAL_WEBHOOK`; guard approval by `GODOT_MCP_APPROVAL_REQUIRE`
with no webhook; with none of them, `confirm` is the accident guard.

- A consent token is **bound to** the exact tool and canonical args, **expires
  after 120s**, and is **single-use**. A changed arg, an expired token or a
  replay is `CONSENT_MISMATCH` with a `next_call` to `godot_describe_tool`.
- A guard approval is **bound to** the exact call: its tool name, arguments and
  safety class. It **expires after 120s** and is **single-use**. A continuation
  after the TTL, a replayed one, or one that names different arguments is denied
  with `APPROVAL_DENIED`.
- `confirm` is accepted in every mode but is only *required* when no approval is
  configured; after token or guard approval the server injects it.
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
5. consent/approval → `CONSENT_MISMATCH` / `APPROVAL_DENIED`
6. invoke → result validation → receipt

So a disabled toolset or a misspelled argument never asks a human. Fix the call
(or follow `next_call`), then retry. Stringified JSON arguments are repaired
before every gate, so `"dry_run": "false"` behaves like `false`. Send native
booleans and objects where you can.
