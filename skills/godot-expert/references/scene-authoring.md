# Scene File (.tscn) Authoring

## Format overview

A `.tscn` file is a text-based Godot scene. Three block types:

```
[gd_scene format=3 uid="uid://b5mosf1awod8s"]

[ext_resource type="Script" path="res://scripts/player.gd" id="1_abc"]
[ext_resource type="Script" path="res://scripts/hud.gd" id="2_def"]

[sub_resource type="RectangleShape2D" id="Rect_1"]
size = Vector2(32, 32)

[node name="main" type="Node2D"]
script = ExtResource("1_jyhfs")

[node name="Player" type="CharacterBody2D" parent="." groups=["player"]]
collision_mask = 18
script = ExtResource("1_sugp2")

[node name="Body" type="Polygon2D" parent="Player"]
polygon = PackedVector2Array(-16, -16, 16, -16, 16, 16, -16, 16)
color = Color(0.2, 0.8, 1, 1)

[node name="Collision" type="CollisionShape2D" parent="Player"]
shape = SubResource("Rect_1")
```

### Block types

| Block | Purpose | Example |
|-------|---------|---------|
| `[gd_scene]` | Header with format version + UID | Required first line |
| `[ext_resource]` | External file reference (scripts, textures, scenes) | `path="res://..."` |
| `[sub_resource]` | Inline resource (shapes, materials) | Defined before nodes that use it |
| `[node]` | A node in the scene tree | `parent="."` = child of root |

### Node properties

```
[node name="Player" type="CharacterBody2D" parent="." groups=["player"]]
collision_layer = 1
collision_mask = 18
script = ExtResource("1_sugp2")
```

- `parent="."` = child of the scene root
- `parent="Player"` = child of the Player node
- `groups=["player"]` = the node's groups
- `script = ExtResource("id")` = reference to an ext_resource
- `shape = SubResource("id")` = reference to a sub_resource
- `unique_id = 123456789` = Godot's internal node ID (auto-generated)

---

## Text format vs GDScript syntax

### PackedVector2Array

**In .tscn (flat floats):**
```
polygon = PackedVector2Array(-16, -16, 16, -16, 16, 16, -16, 16)
```

**In GDScript (Vector2 objects):**
```gdscript
poly.polygon = PackedVector2Array([
    Vector2(-16, -16), Vector2(16, -16), Vector2(16, 16), Vector2(-16, 16)
])
```

### Colors

Both formats use `Color(r, g, b, a)`:
```
color = Color(0.2, 0.8, 1, 1)     # .tscn
poly.color = Color(0.2, 0.8, 1, 1)  # GDScript
```

### Vector2

```
position = Vector2(20, 50)         # .tscn
node.position = Vector2(20, 50)    # GDScript
```

---

## Editing scenes: disk vs bridge

### Via the MCP tools (live editor)

Use when the editor is open and connected:

```jsonc
godot_enable_toolset(category="scene_edit")
godot_scene_edit_create_node(parent_path=".", node_type="CharacterBody2D", node_name="Player")
godot_scene_edit_set_node_property(node_path="Player", property="collision_layer", value=1)
godot_scene_edit_attach_script(node_path="Player", script_path="res://scripts/player.gd")
godot_scene_edit_save_scene()
```

**Critical:** script writes **do** flush to disk immediately
(`godot_scripts_write`), but **scene edits do not** — a node/property change
lives in the editor's in-memory scene until you call `godot_scene_edit_save_scene()`
(or `save_all_scenes`). Save the scene, not the script.

Write new scripts and `class_name` changes with `godot_scripts_write`, and edits with
`godot_scripts_patch`; both keep the editor in sync. A direct file-tool edit of an
existing script triggers no editor rescan, so follow it with
`godot_scene_edit_rescan_filesystem()` and then `godot_scripts_get_parse_errors()`.

### On disk (no editor needed)

Use when the editor is closed or for bulk changes. If the editor has the scene open,
don't hand-edit it: the editor overwrites the file when it next saves.

