@tool
class_name MCPSaveGuard
extends RefCounted
## Scene-save transaction layer: preflight, post-save verification, and
## unsaved-content reporting (#1056, #1057, #1060, #1062, #1063, #1064).
##
## Path containment, the project link policy, and resource-target discovery live
## in the dependency-free leaf mcp_save_paths.gd; this module adds the editor
## state checks and the save transaction around them. The docs/site/architecture/safety.md
## section states the per-platform TOCTOU matrix.

const Paths := preload("./mcp_save_paths.gd")

const LIMITATION_NOTE := (
	"Saved only confirms the scene file and the resources checked for this call; "
	+ "Godot's editor API has no complete list of unsaved resources, so changes "
	+ "to resources not referenced by this scene cannot be reported."
)


# -- file state + unsaved content ---------------------------------------------

static func file_state(path: String) -> Dictionary:
	var exists := FileAccess.file_exists(path)
	var is_dir := Paths.is_dir(path)
	var size := 0
	var md5 := ""
	if exists:
		var file := FileAccess.open(path, FileAccess.READ)
		if file != null:
			size = file.get_length()
			file.close()
		md5 = FileAccess.get_md5(path)
	return {"exists": exists, "is_dir": is_dir, "size": size, "md5": md5}


## true/false on Godot 4.7+, null when unsaved-scene state is unavailable.
static func _string_list(raw: Variant) -> Variant:
	var kind := typeof(raw)
	if kind != TYPE_PACKED_STRING_ARRAY and kind != TYPE_ARRAY:
		return null
	var out: Array[String] = []
	for item in raw:
		out.append(str(item))
	return out


static func scene_dirty_state(scene_path: String) -> Variant:
	if not Engine.is_editor_hint():
		return null
	if not EditorInterface.has_method("get_unsaved_scenes"):
		return null
	var unsaved: Variant = EditorInterface.call("get_unsaved_scenes")
	var listed: Variant = _string_list(unsaved)
	if listed == null:
		return null
	return scene_path in (listed as Array)


## Array of unsaved script/text paths on editors that expose ScriptEditor.get_unsaved_files()
## (called dynamically so the 4.4 floor still parses); null when unavailable.
static func unsaved_script_paths() -> Variant:
	if not Engine.is_editor_hint():
		return null
	if not EditorInterface.has_method("get_script_editor"):
		return null
	var script_editor: Variant = EditorInterface.call("get_script_editor")
	if script_editor == null or not (script_editor is Object):
		return null
	if not (script_editor as Object).has_method("get_unsaved_files"):
		return null
	return _string_list((script_editor as Object).call("get_unsaved_files"))


## Resources referenced by the tree that the editor marks as edited. Best-effort:
## Godot only exposes is_object_edited() and only for known objects.
static func edited_resource_paths(root: Node, scene_path: String = "") -> Array[String]:
	var out: Array[String] = []
	if not Engine.is_editor_hint():
		return out
	if root == null or not EditorInterface.has_method("is_object_edited"):
		return out
	for resource_path in Paths.node_resource_paths(root, scene_path):
		if resource_path.is_empty() or resource_path == scene_path:
			continue
		if not ResourceLoader.exists(resource_path):
			continue
		var loaded: Variant = ResourceLoader.load(resource_path, "", ResourceLoader.CACHE_MODE_REUSE)
		if loaded == null or not (loaded is Object):
			continue
		var edited: Variant = EditorInterface.call("is_object_edited", loaded)
		if bool(edited):
			out.append(resource_path)
	out.sort()
	return out


