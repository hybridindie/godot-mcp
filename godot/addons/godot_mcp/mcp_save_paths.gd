@tool
class_name MCPSavePaths
extends RefCounted
## Save-path containment, project link policy, and resource-target discovery
## (#1056, #1057, #1064, #1067, #1068).
##
## Dependency-free leaf (only mcp_paths.gd): handlers and the transaction layer
## (mcp_save_guard.gd) can call it without an import cycle.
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
## The docs/site/architecture/safety.md section states the per-platform matrix.

const Paths := preload("./mcp_paths.gd")

# One project-wide link scan per command dispatch. The router opens/closes this
# window around handle(); saves within one command (save_all_scenes over several
# tabs, extract_scene's repeat preflights) share the scan, while every new
# command rescans. Outside a dispatch the scan is never cached, so direct
# helper calls always see the live tree.
static var _link_scan_active := false
static var _link_scan_valid := false
static var _link_scan_cached := ""


static func begin_dispatch() -> void:
	_link_scan_active = true
	_link_scan_valid = false
	_link_scan_cached = ""


static func end_dispatch() -> void:
	_link_scan_active = false
	_link_scan_valid = false
	_link_scan_cached = ""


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


static func is_dir(path: String) -> bool:
	return DirAccess.dir_exists_absolute(ProjectSettings.globalize_path(path))


## Strict project-wide link check (#1067/#1068): any symlink/junction anywhere in
## the project can redirect a save/autosave of an unreferenced or nested
## resource, so saves refuse the project while one exists. Cached for the
## duration of one router dispatch (see begin_dispatch/end_dispatch).
static func project_link_error() -> String:
	if _link_scan_active and _link_scan_valid:
		return _link_scan_cached
	var error := _scan_project_links()
	if _link_scan_active:
		_link_scan_cached = error
		_link_scan_valid = true
	return error


static func _scan_project_links() -> String:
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
	if is_dir(scene_path):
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
	if is_dir(scene_path):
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


## Resource paths referenced by the node tree itself (used by the "edited
## resources" unsaved report).
static func node_resource_paths(root: Node, scene_path: String = "") -> Array[String]:
	var found: Dictionary = {}
	_collect_node_resources(root, scene_path, found, 0)
	var paths: Array[String] = []
	for path in found.keys():
		paths.append(str(path))
	paths.sort()
	return paths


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
		if is_dir(resolved):
			return (
				"Scene '%s' references resource '%s' whose target is a directory; nothing was saved."
				% [scene_path, resource_path]
			)
	return ""


## "" when every resource target of the scene is contained, else a message
## naming the scene and offending resource.
static func scene_resources_error(scene_path: String, root: Node) -> String:
	return resource_target_error(scene_path, resources_for_scene(scene_path, root))
