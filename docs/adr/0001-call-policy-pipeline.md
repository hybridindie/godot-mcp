# ADR 0001: One call-policy pipeline and one approval mechanism

- **Status:** Accepted (2026-12-02, #878)
- **Supersedes:** the implicit middleware order in `mcp_server/server.py`
- **Related:** #872 (coercion order), #877 (gate order), #759 (consent token), #346 (guard), #153 (webhook), #903 (approval modes)

## Context

A `tools/call` crosses nine FastMCP middlewares, registered in `create_server`:

1. `AgentErrorMiddleware` (also contains `UndeclaredArgumentMiddleware`)
2. `ArgumentCoercionMiddleware`
3. `ToolsetMiddleware`
4. `UndeclaredArgumentMiddleware`
5. `ReadinessMiddleware`
6. `ConsentMiddleware`
7. `ReceiptMiddleware`
8. `ApprovalMiddleware`
9. `ResultValidationMiddleware`

Six of them call `ctx.fastmcp.get_tool(name)` and read `context.message.arguments`
themselves (11 `get_tool` call sites in total), and the order that makes them
correct is a comment in `create_server`, not an executable list. The #872 bug —
a stringified `"dry_run": "false"` read as truthy by the gates — existed because
coercion has to run first and nothing enforced it.

A destructive call also has four overlapping approval mechanisms: the `confirm`
flag, the consent token (#759), the webhook gate (#153) and the guard
elicitation (#346). Which one applies depends on configuration, and the agent
has to know the matrix.

## Decision

### 1. One pipeline, one tool lookup

Replace the per-concern middlewares with one `CallPolicyMiddleware` — the only
FastMCP middleware on the call path — that resolves the tool once into a
`CallPlan` (tool, effective safety class, canonical arguments) and then runs an
explicit, ordered list of plain async stages:

| # | Stage | Raises / returns |
|---|-------|------------------|
| 1 | resolve | plan, or `RESOURCE_NOT_FOUND` for an unknown tool |
| 2 | coerce arguments | repaired plan |
| 3 | toolset gate | `PRECONDITION_FAILED` + `next_call` |
| 4 | undeclared-argument gate | `UNDECLARED_PARAMETER` |
| 5 | readiness gate | `EDITOR_BUSY` / `BRIDGE_DISCONNECTED` |
| 6 | consent / approval | `CONSENT_MISMATCH` / `APPROVAL_DENIED` / `InputRequired` |
| 7 | invoke | `call_next` |
| 8 | receipt fallback | result |
| 9 | result validation | result, or `INTERNAL_ERROR` |
| 10 | error shaping | any raise from 1–9 becomes structured `ToolError` |

Stages are functions over the plan, unit-testable by name; the middleware is
only the FastMCP adapter. The order is one list, not nine registrations.

### 2. One approval mechanism

- When approval is configured (secret or webhook), **the consent token is the
  approval**. It binds the exact tool and canonical arguments, expires, is
  single-use, and pre-clears the call.
- The webhook and the guard elicitation become **backends of the token stage**,
  not independent gates: the stage either accepts a valid token, asks the guard,
  or asks the webhook.
- `confirm=True` remains only as the no-config accident guard.
- `dry_run` never needs approval.

The agent-facing flow collapses to: call `godot_describe_tool(tool, args)` and
pass its token as `consent`; use `confirm=True` only when no approval is
configured, and the failure hint says which applies.

## Consequences

**Positive:** one lookup per call; one executable order (the coercion/gate bugs
become impossible to reintroduce silently); one approval story for the docs,
skills and agents.

**Negative:** this is a refactor of the call boundary. The elicitation
round-trip, structured error `structuredContent`, receipts and task execution
must keep working unchanged, and a stage reorder changes which error wins.

**Risks:** the pipeline must preserve the `InputRequired` continuation
(`request_state` binding) and per-tool `dry_run` short-circuits. Contract tests
pin both; move them first.

## Migration

1. #967 — introduce `CallPolicyMiddleware` wrapping today's middlewares as
   stages and resolving the tool once. No behaviour change.
2. #967 — delete the per-middleware lookups.
3. #968 — unify approval behind the token stage; `confirm` as the fallback.
4. #969 — update `docs/tool-contracts.md`, the safety/error reference pages and
   the skills to the single flow.
