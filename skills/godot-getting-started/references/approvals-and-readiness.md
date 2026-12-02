# Approvals, readiness and gate order

The current semantics (Epic #889), verified against `approval_middleware.py`,
`readiness_middleware.py` and the middleware order in `server.py`.

## Guard approvals

- An approval is **bound to** the exact call: its tool name, arguments and safety
  class. A continuation that names different arguments is denied, not approved.
- It **expires after 120s** and is **single-use**. A continuation after the TTL,
  or a replayed one, is denied with `APPROVAL_DENIED`.
- Recover by calling the tool again: a fresh call gets a fresh approval.

## Readiness: `EDITOR_BUSY`

- `EDITOR_BUSY` means the editor is importing, showing a modal, or running
  another **mutation**. It is not about reads: a pending read never blocks a mutation.
  A pending read is never refused for being in flight.
- While a long command runs, the editor is reported **busy**, not disconnected.
  Wait for `godot_health_check()` to report ready, then retry.
- `TIMEOUT` is different: the command may still have applied. Check
  `may_have_applied` before retrying.

## Gating and coercion run first

- A disabled toolset, or an undeclared argument, is refused before any approval
  prompt: a call that can never run never asks a human. Fix the call (or follow
  `next_call`), then retry.
- Stringified JSON arguments are repaired before every gate, so `"dry_run":
  "false"` behaves like `false`. Send native booleans and objects where you can.
