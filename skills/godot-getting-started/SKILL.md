---
name: godot-getting-started
description: "Use at the start of any task in a Godot project when the Godot Editor MCP tools are available — writing or editing scripts, adding or changing nodes and scenes, setting properties, attaching scripts — and whenever a Godot MCP tool is missing or refused. Teaches the version check, toolset gating (enable a toolset before its tools exist), the dry_run/confirm safety convention, and how to verify the bridge."
---

# godot: getting started

Godot Editor MCP exposes the Godot editor (inspection, scene edits, scripts, runtime) over MCP. This skill documents the **2027.01.01** surface. Tools are named `godot_<toolset>_<action>`; when a live tool disagrees with this text, `godot_get_server_info()` and `godot_list_toolsets()` win.

## 1. Confirm the bridge and the version

- `godot_health_check()` returns `version`; `godot_get_server_info()` returns `contract_version` (currently 1), toolsets, active scene and `next_steps`.
- If `version` isn't **2027.01.01**, this skill may be stale — trust the live inventory.
- Disconnected: open **your Godot project** with the addon enabled (Godot 4.4+; validated on 4.8), then check the status dock.
- A server↔addon mismatch appears as `version_notice`; with `GODOT_MCP_CHECK_UPDATES`, `godot_check_for_updates()` reports a newer release.

## 2. Toolsets are gated — enable before you use

Only `core` and `inspection` start enabled, unless `GODOT_MCP_DEFAULT_TOOLSETS` seeds more. A disabled toolset's tool returns `PRECONDITION_FAILED` with `required: "toolset"` and a `next_call`; make that call, then retry.

```
godot_list_toolsets()                    # live list + min Godot per toolset
godot_enable_toolset('scene_edit')       # one toolset...
godot_enable_toolset('author,playtest')  # ...or bundles: author, playtest, ship
```

Before choosing, read `references/toolsets.md` for the gated map, the always-on `core` extras and `godot_composite_compose_node`.

## 3. Safety in brief

- **Read-only** never mutates. **Mutating** takes `dry_run=True` to preview. **Destructive** previews first, then uses the approval the session's mode requires: read `godot_get_server_info().approval` — `confirm_required` means `confirm=True`, `token_required` means a `consent` token from `godot_describe_tool`, `ask`/`auto` may return an elicitation, and `yolo` needs none. **Runtime** needs no flags. Overwrite-capable file writers (`create_scene`, `create_theme`, `create_tileset`, `create_mesh_library`, `create_material_from_textures`, `import_asset`, `move_resource_file`) are escalated to destructive and refuse to replace an existing file without `confirm=True`.

Before reading result honesty fields — `receipt`, `reversible_by`, `undoable`, `aborted_at`, `may_have_applied`, `rescan_pending` — or using the snapshot/diff tools, read `references/result-fields.md`; for approval expiry, `EDITOR_BUSY` and gate order, read `references/approvals-and-readiness.md`.

## 4. Workflow prompts

Slash commands are `/mcp__<registered-name>__<prompt>`; with the documented `godot` registration that is `/mcp__godot__build_scene`. Prompts: `toolset_discovery`, `build_scene`, `play_test`, `script_edit`, `debug_scene`, `troubleshoot`, `author_resource`, `export_build`, `batch_refactor`.

## 5. Read context as resources

Prefer the read-only `godot://` snapshots when your client supports resources: `godot://project/info`, `godot://scene/current`, `godot://scene/tree`, `godot://scene/tree/{max_depth}`, `godot://node/selected`. Without resource support, call `godot_read_resource(uri=...)` with the same URI.

## A complete small edit (copy this shape)

```
godot_enable_toolset(category="scene_edit")
godot_composite_compose_node(
    parent_path=".", node_type="CharacterBody2D", node_name="Player",
    properties={"position": {"x": 400, "y": 300}},
    children=[{"node_type": "CollisionShape2D", "node_name": "CollisionShape2D"}])

godot_scripts_write(script_path="res://scripts/player.gd", content="extends CharacterBody2D\n...")
godot_scene_edit_attach_script(node_path="Player", script_path="res://scripts/player.gd")
godot_scripts_get_parse_errors(script_path="res://scripts/player.gd")

godot_scene_edit_save_scene()
```

## When something fails

**A result carrying `next_call` names the one-step recovery — make that call.**

- `PRECONDITION_FAILED` with `required`: `toolset` → step 2; `active_scene` → open a scene; `confirm` → the mode requires `confirm=True` (only `default` with no approval configured); `consent` → token approval, mint one with `godot_describe_tool`; `bridge_connected` → step 1; `play_session` → play first; `runtime_probe` → register `MCPRuntimeProbe`; `game_not_breaked` → continue execution; `godot_version` → newer editor; `godot_bin` / `project_dir` → set the env var; `human_approval` → approve the elicitation (the `ask`/`auto` mode or a configured backend).
- `UNDECLARED_PARAMETER` → the hint lists the accepted names; `next_call` corrects a near miss.
- `CONSENT_MISMATCH` → token approval is configured; call `godot_describe_tool(tool, args)` with the exact args, then pass its token as `consent`.
- `EDITOR_BUSY` (`required: "editor_ready"`) → a mutation is in flight; wait, then retry.
- `BRIDGE_DISCONNECTED` → step 1.
- `TIMEOUT` on a mutation with `may_have_applied: true` → re-read state; never double-apply.

## Working efficiently

- Enable only what the task needs, right before you need it.
- Batch independent operations with `godot_composite_run_commands`; bulk property sets with `godot_batch_set_property`.
- `godot_debug_workflow()` returns parse errors, the scene tree, a headless run and bridge state in one call.
- `dry_run` first on unfamiliar mutations — the preview includes projected honesty flags.
