@tool
class_name MCPSaveGuard
extends RefCounted
## Shared scene-save containment, post-save verification, and unsaved-content
## reporting (#1056, #1057, #1060, #1062, #1063, #1064).
##
## Dependency-free leaf (only mcp_paths.gd): handlers, the router helpers and
## the headless save smoke can all call it without an import cycle.
##
## What this does NOT protect against (#1064 residual TOCTOU):
## - A directory swapped to a link *after* the pre-save check and *reversed*
##   before the post-save check is indistinguishable from a normal save.
## - Godot's file API takes paths, not directory handles, so the write itself
##   cannot be pinned to the directory that was checked.
## - Resources saved alongside the scene are pre-checked; if one is redirected
##   during the write and restored before the post-check, it is not detected.
## - Code running inside the editor (@tool scripts, plugins) can write files by
##   itself and is outside this guard.
## - A crash during a save can leave temporary files behind; no cleanup runs.
## The docs/site/architecture/safety.md section states the per-platform matrix.

const Paths := preload("./mcp_paths.gd")

const LIMITATION_NOTE := (
	"Saved only confirms the scene file and the resources checked for this call; "
	+ "Godot's editor API has no complete list of unsaved resources, so changes "
	+ "to resources not referenced by this scene cannot be reported."
)


# -- path containment ---------------------------------------------------------

static func _global_root() -> String:
	var root := ProjectSettings.globalize_path("res://").replace("\\", "/")
	if not root.ends_with("/"):
		root += "/"
	return root


static func _abs_path(path: String) -> String:
	return ProjectSettings.globalize_path(path).replace("\\", "/")


static func _inside_project(path: String) -> bool:
	var root := _global_root()
	var abs := _abs_path(path)
	var is_windows := OS.get_name() == "Windows"
	if is_windows:
		root = root.to_lower()
		abs = abs.to_lower()
	return abs == root.trim_suffix("/") or abs.begins_with(root)


static func _is_dir(path: String) -> bool:
	return DirAccess.dir_exists_absolute(ProjectSettings.globalize_path(path))


## Strict project-wide link check (#1067/#1068): any symlink/junction anywhere in
## the project can redirect a save/autosave of an unreferenced or nested
## resource, so saves refuse the project tree while one exists.
static func project_link_error() -> String:
	var stack: Array[String] = ["res://"]
	while not stack.is_empty():
		var dir_path: String = stack.pop_back()
		var dir := DirAccess.open(dir_path)
		if dir == null:
			continue
		dir.list_dir_begin()
		var name := dir.get_next()
		while name != "":
			var full := dir_path.path_join(name)
			if dir.is_link(name):
				dir.list_dir_end()
				return (
					"Refusing save: project path '%s' is a symlink/junction; the "
					% full
					+ "project link policy rejects all links."
				)
			if dir.current_is_dir():
				stack.append(full)
			name = dir.get_next()
		dir.list_dir_end()
	return ""


## Shared scene-target validation: {"code": error_code, "message": hint} with
## empty values when safe. `for_write_new` allows a missing target
## (extract_scene's new prefab) while still refusing directories, escapes, and
## symlinked/junction components.
static func _scene_target_check(scene_path: String, for_write_new: bool) -> Dictionary:
	if scene_path.is_empty():
		return {
			"code": "PRECONDITION_FAILED",
			"message": "Scene has no file path yet (untitled scene); save it with a path first.",
		}
	var path_error := Paths.res_path_error(scene_path)
	if path_error != "":
		return {
			"code": "VALIDATION_ERROR",
			"message": "Scene '%s' cannot be saved: %s" % [scene_path, path_error],
		}
	if not _inside_project(scene_path):
		return {
			"code": "VALIDATION_ERROR",
			"message": (
				"Scene '%s' cannot be saved: its resolved path is outside the project root (res://)."
				% scene_path
			),
		}
	if _is_dir(scene_path):
		return {
			"code": "PRECONDITION_FAILED",
			"message": (
				"Scene '%s' cannot be saved: the target is a directory, not a scene file."
				% scene_path
			),
		}
	if not for_write_new and not FileAccess.file_exists(scene_path):
		return {
			"code": "PRECONDITION_FAILED",
			"message": (
				"Scene '%s' cannot be saved: the scene file is missing or cannot be resolved."
				% scene_path
			),
		}
	return {"code": "", "message": ""}