## Before play_scene: the editor's save-before-running autosave can write open
## scenes/resources, so run the same containment validation as an explicit save
## (#1067). Returns "" when safe, else the refusing message.
static func autosave_preflight_error(root: Node = null) -> String:
	var link_error := Paths.project_link_error()
	if link_error != "":
		return link_error
	var active_path := root.scene_file_path if root != null else ""
	if not active_path.is_empty():
		var active_error := Paths.scene_target_error(active_path)
		if active_error != "":
			return active_error
		var active_resources := Paths.resources_for_scene(active_path, root)
		var active_resource_error := Paths.resource_target_error(active_path, active_resources)
		if active_resource_error != "":
			return active_resource_error
	for raw in EditorInterface.get_open_scenes():
		var path := str(raw)
		if path.is_empty() or path == active_path:
			continue
		var target_error := Paths.scene_target_error(path)
		if target_error != "":
			return target_error
		var resource_error := Paths.resource_target_error(
			path, Paths.resources_for_scene(path, null)
		)
		if resource_error != "":
			return resource_error
	return ""


## Snapshot of unsaved editor content after a save (#1062): scripts from the
## script editor, edited resources referenced by this scene, and remaining
## unsaved scene tabs. `scenes_known`/`scripts_known` say whether the engine
## exposes that class of state on this Godot version.
static func unsaved_report(root: Node, saved_scene_path: String = "") -> Dictionary:
	var scenes_value: Variant = null
	if Engine.is_editor_hint() and EditorInterface.has_method("get_unsaved_scenes"):
		scenes_value = _string_list(EditorInterface.call("get_unsaved_scenes"))
	var remaining_scenes: Array[String] = []
	if scenes_value != null:
		for item in (scenes_value as Array):
			remaining_scenes.append(str(item))
	var scripts_value: Variant = unsaved_script_paths()
	var scripts: Array[String] = []
	var scripts_known := scripts_value != null
	if scripts_value is Array:
		for item in (scripts_value as Array):
			scripts.append(str(item))
	var resources := edited_resource_paths(root, saved_scene_path)
	return {
		"unsaved_scenes": remaining_scenes,
		"unsaved_scripts": scripts,
		"unsaved_resources": resources,
		"scenes_known": scenes_value != null,
		"scripts_known": scripts_known,
	}


## Snapshot unsaved scene files before launching the game (#1088).
## Returns {"known": bool, "states": {path: file_state}}. When Godot does not
## expose get_unsaved_scenes() (4.4-4.6), `unsaved` is null and `known` is false.
static func snapshot_unsaved_scenes(unsaved: Variant) -> Dictionary:
	var listed: Variant = _string_list(unsaved)
	if listed == null:
		return {"known": false, "states": {}}
	var states: Dictionary = {}
	for raw in (listed as Array):
		var path := str(raw)
		if path.is_empty():
			states[path] = {"exists": false, "is_dir": false, "size": 0, "md5": ""}
		else:
			states[path] = file_state(path)
	return {"known": true, "states": states}


## Compare unsaved scene snapshots before and after play launch (#1088).
## A scene is reported in `saved_scenes` only when it left the unsaved list AND
## its file on disk changed (or appeared). A cleared flag without a confirmed
## disk change is listed in `unconfirmed_saved_scenes` instead.
static func launch_save_report(before_snapshot: Dictionary, after_unsaved: Variant) -> Dictionary:
	var after_listed: Variant = _string_list(after_unsaved)
	if not bool(before_snapshot.get("known", false)) or after_listed == null:
		return {
			"saved_scenes": [],
			"saved_scenes_known": false,
			"unconfirmed_saved_scenes": [],
			"unsaved_scenes": [],
			"hint": (
				"This Godot version does not expose get_unsaved_scenes(), so it is "
				+ "unknown whether launching saved modified scenes."
			),
		}
	var before_states: Dictionary = before_snapshot.get("states", {})
	var remaining: Array[String] = []
	for raw in (after_listed as Array):
		remaining.append(str(raw))
	remaining.sort()
	var saved: Array[String] = []
	var unconfirmed: Array[String] = []
	for key in before_states.keys():
		var path := str(key)
		if path in remaining:
			continue
		var pre: Dictionary = before_states[key]
		var post: Dictionary = (
			file_state(path)
			if not path.is_empty()
			else {"exists": false, "is_dir": false, "size": 0, "md5": ""}
		)
		var exists_now := bool(post.get("exists", false)) and not bool(post.get("is_dir", false))
		var existed_before := bool(pre.get("exists", false))
		var changed := exists_now and (
			not existed_before or str(post.get("md5", "")) != str(pre.get("md5", ""))
		)
		if changed:
			saved.append(path)
		else:
			unconfirmed.append(path)
	saved.sort()
	unconfirmed.sort()
	var parts: Array[String] = []
	if not saved.is_empty():
		parts.append("Launching saved modified scene(s): %s." % ", ".join(saved))
	if not unconfirmed.is_empty():
		parts.append(
			"Scene(s) left the unsaved list during launch without a confirmed file change: %s."
			% ", ".join(unconfirmed)
		)
	if not remaining.is_empty():
		parts.append("Unsaved scene(s) remained dirty after launch: %s." % ", ".join(remaining))
	return {
		"saved_scenes": saved,
		"saved_scenes_known": true,
		"unconfirmed_saved_scenes": unconfirmed,
		"unsaved_scenes": remaining,
		"hint": " ".join(parts),
	}