1. Edit the `.tscn` file directly
2. Edit `project.godot` if needed
3. Reopen/reload the project in Godot

**When editing on disk:** The editor won't pick up changes until you
reload (Project → Reload Current Project). This is required for
`project.godot` changes (input actions, autoloads, resolution).

---

## Common scene patterns

### CollisionShape2D with RectangleShape2D

```
[sub_resource type="RectangleShape2D" id="Rect_1"]
size = Vector2(32, 32)

[node name="Collision" type="CollisionShape2D" parent="Player"]
shape = SubResource("Rect_1")
```

**Don't** add `RectangleShape2D` as a child node — it's a resource.

### Camera2D

```
[node name="Camera" type="Camera2D" parent="Player"]
enabled = true
```

As a child of the player, it automatically follows.

### Groups

```
[node name="Player" type="CharacterBody2D" parent="." groups=["player"]]
```

Or via the MCP tools:
```jsonc
godot_scene_edit_add_to_group(node_path="Player", group="player")
```

### Node ordering for z-ordering

**Node order in the file = tree order = render order (2D).** Earlier
siblings draw first (underneath):

```
[node name="Background" type="Node2D" parent="."]    ← bottom
[node name="Obstacles" type="Node2D" parent="."]
[node name="Player" type="CharacterBody2D" parent="."]  ← on top
[node name="HUD" type="CanvasLayer" parent="."]          ← screen space
```

---

## .uid files

Godot 4.4+ generates `.gd.uid` files alongside each script. These contain
a unique identifier for the script resource. They're safe to commit (small,
one line). If missing, Godot regenerates them on import.
## MCP tools for scene and project work

Moved from the `godot-expert` core (#788). Enable the matching toolset first
(`godot-getting-started`).

| Tool | Purpose |
|------|---------|
| `godot_inspection_get_project_info()` | Project name, autoloads, input actions |
| `godot_inspection_get_scene_tree()` | Current scene tree (max_depth) |
| `godot_scene_edit_open_scene()` | Open a scene in the editor |
| `godot_scene_edit_create_node()` | Add a node to the active scene |
| `godot_scene_edit_set_node_property()` | Set a property (handles type coercion) |
| `godot_scene_edit_attach_script()` | Attach a .gd script to a node |
| `godot_scripts_write()` | Write/overwrite a .gd file (flushes to disk, editor stays in sync) |
| `godot_scripts_patch()` | Find/replace inside a script (editor stays in sync) |
| `godot_scene_edit_rescan_filesystem()` | Rescan after a direct file-tool edit of a script, then `godot_scripts_get_parse_errors()` |
| `godot_scene_edit_add_to_group()` | Add a node to a group |
| `godot_scene_edit_save_scene()` | Save the active scene to disk |
| `godot_scene_edit_save_all_scenes()` | Save all open scenes |
| `godot_scene_edit_reload_scene()` | Reload a scene from disk after a hand edit |
| `godot_runtime_play_scene()` | Play the scene in the editor |
| `godot_runtime_run_and_capture()` | Headless run + captured errors/output (runs files on disk) |
| `godot_debug_workflow()` | One-call diagnostics: parse + tree + run + bridge (core, always on) |
| `godot_composite_run_commands()` | N editor commands in one round-trip (stop_on_error reports what was skipped) |
| `godot_batch_set_property()` | Set one property on many nodes (reports `undoable`; >20 nodes bypass undo) |
| `godot_project_set_setting()` | Write a project.godot setting (refuses unknown keys with a hint) |
| `godot_scene_edit_close_scene()` | Close a scene tab (destructive, needs confirm) |
| `godot_undo()` / `godot_redo()` | Undo / re-apply the last editor action (always-on core) |
| `godot_list_history()` | Editor undo history: version, depth, recent actions (read-only) |
| `godot_describe_class()` | ClassDB metadata: properties/methods/signals/enums with Variant.Type names |

**Round-trip economy:** for a multi-step build (create scene → add nodes → attach
script → save), prefer one `godot_composite_run_commands` batch over a sequence of
single calls; the editor drains each command in about one frame.