static func scene_target_error(scene_path: String, for_write_new: bool = false) -> String:
	return str(_scene_target_check(scene_path, for_write_new).get("message", ""))


static func scene_target_error_code(scene_path: String, for_write_new: bool = false) -> String:
	return str(_scene_target_check(scene_path, for_write_new).get("code", ""))


## #1064: re-check after the write. Any containment failure now is reported as
## an error that warns a file may have been written outside the project.
static func post_save_target_error(scene_path: String, noun: String = "Scene") -> String:
	if scene_path.is_empty():
		return ""
	var path_error := Paths.res_path_error(scene_path)
	if path_error != "" or not _inside_project(scene_path):
		return (
			"%s '%s' was saved, but its target now fails containment: %s A file may have been "
			+ "written outside the project. Check the external location and restore the project path."
		) % [noun, scene_path, path_error]
	if _is_dir(scene_path):
		return (
			"%s '%s' was not saved: its target is now a directory, not a scene file."
			% [noun, scene_path]
		)
	return ""


# -- resources that may be written with a scene (#1056) -----------------------

static func _resolve_uid(path: String) -> String:
	if not path.begins_with("uid://"):
		return path
	var id := ResourceUID.text_to_id(path)
	if id != -1 and ResourceUID.has_id(id):
		return ResourceUID.get_id_path(id)
	return ""


static func _add_resource_path(out: Dictionary, raw_path: String) -> void:
	if raw_path.is_empty():
		return
	var resolved := _resolve_uid(raw_path)
	if resolved.is_empty():
		# Keep an unresolved uid as a bad target so the caller refuses it.
		out[raw_path] = true
		return
	var container := resolved.get_slice("::", 0)
	if not container.is_empty():
		out[container] = true


static func _collect_resource_value(value: Variant, out: Dictionary, depth: int) -> void:
	if depth > 8:
		return
	if value is Resource:
		var resource := value as Resource
		if resource != null:
			_add_resource_path(out, resource.resource_path)
			for entry in resource.get_property_list():
				var usage := int(entry.get("usage", 0))
				if (usage & PROPERTY_USAGE_STORAGE) == 0:
					continue
				var prop_name := str(entry.get("name", ""))
				if prop_name == "script" or prop_name == "resource_path":
					continue
				var nested: Variant = resource.get(prop_name)
				if nested is Resource or nested is Array or nested is Dictionary:
					if nested != resource:
						_collect_resource_value(nested, out, depth + 1)
	elif value is Array:
		for item in (value as Array):
			_collect_resource_value(item, out, depth + 1)
	elif value is Dictionary:
		for key in (value as Dictionary):
			_collect_resource_value((value as Dictionary)[key], out, depth + 1)


static func _collect_node_resources(node: Node, scene_path: String, out: Dictionary, depth: int) -> void:
	if node == null or depth > 64:
		return
	if depth > 0 and not node.scene_file_path.is_empty() and node.scene_file_path != scene_path:
		_add_resource_path(out, node.scene_file_path)
	var script: Variant = node.get_script()
	if script is Resource:
		_add_resource_path(out, (script as Resource).resource_path)
	for entry in node.get_property_list():
		var usage := int(entry.get("usage", 0))
		if (usage & PROPERTY_USAGE_STORAGE) == 0:
			continue
		var prop_name := str(entry.get("name", ""))
		if prop_name == "script" or prop_name == "scene_file_path":
			continue
		var value: Variant = node.get(prop_name)
		if value is Resource or value is Array or value is Dictionary:
			_collect_resource_value(value, out, 0)
	for child in node.get_children():
		_collect_node_resources(child, scene_path, out, depth + 1)


static func _scene_text_attr(line: String, key: String) -> String:
	var needle := key + "=\""
	var start := line.find(needle)
	if start == -1:
		return ""
	start += needle.length()
	var end := line.find("\"", start)
	if end == -1:
		return ""
	return line.substr(start, end - start)


