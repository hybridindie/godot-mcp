# Tool, resource & prompt contracts

The MCP surface is the product: agents call it with no human in the loop, so the types,
safety classes, and preconditions *are* the API. This document specifies that surface. The
underlying transport and envelope are in [`architecture.md`](architecture.md); the binding
rules are [`../.claude/rules/mcp-tools.md`](../.claude/rules/mcp-tools.md) and
[`../.claude/rules/error-handling.md`](../.claude/rules/error-handling.md).

> **For user-facing setup instructions, see [`README.md`](../README.md).** This document is the
> authoritative per-tool reference for implementers and agents.

> Scope note: this document is the current-state contract for every registered tool,
> resource, and prompt. Add or change a row in the same PR as the surface change.

## Tools

A tool is a thin wrapper over the bridge or a service:

```
@mcp.tool()  →  validate typed args  →  check preconditions  →  bridge.send("cmd_…", params)  →  typed result
```

Every `@mcp.tool()`:

- Takes **typed** parameters (a Pydantic model or typed args) and returns a **typed**
  Pydantic model — never a raw `dict`.
- Has an **agent-facing docstring**: what it does, when to use it, what it returns.
- Validates inputs and checks preconditions **before** any side effect.
- Is **delegation only** — no domain branching in the handler body.
- Carries a `safety_class`.
- **Bounds resource/safety-relevant numeric params** with the `Annotated[...]` aliases in
  `mcp_server/constraints.py` (timeouts, sample/result counts, depths, delays, TileMap ids),
  so absurd input is rejected before the bridge round-trip and the bounds show in the schema
  (issue #221). Pass-through geometry/identifiers (coordinates, node/port ids) stay unbounded.
- **Confines file paths** (issue #637): every `res://` file/directory parameter is typed
  `mcp_server.paths.ResPath`, which rejects a missing scheme, an absolute filesystem path,
  a `res://../` escape, backslashes, NUL bytes, colons (Windows drive/ADS), and
  trailing-dot/space components at the schema boundary. `run_commands` sub-commands (which bypass
  the argument schema) are re-checked by the same predicate in `tools/_route.py`. Node paths
  (`Player/Gun`) are **not** `res://` paths and are exempt. `export_project.output_path` is
  confined to the project dir — a target outside it is refused unless `confirm=True`. An
  enumerating contract test pins that every `*path*`/`directory` param is a containment type
  or a documented node-path exemption, so a new tool cannot skip it.
- **Bounds large reads** (issue #222): list-shaped tools (`godot_batch_find_nodes_by_type`, `godot_scripts_list`)
  paginate with `offset`/`limit` and report `total`/`returned`/`truncated`/`next_offset`;
  reads that can be huge (the scene tree, `godot://scene/tree`) are capped at
  `output.CHARACTER_LIMIT` (25k) — an oversized resource payload becomes a truncation
  marker and `godot_inspection_get_scene_tree` falls back to a lightweight view with `truncated=true`.

### Naming

The addon handler is `cmd_<verb>_<noun>`; the matching MCP tool drops the `cmd_` prefix
(`cmd_create_node` ⇄ `godot_scene_edit_create_node`). All domain/data fields are `snake_case`.

### Value shapes

Polymorphic `value: Any` setters (`godot_scene_edit_set_node_property`, `godot_project_set_setting`,
`godot_resources_edit_set_resource_property`, `godot_batch_set_property`, `godot_batch_cross_scene_set_property`,
`godot_animation_insert_keyframe`, `godot_shader_set_param`, `godot_visual_shader_set_node_param`) accept JSON that the
addon coerces to the target Godot type (`type_coerce.gd`, the single source of truth).
The accepted shapes:

| Godot type | Accepted JSON | Example |
|------------|---------------|---------|
| `Vector2` / `Vector2i` | `{"x":…,"y":…}` or `[x, y]` or `"Vector2(x, y)"` | `{"x": 100, "y": 64}` |
| `Vector3` / `Vector3i` | `{"x":…,"y":…,"z":…}` or `[x, y, z]` | `{"x": 1, "y": 2, "z": 3}` |
| `Vector4` / `Vector4i` | `{"x":…,"y":…,"z":…,"w":…}` or `[x, y, z, w]` or `"Vector4(x, y, z, w)"` | `{"x": 1, "y": 0.5, "z": 0.25, "w": 1}` |
| `Color` | `{"r":…,"g":…,"b":…,"a":…}` or hex string | `"#ff0000"` / `{"r":1,"g":0,"b":0,"a":1}` |
| `Rect2` / `Rect2i` | `{"position":{x,y},"size":{x,y}}` or `"Rect2(x, y, w, h)"` | `{"position":{"x":0,"y":0},"size":{"x":4,"y":5}}` |
| `NodePath` / `StringName` | string | `"Player/Sprite2D"` |
| Object (Resource) | `"res://…"` path (loaded via `ResourceLoader`) or `null` to clear | `"res://materials/stone.tres"` |
| `int` / `float` / `bool` / `String` | the primitive as-is | `42`, `1.5`, `true`, `"hi"` |

The addon coercion is the fallback: a string like `"Vector2(100, 200)"` or a bare array
also works for vectors. When in doubt, the dict form is the most explicit.

### Safety classes

Every tool is tagged with exactly one:

| Class | Meaning | Extra requirements |
|-------|---------|--------------------|
| `read_only` | Never mutates. | none |
| `mutating` | Reversible editor change (registered with `UndoRedo`). | accept `dry_run: bool = False` |
| `destructive` | Deletes/overwrites, possibly irreversible. | accept `dry_run` **and** require `confirm: bool = True` |
| `runtime` | Controls game execution. | — |

- `dry_run=True` returns what *would* happen and performs nothing.
- All safety logic lives in `mcp_server/safety.py` — **never** in the addon (issue #14).
- Tag tools with the `READ_ONLY` / `MUTATING` / `DESTRUCTIVE` / `RUNTIME` meta constants
  from `safety.py`, e.g. `@mcp.tool(meta=MUTATING)`. Mutating file writers that can
  overwrite or move existing files use `MUTATING_OVERWRITE_CAPABLE` (`overwrite_capable`
  meta): the call policy escalates them to destructive confirm/consent/approval,
  `run_commands` requires the outer `confirm`, and they advertise `destructiveHint` +
  `consent` and accept `confirm`.
- `list_tools_by_safety_class()` is a `read_only` tool returning `{ class: [tool names] }`
  for agent introspection.
- Each `safety_class` also drives the tool's **standard MCP `annotations`** (issue #220), set
  for every tool (incl. gated-off ones) at server build so clients render them natively:
  `read_only` → `read_only_hint=true, idempotent_hint=true`; `destructive` → `destructive_hint=true`;
  `mutating`/`runtime` → `read_only_hint=false, destructive_hint=false` (overwrite-capable
  mutating tools are advertised with `destructive_hint=true` and `consent`). An annotation
  set explicitly at registration is preserved.

### outputSchema / structuredContent (issue #385)

Every JSON-result tool declares a **standard `outputSchema`** (JSON Schema 2020-12) and
returns **`structuredContent`** alongside the text content — FastMCP 4.0 derives both
from the tool's Pydantic return annotation automatically, so the rule is simply:

- **Return a typed Pydantic model** from every tool handler; the schema and the
  structured emission follow from the annotation. Never return a raw `dict`.
- The text content remains the faithful JSON serialization of the same object
  (the serialized fallback per spec) — text-parsing clients see identical data.
- The one exception is `godot_editor_capture_screenshot`: it returns
  `ImageContent` (non-JSON), so it declares no schema and no `structuredContent`.
- A `@model_serializer` on the result model hides fields from pydantic's
  serialization-mode schema generation (the auto-derived schema degenerates to
  `{additionalProperties: true}`). When a model needs one, declare the
  validation-mode schema explicitly:
  `@mcp.tool(..., output_schema=Model.model_json_schema())` — see `godot_undo`.
- `tests/contract/test_output_schema.py` pins the contract in both directions:
  the emitted `structuredContent` validates against the declared schema, and no
  tool on the surface (image tool aside) ships a degenerate schema.

### Approval (issues #153/#346/#759; one flow, ADR 0001/0002)

Approval is controlled by one operator-selected **mode** (ADR 0002); `default`
is the pre-mode behavior, so the surface stays opt-in unless the operator
chooses otherwise. The single approval stage runs at the `tools/call` boundary
and gates `destructive` calls (plus `runtime` tools flagged `writes_disk` /
`executes_code`) according to the mode:

| Mode | `mutating` | `destructive` / gated `runtime` |
|------|------------|---------------------------------|
| `ask` | asks | asks; token when configured |
| `default` | pre-mode behavior | pre-mode behavior |
| `auto` | runs | asks; never satisfied by bare `confirm` |
| `yolo` | runs | runs; `confirm` injected and audited |

The mode changes approval only; every other gate still runs. The agent reads
the effective policy from `godot_get_server_info().approval`:
`{mode, confirm_required, token_required, asks_mutating, asks_destructive}`.
`confirm_required` is true only under `default` with no token approval
configured.

For a destructive call the agent flow is always the same:

1. Preview with `dry_run=True` (never needs approval).
2. Call `godot_describe_tool(tool, args)` with the exact arguments.
3. Follow its `hint`:
   - `consent_required: true` → pass its `token` as `consent` on the call.
   - `consent_required: false` → approve the elicitation if the client asks
     (guard approval), or pass `confirm=True` when the mode is `default` and no
     approval is configured. Under `yolo` the server injects `confirm`; no
     approval step is needed.

Token approval is enabled by `GODOT_MCP_CONSENT_SECRET` or
`GODOT_MCP_APPROVAL_WEBHOOK`; guard approval by `GODOT_MCP_APPROVAL_REQUIRE`
or by the `ask`/`auto` modes, which force it. Under `default`, with none of
them, `confirm` is the accident guard.

A webhook-minted consent token binds the exact tool and canonical args, expires
(120s), is single-use, and **pre-clears** the call. A consent secret alone binds
the args but is not a human: it never pre-clears an enabled guard, so
`ask`/`auto` still ask after it (and `default`'s old shortcut for this case is
closed). `yolo` skips the token requirement entirely. A webhook is consulted
when the token is minted, so the approved args are the executed args. The guard
is asked at call time and its approval is bound to the exact call, expiring and
single-use. `confirm` is accepted in every mode, but it is only *required* under
`default` with no approval configured — after a token or guard approval the
server injects it for the tool's own body gate. `dry_run=True` never needs
approval.

Configure via environment:

| Env var | Default | Meaning |
|---------|---------|---------|
| `GODOT_MCP_APPROVAL_MODE` | `default` | `ask` / `default` / `auto` / `yolo` (ADR 0002). `--approval-mode` wins over this; no tool can set it; a dock change is session-only. |
| `GODOT_MCP_APPROVAL_WEBHOOK` | unset | Approval endpoint URL; setting it turns on token approval. |
| `GODOT_MCP_APPROVAL_TIMEOUT` | `30.0` | Per-request timeout, seconds. |
| `GODOT_MCP_APPROVAL_FAIL_OPEN` | `false` | On an unreachable/slow webhook: `false` **denies** (fail closed, #638), `true` approves. |
| `GODOT_MCP_APPROVAL_REQUIRE` | `false` | **Deprecated** guard-pattern approval (#346): `true` maps to `ask` when no explicit mode is set; an explicit mode wins. |
| `GODOT_MCP_CONSENT_SECRET` | random per process | Enables token approval and pins the token HMAC key across restarts. |

When a webhook is set, the server `POST`s an **`ApprovalRequest`** before the action runs
and expects an **`ApprovalResponse`**:

```jsonc
// Request →
{ "action": "delete_node", "safety_class": "destructive",
  "params": { "node_path": "Enemy" }, "task_context": null, "timestamp": 1739000000.0 }
// Response ←
{ "approved": false, "reason": "blocked by reviewer" }   // approved defaults to false if absent
```

A denial (or a fail-closed unreachable webhook) raises the structured error
`APPROVAL_DENIED` (`required: "human_approval"`) **before the destructive command
executes**. A missing or invalid token raises `CONSENT_MISMATCH`
(`required: "consent"`) with a `next_call` to `godot_describe_tool`. Under
`ask`/`auto`, bare `confirm=True` is not a fallback: with token approval
configured the call is `CONSENT_MISMATCH`, otherwise it asks via the guard. A
malformed webhook reply fails safe to *denied*, never auto-approved. Every
decision is logged. Gated tools today: `godot_scene_edit_delete_node`,
`godot_scene_edit_reload_scene`, `godot_project_scaffold`,
`godot_input_map_remove_action`, `godot_input_map_clear_action_events`.

#### Observable stage order (which error wins)

The pipeline is one ordered list (ADR 0001). A call that can never run is
refused **before** any approval prompt:

1. Argument coercion (stringified JSON is repaired).
2. Toolset gate → `PRECONDITION_FAILED` with `required: "toolset"`.
3. Undeclared argument → `UNDECLARED_PARAMETER` (with a rename `next_call` when
   exactly one unknown remains).
4. Readiness → `EDITOR_BUSY` or `BRIDGE_DISCONNECTED`.
5. Consent / approval → `CONSENT_MISMATCH` (missing/invalid token) or
   `APPROVAL_DENIED` (webhook/guard denied).
6. Invoke → result-model validation (`INTERNAL_ERROR`) → receipt.

A disabled tool or a misspelled parameter therefore never asks a human.

#### Version gating (per-toolset)

Some toolsets depend on Godot editor APIs that are only reliable from a specific
version onward (e.g. `input_map` needs `ProjectSettings.save()` to persist input
actions, which is only fully reliable from 4.4+).

`godot_enable_toolset` checks the connected Godot version **lazily** (once per session
via `cmd_get_project_info`) against `TOOLSET_MIN_GODOT` in `mcp_server/toolsets.py`:

- `godot_list_toolsets` surfaces `min_godot: "4.4" | null` per toolset so the agent
  knows the requirement before attempting to enable it.
- `enable_toolset("input_map")` on a 4.3 editor raises a structured `ToolError`:
  ```
  PRECONDITION_FAILED: Toolset 'input_map' requires Godot 4.4+ (connected editor is 4.3). Upgrade the editor or enable a different toolset. [required=godot_version]
  ```
- If the bridge is disconnected, the gate raises `BRIDGE_DISCONNECTED: ... [required=bridge_connected]` rather than enabling blindly.
- If the version cannot be determined (query fails or response is unparseable), the gate raises `PRECONDITION_FAILED: ... [required=bridge_connected]` — failing closed rather than enabling blindly.

Only toolsets with a documented version risk are gated. The rest
(`inspection`, `scripts`, `physics`, `runtime`, etc.) are left un-gated so the agent
can try them; the addon will produce its own structured error if an API is missing.

#### `dry_run` / `confirm` convention (issue #14)

- `mutating` and `destructive` tools take `dry_run: bool = False`. With `dry_run=True`, the
  tool runs its preconditions and returns its typed result describing what *would* happen
  (e.g. a `created=False` / `dry_run=True` flag), **sending no mutation** over the bridge.
- `destructive` tools additionally take `confirm: bool = False` and call
  `require_confirmation(confirm, action)` — without `confirm=True` they fail with a
  `PRECONDITION_FAILED` (`required="confirm"`), never deleting anything.

#### Persistence truth for scene mutations (issue #458, #476, #477)

Every scene-mutation result carries three extra fields: `persisted: bool?` —
whether the change that applied live will survive a scene save — plus `reason?`
and `hint?` when it will not. `reason` is a stable token
(`instanced_child_not_editable`, `node_not_owned`, `embedded_in_other_resource`,
`group_from_base_scene`); `hint` names the recovery action in plain words.

The verdict is decided **only by the addon**, against the real editor (the scene
owner chain and the edited resources' paths — `command_router.gd`):
`_persistent_target()` walks the node's owner chain to the scene root; edits
through a resource let the resource's *container* decide where it saves.

A `dry_run` preview reproduces that verdict instead of leaving it unknown (issue
#476): the tool sends the read-only `cmd_node_persistence` probe — target
`node_path`, plus `resource_properties` naming the property an edit reaches
through (e.g. `process_material`, `tree_root`, `tile_set`, `mesh_library`) or
`animation` naming an AnimationPlayer animation whose library would host the edit
— and stamps the addon's answer into the preview. The probe runs the *same* rules
as the real handler, so the two agree. File-only resource authors
(`create_tileset`/`create_mesh_library` with `save_path` on a fresh `.tres`,
atlas-source/item additions against a `.tres`) are already on disk by the time
the tool returns, so their previews report `persisted: true` without a probe.

**Structural edits carry the parent rule (#477).** A change is packed only when
its *owner* is the edited root or an editable instance — and a skipped node's
subtree is never visited — so a **create/instance/duplicate under a parent that
does not persist is lost on save**, and a **move is decided by its destination
parent** (a node moved into a non-editable instance is lost; the removal from
the source that the scene owns saves fine). Structural handlers probe the verdict
*before* the mutation (the target does not exist yet) and stamp the same
`persisted`/`reason`/`hint` fields:

- `scene_edit`: `create_node`, `delete_node` (node rule — the node itself is what
  stops being packed), `move_node` (destination), `duplicate_node` (parent),
  `instance_scene` (parent)
- `physics`: `setup_collision`, `add_raycast` (parent rule)
- `composite`: `compose_node`, `batch_create_nodes` (parent rule; the batch
  shares one parent, so one verdict covers every created node)
- `scene_3d`: `add_mesh_instance`, `setup_camera`, `setup_lighting`,
  `setup_environment` (parent rule)
- `navigation`: `setup_navigation_region`, `setup_navigation_agent`
- `particles`: `create_particles` · `animation`: `create_animation_tree`
- `audio`: `add_audio_player`

**Multi-target batches report per-target verdicts (#477).** `_batch_targets`
(and `apply_node_edits`) descend into instanced children, so their
`applied[]`/`edited[]` entries are *not* uniformly persistent. The batch result
carries a `persistence[]` array — one `{node_path, persisted, reason?, hint?}`
entry per applied/edited target. A target inside a non-editable instance applies
live, reports `persisted: false` with `reason: instanced_child_not_editable`,
and is lost on save while the same batch's scene-owned targets persist.
Previews of these two handlers stamp the per-target array directly from the
probe rules (no extra round-trip per target).

Structural preview probes: `cmd_node_persistence` gains `probe_parent: true`
(keys on the resolved parent — creates/instances/moves: the target does not
exist yet) and `probe_parent_of: true` (duplicates: resolves the *parent of* the
named node). The probe and the real run name the same paths in their hints.

Consumer tools (each carries `persisted`/`reason`/`hint` in its result):

- `scene_edit`: `rename_node`, `set_node_property`, `attach_script`, `add_to_group`,
  `remove_from_group`
- `theme_ui`: `create`, `set_color`, `set_font_size`, `set_stylebox`
- `physics`: `setup_body`, `set_layers`
- `navigation`: `bake_mesh`, `set_layers`
- `particles`: `set_material`, `set_color_gradient`, `apply_preset`
- `scene_3d`: `gridmap_set_cell`, `create_mesh_library`, `add_mesh_library_item`
- `tilemap`: `tilemap_set_cell`, `tilemap_fill_rect`, `tilemap_clear`,
  `create_tileset`, `add_tileset_atlas_source`, `create_tile`
- `animation`: `create`, `add_track`, `insert_keyframe`, `add_state_machine_state`,
  `set_blend_tree_node`
- `shader`: `assign_material`, `set_param` (see its section below)

(The structural create/move/delete family and the multi-target batch shapes are
listed in the #477 section above — same fields, different deciding rule.)

#### Change receipts (issue #756)

`persisted` answers "will this survive a save?"; a **receipt** answers "what
actually changed now?" — built from the addon's read-back, never from the
request. It is additive and currently emitted by the core node-mutation family
(`create_node`, `rename_node`, `set_node_property`, `delete_node`,
`attach_script`, `connect_signal`), the batch/composite family
(`batch_set_property`, `apply_node_edits`, `batch_create_nodes`, `compose_node`),
and the file/resource family (`create_resource`, `set_resource_property`,
`write_script`, `patch_script`, `create_shader`, `assign_shader_material`,
`set_shader_param`, `import_asset`, `delete_resource_file`,
`move_resource_file`); the remaining mutating tools adopt it as the rollout
continues. Tools in the remaining domains get a coarse fallback receipt
synthesized from the addon result flags/paths by the receipt stage of the
call-policy pipeline; a handler-specific read-back replaces it as each domain
lands.

```json
{
  "status": "updated",
  "changes": [
    {"path": "Hero", "op": "set", "before": {"x": 0, "y": 0}, "after": {"x": 10, "y": 20}}
  ],
  "truncated": false
}
```

- `status`: `created` · `updated` · `existed` (the target already matched the
  request — an idempotent re-run) · `noop` (accepted but nothing changed).
- `op`: `add` · `remove` · `set` · `write` · `rename`; `path` is a node path or a
  `res://` file path; values use the normal JSON-coerced shapes.
- File changes report a compact state (`{exists, bytes}`), never the file body;
  the handler still compares the read-back content (or reloads the resource)
  before claiming the change landed.
- `reversible_by` on the result declares the reverse strategy: `undo` for
  UndoRedo-tracked edits, `none` for file moves/settings/imports/scaffolds, and
  `vcs` reserved for the snapshot backstop (#760). Over-threshold batches report
  `none`.
- `changes` is bounded (50); `truncated: true` means entries were dropped.
- `auto_approved` (optional, `true` only under `yolo`): the server bypassed
  approval for this call. It also logs one audit line and pushes a dock event;
  human- or token-approved receipts omit the field.
- A write the engine silently drops returns `set: false` with a `noop` receipt
  and the read-back value — never an `updated` success.

**Consent tokens (#759).** Token approval is the flow described above:
`godot_describe_tool(tool, args)` mints the `consent=<token>` value, HMAC-bound
to the exact canonical args, expiring (default 120s) and single-use.
`CONSENT_MISMATCH` carries a `next_call` to `godot_describe_tool`. With no
token approval configured, `describe_tool` mints no token and its `hint` names
what applies instead (`confirm=True`, or the guard).

| Tool | Params | Returns | Class |
|------|--------|---------|-------|
| `godot_describe_tool` | `tool, args={}` | `ConsentToken { tool, consent_required, token?, expires_at?, hint? }` | `read_only` |

`consent_required` is `false` (and no token is minted) for
`read_only`/`mutating` tools. For a destructive tool it is `true` only when
token approval is configured; otherwise `hint` says whether to pass `confirm`
or approve the guard elicitation. `args` is validated against the target tool's
input schema, so a malformed describe is a `VALIDATION_ERROR` rather than a
token bound to the wrong call.

### Preconditions

Checked before any side effect. Each is a function in `safety.py` that raises a typed
`PreconditionError`; the `enforce_preconditions` decorator converts it to a `ToolError`
carrying `"<ERROR_CODE>: <hint> [required=<field>]"` — a structured, actionable message,
never a Python traceback. The structured precondition shape (matching the bridge envelope):

```json
{
  "ok": false,
  "error": "PRECONDITION_FAILED",
  "hint": "No scene is open. Recover, don't fail: call list_scenes() … then open_scene(path) or create_scene(root_type, scene_path).",
  "required": "active_scene"
}
```

The error result's `structuredContent` also carries an optional **`next_call`** — a
fully-formed follow-up call the client can send as-is (#757):

```json
{
  "ok": false,
  "error": "PRECONDITION_FAILED",
  "hint": "No scene is open. …",
  "required": "active_scene",
  "next_call": {
    "tool": "godot_inspection_list_scenes",
    "args": {},
    "reason": "list the project's scenes, then open or create one"
  }
}
```

`UNDECLARED_PARAMETER` rejects an argument the tool does not declare (it is never
silently dropped); `hint` lists the accepted parameters and, for a near-miss,
`next_call` is the same tool with the argument renamed. The text form
(`"<ERROR_CODE>: <hint> [required=<field>]"`) is unchanged.

- `require_bridge_connected(bridge)` — Godot reachable (else `BRIDGE_DISCONNECTED`,
  `required="bridge_connected"`).
- `require_active_scene(bridge)` — a scene is open (`required="active_scene"`). Its hint
  names the recovery path (`list_scenes` → `open_scene` / `create_scene`) so an agent
  can act on the failure rather than treating no-scene as a dead-end (#304).
- `require_node_exists(bridge, path)` — the target node path resolves (else
  `RESOURCE_NOT_FOUND`, `required="node_exists"`).
- `require_confirmation(confirm, action)` — destructive guard (`required="confirm"`).

### Per-tool contract template

Document each tool here as it lands, using this shape:

> #### `godot_scene_edit_create_node` — `mutating`
> Create a node of `node_type` as a child of `parent_path`, named `name`.
> **Preconditions:** `require_bridge_connected`, `require_active_scene`,
> `require_node_exists(parent_path)`.
> **Params:** `parent_path: str`, `node_type: str`, `name: str`, `dry_run: bool = False`.
> **Returns:** `CreateNodeResult { node_path: str, created: bool }`.
> **Bridge command:** `cmd_create_node`.

### Implemented tools

#### Inspection (issue #5) — all `read_only`

Every tool routes to the matching `cmd_*` addon handler and returns a typed model.
Failures surface as a `ToolError` carrying `"<ERROR_CODE>: <hint>"`. No-scene / no-selection
states return an empty model (`is_open=False` / `tree=None` / `selected=None`), not an error.

| Tool | Params | Returns | Bridge command |
|------|--------|---------|----------------|
| `godot_inspection_get_project_info` | — | `ProjectInfo { name, godot_version, main_scene?, autoloads, input_actions }` | `cmd_get_project_info` |
| `godot_inspection_get_active_scene` | — | `ActiveScene { is_open, path?, name?, dirty, dirty_known }` | `cmd_get_active_scene` |
| `godot_inspection_list_scenes` | — | `ScenesResult { scenes: [SceneEntry { path, is_main, is_open, is_active }], main_scene? }` | `cmd_list_scenes` |
| `godot_inspection_get_scene_tree` | `max_depth: int = -1, lightweight: bool = False` | `SceneTree { tree: SceneNode? }` | `cmd_get_scene_tree` |
| `godot_inspection_get_selected_node` | — | `SelectedNode { selected: NodeInfo? }` | `cmd_get_selected_node` |
| `godot_inspection_get_node_properties` | `node_path: str` | `NodeInfo { node_path, type, script?, properties, metadata, children }` | `cmd_get_node_properties` |
| `godot_inspection_get_node_property` | `node_path: str, property: str` | `NodeProperty { node_path, property, value, exists }` | `cmd_get_node_property` |
| `godot_inspection_get_node_property_list` | `node_path: str` | `NodePropertyList { node_path, type, properties[] }` | `cmd_get_node_property_list` |
| `godot_inspection_get_node_groups` | `node_path: str` | `NodeGroups { node_path, groups[] }` | `cmd_get_node_groups` |
| `godot_inspection_snapshot_subtree` | `node_path: str = ".", properties: [str] = [], max_depth: int = -1` | `SnapshotResult { snapshot_id, node_path, snapshot }` | `cmd_snapshot_subtree` |
| `godot_inspection_diff_snapshots` | `before_id: str, after_id: str? = None, node_path: str = "."` | `SnapshotDiff { added: [node], removed: [node], changed: [DiffEntry { node, property, before, after }] }` | `cmd_snapshot_subtree` (live re-read only) |

`ActiveScene.dirty` is the editor's dirty-tab marker. On Godot 4.4–4.6 the engine cannot
report unsaved scenes (`get_unsaved_scenes()` is 4.7+), so the addon returns `dirty=false`
with `dirty_known=false` — treat that as unknown, not clean (#738).

`SceneNode = { name, type, path, script?, owner?, editable_children?, children: [SceneNode] }`. Each node's `path` (#180)
is scene-relative (`"."` for the root, e.g. `Player/Weapon` below it) and is accepted verbatim
by the path-taking tools (`godot_scene_edit_set_node_property`, `godot_scene_edit_create_node` parent, `godot_scene_edit_attach_script`,
`godot_inspection_get_node_properties`) — clients must not reconstruct paths by walking the tree.
Instanced nodes (from another scene) carry `owner` — the source scene's `res://` path —
and `editable_children: true` when Editable Children is on (#487); local nodes carry
neither key. `lightweight=True` drops `script` *and* the instance metadata.
Nodes carrying user metadata (`Node.set_meta`) expose it as `metadata` on the tree node
when non-empty and always on `NodeInfo.metadata` — JSON-coerced, never in `properties`
(#600). Scene-level `PackedScene` metadata was reverted upstream before 4.8-stable
(godotengine/godot#126014), so the scene results keep the `metadata` field for
contract compatibility but it is `{}` on 4.8.
`lightweight=True` (#168) drops `script` → `{ name, type, path, children }` for a smaller
discovery payload (pair with `max_depth`). `godot_inspection_get_node_properties` errors
with `RESOURCE_NOT_FOUND` (bad path) or `PRECONDITION_FAILED` (no scene open).
`godot_inspection_get_node_property_list` returns every valid property name for a node (useful before calling
`godot_scene_edit_set_node_property`). `godot_inspection_get_node_property` reads a single property by name — **including
built-in Godot properties** (`position`, `modulate`, `collision_layer`, …) that
`godot_inspection_get_node_properties` omits (it returns only script vars) — as `{ value, exists }`
(`exists=false`, value null when absent), for snapshotting a value before a set (#215).
`godot_inspection_get_node_groups` returns a node's group memberships (editor-internal `_`-prefixed groups
excluded) for snapshotting before `godot_scene_edit_add_to_group`/`godot_scene_edit_remove_from_group` (#216).

**Snapshot + diff (issue #535).** `godot_inspection_snapshot_subtree` serializes a subtree
(tree shape + per-node property values: script vars, transforms — position/rotation/scale
where the class exposes them — group memberships by default, plus any further built-in named
in `properties`) and stores it server-side under a stable `snapshot_id` (`s1`, `s2`, …). The
store is a bounded LRU (32 entries) — an evicted id errors with `RESOURCE_NOT_FOUND` and a
re-snapshot hint; an oversized snapshot errors with `OUTPUT_LIMIT` (narrow with `max_depth`).
`godot_inspection_diff_snapshots` diffs two ids — or, with `after_id` unset, re-reads the same
`node_path` live (the only diff path that touches the bridge) — into
`{ added: [node], removed: [node], changed: [{ node, property, before, after }] }` (all empty =
identical; group changes appear as `property: "groups"`). It is a server-side op: a
`run_commands` batch entry naming it is refused with a call-it-directly hint. The verify
playbook for any mutating tool: snapshot → mutate → `diff_snapshots` (one round-trip instead
of N re-reads). Nodes key on their scene-relative `path` (#180), so a diff across different
snapshot depths is still well-defined per node.

#### Mutation (issue #6) — `mutating` (except `godot_scene_edit_delete_node`)

All take `dry_run: bool = False` (preview, sends no change). Each routes to a
UndoRedo-wrapped `cmd_*` handler and runs preconditions first.

| Tool | Params | Returns | Class |
|------|--------|---------|-------|
| `godot_scene_edit_create_node` | `parent_path, node_type, node_name` | `CreateNodeResult { node_path, created, persisted, reason?, hint? }` | `mutating` |
| `godot_scene_edit_rename_node` | `node_path, new_name` | `RenameNodeResult { node_path, old_name?, new_name, renamed }` | `mutating` |
| `godot_scene_edit_set_node_property` | `node_path, property, value` | `SetPropertyResult { node_path, property, value, set }` | `mutating` |
| `godot_scene_edit_delete_node` | `node_path, confirm=False` | `DeleteNodeResult { node_path, deleted, persisted, reason?, hint? }` | **`destructive`** |
| `godot_scene_edit_attach_script` | `node_path, script_path` | `AttachScriptResult { node_path, script_path, attached }` | `mutating` |
| `godot_scene_edit_connect_signal` | `source_path, signal_name, target_path, method_name` | `ConnectSignalResult { …, connected }` | `mutating` |
| `godot_scene_edit_save_scene` | — | `SaveSceneResult { path?, saved, unsaved_scripts[], unsaved_resources[], hint }` | `mutating` |
| `godot_scene_edit_create_scene` | `root_type, scene_path, confirm=False` | `CreateSceneResult { scene_path, root_type, created }` | `mutating` (overwrite requires `confirm`; destructive at approval) |
| `godot_scene_edit_instance_scene` | `parent_path, scene_path, name=""` | `InstanceSceneResult { node_path, scene_path, instanced, persisted, reason?, hint? }` | `mutating` |
| `godot_scene_edit_extract_scene` | `node_path, scene_path, replace_with_instance=False, save_current=False` | `ExtractSceneResult { node_path, scene_path, extracted, replaced, saved, node_count, instance_path?, persisted, reason?, hint?, unsaved_scripts[], unsaved_resources[] }` | `mutating` |
| `godot_scene_edit_set_editable_children` | `node_path, editable=True` | `SetEditableChildrenResult { node_path, editable, persisted, reason?, hint? }` | `mutating` |

`godot_scene_edit_rename_node` refuses (`VALIDATION_ERROR`) the renames the editor itself refuses
(#473): a node inside an instanced scene (Editable Children or not) and a node the
edited scene inherits from its base — renaming either corrupts the save (dropped /
duplicated node). The error hint names the source scene to rename in. Still allowed:
scene-owned nodes, instance roots the scene owns, and the edited root (inherited
roots included).

`godot_scene_edit_set_editable_children` toggles Editable Children on an instanced
scene (#487) — the action the persistence verdicts name when they report
`instanced_child_not_editable` ("Enable Editable Children on '<instance>'"). The
instance must come from another scene (a local node is refused — the flag would be
a silent no-op); the flag lives on the node's parent entry in the scene state, so
the persisted verdict keys on the parent.

`godot_scene_edit_create_scene`'s `root_type` accepts **built-in ClassDB node types only**
(#429): a custom registered `class_name` script is rejected with `VALIDATION_ERROR: Unknown
or non-instantiable root type '<name>'` (the addon instantiates via `ClassDB`, which does not
cover script classes). To root a scene on a custom class: `create_scene(root_type=<base
built-in type>)`, then `attach_script` on the root.


 - `godot_scene_edit_set_node_property` coerces JSON to the property's declared Godot type via
   `type_coerce.from_json` (Vector2/3 & Color as `{…}` objects or arrays, NodePath as string,
   plus string forms like `"Vector2(100, 200)"` and `"#ff0000"` — issue #51). Object-typed
   properties accept a `res://`/`uid://` path (loaded via `ResourceLoader`) or `null` to clear;
   a missing resource is a structured `RESOURCE_NOT_FOUND`, and a set that lands as `null`
   (engine rejected the assignment) is a `VALIDATION_ERROR` — the tool never reports
   `set:true` for a write that didn't stick (issue #414).
 - `godot_scene_edit_delete_node` (destructive) requires `confirm=True` to delete; `dry_run=True` previews
   without confirming. The addon also honors the `confirm` flag defensively.
 - `godot_scene_edit_create_scene` writes a new `.tscn`/`.scn` and opens it; it is a file creation, not a
   UndoRedo-tracked tree edit. If the target scene already exists, it refuses unless `confirm=True`;
   overwrite-capable file writers are escalated to destructive confirm/consent/approval in the call policy.
  - `godot_scene_edit_instance_scene` (issue #80) loads a `PackedScene`, instantiates with `GEN_EDIT_STATE_INSTANCE`
    (editor builds), adds it under `parent_path`, and sets owner. Reversible via undo.
  - `godot_scene_edit_extract_scene` (issue #531) is the inverse: it packs the subtree at `node_path`
    into a new `.tscn` at `scene_path` (a detached duplicate, re-owned to the pack root, saved via
    `ResourceSaver`) — the editor's own "Save Branch as Scene". `replace_with_instance=True` removes
    the original subtree and instances the new prefab in place in **one** UndoRedo action (undo
    restores the original subtree wholesale; the instance root keeps its name and sibling index).
    `save_current=True` saves the edited scene after the extract, so the prefab + (possibly replaced)
    tree land on disk together; it validates the current scene target/resources before any write and
    returns an error naming the scene (and what was already written/changed) if that save fails.
    `dry_run=True` routes a read-only `preview` to the addon: the same
    refusals the real run applies + the `node_count` that would be extracted, and nothing is written.
    Refusals (#477 family, all structured `VALIDATION_ERROR` with a hint): a subtree from a
    non-editable instanced scene ("Open '<source>' and extract there, or enable Editable Children"),
    a subtree containing foreign-owned nodes (mixed-ownership prefab), and an existing destination
    ("A scene already exists at '<path>'"). `server-side`: `scene_path` must be `res://…​.tscn`
    (enforced in the tool before any bridge call).

Node parity (issue #31), also in `scene_edit`:

| Tool | Params | Returns | Class |
|------|--------|---------|-------|
| `godot_scene_edit_duplicate_node` | `node_path` | `DuplicateNodeResult { node_path, source_path, persisted, reason?, hint? }` | `mutating` |
| `godot_scene_edit_move_node` | `node_path, new_parent_path, index=-1` | `MoveNodeResult { node_path, moved, persisted, reason?, hint? }` | `mutating` |
| `godot_scene_edit_add_to_group` | `node_path, group` | `GroupResult { node_path, group, in_group, changed, persisted?, reason?, hint? }` | `mutating` |
| `godot_scene_edit_remove_from_group` | `node_path, group` | `GroupResult { node_path, group, in_group, changed, persisted?, reason?, hint? }` | `mutating` |
| `godot_scene_edit_list_signal_connections` | `node_path` | `SignalConnectionList { node_path, connections: [{signal, target_path, method, persistent}] }` | `read_only` |
| `godot_scene_edit_disconnect_signal` | `source_path, signal_name, target_path, method_name, confirm=False, dry_run=False` | `DisconnectSignalResult { …, disconnected }` | `destructive` |

`godot_scene_edit_duplicate_node` adds with a readable name (`Box2`). `godot_scene_edit_move_node` rejects moving the root or
into a descendant. Group membership is persistent (saved into the scene). All reversible via
the editor's undo. The `mutating` tools also accept `dry_run: bool = False` and echo it in
 the result (omitted from the table for brevity, per the `dry_run`/`confirm` convention above).

#### Scene session (issue #79) — category: `scene_edit` (gated off by default)

Editor session management. `godot_scene_edit_reload_scene` discards unsaved changes and is
**`destructive`** (`confirm=True` required); the rest are `mutating` or `read_only`.

| Tool | Params | Returns | Class |
|------|--------|---------|-------|
| `godot_scene_edit_open_scene` | `scene_path` | `OpenSceneResult { scene_path, opened, already_open }` | `mutating` |
| `godot_scene_edit_close_scene` | `scene_path="", confirm=False` | `CloseSceneResult { scene_path, closed }` | **`destructive`** |
| `godot_scene_edit_reload_scene` | `scene_path, confirm=False` | `ReloadSceneResult { scene_path, reloaded }` | **`destructive`** |
| `godot_scene_edit_rescan_filesystem` | — | `RescanFilesystemResult { scanned, scanning }` | `runtime` |
| `godot_scene_edit_save_all_scenes` | — | `SaveAllScenesResult { saved, count, saved_scenes[], unsaved_scenes[], unsaved_scripts[], unsaved_resources[], hint }` | `mutating` |
| `godot_scene_edit_list_open_scenes` | — | `ListOpenScenesResult { scenes[{path}] }` | `read_only` |
| `godot_scene_edit_select_nodes` | `node_paths: str[]` | `SelectNodesResult { scene_path, selected[], count }` | `mutating` |

`godot_scene_edit_open_scene` uses `EditorInterface.open_scene_from_path`.
`godot_scene_edit_close_scene` (issue #355) closes the active scene (or a
specific open scene when `scene_path` is set; the addon activates it first),
discarding unsaved changes — `confirm=True` required; call `save_scene`
first to keep edits. `godot_scene_edit_reload_scene` requires
the scene to already be open. `godot_scene_edit_select_nodes` replaces the current editor
selection with the resolved nodes. All accept `dry_run: bool = False` (the
destructive tools also accept `confirm`).

`godot_scene_edit_save_all_scenes` validates every open scene target and its
resources first (a refused target saves nothing), then verifies each dirty scene
file after saving; `count` is the number of scenes actually saved and confirmed
(clean skipped scenes are excluded) and `saved_scenes` names them. Any failure
returns an error naming the saved and unsaved scenes; open scenes without a path
are refused. Remaining unsaved scripts/resources are reported honestly (#1062/#1063).
`godot_scene_edit_save_scene` fails with an error naming the scene if its target
or referenced resources are refused or the file was not actually written (#1056/#1057/#1060/#1064).

`godot_scene_edit_rescan_filesystem` triggers `EditorFileSystem.scan()` so external file
edits (made by other tools/agents/git) are picked up (#486). Non-destructive — the scan
discards no editor state (unlike `reload_scene`, which discards unsaved changes and stays
confirm-gated). The scan is asynchronous: `scanning` reports whether it is still in flight
(the #459/#453 read-side keys on the same state).

#### Scripts (issue #10) — category: `scripts` (gated off by default)

Read/write/patch route through the addon (single path; the editor re-scans after
writes, and writes register `UndoRedo`). `godot_scripts_get_parse_errors` shells out to
`godot --check-only` (Godot has no in-editor API for structured parse errors).

| Tool | Params | Returns | Class |
|------|--------|---------|-------|
| `godot_scripts_read` | `script_path` | `ScriptContent { script_path, content }` | `read_only` |
| `godot_scripts_list` | `directory = "res://", language = "gd", offset = 0, limit = 200` | `ScriptList { directory, scripts[] }` (recursive; `language="cs"` lists `.cs`) | `read_only` |
| `godot_scripts_get_for_node` | `node_path = ""` (else selected) | `NodeScript { node_path, script_path?, content? }` | `read_only` |
| `godot_scripts_write` | `script_path, content, dry_run=False` | `WriteScriptResult { script_path, created, would_overwrite, dry_run, hint? }` | `mutating` |
| `godot_scripts_patch` | `script_path, find, replace, dry_run=False` | `PatchScriptResult { script_path, replacements, dry_run }` | `mutating` |
| `godot_scripts_get_parse_errors` | `script_path` | `ParseCheckResult { script_path, ok, errors: [ParseError{message, source?, line?}], rescan_pending }` | `read_only` |

Non-`.gd` paths, missing files, and a `find` string that isn't present return structured
errors. A `script_path` that isn't a `res://` path **or that escapes the project root**
(`res://../…`, `res:///abs`) is rejected with `PARAM_ERROR` before reaching the addon
(path-traversal containment, server-side). `godot_scripts_write` reports `would_overwrite` (in
`dry_run`, determined by a read-only existence probe) so the agent isn't blind to
replacing hand-written code; it stays `mutating` because the change is reversible via the
editor's undo (the prior content is restored, and undoing a *created* script also removes
its `.uid` sidecar). The agent composes `godot_scripts_get_parse_errors` to validate after a write —
`godot_scripts_write` does not auto-validate.

**C# authoring (issue #207 Phase 1).** The scripts surface is language-aware: `read`/`list`/`write`
accept `.cs` alongside `.gd` (default contracts unchanged), `godot_scripts_list` gains
`language="gd"|"cs"`. C# is **compiled, not live**: a `.cs` write lands the bytes but the new
script is invisible to the game until an MSBuild rebuild, so the write result carries a `hint`
saying to validate via a C# build (Phase 2) — never a false parse-OK. `godot_scripts_patch`
stays GDScript-only in Phase 1 (a find/replace in compiled C# without a build check invites
broken code — refused with the Phase 2 pointer); `godot_scripts_get_parse_errors` refuses
`.cs` for the same reason (`godot --check-only` does not validate C#). The backend capability
rides `cmd_get_project_info` and surfaces in `godot_get_server_info.bridge.backend`:
`{ csharp_supported (the editor is a .NET build — `CSharpScript` in ClassDB),
csharp_project (a `.csproj` exists in res://), csharp_build (false until Phase 2) }`.
An older addon omits the probe — the field reads `null` ("unknown backend"), not an error.

`get_parse_errors` is deterministic across the deferred rescan (#453): the subprocess
reads `global_script_class_cache.cfg` from disk, and the editor's post-write scan (#417)
is asynchronous, so the tool first polls the addon's scan state (`cmd_get_scan_state`
→ `EditorFileSystem.is_scanning()`) and waits — bounded at 2s — for it to flush. If a
scan is still in flight after the budget, the result carries `rescan_pending: true`
alongside the errors: a fresh-class_name "Could not find type" then may be stale cache,
not a real parse error (re-check after a moment). An unreachable bridge skips the gate
(best-effort) and stamps `rescan_pending: false`.

#### Resource files & autoloads (issue #34) — category: `resources_edit` (gated off by default)

Author resource (`.tres`/`.res`) files and register autoloads. Distinct from the read-only
`godot://` resources — this is the *authoring* surface. Property values are coerced to each
property's declared Godot type.

| Tool | Params | Returns | Class |
|------|--------|---------|-------|
| `godot_resources_edit_read_resource_file` | `resource_path` | `ResourceContent { resource_path, type, script?, properties }` | `read_only` |
| `godot_resources_edit_create_resource` | `type, resource_path, properties?, confirm=False, dry_run=False` | `CreateResourceResult { resource_path, type, created }` | `destructive` |
| `godot_resources_edit_set_resource_property` | `resource_path, property, value` | `SetResourcePropertyResult { resource_path, property, value }` | `mutating` |
| `godot_resources_edit_register_autoload` | `name, path, confirm=False, dry_run=False` | `RegisterAutoloadResult { name, path, registered }` | `destructive` |
| `godot_resources_edit_unregister_autoload` | `name, confirm=False, dry_run=False` | `UnregisterAutoloadResult { name, unregistered }` | `destructive` |

`godot_resources_edit_set_resource_property` is undo-reversible (`mutating`). `godot_resources_edit_create_resource`
is a file write (not undo-tracked). `godot_resources_edit_register_autoload`/`unregister_autoload`
go through `EditorPlugin.add_autoload_singleton()` / `remove_autoload_singleton()`, so the
Autoload panel refreshes and the change lands on the editor undo stack; the result is still
persisted with `ProjectSettings.save()`. All three remain **`destructive`** (issue #638):
they accept `dry_run: bool = False` (preview, no change) and require `confirm=True` to run.

#### External asset import (issue #108) — category: `asset_import` (gated off by default)

Import external files (local paths or HTTP URLs) into a Godot project and assemble PBR materials from texture channels. This is the open-source foundation for external AI content pipelines (e.g. Meshy, Tripo) without hard-coding provider-specific logic.

| Tool | Params | Returns | Class |
|------|--------|---------|-------|
| `godot_asset_import_asset` | `source: str`, `target_path: str`, `options?: dict`, `confirm: bool = false`, `wait_for_scan: bool = false`, `timeout_ms: int = 5000` | `ImportAssetResult { imported, target_path, detected_type, scan_complete, loop_applied, scan_deferred }` | `mutating` |
| `godot_asset_import_create_material_from_textures` | `albedo?, normal?, roughness?, metallic?, ao?, emission?, emission_enabled?, path?, confirm=False, dry_run=False` | `CreateMaterialResult { material_path, created, channels_set }` | `mutating` (overwrite requires `confirm`; destructive at approval) |
| `godot_asset_import_get_status` | `target_path: str`, `wait_ms: int = 0` | `ImportStatusResult { imported, last_modified?, type? }` | `read_only` |

`godot_asset_import_asset` auto-detects the Godot type from the file extension (`.png`→`Texture2D`, `.glb`→`PackedScene`, `.wav`→`AudioStreamWAV`, etc.). A local filesystem `source` outside `res://` requires `confirm=True`; a `res://` source must stay inside the project. When `source` is an HTTP(S) URL it is downloaded via `httpx2` with a 60-second timeout, then copied to `target_path` (must start with `res://`). URL downloads refuse private/local addresses (including redirects to them), cap redirects at 5 and payloads at 100 MiB, and stream to disk in 64 KiB chunks to avoid buffering the entire payload in memory. The `options` dict may contain `overwrite` (bool, default `false`) and `import_settings` (dict, e.g. `{"type": "Texture2D", "compress": "lossy"}`); `overwrite=True` requires `confirm=True`. For a `.wav`, `import_settings` may carry the AudioStreamWAV loop config `{"loop_mode": 1, "loop_begin": 0, "loop_end": N}` (#418): the params land in the `.import` sidecar and the file is reimported — `loop_applied` in the result reports whether the loop config was applied (looping music/ambience is then expressible end-to-end through the MCP surface). The editor filesystem scan is triggered after copy so Godot imports the file — but the scan is **asynchronous**: `imported: true` means the copy landed, not that import artifacts exist yet. Godot coalesces `scan()` calls, so a scan issued while one is already in flight is dropped; the addon therefore defers and re-issues one when the in-flight scan finishes (#628), reporting `scan_deferred: true` for that call — the import still lands, just a scan cycle later (the plugin's status timer drains the deferred scan). With `wait_for_scan: true` the server polls `cmd_get_import_status` (250 ms steps, up to `timeout_ms`) and reports `scan_complete: true` only once the `.import` sidecar exists (default `false` keeps the old immediate behavior; `scan_complete` is then always `false`). Likewise `godot_asset_import_get_status` accepts `wait_ms` to poll before returning, so agents do not have to hand-roll retry loops after an import (issue #400).

`godot_asset_import_create_material_from_textures` creates a `StandardMaterial3D`, assigns every non-empty texture channel that exists in the project, and saves the material as a `.tres`. The default `path` is `res://materials/generated_{rand}.tres`. Only channels with a valid `res://` texture path are included in `channels_set`. Both mutating tools accept `dry_run: bool = False` and echo it in the result (sending no change when true). Overwriting an existing material requires `confirm=True`.

`godot_asset_import_get_status` checks whether the target file has an `.import` sidecar (the canonical signal that Godot has processed it) and reads the `remap/type` metadata from that sidecar. When the sidecar is missing, it falls back to `ResourceLoader.exists(target_path)` and type detection from the file extension.

#### Project & filesystem (issue #32) — category: `project` (gated off by default)

| Tool | Params | Returns | Class |
|------|--------|---------|-------|
| `godot_project_get_filesystem_tree` | `directory="res://", max_depth=-1` | `FilesystemTree { tree: FsEntry{name,path,type,children} }` | `read_only` |
| `godot_project_search_files` | `directory="res://", name_glob="", content="", max_results=200` | `SearchResult { matches[], truncated }` | `read_only` |
| `godot_project_get_setting` | `name` | `SettingValue { name, value, exists }` | `read_only` |
| `godot_project_set_setting` | `name, value, confirm=False, dry_run=False` | `SetSettingResult { name, value, set, dry_run }` | `destructive` |
| `godot_project_resolve_uid` | `value` (a `res://` path or `uid://…`) | `UidResolution { uid?, path? }` | `read_only` |
| `godot_project_delete_resource_file` | `path, confirm=False, dry_run=False` | `DeleteResourceFileResult { path, deleted, had_uid, tab_closed, undoable, reversible_by, hint?, receipt, dry_run }` | `destructive` |
| `godot_project_move_file` | `path, new_path, confirm=False, dry_run=False` | `MoveResourceFileResult { old_path, new_path, updated_refs: [MovedRef{file,count}], moved, undoable, hint?, dry_run }` | `mutating` (real moves require `confirm`; destructive at approval) |

Hidden entries (`.godot`, `.git`, …) are skipped. `godot_project_search_files` matches `name_glob`
and/or `content` substring (truncating at `max_results`). `godot_project_set_setting` coerces to the
setting's existing type, persists to project settings (not undo-tracked), and accepts
`dry_run`. `godot_project_resolve_uid` picks direction by the input prefix. `godot_project_delete_resource_file`
removes a `res://` file (and its `.uid` sidecar) — the inverse of the file-creating tools;
`destructive` (requires `confirm=True`, `dry_run` previews), `res://` containment enforced,
undoable in the editor. Deleting a `.tscn`/`.scn` that is open in the editor also closes its
tab (`tab_closed:true`) so the stale in-memory scene can't resurrect mangled duplicates when
the path is later recreated (#422).

`godot_project_move_file` (issue #532) moves/renames a `res://` file and rewrites every
project file referencing it: it discovers referencing files project-wide (text-editable
kinds — `.tscn`/`.scn`/`.gd`/`.cs`/`.tres`/`.import`/`.cfg`/shader sources — hidden dirs
skipped) by both path form (`res://old.gd`) and uid form (`uid://…`), rewrites path-form
references (`updated_refs` reports each file + how many references changed), moves the file
and its `.uid` sidecar via `DirAccess.rename_absolute`, re-points the file's UID at its new
path (`ResourceUID.set_id`), and rescans the filesystem so instances/imports follow. The
uid reference strings themselves never change — the uid moves *with* the file. A file move
is NOT UndoRedo-tracked (`undoable:false` always, with a recovery hint: reverse it with a
second move or version control) — the editor's own move dialog does its remap in C++, and
no GDScript-reachable move-with-remap API exists (verified live on 4.7: ClassDB exposes no
`EditorFileSystem`/`EditorInterface`/dock move method). `dry_run=True` routes a read-only
`preview` to the addon: the same refusals + `updated_refs` of files that *would* change,
nothing moved. Structured refusals: `RESOURCE_NOT_FOUND` (no source file),
`VALIDATION_ERROR` ("A file already exists at '<new_path>'"), `PRECONDITION_FAILED`
("'<path>' is open and has unsaved changes — call save_scene first"; `get_unsaved_scenes()`,
4.4+) — the in-memory copy would clobber the moved file. `res://` containment is enforced
server-side for both endpoints before any bridge call (#205/#217 parity).

#### Project-registered tools (issue #761) — category: `project` (gated off by default)

Projects can expose their own operations as tools instead of making the agent
reconstruct them from generic node edits.

| Tool | Params | Returns | Class |
|------|--------|---------|-------|
| `godot_project_scan_tools` | — | `ProjectToolsResult { registered[]{name, script, function, safety_class, description}, rejected[]{script, function?, reason, line?}, count }` | `read_only` |

Annotate a typed function in an `@tool` script; the scanner reads the source (doc
comments are not available through GDScript reflection) and derives JSON Schema
from the static types:

```gdscript
@tool
extends RefCounted

enum Kind { ENEMY, BOSS }

## Spawn a wave of enemies.
## @mcp_tool safety=mutating
func spawn_wave(count: int, kind: Kind = Kind.ENEMY) -> Dictionary:
	return {"spawned": count}
```

`godot_project_scan_tools` registers each function as
`godot_project_<script stem>_<function>` **in this same `project` toolset**,
announces the change on `notifications/tools/list_changed`, and returns the new
surface plus every annotation it refused. Re-scanning replaces the previous set,
so removed annotations disappear. A project filesystem change schedules a
**debounced** rescan automatically (#802); the explicit tool remains the
deterministic fallback, and a failed rescan keeps the previous surface. A
rejection is partial success, never an error.

Supported parameter types: `int`, `float`, `bool`, `String`/`StringName`/`NodePath`,
`Vector2`/`Vector3`/`Color`, script-level enums (as a string enum, converted back to
the enum value on call), and `Array[T]`. `Dictionary`, bare `Array`, an untyped
parameter, or a non-default parameter after a default one is rejected with a
reason and line number. Optional parameters carry their default in the schema and
must be trailing.

Safety is per function: `safety=mutating|destructive` in the tag (default
`mutating`). A project-declared `read_only` is escalated to `mutating`: project
code executes in the editor process and cannot be trusted to be side-effect-free.
`mutating`/`destructive` gain `dry_run`; `destructive` also requires
`confirm=True` — enforced **server-side** before any bridge call, like every
other tool. A tool name colliding with an existing tool is rejected instead of
shadowing it. Execution is `load(script).new()` + `callv`, so project tool
scripts should extend `RefCounted`; **each function owns its own undo behavior**
(the addon does not wrap project-tool calls in `EditorUndoRedoManager`), so a
mutating project tool should make its edits undoable itself or report
`reversible_by`. Timeouts on the shared `cmd_run_project_tool` bridge command are
flagged `may_have_applied`. See `examples/project_tools/` for a runnable example.

#### Editor screenshots (issue #33) — category: `editor` (gated off by default)

| Tool | Params | Returns | Class |
|------|--------|---------|-------|
| `godot_editor_capture_screenshot` | `timeout_ms?` | image content (PNG) | `read_only` |

The addon captures the editor viewport and returns a base64 PNG; the tool decodes it
into a FastMCP `Image` so a vision-capable client receives an image block (no temp
files). Returns a structured `INTERNAL_ERROR` if no frame is available (e.g. headless,
no display). Frame-dependent commands are non-stalling (#416/#456): a pending grab
answers every poll with `{ready: false, pending: true, reason: "editor_not_drawing"}`
once it stops progressing, and the tool's expiry error relays that `reason` — the agent
sees the actual cause (occluded/minimized editor) instead of the bridge's generic
`TIMEOUT` text.

#### Physics (issue #41) — category: `physics` (gated off by default)

Generic over 2D/3D — pass the Godot type names. All `mutating` (UndoRedo-wrapped), `dry_run`.

| Tool | Params | Returns |
|------|--------|---------|
| `godot_physics_setup_body` | `node_path, properties` | `SetupBodyResult { node_path, properties }` |
| `godot_physics_setup_collision` | `node_path, shape_type, collision_node_type="CollisionShape2D", properties?` | `CollisionShapeResult { node_path, shape_type, created, persisted, reason?, hint? }` |
| `godot_physics_set_layers` | `node_path, layers?, mask?` (1-based bit indices) | `PhysicsLayersResult { node_path, collision_layer, collision_mask }` |
| `godot_physics_add_raycast` | `parent_path, name="RayCast", raycast_type="RayCast2D", properties?` | `RaycastResult { node_path, created }` |

`godot_physics_setup_body`/`godot_physics_set_layers` require a `CollisionObject2D`/`3D` target.
`godot_physics_setup_collision` creates a `CollisionShape` holding a `shape_type` shape with `properties`
(size/radius). `godot_physics_set_layers` turns `[1,3]` into the bitmask `5`.

#### Animation (issue #39) — category: `animation` (gated off by default)

Author AnimationPlayer animations and AnimationTree graphs. All `mutating`
(UndoRedo-wrapped), `dry_run`.

| Tool | Params | Returns |
|------|--------|---------|
| `godot_animation_create` | `node_path, name, length=1.0` | `CreateAnimationResult { player_path, animation, length }` |
| `godot_animation_add_track` | `node_path, animation, track_path, track_type="value"` | `AnimationTrackResult { animation, track, track_path }` |
| `godot_animation_insert_keyframe` | `node_path, animation, track, time, value, easing=1.0` | `KeyframeResult { animation, track, time }` |
| `godot_animation_create_tree` | `parent_path, name="AnimationTree", anim_player?, root_type="AnimationNodeStateMachine"` | `AnimationTreeResult { node_path, root_type }` |
| `godot_animation_add_state_machine_state` | `tree_path, state_name, animation?` | `StateMachineStateResult { tree_path, state }` |
| `godot_animation_set_blend_tree_node` | `tree_path, node_name, node_type` | `BlendTreeNodeResult { tree_path, node, node_type }` |
| `godot_animation_list_animations` | `node_path` | `AnimationList { player_path, animations[] }` (`read_only`) |
| `godot_animation_get` | `node_path, animation_name` | `AnimationDetail { name, length, loop_mode, tracks[]{type, path, keys[]{time, value}} }` (`read_only`) |

`godot_animation_create` adds a default `AnimationLibrary` ("") if absent and rejects a
duplicate name. `godot_animation_add_track` returns the new track index; `track_type` is one
of value/position_3d/rotation_3d/scale_3d/method/bezier/audio/animation. `godot_animation_insert_keyframe`
accepts Godot string forms for `value` (e.g. `"Vector2(10, 20)"`, coerced via `str_to_var`).
`godot_animation_add_state_machine_state` requires an `AnimationNodeStateMachine` root; `godot_animation_set_blend_tree_node`
requires an `AnimationNodeBlendTree` root and an `AnimationNode` `node_type`. `godot_animation_list_animations`
and `godot_animation_get` (#218) are the `read_only` inverses of the writers — `godot_animation_get`
returns each track's keyframes (values JSON-coerced) for snapshot/rollback.

#### 3D scene (issue #40) — category: `scene_3d` (gated off by default)

Build 3D scenes — generic Godot, pass the node/resource type names. All `mutating`
(UndoRedo-wrapped), `dry_run`.

| Tool | Params | Returns |
|------|--------|---------|
| `godot_scene_3d_add_mesh_instance` | `parent_path, mesh_type="BoxMesh", name="MeshInstance3D", properties?` | `MeshInstanceResult { node_path, mesh_type, created }` |
| `godot_scene_3d_setup_camera` | `parent_path, name="Camera3D", make_current=True, properties?` | `CameraResult { node_path, current, created }` |
| `godot_scene_3d_setup_lighting` | `parent_path, light_type="DirectionalLight3D", name?, properties?` | `LightResult { node_path, light_type, created }` |
| `godot_scene_3d_setup_environment` | `parent_path, name="WorldEnvironment", properties?` | `EnvironmentResult { node_path, created }` |
| `godot_scene_3d_gridmap_set_cell` | `node_path, position=[x,y,z], item, orientation=0` | `GridMapCellResult { node_path, position, item }` |
| `godot_scene_3d_gridmap_get_cell` | `node_path, position=[x,y,z]` | `GridMapCellGet { node_path, position, item, orientation, empty }` (`read_only`) |

`godot_scene_3d_add_mesh_instance` creates a `MeshInstance3D` holding a `mesh_type` primitive mesh
(BoxMesh/SphereMesh/…) configured with `properties` (size/radius/…). `godot_scene_3d_setup_lighting`
requires a `Light3D` subclass (DirectionalLight3D/OmniLight3D/SpotLight3D);
`godot_scene_3d_setup_environment` attaches a `WorldEnvironment` with a new `Environment` resource
configured from `properties` (background_mode, ambient_light_color, …). `godot_scene_3d_gridmap_set_cell`
requires a `GridMap` with a `mesh_library` (else a structured `mesh_library` precondition);
a negative `item` clears the cell.

#### MeshLibrary authoring (issue #83) — category: `scene_3d` (gated off by default)

Build the MeshLibrary that `godot_scene_3d_gridmap_set_cell` references — without one, a GridMap has
nothing to place. Target a MeshLibrary by `node_path` (an in-scene GridMap,
UndoRedo-wrapped) or `library_path` (a saved `.tres`, re-saved via ResourceSaver). All
`mutating`, `dry_run`.

| Tool | Params | Returns |
|------|--------|---------|
| `godot_scene_3d_create_mesh_library` | `node_path="", save_path="", confirm=False` | `MeshLibraryResult { node_path, library_path, created }` |
| `godot_scene_3d_add_mesh_library_item` | `node_path="", library_path="", mesh_type="", mesh_path="", item_id?, name="", properties?` | `MeshLibraryItemResult { node_path, library_path, item_id, name, mesh_type, mesh_path }` |

Typical chain: `godot_scene_3d_create_mesh_library` (assign to a GridMap and/or save a `.tres`) →
`godot_scene_3d_add_mesh_library_item` (returns the `item_id`) → `godot_scene_3d_gridmap_set_cell` with that `item_id`.
For `godot_scene_3d_create_mesh_library` pass at least one of `node_path`/`save_path` (combinable);
overwriting an existing `.tres` requires `confirm=True`. For
`godot_scene_3d_add_mesh_library_item` pass exactly one target (`node_path`|`library_path`) and exactly
one mesh source: `mesh_type` (a primitive like BoxMesh, configured via `properties` — no
asset needed, good for greyboxing) or `mesh_path` (an imported Mesh resource
`.tres`/`.res`/`.obj`; `.glb`/`.gltf` import as scenes, not meshes). `item_id` overrides
the auto-assigned id.

#### Particles (issue #42) — category: `particles` (gated off by default)

Create and configure GPU particle systems — generic Godot, pass the node type names.
Writes are `mutating` (UndoRedo-wrapped), `dry_run`; `godot_particles_get_material` is `read_only`.

| Tool | Params | Returns |
|------|--------|---------|
| `godot_particles_create` | `parent_path, particles_type="GPUParticles2D", name?, amount=8, lifetime=1.0, properties?` | `CreateParticlesResult { node_path, particles_type, created }` |
| `godot_particles_set_material` | `node_path, properties` | `ParticleMaterialResult { node_path, properties }` |
| `godot_particles_set_color_gradient` | `node_path, colors[], offsets?` | `ParticleGradientResult { node_path, stops }` |
| `godot_particles_apply_preset` | `node_path, preset` | `ParticlePresetResult { node_path, preset }` |
| `godot_particles_get_material` | `node_path` | `ParticleMaterialDetail { node_path, has_material, properties, color_ramp{colors, offsets}? }` (`read_only`) |

`godot_particles_create` adds a GPUParticles2D/3D with a fresh ParticleProcessMaterial.
`godot_particles_set_material` applies process-material properties (`gravity`,
`initial_velocity_min`/`max`, `scale_min`/`max`, `spread`, `color`, …), creating the
material if absent. `godot_particles_set_color_gradient` builds a GradientTexture1D from
`colors` (HTML strings like `#ff8800` or `[r,g,b,a]`) at `offsets` (0..1, evenly
spaced if omitted) and assigns it to `color_ramp`. `godot_particles_apply_preset` applies a
generic VFX preset — one of `fire` / `smoke` / `explosion` / `sparks` — to the node +
material + ramp in one call.

#### Navigation (issue #43) — category: `navigation` (gated off by default)

Author navigation — generic over 2D/3D, pass the node type names. All `mutating`
(UndoRedo-wrapped), `dry_run`.

| Tool | Params | Returns |
|------|--------|---------|
| `godot_navigation_setup_region` | `parent_path, region_type="NavigationRegion2D", name?, properties?` | `NavigationRegionResult { node_path, region_type, created }` |
| `godot_navigation_setup_agent` | `parent_path, agent_type="NavigationAgent2D", name?, properties?` | `NavigationAgentResult { node_path, agent_type, created }` |
| `godot_navigation_bake_mesh` | `node_path` | `BakeNavigationResult { node_path, baked, polygon_count, vertex_count }` |
| `godot_navigation_get_region` | `node_path` | `NavigationRegionInfo { node_path, has_polygon, outline_count, vertex_count, polygon_count }` (`read_only`) |
| `godot_navigation_set_layers` | `node_path, layers[]` (1-based bit indices) | `NavigationLayersResult { node_path, navigation_layers }` |

`godot_navigation_setup_region` adds a NavigationRegion2D/3D with an empty navmesh resource
assigned (NavigationPolygon for 2D, NavigationMesh for 3D) so it is ready to bake.
`godot_navigation_setup_agent` adds a NavigationAgent2D/3D configured with `properties`
(radius, path_desired_distance, target_desired_distance, max_speed, …). `godot_navigation_bake_mesh`
bakes the region's navmesh/navpoly synchronously (undo restores the pre-bake resource;
a region with no navmesh returns a structured precondition). A bake that yields zero
polygons (no source geometry parsed) is refused with a VALIDATION_ERROR naming the fix —
`baked:true` is never reported for an empty navmesh (#413); a successful bake echoes
`polygon_count`/`vertex_count` for verification. The bake is task-enabled (`task=True`,
#315) and its bridge command waits for the **long-operation timeout** instead of the 10 s
default request timeout (#875): `120` seconds, overridable with
`GODOT_MCP_LONG_REQUEST_TIMEOUT` (seconds; a missing, non-numeric, non-finite (`inf`, `1e999`) or
non-positive value falls back to `120`). The other task-enabled tools, `godot_runtime_run_and_capture` and
`godot_export_project`, do not wait on the bridge for their long phase: they run a
headless Godot subprocess through the runner, bounded by their own `timeout_seconds`, and
use the bridge only for short default-timeout lookups. `godot_navigation_set_layers`
turns `[1,3]` into the bitmask `5` on any node with a `navigation_layers` property.

#### Audio (issue #44) — category: `audio` (gated off by default)

Set up audio — stream players, the AudioServer bus layout, and bus effects.
`godot_audio_get_bus_layout` is `read_only`; the adders are `mutating` (UndoRedo-wrapped),
`dry_run`; the removers are `destructive` (`confirm`, `dry_run`). The bus layout is
**global** AudioServer/editor state (not per-scene).

| Tool | Params | Returns |
|------|--------|---------|
| `godot_audio_add_player` | `parent_path, player_type="AudioStreamPlayer", name?, stream_path?, properties?` | `AudioPlayerResult { node_path, player_type, created }` |
| `godot_audio_get_bus_layout` | — | `AudioBusLayoutResult { buses[] }` — each effect echoes `properties` (#427) (read_only) |
| `godot_audio_add_bus` | `name, volume_db=0.0` | `AudioBusResult { index, name }` |
| `godot_audio_add_bus_effect` | `bus, effect_type, properties?` | `AudioBusEffectResult { bus, bus_index, effect_type, effect_index }` |
| `godot_audio_remove_bus` | `bus, confirm` | `AudioBusRemoveResult { name, index, removed }` (destructive) |
| `godot_audio_remove_bus_effect` | `bus, effect_index, confirm` | `AudioBusEffectRemoveResult { bus, bus_index, effect_index, removed }` (destructive) |

`godot_audio_add_player` creates an AudioStreamPlayer/2D/3D, optionally loading a `res://`
AudioStream (`stream_path`) and applying `properties` (volume_db, bus, autoplay, …).
`godot_audio_get_bus_layout` returns each bus's index/name/volume_db, mute/solo/bypass, and
its effect stack. `godot_audio_add_bus` appends a uniquely-named bus; `godot_audio_add_bus_effect`
appends an AudioEffect (e.g. AudioEffectReverb) to the named bus. `godot_audio_remove_bus`
(the Master bus is never removable) and `godot_audio_remove_bus_effect` are the inverses —
both undoable (the bus/effect, with its state, is restored on undo).

#### TileMap (issue #45) — category: `tilemap` (gated off by default)

Edit tile cells — works with both `TileMapLayer` (current; single layer, `layer` is
ignored) and the deprecated multi-layer `TileMap` (`layer` selects the layer). Reads
are `read_only`; edits are `mutating` (UndoRedo-wrapped), `dry_run`.

| Tool | Params | Returns |
|------|--------|---------|
| `godot_tilemap_set_cell` | `node_path, coords[x,y], source_id=-1, atlas_coords[x,y]=[0,0], alternative_tile=0, layer=0` | `TileCellResult { node_path, coords, source_id, layer }` |
| `godot_tilemap_fill_rect` | `node_path, rect[x,y,w,h], source_id=-1, atlas_coords=[0,0], alternative_tile=0, layer=0` | `TileFillResult { node_path, rect, cells, layer }` |
| `godot_tilemap_get_cell` | `node_path, coords[x,y], layer=0` | `TileGetResult { node_path, coords, source_id, atlas_coords, alternative_tile, empty }` (read_only) |
| `godot_tilemap_get_used_cells` | `node_path, layer=0` | `TileUsedCellsResult { node_path, layer, count, cells[]{coords, source_id, atlas_coords, alternative_tile} }` (read_only) |
| `godot_tilemap_clear` | `node_path, layer?` | `TileClearResult { node_path, layer, cleared }` |
| `godot_tilemap_layers` | `node_path` | `TileLayersResult { node_path, node_type, layers[] }` (read_only) |

`godot_tilemap_set_cell` sets/erases (`source_id=-1`) the cell; `godot_tilemap_fill_rect` fills a
rectangle in one undoable action (capped at 16384 cells, returns a structured error
above that). `godot_tilemap_clear` clears a layer (TileMap: the given layer, default 0;
TileMapLayer: the node) and reports the cell count, undo restoring the prior cells.
`godot_tilemap_layers` lists each layer's index/name/enabled.

#### TileSet authoring (issue #82) — category: `tilemap` (gated off by default)

Build the TileSet that `godot_tilemap_set_cell`/`godot_tilemap_fill_rect` reference — without one,
those tools have nothing to place. Target a TileSet by `node_path` (an in-scene
TileMap/TileMapLayer, UndoRedo-wrapped) or `tileset_path` (a saved `.tres`, re-saved via
ResourceSaver). All `mutating`, `dry_run`.

| Tool | Params | Returns |
|------|--------|---------|
| `godot_tilemap_create_tileset` | `node_path="", save_path="", tile_size[w,h]=[16,16], confirm=False` | `TileSetResult { node_path, tileset_path, tile_size, created }` |
| `godot_tilemap_add_tileset_atlas_source` | `texture_path, region_size[w,h], node_path="", tileset_path="", source_id?` | `TileSetSourceResult { node_path, tileset_path, source_id, texture_path, region_size }` |
| `godot_tilemap_create_tile` | `source_id, atlas_coords[x,y], node_path="", tileset_path="", size[w,h]=[1,1]` | `TileCreateResult { node_path, tileset_path, source_id, atlas_coords, size }` |

Typical chain: `godot_tilemap_create_tileset` (assign to a node and/or save a `.tres`) →
`godot_tilemap_add_tileset_atlas_source` (slice an imported `Texture2D` at `res://texture_path` into a
tile grid, returns the `source_id`) → `godot_tilemap_create_tile` (mark an atlas cell placeable). Then
`godot_tilemap_set_cell` with that `source_id` + `atlas_coords` places a real tile.
`godot_tilemap_add_tileset_atlas_source` requires the texture to already exist in the project (it
`load`s `texture_path`); `godot_tilemap_create_tile` validates the region is inside the atlas grid and
not overlapping (`has_room_for_tile`). Overwriting an existing `.tres` with `create_tileset` requires
`confirm=True`.

#### Theme & UI (issue #46) — category: `theme_ui` (gated off by default)

Create a Theme for a Control and override theme colors, font sizes, and styleboxes on
Control nodes. Writes are `mutating` (UndoRedo-wrapped), `dry_run`;
`godot_theme_ui_get_node_overrides` is `read_only`. Overrides are local to the node and take
precedence over its assigned theme.

| Tool | Params | Returns |
|------|--------|---------|
| `godot_theme_ui_create` | `node_path, save_path?, confirm=False` | `ThemeResult { node_path, theme_path, created }` |
| `godot_theme_ui_set_color` | `node_path, name, color` | `ThemeColorResult { node_path, name }` |
| `godot_theme_ui_set_font_size` | `node_path, name, size` | `ThemeFontSizeResult { node_path, name, size }` |
| `godot_theme_ui_set_stylebox` | `node_path, name, stylebox_type="StyleBoxFlat", properties?` | `ThemeStyleboxResult { node_path, name, stylebox_type }` |
| `godot_theme_ui_get_node_overrides` | `node_path` | `NodeThemeOverrides { node_path, colors{name→rgba}, font_sizes{name→int}, styleboxes[{name, type, properties}] }` (`read_only`) |

`godot_theme_ui_create` refuses to overwrite an existing theme file unless `confirm=True`.
It makes a Theme and assigns it to the Control (saved to a `res://*.tres`
when `save_path` is given, else embedded with the scene). `godot_theme_ui_set_color` /
`godot_theme_ui_set_font_size` apply local overrides (`name` is the theme item, e.g.
"font_color", "font_size"); `color` accepts HTML strings or `[r,g,b,a]`.
`godot_theme_ui_set_stylebox` builds a `stylebox_type` (StyleBoxFlat/Texture/Empty/Line)
configured with `properties` (e.g. `bg_color`, `corner_radius_top_left`) and overrides
the named stylebox. Undo restores the prior override (or removes it).
`godot_theme_ui_get_node_overrides` is the inverse read — it returns the node's local color,
font-size, and stylebox overrides (each stylebox with its class + serialized
`properties`) for rollback. It covers theme items the control's type defines (the same
set the Inspector exposes — e.g. `font_color` on a Label, the `panel` stylebox on a Panel).

#### Shaders (issue #47) — category: `shader` (gated off by default)

Author shaders — create/read `.gdshader` files, assign a ShaderMaterial, set uniforms.
`godot_shader_read` is `read_only`; the others are `mutating` (UndoRedo-wrapped), `dry_run`.

| Tool | Params | Returns |
|------|--------|---------|
| `godot_shader_create` | `shader_path, code=<canvas_item default>` | `ShaderResult { shader_path, created }` |
| `godot_shader_read` | `shader_path` | `ShaderReadResult { shader_path, code }` (read_only) |
| `godot_shader_validate` | `shader_path` | `ShaderValidateResult { shader_path, ok, errors: [ParseError] }` (read_only) |
| `godot_shader_assign_material` | `node_path, shader_path` | `ShaderMaterialResult { node_path, shader_path, material_property, assigned, persisted, reason?, hint? }` |
| `godot_shader_set_param` | `node_path, name, value, param_type?` | `ShaderParamResult { node_path, name, value, set, persisted, reason?, hint? }` |
| `godot_shader_get_param` | `node_path, name` | `ShaderParamReadResult { node_path, name, value, exists }` (`read_only`) |

`godot_shader_validate` compile-checks the shader through a real headless engine compile
(#423): setting the code on a scratch `Shader` triggers the engine's compile, and the
`SHADER ERROR` / `Shader compilation failed` lines are structured into `errors`. This catches
what `get_parse_errors` (GDScript syntax only) and `read_shader` byte-equality cannot — an
invalid uniform type hint or `render_mode` parses fine and fails hard at runtime. No user
code runs (the throwaway runner touches only the shader resource).

`godot_shader_create` writes a `res://*.gdshader` file (undo restores the prior content or
removes it). `godot_shader_assign_material` wraps the shader in a ShaderMaterial and assigns it
to `material` (CanvasItem) or `material_override` (GeometryInstance3D), reporting which.
`godot_shader_set_param` sets a uniform on the node's ShaderMaterial; `param_type`
(float/int/bool/vector2/vector3/vector4/color) coerces `value`, or it is inferred
(number/bool as-is, `[x,y,z]` → vector, HTML string → color).
`godot_shader_get_param` reads a uniform back: `exists` is whether the material's shader
declares it, and `value` is the JSON-coerced current value, or `null` when the uniform has
never been set on this material (the shader's own default applies).

`set_param` validates the name against the shader's uniform list **before** any undo
action (#474): an undeclared name (or a material with no shader) is a `VALIDATION_ERROR`
naming the uniform and the declared ones, and nothing is set — the old read-back check
never fired because `ShaderMaterial` caches any name it is handed.

**Persistence truth (#458).** Both mutations always apply live, then report whether the change
survives a scene save. `persisted: false` comes with a stable `reason` token and a `hint`;
A `dry_run` preview applies nothing but asks the addon for the same verdict
(`cmd_node_persistence`), so it carries `persisted`/`reason`/`hint` too — for `set_param` the
probe follows the node's current material, like the real run. `set_param` reports
the landed `value` read back after the set; a uniform the shader does not declare is a
`VALIDATION_ERROR`.

| `reason` | Meaning |
|----------|---------|
| `instanced_child_not_editable` | The node (or an ancestor) is inside an instanced scene without Editable Children — Godot never packs it. |
| `node_not_owned` | The node (or an ancestor) has no owner in the edited scene (e.g. added by a `@tool` script). |
| `embedded_in_other_resource` | `set_param` only: the ShaderMaterial is a sub-resource of another scene (or of a resource file that is no longer loaded), which the editor does not re-save. |

A material in its own `.tres` file is saved by the editor alongside the scene, so edits to it
report `persisted: true` even when the node itself is an instanced child.

#### Visual shaders (issue #107) — category: `visual_shader` (gated off by default)

Create and edit VisualShader node graphs programmatically — the node-based counterpart
to the text-shader `shader` toolset (issue #47). All mutating tools support `dry_run`.

| Tool | Params | Returns | Class |
|------|--------|---------|-------|
| `godot_visual_shader_create` | `name, type="3d", path?` | `CreateVisualShaderResult { path, created }` | `mutating` |
| `godot_visual_shader_add_node` | `shader_path, node_type, node_id, position=[x,y]` | `AddShaderNodeResult { node_id, node_type, added }` | `mutating` |
| `godot_visual_shader_connect_nodes` | `shader_path, from_node, from_port, to_node, to_port` | `ConnectShaderNodesResult { connected }` | `mutating` |
| `godot_visual_shader_set_node_param` | `shader_path, node_id, property, value` | `SetShaderNodeParamResult { node_id, property, value, set }` | `mutating` |
| `godot_visual_shader_list_node_types` | — | `ListShaderNodeTypesResult { types[] }` | `read_only` |
| `godot_visual_shader_read` | `shader_path` | `VisualShaderGraph { shader_path, mode, nodes[{id, type, position, parameters, group}], connections[{from_node, from_port, to_node, to_port}], groups[{node_id, name, members[]}] }` | `read_only` |
| `godot_visual_shader_create_group` | `shader_path, name, node_id, position=[x,y]` | `CreateShaderGroupResult { node_id, name, created }` | `mutating` |
| `godot_visual_shader_rename_group` | `shader_path, node_id, name` | `RenameShaderGroupResult { node_id, name, renamed }` | `mutating` |
| `godot_visual_shader_remove_group` | `shader_path, node_id, confirm=False` | `RemoveShaderGroupResult { node_id, name, removed }` | **`destructive`** |
| `godot_visual_shader_add_group_node` | `shader_path, group_node_id, node_type, node_id, position=[x,y]` | `AddShaderGroupNodeResult { group_node_id, node_id, node_type, added }` | `mutating` |
| `godot_visual_shader_remove_group_node` | `shader_path, group_node_id, node_id, confirm=False` | `RemoveShaderGroupNodeResult { group_node_id, node_id, removed }` | **`destructive`** |

`godot_visual_shader_create` creates a `VisualShader` resource with `shader_type` set from
`type` (`"2d"` → canvas_item, `"3d"` → spatial, `"particles"` | `"sky"` | `"fog"`).
`godot_visual_shader_add_node` instantiates a `VisualShaderNode` subclass and assigns it a graph
`position`. `godot_visual_shader_connect_nodes` wires an output port to an input port by
integer ids. `godot_visual_shader_set_node_param` sets a property on the node (values coerced via
`type_coerce`). `godot_visual_shader_list_node_types` scans ClassDB for instantiable
`VisualShaderNode*` classes so agents know what's available. `godot_visual_shader_read` is the
inverse read — it serializes the whole graph (mode, every node with its class/position/
parameters, and the connections) for rollback before edits.

##### Node groups / subgraphs (Godot 4.8+, issue #601)

`godot_visual_shader_create_group` adds a `VisualShaderNodeGroup` (backed by a
`VisualShaderGroup` resource) to the shader at `node_id`, so the group is addressable by that
id in the parent graph. `godot_visual_shader_add_group_node` adds a node to the group's internal
graph — its `node_id` is local to the group (id 0 is available there, unlike the shader graph
where 0/1 are reserved). `godot_visual_shader_rename_group` renames it;
`godot_visual_shader_remove_group` removes the group node and its subgraph, and
`godot_visual_shader_remove_group_node` removes one member. Every mutation is UndoRedo-tracked
(removes restore the node and its connections), and both remove verbs are `destructive`, so
they require `confirm=True` (`dry_run=True` previews without changing anything).

Groups are gated on `ClassDB.class_exists("VisualShaderGroup")`. On Godot 4.4–4.7 every group
verb returns a structured `UNSUPPORTED` error (`required=godot_version`) rather than failing
opaquely; `godot_visual_shader_read` reports `groups: []`. On 4.8+, `read` lists each group's
`{node_id, name, members}` and each member carries its owning group's `group` node id.

#### Project scaffold (issue #112) — category: `project_scaffold` (gated off by default)

Generate a project skeleton (directories, settings, autoloads, root scene) for common
game types so agents start from a known structure.  This is not a template system — it
creates empty nodes and configuration values that the agent builds on with existing tools.

| Tool | Params | Returns | Class |
|------|--------|---------|-------|
| `godot_project_scaffold` | `type, project_name?, main_scene?, confirm=False, dry_run=False` | `ScaffoldProjectResult { created, paths_created[], autoloads_registered[] }` | **`destructive`** |

`type` is one of `2d_platformer`, `3d_fps`, `top_down_rpg`, `visual_novel`.
Requires `confirm=True` because it mutates the project filesystem broadly.
Action (when not dry-run):

1. Creates directories: `res://scenes/`, `res://scripts/`, `res://assets/`, `res://shaders/`
2. Sets project defaults: application name, viewport size, rendering method, gravity
3. Registers autoloads: `GameState` (empty Node script)
4. Creates a root scene (`Node2D` for 2D types, `Node3D` for 3D) saved as `res://scenes/{main_scene}.tscn`
5. Sets `application/run/main_scene` and persists to `project.godot`

All changes are persisted via `ProjectSettings.save()`. The tool is `destructive`
because there is no clean UndoRedo path for broad project mutations.

The scaffold is **all-or-nothing** (#700): `main_scene` must be a valid identifier,
and any failure after work has begun restores the project-settings snapshot, removes
files/directories this run created, and returns `INTERNAL_ERROR` with a hint naming
the failed step and whether rollback completed. Pre-existing files and directories are
left untouched.

#### Composite / macro (issue #154) — category: `composite` (gated off by default)

Macro tools that collapse a multi-step scene edit into **one** bridge round-trip the
addon runs as a **single `UndoRedo` action** — fewer LLM turns, less latency, one atomic
undo. Opt-in; the individual `scene_edit` tools still work unchanged. All `mutating`, all
support `dry_run`; `save=True` also saves the scene (a file write after the undo action).

| Tool | Params | Returns | Class |
|------|--------|---------|-------|
| `godot_composite_compose_node` | `parent_path, node_type, node_name, properties?, script_path?, children?, save=False, dry_run=False` | `ComposeNodeResult { node_path, created, children[], script_attached, properties_set[], saved, unsaved_scripts[], unsaved_resources[], hint? }` | `mutating` |
| `godot_composite_batch_create_nodes` | `parent_path, node_type, names[], properties?, save=False, dry_run=False` | `BatchCreateNodesResult { created[], count, saved, undoable, hint? }` (+ `unsaved_scripts[]`, `unsaved_resources[]`) | `mutating` |
| `godot_composite_apply_node_edits` | `edits[] ({node_path, properties}), save=False, dry_run=False` | `ApplyNodeEditsResult { edited[], skipped[], count, saved, undoable, hint?, persistence[] }` (+ `unsaved_scripts[]`, `unsaved_resources[]`) | `mutating` |
| `godot_composite_run_commands` | `commands[] ({command, params}), stop_on_error=True, confirm=False, dry_run=False` | `RunCommandsResult { results[] ({command, ok, result?, error?, hint?}), ok_all, count, planned[], plan[] ({command, tool, toolset, safety_class}), dry_run, aborted_at?, skipped_count?, hint? }` | `mutating` |

Every result model also carries `dry_run` (true on a preview), as for all `dry_run`-aware tools.

- `godot_composite_compose_node` replaces create_node + set_node_property(s) + attach_script + child
  creation; `children` is a list of `{node_type, node_name, properties?}` parented under
  the new node. The node, its config, and its children commit as one action.
- With `save=True`, a refused/failed save returns an error naming the scene and
  stating that the edit was already applied and remains unsaved; a successful
  save reports any remaining `unsaved_scripts`/`unsaved_resources` (#1060/#1062).
- `godot_composite_batch_create_nodes` creates many same-typed nodes (each with the same `properties`).
- `godot_composite_apply_node_edits` sets many properties across many existing nodes; a node missing a
  property is reported under `skipped` (the rest still apply).
- `godot_composite_run_commands` (issue #167) is a **generic** batch envelope: it runs an arbitrary
  sequence of bridge commands in **one** round-trip (the addon executes them in a single
  `_process` frame), the main throughput lever for scripted harnesses since the editor
  drains commands serially. `command` may be the bare tool name (`godot_scene_edit_set_node_property`) or
  the addon form (`cmd_set_node_property`). Each sub-mutation still wraps its own
  `UndoRedo` action; order is preserved. `ok_all` is true only if every sub-command
  succeeded — the batch envelope itself is a success (it ran); inspect `results[].ok`.
  `stop_on_error=True` (default) halts at the first failure; `False` runs them all.
  #461: a halt is **never silent** — the result then carries `aborted_at` (index of
  the failing sub-command), `skipped_count`, and a `hint` naming the consequence
  ("the scene may be unsaved"); `stop_on_error=False` leaves all three unset.
- **Per-entry safety (#634).** The batch is not a safety bypass: each entry is
  resolved back to the tool that backs it and inherits that tool's policy. A
  sub-command whose toolset is disabled is refused (enable it first — the hint uses
  the same wording as the toolset middleware); a **destructive** sub-command
  (`delete_node`, `delete_resource_file`, `remove_audio_bus*`, …) requires
  `confirm=True` on the batch; each entry's params go through the server path
  preflight (so a `res://../` traversal is refused); an unknown `cmd_*` that backs
  no registered tool is refused. A batch containing a destructive entry is presented
  to the approval gate as `destructive` (the webhook/guard sees the real risk, not
  the outer `mutating` class). `plan` names the resolved `tool`/`toolset`/
  `safety_class` for every entry and is populated on `dry_run` too.
- These are game-agnostic, generic Godot operations — no game vocabulary (see the
  game-agnostic scope rule in `AGENTS.md`).

#### Runtime (issue #13) — `runtime` (category: `runtime`, gated off by default)

| Tool | Params | Returns |
|------|--------|---------|
| `godot_runtime_run_and_capture` | `scene?: str`, `timeout_seconds: int = 10` | `RunCaptureResult { ran, exit_code?, timed_out, duration_seconds, errors[], warnings[], output[], command }` |

Runs the project headless (optionally a specific `scene`), waits up to the timeout,
and returns a structured summary. `errors`/`warnings` are `LogEntry { type, message,
source?, line? }` parsed from stdout/stderr. Project directory is resolved from
`GODOT_MCP_PROJECT_DIR` else the connected editor's project; the Godot binary from
`GODOT_MCP_GODOT_BIN` else `PATH`/known locations (missing binary → structured error).
Enable with `enable_toolset("runtime")`. Launches a Godot process directly (see the
runtime-execution note in [`architecture.md`](architecture.md)).

##### Runtime session bridge (issue #66) — same `runtime` toolset

Control an editor **play session** and inspect the running game live. Unlike
`godot_runtime_run_and_capture` (a detached headless subprocess), these play *from the editor* so the
game connects to the editor debugger, which the addon's `MCPDebugger`
(`EditorDebuggerPlugin`) captures. Live inspection requires the game to include the
**godot-mcp runtime probe** autoload (`addons/godot_mcp/mcp_runtime_probe.gd`), which
answers `godot_mcp:` debugger queries. Play control is `runtime`; reads are `read_only`.

| Tool | Params | Returns |
|------|--------|---------|
| `godot_runtime_play_scene` | `scene_path?` | `PlayResult { playing, scene, saved_scenes[], saved_scenes_known?, unconfirmed_saved_scenes[], unsaved_scenes[], hint }` |
| `godot_runtime_stop_scene` | — | `PlayResult { playing }` |
| `godot_runtime_is_playing` | — | `PlayResult { playing, scene, paused }` |
| `godot_runtime_get_game_scene_tree` | — | `GameSceneTreeResult { playing, connected, tree?, hint }` (read_only) |
| `godot_runtime_capture_game_screenshot` | `timeout_ms?` | image content (PNG) (read_only) |
| `godot_runtime_get_game_output` | `since_seq=0` | `GameOutputResult { playing, connected, entries[] ({seq, kind, text, time_ms}), next_seq, total, dropped, ready, reason? }` (read_only) |

`godot_runtime_play_scene` runs `scene_path` (a `res://*.tscn`) or the main scene when omitted.
It validates the target before launch (unset main scene → `PRECONDITION_FAILED`, missing file →
`RESOURCE_NOT_FOUND`, corrupt/unloadable scene → `VALIDATION_ERROR`, naming the scene) and errors
if the editor did not enter a play session (#1061).
When Godot exposes `EditorInterface.get_unsaved_scenes()` (4.7+), it snapshots dirty scenes before
launch and reports confirmed disk writes in `saved_scenes` (only when the dirty flag cleared and
the file changed or appeared on disk), cleared-without-disk-change paths in
`unconfirmed_saved_scenes`, remaining dirty tabs in `unsaved_scenes`, and `saved_scenes_known=true`
(#1088). On versions without `get_unsaved_scenes()` (4.4–4.6), `saved_scenes_known` is `false` and
`hint` states that autosaved scenes are unknown.
`godot_runtime_get_game_scene_tree` returns the *running* game's live tree (`GameNode { name, type,
path, children }`) from the probe; with no play session it is a `PRECONDITION_FAILED`
(`required=play_session`), and when playing without the probe it returns
`connected=false` with a `hint` to add the autoload. Replies are cached addon-side
(poll-and-cache) so the synchronous bridge stays simple. This is the foundation for
input simulation (#36) and the rest of runtime inspection (#35).

`godot_runtime_capture_game_screenshot` (issue #446) returns the *running game's* rendered
viewport as an image block — the pixels the player sees, which the editor-viewport capture
(#33) cannot show (the game is a separate child process). The probe grabs
`get_viewport().get_texture().get_image()` one rendered frame after the request and replies
`godot_mcp:game_frame` (base64 PNG); the addon caches it per `request_id` (one grab per
invocation, mirroring `find_ui_elements`), and the tool polls until ready/`timeout_ms`
(default 2000). Requires a play session + probe (`PRECONDITION_FAILED` otherwise). Not
headless-testable (`--headless` does not render; same caveat as #33). Note payload size:
a 1920×1080 frame is ~1–4 MB base64 over the debugger channel. A frame captured while the
game is paused at a debugger break shows the frozen viewport. Same non-stalling readiness
envelope as the editor capture (#416/#456): a stalled grab reports
`reason: "editor_not_drawing"` on every poll and the tool relays it in the expiry error.

`godot_runtime_get_game_output` (issue #534) reads the *running game's* console stream —
`print()` lines, `push_error()`/script errors, and `push_warning()` — captured by a custom
`Logger` (`OS.add_logger`) the probe registers at startup into a **bounded ring** (500
entries; eviction is counted in `dropped`, never silent). Entries carry a monotonic `seq`
cursor; pass the previous call's `next_seq` as `since_seq` for incremental pulls. Unlike
input injection, there is **no break-state gate** — the ring stays readable while the game
is frozen at a debugger break, which is exactly when crash traces matter. `kind` is
`stdout` / `error` / `warning`; script errors carry the engine's rationale text.
**Compatibility (#648/#738):** the `Logger`/`OS.add_logger` API is Godot **4.5+**. The
probe compiles the logger subclass from an embedded source string only when
`OS.has_method("add_logger")`, so the addon still parses and every non-output feature
works on the 4.4 floor — but `get_game_output` returns an **empty ring** on 4.4 (output
capture needs 4.5+).

#### Input simulation (issue #36) — category: `input` (gated off by default)

Drive a *running* game — synthesize input on the #66 rails. Requires a play session +
the runtime probe; the probe calls `Input.parse_input_event` / `Input.action_press`.
Injection is `runtime`; stats are `read_only`. (Recording live input for replay is the
follow-up #68.)

| Tool | Params | Returns |
|------|--------|---------|
| `godot_input_simulate_key` | `key, pressed=True, shift/ctrl/alt/meta=False` | `SimInputResult { sent, kind, count }` |
| `godot_input_simulate_mouse` | `x, y, button="", pressed=True, relative_x/relative_y=0, double_click=False` | `SimInputResult` |
| `godot_input_simulate_action` | `action, pressed=True, strength=1.0` | `SimInputResult` |
| `godot_input_play_sequence` | `events[], delay_ms=0` | `SimInputResult { count = len(events) }` |
| `godot_input_get_stats` | — | `InputStatsResult { playing, connected, injected }` (read_only) |
| `godot_input_record` | `include_motion=False` | `RecordResult { recording }` |
| `godot_input_stop_recording` | `timeout_ms=2000` | `RecordingResult { ready, connected, events[] }` (runtime) |

`key` is a Godot key name ("A", "Space", "Enter"). `godot_input_simulate_mouse` sends motion when
`button` is empty, else a button event (left/right/middle/wheel_up/wheel_down).
`double_click=True` sets `InputEventMouseButton.double_click` on the button event — the flag a
`Tree`'s `item_activated` and Control double-click checks read; `Input.parse_input_event`
never derives it from two quick presses. The flag applies to press and release alike (so
recorded events round-trip), though handlers normally read it on the press. Recorded
mouse-button events carry `double_click`, so a recorded double-click replays as one.
`godot_input_simulate_action` presses/releases an Input Map action (an action not in the *running
game's* InputMap is dropped by the probe). `godot_input_play_sequence` replays `events` (each
`{type: key|mouse|action, …}`) `delay_ms` apart; every event's shape is validated up
front (bad `type`/missing field/unknown button → `VALIDATION_ERROR`), so `count` =
events sent. All injection requires a live probe (else `PRECONDITION_FAILED`,
`required=play_session` / `runtime_probe`) **and a game that is not paused at a
debugger break** (#443: injection into a frozen game is refused with
`PRECONDITION_FAILED`, `required=game_not_breaked`, hint naming
`continue_execution`/unpause) — the probe would otherwise ack input it can never
process. `get_input_stats.injected` is the count of
synthesized events the game has acknowledged — use it to confirm delivery.
`godot_input_record` (issue #68) captures the input the game receives — key + mouse button, plus
mouse motion when `include_motion` — via the probe's `_input` hook; `godot_input_stop_recording`
returns the buffered `events` in the same `godot_input_play_sequence` format, so a recording
 replays directly (regression). Since `parse_input_event` also fires `_input`, synthesized
 input is recorded too.

#### Input Map (issue #81) — category: `input_map` (gated off by default, Godot 4.4+)

Edit the project's Input Map (ProjectSettings `input/` entries) — persists via
`ProjectSettings.save()` (4.4+ reliable; the reason for the toolset's version gate).
Every mutation is UndoRedo-tracked on the editor's history (`reversible_by: "undo"`)
and mirrors the change into the running `InputMap`. An action with no events is
settings-only, so it is removed from the runtime `InputMap` (adding the first event
registers it again). A failed save returns `INTERNAL_ERROR` and the edit stays live
for the session; `dry_run` previews without saving. `remove_input_action` and
`clear_input_action_events` are `destructive` (require `confirm=True`).

| Tool | Params | Returns |
|------|--------|---------|
| `godot_input_map_add_action` | `name, deadzone=0.5, dry_run=False` | `AddInputActionResult { name, added, deadzone, dry_run }` |
| `godot_input_map_remove_action` | `name, confirm=False, dry_run=False` | `RemoveInputActionResult { name, removed, dry_run }` (destructive) |
| `godot_input_map_add_event` | `action, event_type, keycode="", physical_keycode="", shift/ctrl/alt/meta=False, button="", device=0, joy_button_index=-1, axis=-1, axis_value=0.0, dry_run=False` | `AddInputEventResult { action, event_index, added, dry_run }` |
| `godot_input_map_clear_action_events` | `action, confirm=False, dry_run=False` | `ClearInputActionEventsResult { action, cleared, dry_run }` (destructive) |
| `godot_input_map_get_action_events` | `action` | `InputActionEvents { action, deadzone, events[] }` (read_only) |

`event_type` is `key | mouse | joypad_button | joypad_motion`. Each event is validated up front
(`keycode`/`physical_keycode` take Godot key names like `"A"`/`"Space"`; modifiers are
booleans). `godot_input_map_get_action_events` returns events in exactly the shape
`add_input_event` accepts — snapshot before editing so the change can be rebuilt; the
injected-key probe matches physical-keycode bindings (#570). An unknown action is
`RESOURCE_NOT_FOUND`; the action-not-in-running-InputMap note on
`godot_input_simulate_action` still applies (this toolset edits the *project* map).

#### Export (issue #50) — category: `export` (gated off by default)

Drive Godot's export pipeline. List/info are `read_only` (read `export_presets.cfg` via
the addon's `ConfigFile`); `godot_export_project` is `runtime` (runs a Godot process, like the
runtime loop — see the note in [`architecture.md`](architecture.md)). Because it writes an
arbitrary output file it carries the `writes_disk` flag and is **approval-gated** (issue #638),
and its `output_path` is confined to the project dir unless `confirm=True` (issue #637).

| Tool | Params | Returns |
|------|--------|---------|
| `godot_export_list_presets` | — | `ExportPresetsResult { presets[], has_config }` |
| `godot_export_get_info` | — | `ExportInfoResult { has_config, preset_count, preset_names, config_path }` |
| `godot_export_project` | `preset, output_path, debug=False, confirm=False, timeout_seconds=300` | `ExportResult { exported, preset, output_path, exit_code, timed_out, duration_seconds, errors[], warnings[], output[], command }` |

`godot_export_list_presets` returns each preset's `{index, name, platform, runnable,
export_path}`. `godot_export_project` validates the preset name, then runs `godot --headless
--path <project> --export-release|--export-debug "<preset>" <output_path>` (relative
`output_path` resolves against the project dir) and summarizes the run — `exported` is
true when the process exits 0. **Requires export templates installed** for the target
platform (missing templates surface as errors in the result). Use a generous
`timeout_seconds`.

#### Static analysis (issue #49, #111) — category: `analysis` (gated off by default)

Project-wide static analysis, computed Python-side from the project's files (no addon
commands). All `read_only`. The project dir is resolved like the runtime loop
(`GODOT_MCP_PROJECT_DIR` else the connected editor's project; `PRECONDITION_FAILED`,
`required=project_dir` if unreachable).

| Tool | Params | Returns |
|------|--------|---------|
| `godot_analysis_find_unused_resources` | — | `UnusedResourcesResult { unused[], scanned, referenced }` |
| `godot_analysis_analyze_signal_flow` | `scene=""` | `SignalFlowResult { connections[], count }` |
| `godot_analysis_detect_circular_dependencies` | — | `CircularDependenciesResult { cycles[], count }` |
| `godot_analysis_project_stats` | — | `ProjectStatsResult { scenes, scripts, resources, total_nodes, connections, by_extension, busiest_scenes[] }` |
| `godot_analysis_project_structure` | — | `ProjectStructureResult { scenes[], scripts[], resources[], entry_points[] }` |
| `godot_analysis_analyze_dependencies` | `resource_path` | `AnalyzeDependenciesResult { path, type, references[], referencers[] }` |
| `godot_analysis_find_orphaned_resources` | `scan_dir="res://"`, `resource_types` | `FindOrphanedResult { orphaned[]{path, type, estimated_size}, scanned }` |
| `godot_analysis_validate_scene_integrity` | `scene_path` | `ValidateSceneIntegrityResult { valid, errors[]{severity, message, node_path, property}, warnings[] }` |
| `godot_analysis_cross_scene_find_refs` | `target_path` | `CrossSceneRefsResult { scenes[], resources[], scripts[] }` |
| `godot_analysis_validate_project` | `include_warnings=False, paths=[]` | `ValidateProjectResult { valid, findings[]{validator, severity, path, message, next_call?}, validators[], scoped_to[], project_dir }` |

`godot_analysis_find_unused_resources` flags resource files not referenced by any project file (excluding
entry points — the main scene, autoloads, plugin scripts). `godot_analysis_analyze_signal_flow` parses
`[connection ...]` from scene files (each `{scene, signal, from, to, method}`).
`godot_analysis_detect_circular_dependencies` finds cycles in the `preload`/`load`/`extends` graph among
`.gd` files. `godot_analysis_project_stats` reports counts, total nodes, connections, a per-extension
breakdown, and the busiest scenes. `godot_analysis_project_structure` returns the raw inventory — the
actual scene/script/resource `res://` paths (sorted, non-overlapping) plus `entry_points`
— for an agent to learn what exists before planning edits.

`godot_analysis_validate_project` runs the project's own rules (`res://.mcp/validators/*.gd`),
plus built-in checks for missing autoload targets, broken scene/resource
dependencies and scripts that fail to load, in a headless Godot process. The
same runner is available in CI, so findings match. `valid` is the *project*
verdict (an `error` finding sets it false) while the tool call's `ok` stays true
— the findings remain inspectable. `paths` scopes the run to `res://` files or
folders (empty = whole project): built-ins scan only in scope, custom validators
receive `paths` in their context, and all findings outside the scope are dropped
(including a finding with no `path`). `scoped_to` echoes the normalized scopes.
See `examples/validators/` for the interface.

Issue #111 adds **dependency-aware** analysis: `godot_analysis_analyze_dependencies` extracts `res://` and
`uid://` references from a resource file (recursing into sub-dependencies). `godot_analysis_find_orphaned_resources`
surfaces resource files with no referencers, optionally filtered by Godot type and scoped to a
directory. `godot_analysis_validate_scene_integrity` checks a scene for broken `ext_resource` paths, missing
scripts, and signal connections pointing to non-existent nodes. `godot_analysis_cross_scene_find_refs` scans
all project files to find who references a given resource. Results remain **heuristic** text
analysis — dynamically-built paths aren't tracked, so treat them as a strong hint.

#### Batch / refactor (issue #48) — category: `batch` (gated off by default)

Operate over many nodes/scenes. Finds/deps are `read_only`; writes are `mutating`,
`dry_run`.

| Tool | Params | Returns |
|------|--------|---------|
| `godot_batch_find_nodes_by_type` | `node_type, parent_path=".", recursive=True, offset=0, limit=200` | `FindNodesResult { type, nodes[], count, total, returned, truncated, next_offset? }` |
| `godot_batch_set_property` | `property, value, node_paths?, node_type?, dry_run=False` | `BatchSetResult { property, applied[], skipped[], count, dry_run, undoable, hint?, persistence[] }` |
| `godot_batch_cross_scene_set_property` | `scenes[], node_type, property, value, confirm=False, dry_run=False` | `CrossSceneResult { results[], total_modified, scenes, dry_run }` |
| `godot_batch_get_dependencies` | `path` | `DependenciesResult { path, dependencies[], count }` |

`godot_batch_find_nodes_by_type` matches by class (incl. derived) under `parent_path` in the open
scene. `godot_batch_set_property` sets one property on many nodes in the open scene in a single
undoable action — target by explicit `node_paths` or by `node_type`; nodes lacking the
property are reported in `skipped`. #461: batches of **more than 20** applicable nodes bypass
`EditorUndoRedoManager` (perf guard) and are applied directly — the result then reports
`undoable: false` plus a `hint` stating undo will not revert the batch; everything ≤20
reports `undoable: true`. The shared 20-node threshold (`MCP_UNDO_THRESHOLD` in the
addon) is owned by one const + one decision site (`command_router.gd`:
`_undoable_for_count` / `_undo_threshold_hint`), consumed by all three batch-apply
tools — `godot_batch_set_property`, `godot_composite_batch_create_nodes`, and
`godot_composite_apply_node_edits` all carry the identical `undoable` + `hint`
honesty shape (issue #523), so a consumer reads one contract.
`godot_batch_cross_scene_set_property` edits scene **files** on
disk: it loads each (`GEN_EDIT_STATE_MAIN`), sets the property on every `node_type` node,
re-packs and saves, and re-scans — a scene **open in any tab** (active or background) is
refused with a hint (its in-memory copy would overwrite the on-disk change; edit the open
scene directly instead), only nodes **owned** by the scene are changed (an instanced
sub-scene's internals are dropped on save, so they aren't counted), and the **cached**
resource is re-packed and saved so the resource cache reflects the change. Each scene's
`{modified, error}` is reported so skips are explicit (this path is not UndoRedo-wrapped —
closed files). It is **`destructive`** (issue #638): it rewrites scene files with no undo,
so it requires `confirm=True`. `godot_batch_get_dependencies` lists what a `res://` resource/scene depends on (each
`{raw, path, type}` parsed from `ResourceLoader.get_dependencies`). `dry_run` on the writes
returns the plan/counts without changing anything.

#### Debugger (issue #110, Tier 1 + Tier 2) — category: `debugger` (gated off by default)

Control breakpoints, step execution, and inspect the paused call stack in a running editor play session. Requires an active play session; `godot_debugger_force_break` additionally needs the godot-mcp runtime probe autoload. All are `runtime`.

**Tier 1 — breakpoint control:**

| Tool | Params | Returns |
|------|--------|---------|
| `godot_debugger_set_breakpoint` | `path (res:// script), line` | `BreakpointResult { breakpoint_set, path, line }` |
| `godot_debugger_remove_breakpoint` | `path, line` | `BreakpointResult { breakpoint_removed, path, line }` |
| `godot_debugger_clear_breakpoints` | — | `ClearBreakpointsResult { breakpoints_cleared }` |
| `godot_debugger_force_break` | — | `ForceBreakResult { force_break_sent, breaked }` |

`godot_debugger_set_breakpoint` uses `EditorDebuggerSession.set_breakpoint(path, line, true)`; `godot_debugger_remove_breakpoint` uses `set_breakpoint(path, line, false)`. `godot_debugger_clear_breakpoints` clears on the game side via the probe (when connected) and removes any individually tracked breakpoints on the editor side. `godot_debugger_force_break` sets `force_break_pending = true` in the probe; the probe services the flag itself from its own `_process` (calling the `breakpoint` keyword there), so games need no cooperation. The tool then polls a read-only `cmd_get_debug_break_state` for up to ~2s and reports `breaked` — whether the game actually entered the break loop (#411). `force_break_sent=true` with `breaked=false` means the break did NOT land: verify the probe autoload or restart the play session before trusting stack tools. `godot_runtime_is_playing` exposes `paused` so a game frozen at a break is distinguishable from running logic (#411). `MCPRuntimeProbe.check_force_break()` remains public for games that want the break at a chosen point in their own loop instead. Note the ordering: as an autoload the probe's `_process` usually runs before game code in the same frame, so a cooperative game check will typically find the flag already cleared and the break will land in the probe instead — treat chosen-point timing as best-effort.

**Tier 2 — step control & stack inspection (issue #110 follow-up):**

| Tool | Params | Returns |
|------|--------|---------|
| `godot_debugger_step_into` | — | `StepResult { stepped }` |
| `godot_debugger_step_over` | — | `StepResult { stepped }` |
| `godot_debugger_step_out` | — | `StepResult { stepped }` |
| `godot_debugger_continue_execution` | — | `ContinueResult { running }` |
| `godot_debugger_get_stack_frames` | — | **`UNSUPPORTED`** on Godot 4.7 (#677) |
| `godot_debugger_evaluate_expression` | `expression, timeout_ms=2000` | `EvaluationResult { expression, value, evaluated, error }` |
| `godot_debugger_get_frame_variables` | — | **`UNSUPPORTED`** on Godot 4.7 (#677) |

Step tools send `step`/`next`/`out`/ `continue` via `EditorDebuggerSession.send_message` and require the game to be paused (`session.is_breaked()`). **`godot_debugger_get_stack_frames` and `godot_debugger_get_frame_variables` are `UNSUPPORTED` on Godot 4.7** (#677): the paused-frame call stack / variable set is delivered by the editor's internal `ScriptEditorDebugger` over the debugger protocol, which is **not** routed to editor debugger plugins — a plugin never receives `stack_dump`/`stack_frame_vars`. They return a structured `UNSUPPORTED` error rather than a silent empty result. `godot_debugger_evaluate_expression` runs in the **running game** via the runtime probe's `Expression` path (#677) — it evaluates in the game's global scope (base instance = the scene root) and is **not** frame-scoped; `error` is set (with `value` null) on a parse/execute failure, never a silent null. It runs arbitrary code in the game process, so it carries the `executes_code` flag and is **approval-gated** (issue #638).

#### Profiling (issue #38) — category: `profiling` (gated off by default)

Read Godot's `Performance` monitors. Both `read_only`.

| Tool | Params | Returns |
|------|--------|---------|
| `godot_profiling_get_editor_performance` | — | `EditorPerformanceResult { monitors }` |
| `godot_profiling_get_performance_monitors` | `timeout_ms=2000` | `GamePerformanceResult { playing, connected, ready, monitors, hint }` |

`monitors` is a name→value map of a curated set: `fps`, `process_time`,
`physics_process_time`, `memory_static`/`_max`, `object_count`, `node_count`,
`resource_count`, `orphan_node_count`, `objects_drawn`, `primitives_drawn`, `draw_calls`,
`video_mem_used`, `texture_mem_used`, `buffer_mem_used`, `physics_2d_active`,
`physics_3d_active`. `godot_profiling_get_editor_performance` reads the editor process directly;
`godot_profiling_get_performance_monitors` reads the *running* game via the #66 runtime probe (a
`PRECONDITION_FAILED` with no play session, `connected=false` + hint without the probe). It
polls the probe up to `timeout_ms`; `ready` is true once a snapshot arrived (false on
timeout, with `monitors` empty). Render/memory metrics may read 0 under `--headless`.

#### Testing / QA (issue #37) — category: `testing` (gated off by default)

Automated play-testing, built entirely on the existing runtime/input/screenshot tools
(no new addon commands). Scenario/stress control the run (`runtime`); assertions and the
screenshot diff are `read_only`.

| Tool | Params | Returns |
|------|--------|---------|
| `godot_testing_run_tests` | `test_dir="res://test", test_file="", test_path="", timeout_seconds=120.0` | `RunTestsResult { ran, framework, framework_absent, passed, failed, total, failures[{test, file, line, message}], timed_out, exit_code, raw_summary }` |
| `godot_testing_assert_node_state` | `node_path, property, expected, op="==", timeout_ms=1500` | `AssertionResult { …, actual, passed, error }` |
| `godot_testing_run_test_scenario` | `scene="", events[], assertions[], setup_ms=800, settle_ms=300, stop_after=True` | `ScenarioResult { passed, played, launched, scene_loaded?, load_state, scene, connected, saved_scenes[], saved_scenes_known?, unconfirmed_saved_scenes[], unsaved_scenes[], assertions[], error, hint }` |
| `godot_testing_run_stress_test` | `iterations=100, actions[], seed=0, delay_ms=8` | `StressTestResult { survived, iterations, playing_after, seed }` |
| `godot_testing_compare_screenshots` | `image_a, image_b (base64 PNG), tolerance=0.0` | `ScreenshotDiffResult { same_size, diff_pixels, diff_ratio, mean_abs_diff, match }` |

`godot_testing_run_tests` runs the project's GDScript test suite ([GUT](https://github.com/bitwes/Gut)) headlessly (`godot --headless -s res://addons/gut/gut_cmdln.gd -gdir=<test_dir> -gexit`) and returns structured pass/fail. Set `test_file` to a `res://*.gd` path to run exactly that script (`-gtest=<file>`), or set `test_path` to a `res://` file *or* folder and let the tool pick `-gtest`/`-gdir`. A missing target returns `RESOURCE_NOT_FOUND`, and combining `test_path` with an explicit `test_file`/non-default `test_dir` returns `VALIDATION_ERROR` — the same out-of-process pattern as `godot_scripts_get_parse_errors`. It is a **neutral capability** (execute + report); it encodes no test-first/TDD workflow — the agent composes it. When GUT is not installed (no `res://addons/gut/`), it returns `framework_absent=true` (a normal outcome, not an error) without launching Godot, so the caller can fall back. `runtime` safety class (it executes project code). Counts/overall are reliable; the `failures[]` detail (test name/file/line) is scraped best-effort and may vary by GUT version. The parser handles GUT 9.3–9.7+ output (including 9.7's omission of the "Failing Tests" line on all-pass runs).

`godot_testing_assert_node_state` reads a live property (one sample via the runtime probe) and compares
with `op` (==, !=, <, <=, >, >=, contains, approx). `godot_testing_run_test_scenario` plays a scene,
runs an input sequence, then evaluates `{node_path, property, expected, op}` assertions
and stops the run. `played` is true only when the runtime probe confirms the scene loaded
(`load_state="loaded"`); without the probe the game may be `launched=true` while
`played=false`, `scene_loaded=null`, `load_state="unconfirmed"`; an unloadable/missing/unset
scene (or one whose process stops before the probe connects) returns an error naming the scene (#1061).
Launch-save fields from `play_scene` (`saved_scenes`, `saved_scenes_known`,
`unconfirmed_saved_scenes`, `unsaved_scenes`, and `hint`) are forwarded on the result (#1088).
`godot_testing_run_stress_test` fuzzes the running game with seeded random input
(keys / input-map actions / "click") and reports whether it survived (still playing).
`godot_testing_compare_screenshots` does a per-pixel diff (via `pypng`) of two base64 PNGs — e.g. from
`godot_editor_capture_screenshot` or saved baselines — with a per-channel `tolerance`.

#### Runtime inspection (issue #35) — `runtime` toolset (reads are `read_only`)

Inspect a *running* game on the #66 rails (the third piece, `godot_runtime_get_game_scene_tree`, shipped
with #66). Requires a play session + the runtime probe. `godot_runtime_monitor_property` is
**`runtime`** (not `read_only`) — starting a sampling monitor is a side effect on the
play session (issue #638).

| Tool | Params | Returns |
|------|--------|---------|
| `godot_runtime_monitor_property` | `node_path, property, samples=30, on_change_only=True, epsilon=0.0001` | `MonitorResult { monitoring, node_path, property, samples, on_change_only, epsilon }` |
| `godot_runtime_get_property_samples` | — | `PropertySamplesResult { ready, connected, node_path, property, samples[], error, requested?, dropped_duplicates?, sampling_usec?, on_change_only? }` |
| `godot_runtime_read_property` | `node_path, property, timeout_ms=2000` | `ReadPropertyResult { ready, node_path, property, value, error }` |
| `godot_runtime_find_ui_elements` | `name_contains="", class_filter="", visible_only=False, timeout_ms=2000` | `UiElementsResult { ready, elements[] }` |
| `godot_runtime_get_velocity_at_point` | `node_path, point, local=False, timeout_ms=2000` | `VelocityAtPointResult { ready, node_path, node_class, dimension, local, point, velocity, error }` |
| `godot_runtime_physics_space_query` | `method, query={}, dimension="2d", node_path="", exclude=[], shape_type="", shape_properties={}, max_results=32, timeout_ms=2000` | `PhysicsSpaceQueryResult { ready, method, dimension, hit, count, results[], safe_fraction?, unsafe_fraction?, error }` |

`godot_runtime_monitor_property` captures `samples` readings of a live node's property (one per frame —
`node_path` is an absolute path from `godot_runtime_get_game_scene_tree`); collect the `[{frame, value}]`
series with `godot_runtime_get_property_samples` (which reports a validation `error` for a bad
node/property). **Push-on-change (#536):** with `on_change_only=True` (default) the probe queues a
sample only when the value changed since the last queued one — exact match for non-floats,
`epsilon`-tolerant for floats (recursively inside Vector2/3, Color, and array shapes). A static
property then yields one sample instead of N duplicates; the capture still ends after `samples`
frames, so the series may legitimately hold fewer entries (`requested` reports the frame count,
`dropped_duplicates` the collapsed readings, `sampling_usec` the cumulative probe-side sampling
time so the profiling surface can measure the win). `on_change_only=False` restores legacy
every-frame sampling (a full `samples`-long series, byte-identical to pre-#536 behavior).
`godot_runtime_find_ui_elements` returns matching Control nodes — each
`UiElement { path, name, node_class, visible, rect{x,y,w,h}, text }` —
and polls the probe up to `timeout_ms` for a fresh result. Each invocation carries an
internal `request_id` (constant across its poll), so the addon dispatches exactly one
full-Control scan per call and never returns a prior identical-filter request's stale
result. The `rect` pairs with `godot_input_simulate_mouse` to click located UI.
`godot_runtime_read_property` reads a live property **once** and returns its current
JSON-coerced value — the dedicated #571 one-shot path that never touches the
`monitor_property` capture slot (assertions and single-value reads during a running
capture leave the capture's series intact). Same `request_id` + poll pattern as
`find_ui_elements`; `reason: "read_pending"` while the probe reply is in flight.

**Physics read-back (issue #599, Godot 4.8+).** These live in the `runtime` toolset (not `physics`): they read the running game, so they need a play session + the runtime probe, while `physics` stays editor-side configuration. `godot_runtime_get_velocity_at_point`
returns the linear velocity at an arbitrary point on a live `RigidBody2D`/`RigidBody3D`
(`get_velocity_at_position`, or `get_velocity_at_local_position` with `local=true`) —
not just the centre-of-mass `linear_velocity`. `godot_runtime_physics_space_query` runs
the non-allocating `PhysicsDirectSpaceState2D/3D.*_into` family with a preallocated typed
result object: `method` is `intersect_ray` / `intersect_point` / `intersect_shape` /
`cast_motion` / `collide_shape` / `get_rest_info`. `query` carries that method's
`Physics*QueryParameters` fields (ray: `from`/`to`; point: `position`; shape:
`transform`/`motion`/`margin`/`collision_mask`/`collide_with_bodies`/`collide_with_areas`),
`shape_type` + `shape_properties` build the query shape (e.g. `SphereShape3D` +
`{"radius": 1.0}`), and `exclude` is a list of live node paths whose colliders are ignored.
`dimension` selects the 2D/3D space and `node_path` (optional) selects that node's world
(root viewport by default). The reply is JSON-safe: colliders are reported as
`{collider_path, collider_class, collider_id, collider_rid (numeric id), shape}`, a ray adds
`position`/`normal`/`face_index`, `get_rest_info` adds `collider_velocity`, `collide_shape`
returns `point_on_queried_shape`/`point_on_colliding_shape` pairs, and `cast_motion` adds
`safe_fraction`/`unsafe_fraction`. A query that hits nothing is `hit=false` with an empty
`results` list — not an error. Both reads run in the game and are deferred to the probe's
`_physics_process` (one request per physics frame), so they are legal space-state queries and
never block the game thread. Both are gated on the 4.8 API via `ClassDB` (never a version-string
parse): on 4.4–4.7 the addon returns `{ok:false, error:"UNSUPPORTED", hint:"…requires Godot
4.8+…"}`, surfaced to the agent unchanged. Pending polls report `velocity_pending` /
`query_pending` through the same readiness envelope as the other probe reads.

### Editor history — `mutating` / `read_only` (category: `core`)

| Tool | Params | Returns | Safety |
|------|--------|---------|--------|
| `godot_undo` | `count: int = 1, dry_run: bool = False` | `UndoResult { dry_run, requested, undone?, last_action?, nothing_to_undo?, has_undo?, would_undo_next? }` | `mutating` |
| `godot_redo` | `count: int = 1, dry_run: bool = False` | `RedoResult { dry_run, requested, redone?, last_action?, nothing_to_redo?, has_redo?, would_redo_next? }` | `mutating` |
| `godot_list_history` | — | `HistoryResult { version, has_undo, has_redo, can_redo, current_action, depth, recent: [{name}] }` | `read_only` |
| `godot_checkpoint_create` | `label: str = ""` | `CheckpointInfo { checkpoint_id, label?, scene_path?, current_action, history_count, created_at? }` | `read_only` |
| `godot_checkpoint_restore` | `checkpoint_id: str, dry_run: bool = False` | `CheckpointRestoreResult { checkpoint_id, label?, scene_path?, requested, undone, complete, dry_run, hint? }` | `mutating` |
| `godot_vcs_snapshot` | `label: str = "", dry_run: bool = False` | `VcsSnapshotResult { snapshot_id?, label?, ref?, commit?, files_snapshotted, dry_run, reversible_by }` | `mutating` |
| `godot_vcs_restore` | `snapshot_id: str, confirm: bool = False, dry_run: bool = False` | `VcsRestoreResult { snapshot_id, label?, restored, files_restored, extra_files, dry_run, hint?, reversible_by }` | `destructive` |

`godot_undo` undoes up to `count` actions on the current scene's undo history (falls
back to the global history when no scene is open). A real undo returns
`{ undone, requested, last_action, nothing_to_undo }`; undoing an empty history is a
no-op (`undone == 0`, `nothing_to_undo == True`), not an error. `dry_run=True` previews
instead — `{ has_undo, would_undo_next }` — and performs nothing. Each response carries
only its mode's keys (a dry-run never emits `nothing_to_undo`). `count < 1` is a
structured `ToolError`.

`godot_checkpoint_create` (#760) marks the current scene's undo history
(server-side and in-memory — not durable across a server restart).
`godot_checkpoint_restore` undoes back to that marker and reports the requested /
undone counts; a different scene, a cleared history, or a checkpoint ahead of the
current position is refused. Only **UndoRedo-tracked** actions are covered: file
writes, project settings and over-threshold batches bypass the undo stack — use the
VCS backstop for those. `dry_run=True` reports the delta without touching the editor.

`godot_vcs_snapshot` (#760) commits the project's tracked and untracked files to a
private `refs/godot-mcp/snapshots/*` ref through a temporary index: HEAD, the branch,
the real index and the working tree are untouched. The project must be the root of a
git repository. `godot_vcs_restore` writes the snapshot's files back via a temporary
index (destructive, requires `confirm=True`); files created after the snapshot are
left in place and counted in `extra_files`. `dry_run` previews the file counts.

`godot_redo` (#529) mirrors `godot_undo` exactly for the redo direction: a real redo
returns `{ redone, requested, last_action, nothing_to_redo }`; redoing with nothing to
redo is a no-op; `dry_run=True` previews `{ has_redo, would_redo_next }`. `last_action`
names the action that was re-applied (the undo pointer's next entry).

`godot_list_history` (#529, read-only) is the orientation view of the same history:
`version` (increments on commit — a cheap change-detector; undo/redo do not bump it on
4.7), `has_undo` / `has_redo` (plus the ticket's literal `can_redo` alias of `has_redo`),
`current_action` (the last committed action under the undo pointer), `depth`
(`get_history_count`), and `recent` (up to 20 action names, oldest first). An empty
history returns zero-values, not an error.

### Diagnostics & debug workflow — `read_only` (category: `core`)

| Tool | Params | Returns | Notes |
|------|--------|---------|-------|
| `godot_health_check` | — | `HealthStatus { server, version, transport, bridge_url, bridge_connected, godot_version?, godot_support?, addon_version?, version_notice?, bridge_bind_error?, editor_status?, editor_heartbeat_age_ms? }` | liveness ping — call first; `version` is the CalVer build (see § contract versioning); `godot_version`/`godot_support` report the attached engine and its support status (#588); `version_notice` flags a server↔addon version mismatch (#629); `bridge_bind_error` is set when the listener could not bind its port (#655); `editor_status` is the readiness heartbeat (#762) |
| `godot_get_server_info` | — | `ServerDiagnostics { server, version, contract_version, min_compatible_contract, transport, toolsets[], prompts[], resources[], bridge{connected, url, godot_version?, project_name?, project_path?, addon_version?, addon_commands?, backend?{csharp_supported, csharp_project, csharp_build}, editor_status?, editor_heartbeat_age_ms?}, godot_support{detected?, status, floor, validated, verified_against, notice?}, approval{mode, confirm_required, token_required, asks_mutating, asks_destructive}, active_scene?, addon_drift_warning?, version_notice?, update?, common_errors[], next_steps[] }` | capability snapshot — call first |
| `godot_check_for_updates` | — | `UpdateStatus { enabled, current, latest?, update_available, url?, checked_at?, error?, hint? }` | opt-in (`GODOT_MCP_CHECK_UPDATES`, off by default → `enabled: false`); when on, queries the release feed and reports a newer version; on finding one it also notifies the editor dock (#629) |
| `godot_debug_workflow` | `scene="", timeout_seconds=5.0, expected_timeout=False` | `DebugWorkflowResult { bridge{}, scene_tree?, run?, parse{ok, errors[], skipped_reason}, findings[], suggestions[] }` | one-call comprehensive check; `expected_timeout=True` suppresses the timeout/NON-ZERO-EXIT findings for games that never self-quit (#490) |
| `godot_read_resource` | `uri` | JSON string for any `godot://` URI (see § resources) | the resources-as-tools fallback for clients without resource-protocol support; unknown URIs → structured `ToolError` |

`godot_get_server_info` returns the full server surface so an agent can discover everything in one call: toolset summaries with counts, registered prompt names, resource URIs, bridge state, active scene, common errors with fixes, and suggested next steps.

#### Version drift & updates (issue #629)

`editor_status` (#762) is the addon's 1s heartbeat: `ready` / `importing` /
`modal`, plus `busy` (a command is in flight), `stale` (no heartbeat within 5s),
`disconnected`, or `unknown` (an older addon). Mutating/destructive calls are
refused with `EDITOR_BUSY` before reaching the editor when it is not ready, and
`BRIDGE_DISCONNECTED` when stale; dry-runs and read-only tools are not gated.

`godot_support` describes the engine that is **actually attached**, classified against the support surface: `floor` 4.4, `validated` 4.8, and `verified_against` naming the newest engine build the lane verifies (`4.8-stable` until a newer prerelease is exercised). `status` is one of `disconnected` (no editor), `unknown` (unparseable version), `below_floor`, `supported` (4.4–4.7), `validated` (4.8.x), `prerelease` (alpha/beta/rc/dev), or `newer` (a stable newer than 4.8). `notice` is populated only when the agent should act differently — below-floor upgrade advice, a prerelease/validated-target warning, or a newer-than-validated warning. This is how the MCP reflects the real binary instead of assuming the validation target.

Both `godot_health_check` and `godot_get_server_info` report the connected addon's version and, when it differs from the server's, a `version_notice` naming which side is behind — a direct compare that the command-set `addon_drift_warning` proxy can miss (a version bump with no command change). Update checking is **opt-in and offline by default**: with `GODOT_MCP_CHECK_UPDATES` unset, `godot_check_for_updates` returns `enabled: false` and makes no request; when set, it queries the GitHub release feed (falling back to PyPI), caches the result (TTL), and reports `{current, latest, update_available, url}`. A known update is also folded into `godot_get_server_info.update` and its `next_steps`, and pushed to the editor dock via `cmd_update_available` so the human sees it too.

#### Server↔addon handshake (issue #530, fixes #521)

On the first exchange with a connected editor the server fetches the addon's self-description — `cmd_get_addon_info` → `{ addon_version (from plugin.cfg), godot_version, commands: [all registered cmd_* names] }` — caches it per peer, and (a) surfaces it in `godot_get_server_info.bridge` as `addon_version` + `addon_commands`, and (b) pushes its own package version back via `cmd_server_hello` `{version}` so the **editor dock** labels the connection `godot-mcp <calVer> / Godot <x.y.z>` (the #521 fix; previously the label could never appear). A pre-handshake addon (older release) leaves both fields `None` — a graceful degrade, not an error. When the addon's command set is missing commands the server's tool surface routes to, the snapshot carries an `addon_drift_warning` naming the missing sample with an update hint, replacing opaque per-command `Unknown command` errors as the drift signal.

#### Peer identity (issue #537)

The addon sends a hello immediately after connecting — `cmd_peer_hello` `{project_path, godot_version, addon_version}` — a control envelope the server consumes without replying. The identity is exposed as `godot_get_server_info.bridge.peer_identity`, so the connected editor's project path is visible even before any command round-trip, and a second editor instance is diagnosable: the server logs a structured `bridge peer replaced` entry naming the previous peer's project path (or `unknown` for a pre-hello addon) when a new peer takes over. A pre-hello addon (older release) is marked identity-unknown (`peer_identity: None`), never refused.

`godot_debug_workflow` aggregates diagnostics — parse errors across all `.gd` files, active scene tree, headless run capture, and bridge state — into a unified report with actionable findings and suggestions. It is `runtime` with `executes_code` because the headless run executes project code (approval-gated under `ask`/`auto`/webhook).

### Class discovery — `read_only` (category: `core`)

| Tool | Params | Returns | Notes |
|------|--------|---------|-------|
| `godot_describe_class` | `class_name: str, include_inherited: bool = False, include_private: bool = False` | `ClassInfo { class_name, inherits, inherits_chain[], can_instantiate, properties: [{name, type, default}], methods: [{name, args[{name, type}], return_type}], signals: [{name, args}], constants: [{name, value, enum}], enums: [{name, members}] }` | ClassDB metadata — call before guessing property/method names (#533) |

`godot_describe_class` reads ClassDB directly — no live node, no instantiation. Use it
before `set_node_property` / method calls: every `type` field is a Variant.Type *name*
(`Vector2`, `float`, …) — exactly the token the addon's JSON coercion layer accepts for
property values, and `default` is the JSON-coerced shape. Default flags list the class's
OWN members (the focused view); `include_inherited=True` widens to the full ancestry.
Script `class_name` globals are not in ClassDB — an unknown class returns
`VALIDATION_ERROR` with did-you-mean suggestions drawn from engine classes plus
`ProjectSettings.get_global_class_list()`.

#### Contract / compatibility versioning (issue #196)

The **contract** is the stable public surface a client builds against: tool names and
parameters, result fields and their meaning, value shapes, the bridge envelope, the error
enum, safety semantics, and toolset categories. “Contract tests” pin that surface;
`contract_version` is the compatibility counter for the guarantees they protect.

`godot_get_server_info` carries two integers — `contract_version` and
`min_compatible_contract` — that let a consuming client (e.g.
[godot-agents](https://github.com/hybridindie/godot-agents)) negotiate compatibility
against that surface, independent of the build and model layers. The site has the full
explainer: [The compatibility contract](https://hybridindie.github.io/godot-mcp/reference-contract.html).

- **`version`** is CalVer (`YYYY.MM.DD[-N]`) — the *build*. It moves on every release, including additive and internal changes, so it cannot tell a client whether a change was breaking.
- **`contract_version`** is a monotonic integer — the *contract*. It is bumped **only on a breaking change** to the surface clients depend on: a removed or renamed tool, a changed/removed required parameter, a changed result-model field, a changed bridge-envelope shape, a changed existing-error-code meaning, or a changed safety class / `dry_run` / `confirm` requirement. **Additive, backward-compatible changes do not bump it** (new tools, toolsets, prompts, resources, *optional* fields, or new error codes).
- **`min_compatible_contract`** is the oldest client contract this server still serves.

A client carries the `contract_version` it was built against and is compatible when:

```
min_compatible_contract  ≤  client_contract  ≤  contract_version
```

Below the floor, the client is too **old** — the server no longer serves that contract.
Above the ceiling, the client is too **new** — it expects behavior the server does not
have. Both are incompatible; inside the range the additive guarantee applies. CalVer
remains a usable coarse signal (and is what godot-agents pins today), but
`contract_version` is the stable thing to gate on as the surface evolves. Bumping
`CONTRACT_VERSION` (in `mcp_server/__init__.py`) is a deliberate, documented act — record
the breaking change in the PR and, when the floor moves, `MIN_COMPATIBLE_CONTRACT` too.

#### Safety introspection (issue #14) — `read_only`

| Tool | Params | Returns |
|------|--------|---------|
| `godot_list_tools_by_safety_class` | — | `{ "read_only": [...], "mutating": [...], ... }` |

#### Toolset gating (issue #26) — `read_only` (category: `core`)

To keep the exposed surface small, tools are grouped into **categories** (`core`,
`inspection`, `scene_edit`, …). `core` is always on; the default exposure is
`core` + `inspection`. Other categories (starting with `scene_edit`) are gated off
until enabled. These meta-tools are always available:

| Tool | Params | Returns | Notes |
|------|--------|---------|-------|
| `godot_list_toolsets` | — | `[ToolsetInfo]` | discover categories (`{ name, enabled, description, min_godot, tools }`) |
| `godot_enable_toolset` | `category` | `ToolsetInfo` | expose a category's tools (fires `list_changed`); `tools` carries the enabled tools' `name`/`description`/`input_schema` (#621) |
| `godot_disable_toolset` | `category` | `ToolsetInfo` | hide a category again (`tools` empty) |

**Bundles & batch (issue #653).** `category` also accepts a **bundle** — `author`
(scene/scripts/assets authoring), `playtest` (run/drive/observe the game), `ship`
(export) — or a **comma-separated list** of toolsets/bundles (e.g.
`"author,playtest"`). A bundle/list enables all its members in ONE call and returns
one combined `ToolsetInfo` whose `tools` carries every member tool's schema; a single
name keeps the exact per-toolset result. Bundles are presets over the existing
categories — one call replaces N `enable_toolset` calls (the build → script → play
loop needs four categories, covered by `"author,playtest"`).

`godot_enable_toolset`/`godot_disable_toolset` reject unknown categories and `core` with a
structured `ToolError`. They change tool *exposure* only — never the Godot project
— so they are `read_only`. The default-off-for-new-categories rule means the live
surface stays small as the catalog grows (see `.claude/rules/mcp-tools.md`).

**Self-sufficient enable result (issue #621).** Most MCP clients ignore
`notifications/tools/list_changed`, so `godot_enable_toolset` does not rely on the client
refreshing its registry: its `ToolsetInfo.tools` carries each newly-exposed tool's exposed
name, description, and input JSON schema, letting the agent call them immediately. A pull-based
path that works on every client, regardless of whether it honors the notification. Listing is
best-effort — a failure yields an empty `tools`, never a failed toggle.

The initial exposure can be seeded via the `GODOT_MCP_DEFAULT_TOOLSETS` env var
(issue #393): `all`, or a comma-separated category list (e.g. `scene_edit,runtime`).
Unknown names are ignored with a log line; unset keeps the default (`core` +
`inspection`). This only seeds the server-global enabled set at startup —
`enable_toolset`/`disable_toolset` work unchanged on top of it.

### Readiness/reason envelope (issue #456, #457, #459)

Poll-based handlers self-report *why* they are pending. While `ready: false`,
the result carries a stable `reason` token; `poll_ready`-driven tools relay it
in their `TIMEOUT` expiry error so an agent can act on the cause:

| Token | Handler | Meaning |
|-------|---------|---------|
| `recording_pending` | `godot_input_stop_recording` | the stop push hasn't landed from the probe yet |
| `capture_pending` | `godot_runtime_get_property_samples`, game-frame capture | the monitor/capture request is dispatched; the probe answers on a later frame |
| `read_pending` | `godot_runtime_read_property` | the one-shot read is dispatched; the probe replies on a later frame (#571) |
| `velocity_pending` | `godot_runtime_get_velocity_at_point` | the velocity read is queued for the next physics frame (#599) |
| `query_pending` | `godot_runtime_physics_space_query` | the space-state query is queued for the next physics frame (#599) |
| `output_pending` | `godot_runtime_get_game_output` (cold start) | the first probe pull is in flight; the ring is empty until it lands |
| `scan_in_flight` | `godot_runtime_find_ui_elements` | the full-Control scan is dispatched and runs over the next frames |
| `probe_pending` | `godot_profiling_get_performance_monitors` | the probe hasn't answered the first monitor pull |
| `rescan_in_flight` | `godot_asset_import_get_status` | the editor's filesystem scan is running (an import just triggered it); the status read is provisional and its `scanning` flag is true |
| `editor_not_drawing` | `godot_editor_capture_screenshot` | the editor hasn't rendered a frame yet (e.g. minimized/unfocused) |

`godot_asset_import_get_status` also reports `scanning: bool` (#453) — the same
`EditorFileSystem.is_scanning()` read the parse-check gate uses, so agents can
distinguish "not imported yet" from "the scan hasn't flushed".

## Resources

- `@mcp.resource("godot://…")` handlers are **read-only** and return JSON strings; no side
  effects ever. Mutations always go through tools.
- Read-only project context is exposed both as tools (issue #5) and as `godot://`
  resources (issue #11); the two are kept consistent.

### Implemented resources (issue #11)

Addressable, refreshed-on-access snapshots. Each returns a JSON string; on a bridge
failure it returns valid JSON carrying the structured error (`{ "error", "hint" }`).

| URI | Content | Bridge command |
|-----|---------|----------------|
| `godot://project/info` | project name, Godot version, main scene, autoloads, input actions | `cmd_get_project_info` |
| `godot://scene/current` | open scene `{ is_open, path, name }` | `cmd_get_active_scene` |
| `godot://scene/tree` | full scene tree (may be large) | `cmd_get_scene_tree` (`max_depth=-1`) |
| `godot://scene/tree/{max_depth}` | scene tree limited to N child levels (template) | `cmd_get_scene_tree` |
| `godot://node/selected` | selected node snapshot, or `{ "selected": null }` | `cmd_get_selected_node` |

**Fallback:** `read_resource(uri)` is a `core` `read_only` tool that returns any of the
above by URI — for clients without resource-protocol support. Unknown URIs return a
structured `ToolError`.

All resources declare `mimeType: application/json` (each returns a JSON string).

### Resource updates (issue #880)

Resources are snapshots; on the sessionless `2026-07-28` protocol a client can
subscribe to change notifications instead of polling. The server serves
`subscriptions/listen`; a client that includes `resource_subscriptions` receives
`notifications/resources/updated` with the URI. Events are level-triggered and
carry no payload: refetch the resource.

| Source | URIs published |
|--------|----------------|
| a successful mutating/destructive tool call | `godot://scene/current`, `godot://scene/tree` |
| addon scene switch | `godot://scene/current`, `godot://scene/tree` |
| addon selection change | `godot://node/selected` |
| addon undo-history change (2 s poll) | `godot://scene/current`, `godot://scene/tree` |

The addon coalesces its scene/selection/history signals into one
`cmd_resource_changed` control per 250 ms burst. Publishing is best-effort and
there is no replay; a missed event is covered by the next poll. The five URIs are
static, so this path emits no `resources/list_changed`.

Client support is uneven — Claude Code does not consume resource updates yet
(open feature request); `read_resource(uri)` and ordinary polling remain the
fallback.

Game-specific resources from the original issue (`godot://game/towers|enemies|waves|domain`)
are **out of scope** here — they depend on a game's domain model and belong to the
separate game project.

### Skills extension (issue #1006)

The bundled `skills/` directories are served over MCP through the official Skills
extension (`io.modelcontextprotocol/skills`, SEP-2640). This is additive: the
copy-install skill path and the `godot://` resources are unchanged.

- `server/discover` advertises `resources` plus
  `extensions["io.modelcontextprotocol/skills"] = {}`. Optional directory reads
  (`resources/directory/read` / `directoryRead: true`) are not served.
- `skills/list` (modern `2026-07-28` sessions only; supports `cursor` /
  `nextCursor`) returns:
  ```jsonc
  {
    "resultType": "complete",
    "skills": [
      {
        "uri": "skill://<skill>/SKILL.md",
        "frontmatter": { "name": "<skill>", "description": "...", "...": "..." },
        "resources": [
          { "uri": "skill://<skill>/SKILL.md", "digest": "sha256:<hex>", "size": 123 }
        ]
      }
    ],
    "ttlMs": 300000,
    "cacheScope": "public"
  }
  ```
- `skills/get` takes `{ "uri": "skill://<skill>/SKILL.md" }` and returns the same
  entry under `skill` with `resultType: "complete"`, `ttlMs`, and `cacheScope`.
  Lookup works without a prior list; an unknown URI returns `INVALID_PARAMS`
  (-32602) with `data: { "uri": ... }`.
- Skill files are served through `resources/read` at `skill://<skill>/<relative-path>`
  URIs (resource template `skill://{skill}/{path*}`), with `mimeType: "text/markdown"`
  for Markdown files. Unknown skill files return `INVALID_PARAMS` (-32602).
- Manifests are computed from the exact bytes served: every file under the skill
  directory is included once, sorted deterministically by relative path, with its
  SHA-256 digest (`sha256:<hex>`) and byte size. `frontmatter` preserves all parsed
  YAML fields; `name` and `description` are required, and the skill directory name
  must match frontmatter `name`.
- Only skill directories with a valid `SKILL.md` are served; `skills/README.md`,
  `skills/godot-rules.md`, and empty directories are excluded. Each skill is
  validated against the extension limits (512 files and 16 MiB) at catalog load.
- Packaging: the repo-root `skills/` directories are force-included in the wheel as
  `mcp_server/skill_data/`; a source checkout serves the repo-root `skills/` directly.

## Prompts

- `@mcp.prompt()` handlers are **step-numbered instruction templates** that tell the agent
  which tools/resources to use in what order. They instruct; they do not act.
- Arguments are typed and documented.
- Prompts here stay **game-agnostic** — generic Godot workflows (e.g. "create a scene with
  a typed root", "wire a signal"). Game-specific prompts belong to the separate game project.

### Implemented prompts

| Prompt | Arguments | What it instructs |
|--------|-----------|-------------------|
| `toolset_discovery` | — | How to discover and enable gated toolsets at session start |
| `build_scene` | `scene_path`, `root_type` | Scaffold a new scene: enable toolsets, create/open scene, add nodes, attach scripts, add collision |
| `play_test` | `scene_path` | Live editor play-test: enable runtime, play scene, inspect tree, simulate input, assert state |
| `script_edit` | `script_path`, `node_path` | Write, attach, and verify a script: write_script → attach_script → get_parse_errors |
| `debug_scene` | `scene_path`, `script_path` | Systematic debugging: debug_workflow, get_parse_errors, run_and_capture, analyze_signal_flow, find_unused_resources, detect_circular_dependencies |
| `troubleshoot` | `error_message`, `scene_path`, `script_path` | Interpret a specific error message, find the source, and suggest fixes |
| `author_resource` | `resource_kind`, `save_path` | Author a resource — TileSet, MeshLibrary, Theme, Shader, or custom `.tres` — routing to the right toolset per `resource_kind` |
| `export_build` | `preset`, `output_path` | Export a platform build: discover presets, check templates, `export_project`, verify exit code |
| `batch_refactor` | `node_type`, `property`, `value` | Change a property across many nodes safely: find targets, preview with `dry_run`, apply, plus a cross-scene variant |

Prompts are discoverable via `list_prompts()` and renderable via `render_prompt(name, arguments={...})`.

## Client fallback

Provide a `resources-as-tools` / `prompts-as-tools` fallback for MCP clients that do not
implement the resource/prompt protocols, so the full surface is reachable as plain tools.
