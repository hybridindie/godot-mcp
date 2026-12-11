# ADR 0004: Resource subscriptions for live scene state

- **Status:** Accepted (2026-12-09, #880)
- **Related:** #11 (godot:// resources), #620 (subscriptions/listen), #802
  (project-tools notice)

## Context

The `godot://` resources are read-only snapshots: project info, the current
scene, the scene tree, and the selected node. They are correct when read, but an
agent has no way to know they became stale other than polling `read_resource` or
re-reading them after every tool call.

The sessionless MCP `2026-07-28` protocol supports exactly this: a client opens
`subscriptions/listen` with a filter, including `resource_subscriptions` (URIs),
and the server may publish `notifications/resources/updated`. The server already
serves `subscriptions/listen` for `tools/list_changed` (#620), and the mcp SDK
derives the advertised `resources.subscribe` capability from whether that method
is served — so the capability was **already advertised** while no resource
update was ever published. FastMCP itself wires neither the subscription bus nor
any resource publication.

## Decision

### 1. Publish `ResourceUpdated` from the one subscription bus

`ServerSubscriptionHub` (the #620 bus) gains
`publish_resource_updated(uri)`. It is best-effort: a failed publish is logged
and never fails the tool call, because the write already happened and the client
can refetch.

### 2. Server-side: after a successful mutation

The call-policy pipeline gets a final `notify_stage`: after a mutating or
destructive call succeeds (and is not a `dry_run`), publish
`godot://scene/current` and `godot://scene/tree`. This covers every agent edit
with no addon work and no extra round-trip.

### 3. Addon-side: scene, selection and history changes

The addon sends one `cmd_resource_changed` control message per **250 ms burst**.
The window starts on the first event and is not restarted by later events, so a
continuous burst (e.g. arrow-key selection walking) flushes every 250 ms instead
of starving; the history comparison includes the undo position and count, so two
same-named commits are distinct.

| Signal | URIs |
|---|---|
| `scene_changed` | `godot://scene/current`, `godot://scene/tree` |
| `selection_changed` | `godot://node/selected` |
| undo-history change (2 s poll) | `godot://scene/current`, `godot://scene/tree` |

The history poll catches human edits and undo/redo that did not go through a
tool call. The queue is cleared only when the bridge accepts the control
envelope, so a flush that races a reconnect is retried when the peer returns.
The server validates that forwarded URIs are `godot://` and publishes each one to
the open listen streams.

### 4. No `ResourcesListChanged`

The five resource URIs are static; there is no resource *list* to change. The
filesystem/tool-list side is already covered by `tools/list_changed` (#620/#761).
A `ResourcesListChanged` here would only make clients re-list an unchanged set.

### 5. Advertise `mimeType: application/json`

Every `godot://` resource returns a JSON string; declaring
`mime_type="application/json"` lets clients render/parse it correctly.

### 6. Level-triggered, no payload, no replay

An event says "this URI changed, refetch if you care"; it carries no body. That
keeps the stream small, avoids a second copy of the resource content, and reuses
the existing `cap_json` bounding on read. There is no replay: a client that
misses an event refetches on its next poll, and a re-listen starts from "now".

### 7. Client support is a caveat, not a dependency

Claude Code has an open feature request for resource subscriptions and does not
consume them yet; OpenCode/other clients are unverified. The events are an
accelerator for clients that do; `read_resource(uri)` and ordinary tool polling
remain the fallback. The server must not require a client to subscribe.

## Consequences

**Positive**

- The already-advertised `resources.subscribe` capability becomes meaningful.
- Agent edits publish immediately (server-side); scene switches, selection and
  human edits publish from the addon with one coalesced control per burst.
- No new transport, no duplicated resource bodies, no polling loops inside the
  server.

**Negative / risks**

- A 2 s poll for history changes adds a small editor tick cost; the existing
  refresh timer already reads the same snapshot, so the increment is negligible.
- Duplicate events (server notify plus addon poll) are harmless level triggers
  but can cause an extra refetch.
- Clients that ignore resource updates see no change; the docs must say so.

## Rejected alternatives

- **Only the legacy `resources/subscribe` handler.** The modern wire cannot
  dispatch it, and the capability derives from `subscriptions/listen`; it would
  be dead code.
- **Push resource bodies on the stream.** Duplicates the content, bypasses the
  `cap_json` bound, and turns a level trigger into a replayable log.
- **Publish `ResourcesListChanged` on filesystem changes.** The URI list is
  static; the project-tool registry already has its own `tools/list_changed`.
- **Wait until every client supports it.** The server-side support is small,
  backward-compatible, and makes an advertised capability honest; polling stays
  the fallback in the meantime.

## Migration

- No configuration: the events ride the existing `subscriptions/listen` stream.
- `godot_read_resource` / normal resource reads are unchanged.
- Docs: the resource contract, bridge controls, client caveat and changelog.