static func _collect_scene_file_resources(scene_path: String, out: Dictionary) -> void:
	if not scene_path.ends_with(".tscn") or not FileAccess.file_exists(scene_path):
		return
	var text := FileAccess.get_file_as_string(scene_path)
	for raw_line in text.split("\n"):
		var line := str(raw_line).strip_edges()
		if not line.begins_with("[ext_resource "):
			continue
		var path := _scene_text_attr(line, "path")
		if not path.is_empty():
			_add_resource_path(out, path)
		var uid := _scene_text_attr(line, "uid")
		if uid.begins_with("uid://"):
			_add_resource_path(out, uid)


## Every resource file a save of `scene_path` may write: resources referenced by
## the edited tree (scripts, instanced scenes, Resource properties), plus
## ext_resource entries written in a text scene. Excludes the scene itself.
static func resources_for_scene(scene_path: String, root: Node) -> Array[String]:
	var found: Dictionary = {}
	_collect_scene_file_resources(scene_path, found)
	if root != null:
		_collect_node_resources(root, scene_path, found, 0)
	found.erase(scene_path)
	var paths: Array[String] = []
	for path in found.keys():
		paths.append(str(path))
	paths.sort()
	return paths


static func resource_target_error(scene_path: String, resources: Array) -> String:
	for raw in resources:
		var resource_path := str(raw)
		var resolved := _resolve_uid(resource_path)
		if resolved.is_empty():
			return (
				"Scene '%s' references resource '%s' that cannot be resolved safely; nothing was saved."
				% [scene_path, resource_path]
			)
		var path_error := Paths.res_path_error(resolved)
		if path_error != "":
			return (
				"Scene '%s' references resource '%s' that cannot be written safely: %s Nothing was saved."
				% [scene_path, resource_path, path_error]
			)
		if not _inside_project(resolved):
			return (
				"Scene '%s' references resource '%s' whose resolved path is outside the project root (res://); nothing was saved."
				% [scene_path, resource_path]
			)
		if _is_dir(resolved):
			return (
				"Scene '%s' references resource '%s' whose target is a directory; nothing was saved."
				% [scene_path, resource_path]
			)
	return ""


## "" when every resource target of the scene is contained, else a message
## naming the scene and offending resource.
static func scene_resources_error(scene_path: String, root: Node) -> String:
	return resource_target_error(scene_path, resources_for_scene(scene_path, root))


# -- file state + unsaved content ---------------------------------------------

static func file_state(path: String) -> Dictionary:
	var exists := FileAccess.file_exists(path)
	var is_dir := _is_dir(path)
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
	var found: Dictionary = {}
	_collect_node_resources(root, scene_path, found, 0)
	for path in found.keys():
		var resource_path := str(path)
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
	var link_error := project_link_error()
	if link_error != "":
		return link_error
	var active_path := root.scene_file_path if root != null else ""
	if not active_path.is_empty():
		var active_error := scene_target_error(active_path)
		if active_error != "":
			return active_error
		var active_resources := resources_for_scene(active_path, root)
		var active_resource_error := resource_target_error(active_path, active_resources)
		if active_resource_error != "":
			return active_resource_error
	for raw in EditorInterface.get_open_scenes():
		var path := str(raw)
		if path.is_empty() or path == active_path:
			continue
		var target_error := scene_target_error(path)
		if target_error != "":
			return target_error
		var resource_error := resource_target_error(path, resources_for_scene(path, null))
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


# -- pre/post save transaction ------------------------------------------------

## Validate the scene target and its resource targets BEFORE any write.
## Returns {"ok": true, "snapshot": {...}} or a structured failure.
static func preflight_scene_save(scene_path: String, root: Node) -> Dictionary:
	var target_error := scene_target_error(scene_path)
	if target_error != "":
		return {
			"ok": false,
			"error": scene_target_error_code(scene_path),
			"hint": "%s Nothing was saved." % target_error,
			"required": "scene_path",
		}
	var resources := resources_for_scene(scene_path, root)
	var resource_error := resource_target_error(scene_path, resources)
	if resource_error != "":
		return {
			"ok": false,
			"error": "VALIDATION_ERROR",
			"hint": resource_error,
			"required": "resource_path",
		}
	var link_error := project_link_error()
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
	var post_target := post_save_target_error(scene_path)
	if post_target != "":
		return {"ok": false, "error": "VALIDATION_ERROR", "hint": post_target}
	for raw in snapshot.get("resources", []):
		var res_path := str(raw)
		var res_target := post_save_target_error(res_path, "Resource")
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