static func unsaved_hint(report: Dictionary) -> String:
	var parts: Array[String] = []
	var scripts: Array = report.get("unsaved_scripts", [])
	if not scripts.is_empty():
		parts.append("unsaved scripts: %s" % str(scripts))
	var resources: Array = report.get("unsaved_resources", [])
	if not resources.is_empty():
		parts.append("unsaved resources: %s" % str(resources))
	if parts.is_empty():
		return ""
	return (
		"Saved the scene, but remaining unsaved editor content was detected (%s). %s"
		% ["; ".join(parts), LIMITATION_NOTE]
	)


## Stamp `unsaved_scripts`/`unsaved_resources` on a successful scene-save
## result and append the honest hint when other unsaved content remains.
static func stamp_save_report(result: Dictionary, root: Node, scene_path: String) -> Dictionary:
	var report := unsaved_report(root, scene_path)
	result["unsaved_scripts"] = report.get("unsaved_scripts", [])
	result["unsaved_resources"] = report.get("unsaved_resources", [])
	var hint := unsaved_hint(report)
	if not hint.is_empty():
		var existing := str(result.get("hint", ""))
		result["hint"] = hint if existing.is_empty() else "%s %s" % [existing, hint]
	return result


# -- pre/post save transaction ------------------------------------------------

## Validate the scene target and its resource targets BEFORE any write.
## Returns {"ok": true, "snapshot": {...}} or a structured failure.
static func preflight_scene_save(scene_path: String, root: Node) -> Dictionary:
	var target_error := Paths.scene_target_error(scene_path)
	if target_error != "":
		return {
			"ok": false,
			"error": Paths.scene_target_error_code(scene_path),
			"hint": "%s Nothing was saved." % target_error,
			"required": "scene_path",
		}
	var resources := Paths.resources_for_scene(scene_path, root)
	var resource_error := Paths.resource_target_error(scene_path, resources)
	if resource_error != "":
		return {
			"ok": false,
			"error": "VALIDATION_ERROR",
			"hint": resource_error,
			"required": "resource_path",
		}
	var link_error := Paths.project_link_error()
	if link_error != "":
		return {
			"ok": false,
			"error": "VALIDATION_ERROR",
			"hint": "Saving scene '%s' refused: %s Nothing was saved." % [scene_path, link_error],
			"required": "scene_path",
		}
	var edited_resources := edited_resource_paths(root, scene_path)
	var resource_states: Dictionary = {}
	for path in edited_resources:
		resource_states[path] = file_state(path)
	return {
		"ok": true,
		"snapshot": {
			"scene_path": scene_path,
			"scene_state": file_state(scene_path),
			"dirty": scene_dirty_state(scene_path),
			"resources": resources,
			"edited_resources": edited_resources,
			"edited_resource_states": resource_states,
		},
	}


