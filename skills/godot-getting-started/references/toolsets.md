# Gated toolsets and core extras

`godot_list_toolsets()` is authoritative: it reports every toolset, whether it is
enabled, and its `min_godot`. Only `core` and `inspection` (read-only) start
enabled. This page is the map that used to sit in the always-on skill (#916),
kept here so a normal session does not pay for it.

## Gated toolsets

- **Scene building** — edit nodes/scenes/signals → `scene_edit` · macro edits in one round-trip → `composite` · extract a subtree into a reusable .tscn prefab (replace-with-instance) → `scene_edit_extract_scene` · 3D scenes (meshes, cameras, lights, GridMap) → `scene_3d` · UI themes → `theme_ui` · tilemaps → `tilemap` · particles → `particles` · navigation → `navigation` · physics → `physics` · animation → `animation` · audio buses → `audio` · shaders → `shader` · visual shader graphs → `visual_shader`
- **Code & data** — GDScript files → `scripts` · C# files (read/list/write; `.cs` needs a build to be usable — check `godot_get_server_info().bridge.backend`) → `scripts` · resources (.tres) + autoloads → `resources_edit` · project files/settings/UIDs → `project` · move/rename a project file with dependency remap → `godot_project_move_file` · new project skeleton → `project_scaffold`
- **Run & verify** — headless run + output capture → `runtime` · live play-test + input sim → `input` · input actions in project settings → `input_map` · automated assertions/screenshots → `testing` · breakpoints/stepping → `debugger` · performance monitors → `profiling`
- **Bulk & ship** — batch/cross-scene ops → `batch` · static analysis → `analysis` · export presets → `export` · import external assets → `asset_import` · editor screenshots (vision clients) → `editor`

## Always-on `core` extras

`godot_describe_class` (ClassDB metadata — check property/method names before setting), `godot_undo` (undo the last editor action), `godot_redo` (re-apply an undone action — `godot_list_history()` orients first), `godot_checkpoint_create()` / `godot_checkpoint_restore(checkpoint_id=…)` (mark and undo back to a point in editor history), `godot_vcs_snapshot()` / `godot_vcs_restore(snapshot_id=…)` (the backstop for edits the undo stack does not cover), `godot_describe_tool(tool, args)` (mint the `consent` token a destructive call requires when approval is configured), `godot_list_tools_by_safety_class()`, `godot_debug_workflow()` (diagnostics recipe), and the toolset tools.

## Create-with-config

`godot_composite_compose_node(parent_path=…, node_type=…, node_name=…, properties=…, script_path=…, children=…)` is the create-with-config macro: one round-trip, one UndoRedo action. The primitive `godot_scene_edit_create_node` takes only parent, type, and name.