## Verify a save after EditorInterface.save_scene() returned OK (#1060/#1064).
## `expect_change` forces a content-change requirement when the caller knows
## an edit happened (composite save). Otherwise a clean scene may legitimately
## save unchanged.
## Returns {"ok": true, "changed": bool, "state": file_state, "unsaved": report}
## or a structured failure whose hint names the scene.
static func verify_scene_save(
	snapshot: Dictionary, root: Node, expect_change: bool = false
) -> Dictionary:
	var scene_path := str(snapshot.get("scene_path", ""))
	var post_target := Paths.post_save_target_error(scene_path)
	if post_target != "":
		return {"ok": false, "error": "VALIDATION_ERROR", "hint": post_target}
	for raw in snapshot.get("resources", []):
		var res_path := str(raw)
		var res_target := Paths.post_save_target_error(res_path, "Resource")
		if res_target != "":
			return {"ok": false, "error": "VALIDATION_ERROR", "hint": res_target}
	var post_state := file_state(scene_path)
	if not bool(post_state.get("exists", false)) or bool(post_state.get("is_dir", false)):
		return {
			"ok": false,
			"error": "INTERNAL_ERROR",
			"hint": (
				"Saving scene '%s' failed: the scene file was not written (missing or not a regular file)."
				% scene_path
			),
		}
	var pre_state: Dictionary = snapshot.get("scene_state", {})
	var changed := str(post_state.get("md5", "")) != str(pre_state.get("md5", ""))
	var dirty_after: Variant = scene_dirty_state(scene_path)
	if dirty_after is bool and bool(dirty_after):
		return {
			"ok": false,
			"error": "INTERNAL_ERROR",
			"hint": (
				"Saving scene '%s' failed: the editor still reports the scene as unsaved (the file on disk may be stale)."
				% scene_path
			),
		}
	var must_change := expect_change or (snapshot.get("dirty") is bool and bool(snapshot.get("dirty")))
	if must_change and not changed and not (dirty_after is bool and not bool(dirty_after)):
		return {
			"ok": false,
			"error": "INTERNAL_ERROR",
			"hint": (
				"Saving scene '%s' failed: the project file on disk was not updated. "
				+ "The write may have been redirected outside the project (or blocked/rejected); "
				+ "changes may remain unsaved or have landed at another location. Check the scene "
				+ "path and any external copy before retrying."
			) % scene_path,
		}
	var pre_edited: Array = snapshot.get("edited_resources", [])
	if not pre_edited.is_empty():
		var still_edited := edited_resource_paths(root, scene_path)
		var edited_states: Dictionary = snapshot.get("edited_resource_states", {})
		for raw in pre_edited:
			var res_path := str(raw)
			if res_path in still_edited:
				return {
					"ok": false,
					"error": "INTERNAL_ERROR",
					"hint": (
						"Scene '%s' was written, but resource '%s' was not saved (still marked edited in the editor)."
						% [scene_path, res_path]
					),
				}
			var pre_res_state: Dictionary = edited_states.get(res_path, {})
			var post_res_state := file_state(res_path)
			if not bool(post_res_state.get("exists", false)) or bool(post_res_state.get("is_dir", false)):
				return {
					"ok": false,
					"error": "INTERNAL_ERROR",
					"hint": (
						"Scene '%s' was written, but resource '%s' was not saved (missing or not a regular file)."
						% [scene_path, res_path]
					),
				}
			if bool(pre_res_state.get("exists", false)) and str(post_res_state.get("md5", "")) == str(pre_res_state.get("md5", "")):
				return {
					"ok": false,
					"error": "INTERNAL_ERROR",
					"hint": (
						"Scene '%s' was written, but resource '%s' was not updated on disk."
						% [scene_path, res_path]
					),
				}
	return {
		"ok": true,
		"changed": changed,
		"state": post_state,
		"unsaved": unsaved_report(root, scene_path),
	}
