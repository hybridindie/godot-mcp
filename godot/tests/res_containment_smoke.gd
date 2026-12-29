@tool
extends SceneTree
## Headless behavior test for addon-side res:// containment (issue #909).
##
## Run via: godot --headless --path godot/ --script res://tests/res_containment_smoke.gd
## Pins: MCPPaths.res_path_error (and MCPHelpers.res_path_error, which
## delegates) refuses a res:// path that escapes the project root (traversal at
## any depth, absolute, backslash, Windows drive, wrong scheme) and accepts a
## contained one (including a harmless `a/../b`); and EVERY path-taking handler
## refuses an escaping path with VALIDATION_ERROR before touching the
## filesystem. The table below names each command + param key, so deleting one
## handler's check fails this smoke. Prints RES_CONTAINMENT_TEST_OK, quits 0 on
## success.

const Router := preload("res://addons/godot_mcp/command_router.gd")

## Helper-only escaping paths (no file behind them). The even-count `..` forms
## are the ones an engine-version-dependent simplify_path collapses to a
## contained path, so the normaliser must catch them on its own.
const HELPER_ESCAPING := [
	"res://..",
	"res://../x.gd",
	"res://../../x.gd",
	"res://a/../../x.gd",
	"res://a/../../../x.gd",
	"res://a/b/../../../../x.gd",
	"res:///abs/x.gd",
	"res://C:/x.gd",
	"res://C:x.gd",
	"res://c:x.gd",
	"res://a:b.gd",
	"res://ab:c.gd",
	"res://./C:/x.gd",
	"res://a/../C:/x.gd",
	"res://a/C:/x.gd",
	"res://.. /x.gd",
	"res://a/.. /x.gd",
	"res://project.godot.",
	"res://dir /x.gd",
	"res://a\\..\\..\\x.gd",
	"user://x.gd",
	"/etc/x",
	"",
	"res:",
	"RES://x",
	"res://a//..//../x",
	"res://./../x",
	"res://CON.gd",
	"res://sub/nul",
	"res://COM1.txt",
]
const HELPER_CONTAINED := [
	"res://",
	"res://a.gd",
	"res://a/b/c.tscn",
	"res://a/../b.gd",
	"res://./x.gd",
	"res://a//b.gd",
	"res://a/b/../../c.gd",
	"res://a/..",
]

const ICON := "res://addons/godot_mcp/icon.png"

## Every path-taking command: [command, param key, extension, extra params].
## Extension "/" marks a directory param. Extras satisfy the checks that run
## before or alongside the path guard so only containment decides the result.
const COMMANDS := [
	["cmd_delete_resource_file", "path", ".gd", {}],
	["cmd_move_resource_file", "path", ".gd", {"new_path": "res://mcp_containment_moved.gd"}],
	["cmd_move_resource_file", "new_path", ".gd", {"path": "res://mcp_containment_missing.gd"}],
	["cmd_path_to_uid", "path", ".gd", {}],
	["cmd_get_filesystem_tree", "directory", "/", {}],
	["cmd_search_files", "directory", "/", {"pattern": "*"}],
	["cmd_read_script", "script_path", ".gd", {}],
	["cmd_list_scripts", "directory", "/", {}],
	["cmd_write_script", "script_path", ".gd", {"content": "extends Node\n"}],
	["cmd_patch_script", "script_path", ".gd", {"find": "probe", "replace": "patched"}],
	["cmd_create_shader", "shader_path", ".gdshader", {"code": "shader_type spatial;\n"}],
	["cmd_read_shader", "shader_path", ".gdshader", {}],
	["cmd_assign_shader_material", "shader_path", ".gdshader", {"node_path": "."}],
	["cmd_create_visual_shader", "path", ".tres", {"name": "probe"}],
	["cmd_add_shader_node", "shader_path", ".tres", {"node_id": 2, "type": "VisualShaderNodeColorConstant"}],
	["cmd_connect_shader_nodes", "shader_path", ".tres", {"from_node": 2, "from_port": 0, "to_node": 0, "to_port": 0}],
	["cmd_set_shader_node_param", "shader_path", ".tres", {"node_id": 2, "property": "constant", "value": 1}],
	["cmd_read_visual_shader", "shader_path", ".tres", {}],
	["cmd_create_shader_group", "shader_path", ".tres", {"name": "g", "node_id": 2}],
	["cmd_rename_shader_group", "shader_path", ".tres", {"name": "g", "node_id": 2}],
	["cmd_remove_shader_group", "shader_path", ".tres", {"node_id": 2}],
	["cmd_add_shader_group_node", "shader_path", ".tres", {"group_node_id": 2, "node_id": 2, "type": "VisualShaderNodeColorConstant"}],
	["cmd_remove_shader_group_node", "shader_path", ".tres", {"group_node_id": 2, "node_id": 2}],
	["cmd_import_asset", "target_path", ".png", {"source": ICON}],
	["cmd_get_import_status", "target_path", ".png", {}],
	["cmd_create_material_from_textures", "path", ".tres", {}],
	["cmd_create_material_from_textures", "albedo", ".png", {"path": "res://mcp_containment_mat.tres"}],
	["cmd_create_material_from_textures", "normal", ".png", {"path": "res://mcp_containment_mat.tres"}],
	["cmd_create_material_from_textures", "roughness", ".png", {"path": "res://mcp_containment_mat.tres"}],
	["cmd_create_material_from_textures", "metallic", ".png", {"path": "res://mcp_containment_mat.tres"}],
	["cmd_create_material_from_textures", "ao", ".png", {"path": "res://mcp_containment_mat.tres"}],
	["cmd_create_material_from_textures", "emission", ".png", {"path": "res://mcp_containment_mat.tres"}],
	["cmd_get_dependencies", "path", ".tscn", {}],
	["cmd_create_mesh_library", "save_path", ".tres", {}],
	["cmd_add_mesh_library_item", "library_path", ".tres", {"mesh_type": "BoxMesh"}],
	["cmd_add_mesh_library_item", "mesh_path", ".tres", {"library_path": "res://mcp_containment_missing.tres"}],
	["cmd_create_tileset", "save_path", ".tres", {}],
	["cmd_add_tileset_atlas_source", "tileset_path", ".tres", {"texture_path": ICON}],
	["cmd_add_tileset_atlas_source", "texture_path", ".png", {"tileset_path": "res://mcp_containment_missing.tres"}],
	["cmd_create_tile", "tileset_path", ".tres", {"source_id": 0, "atlas_coords": [0, 0]}],
	["cmd_run_project_tool", "script", ".gd", {"function": "run"}],
	["cmd_play_scene", "scene_path", ".tscn", {}],
	["cmd_close_scene", "scene_path", ".tscn", {}],
	["cmd_open_scene", "scene_path", ".tscn", {}],
	["cmd_reload_scene", "scene_path", ".tscn", {"confirm": true}],
	["cmd_instance_scene", "scene_path", ".tscn", {"parent_path": "."}],
	["cmd_extract_scene", "scene_path", ".tscn", {"node_path": "."}],
	["cmd_create_theme", "save_path", ".tres", {}],
	["cmd_read_resource", "resource_path", ".tres", {}],
	["cmd_create_resource", "resource_path", ".tres", {"type": "Resource"}],
	["cmd_set_resource_property", "resource_path", ".tres", {"property": "resource_name", "value": "x"}],
	["cmd_register_autoload", "path", ".gd", {"name": "McpContainmentProbe"}],
	["cmd_add_audio_player", "stream_path", ".wav", {"parent_path": "."}],
	["cmd_set_breakpoint", "path", ".gd", {"line": 1}],
	["cmd_remove_breakpoint", "path", ".gd", {"line": 1}],
	["cmd_attach_script", "script_path", ".gd", {"node_path": "."}],
	["cmd_create_scene", "scene_path", ".tscn", {"root_type": "Node"}],
	["cmd_compose_node", "script_path", ".gd", {"node_type": "Node", "name": "Probe"}],
]

const PROBE_TEXT := "probe\n"
const PROBE_RESOURCE := "[gd_resource type=\"Resource\" format=3]\n\n[resource]\n"

const PROJECT_FILE := "res://project.godot"

## The scene_session guards and the move guard name the failing param in
## `required`; the other handlers' guards pass the hint alone.
const REQUIRED_NAMED := [
	"cmd_close_scene", "cmd_open_scene", "cmd_reload_scene", "cmd_instance_scene",
	"cmd_extract_scene", "cmd_move_resource_file",
]

var _probe_dir := ""
## Files this run created under the probe dir; _cleanup deletes only these, so a
## concurrent run (another worktree, a shared CI cache) is never disturbed.
var _created: Array[String] = []
## _write failures, reported by _cleanup: a seed that never landed must fail as
## a test-setup error, not surface as a false containment regression.
var _setup_errors: Array[String] = []
## project.godot's bytes before the run, restored before quitting so a regressed
## guard (e.g. cmd_register_autoload's ProjectSettings.save fallback) cannot
## leave the tracked file modified.
var _project_bytes := PackedByteArray()


func _initialize() -> void:
	var failures: Array[String] = []
	_project_bytes = FileAccess.get_file_as_bytes(PROJECT_FILE)
	# Per-run probe root: pid + a microsecond clock + a random suffix, so two
	# concurrent runs on one machine never share (or delete) each other's probes.
	_probe_dir = OS.get_cache_dir().path_join("mcp_res_containment_%d_%d_%d" % [OS.get_process_id(), Time.get_ticks_usec(), randi()])
	DirAccess.make_dir_recursive_absolute(_probe_dir)
	var router := Router.new()
	_test_helper(failures)
	_test_handlers(router, failures)
	_test_cross_scene(router, failures)
	_test_compose_child(router, failures)
	_test_move_required(router, failures)
	_test_contained(router, failures)
	_test_import_source(router, failures)
	_test_assign_shader_extension(router, failures)
	_test_optional_passthrough(router, failures)
	_test_object_from_json(failures)
	_test_symlinks(router, failures)
	_cleanup(failures)

	if failures.is_empty():
		print("RES_CONTAINMENT_TEST_OK")
		quit(0)
	else:
		for f in failures:
			printerr("FAIL: %s" % f)
		print("RES_CONTAINMENT_TEST_FAIL")
		quit(1)


func _test_helper(failures: Array[String]) -> void:
	# Held as plain Scripts so a missing helper fails the test, not the parse.
	for script_path: String in ["res://addons/godot_mcp/mcp_paths.gd", "res://addons/godot_mcp/mcp_helpers.gd"]:
		if not ResourceLoader.exists(script_path):
			failures.append("helper: %s is missing" % script_path)
			continue
		var script: Script = load(script_path)
		if not _has_static(script, "res_path_error"):
			failures.append("helper: %s has no res_path_error" % script_path)
			continue
		for bad: String in HELPER_ESCAPING:
			var hint: String = script.call("res_path_error", bad)
			if hint.is_empty():
				failures.append("helper %s: '%s' should be refused" % [script_path.get_file(), bad])
		for good: String in HELPER_CONTAINED:
			var hint: String = script.call("res_path_error", good)
			if not hint.is_empty():
				failures.append("helper %s: '%s' should be accepted, got '%s'" % [script_path.get_file(), good, hint])
		# The escape hint is specific, so the handlers can pass it through.
		var escape_hint: String = script.call("res_path_error", "res://../../x.gd")
		if not escape_hint.contains("escapes the project root"):
			failures.append("helper %s: hint should say 'escapes the project root', got '%s'" % [script_path.get_file(), escape_hint])


func _has_static(script: Script, method: String) -> bool:
	for m: Dictionary in script.get_script_method_list():
		if str(m.get("name", "")) == method:
			return true
	return false


## The escaping forms for one probe: [res:// path, absolute probe file or ""].
## The `..` forms resolve (through Godot's res:// mapping) to a probe under the
## user cache dir, so a missing check would really touch that file.
func _escaping_paths(ext: String) -> Array:
	var project := ProjectSettings.globalize_path("res://")
	var ups := ""
	for _part: String in project.split("/", false):
		ups += "../"
	var is_dir := ext == "/"
	var file_name := "" if is_dir else "mcp_containment_probe" + ext
	var target := _probe_dir if is_dir else _probe_dir.path_join(file_name)
	var probe := "" if is_dir else target
	var rel := ups + target.trim_prefix("/")
	var suffix := "" if is_dir else ext
	return [
		["res://" + rel, probe],
		["res://a/../" + rel, probe],
		["res://a/b/../../" + rel, probe],
		["res://" + target, ""],
		["res://a\\..\\..\\probe" + suffix, ""],
		["res://C:probe" + suffix, ""],
	]


func _test_handlers(router: RefCounted, failures: Array[String]) -> void:
	for c: Array in COMMANDS:
		var command: String = c[0]
		var key: String = c[1]
		var ext: String = c[2]
		var extras: Dictionary = c[3]
		for pair: Array in _escaping_paths(ext):
			var path: String = pair[0]
			var probe: String = pair[1]
			# Seed the probe so a missing check that deletes, moves, overwrites
			# or reads it is caught by the content check below.
			if probe != "":
				_write(probe, PROBE_TEXT)
			var params: Dictionary = extras.duplicate()
			params[key] = path
			var body: Dictionary = router.call("handle", {"id": "1", "command": command, "params": params})
			var label := "%s(%s='%s')" % [command, key, path]
			if body.get("ok") != false or str(body.get("error", "")) != "VALIDATION_ERROR":
				failures.append("%s: expected VALIDATION_ERROR, got %s" % [label, str(body)])
			elif not str(body.get("hint", "")).contains("res://"):
				failures.append("%s: hint should name the res:// rule, got '%s'" % [label, str(body.get("hint", ""))])
			elif command in REQUIRED_NAMED and str(body.get("required", "")) != key:
				failures.append("%s: required should be '%s', got %s" % [label, key, str(body)])
			if probe != "":
				if not FileAccess.file_exists(probe):
					failures.append("%s: removed a file outside the project" % label)
				elif FileAccess.get_file_as_string(probe) != PROBE_TEXT:
					failures.append("%s: rewrote a file outside the project" % label)
				DirAccess.remove_absolute(probe)


## cross_scene_set_property reports per-scene errors inside an ok envelope.
func _test_cross_scene(router: RefCounted, failures: Array[String]) -> void:
	for pair: Array in _escaping_paths(".tscn"):
		var path: String = pair[0]
		var body: Dictionary = router.call("handle", {
			"id": "3", "command": "cmd_cross_scene_set_property",
			"params": {"scenes": [path], "type": "Node", "property": "name", "value": "x"},
		})
		var result: Dictionary = body.get("result", {}) if body.get("result") is Dictionary else {}
		var results: Array = result.get("results", [])
		var first: Dictionary = results[0] if not results.is_empty() else {}
		if str(first.get("error", "")).is_empty() or int(first.get("modified", -1)) != 0:
			failures.append("cmd_cross_scene_set_property('%s'): expected a per-scene refusal, got %s" % [path, str(body)])
		elif not str(first.get("hint", "")).contains("res://"):
			failures.append("cmd_cross_scene_set_property('%s'): hint should name the res:// rule, got %s" % [path, str(first)])


## cmd_compose_node validates every child's script_path up front (and _build_node
## re-asserts it at the load sink), so an escaping child path with a clean root
## must still be refused before ResourceLoader sees it.
func _test_compose_child(router: RefCounted, failures: Array[String]) -> void:
	for pair: Array in _escaping_paths(".gd"):
		var path: String = pair[0]
		var probe: String = pair[1]
		if probe != "":
			_write(probe, PROBE_TEXT)
		var body: Dictionary = router.call("handle", {
			"id": "4", "command": "cmd_compose_node",
			"params": {
				"node_type": "Node", "name": "Probe",
				"children": [{"node_type": "Node", "name": "C", "script_path": path}],
			},
		})
		var label := "cmd_compose_node(children[0].script_path='%s')" % path
		if body.get("ok") != false or str(body.get("error", "")) != "VALIDATION_ERROR":
			failures.append("%s: expected VALIDATION_ERROR, got %s" % [label, str(body)])
		elif not str(body.get("hint", "")).contains("res://"):
			failures.append("%s: hint should name the res:// rule, got '%s'" % [label, str(body.get("hint", ""))])
		if probe != "":
			DirAccess.remove_absolute(probe)


## cmd_move_resource_file names the parameter that failed in `required`, for
## both the scheme check and the containment check, and forwards the helper's
## specific hint (one check, one hint).
func _test_move_required(router: RefCounted, failures: Array[String]) -> void:
	var good := "res://mcp_containment_missing.gd"
	var cases := [
		[{"path": good, "new_path": "/tmp/mcp_containment_out.gd"}, "new_path"],
		[{"path": good, "new_path": "user://mcp_containment_out.gd"}, "new_path"],
		[{"path": good, "new_path": "res://../mcp_containment_out.gd"}, "new_path"],
		[{"path": "/tmp/mcp_containment_in.gd", "new_path": "res://mcp_containment_out.gd"}, "path"],
		[{"path": "res://../mcp_containment_in.gd", "new_path": "res://mcp_containment_out.gd"}, "path"],
	]
	for c: Array in cases:
		var params: Dictionary = c[0]
		var want: String = c[1]
		var body: Dictionary = router.call("handle", {"id": "5", "command": "cmd_move_resource_file", "params": params})
		var label := "cmd_move_resource_file(%s)" % str(params)
		if str(body.get("error", "")) != "VALIDATION_ERROR":
			failures.append("%s: expected VALIDATION_ERROR, got %s" % [label, str(body)])
		elif str(body.get("required", "")) != want:
			failures.append("%s: required should be '%s', got %s" % [label, want, str(body)])
		elif str(body.get("hint", "")) != MCPPaths.res_path_error(str(params[want])):
			failures.append("%s: hint should be the helper's '%s', got %s" % [label, MCPPaths.res_path_error(str(params[want])), str(body)])


## Contained-but-missing paths pass validation and reach the existence check
## (accepted as before, no editor access needed).
func _test_contained(router: RefCounted, failures: Array[String]) -> void:
	var cases := [
		["cmd_delete_resource_file", {"path": "res://a/../mcp_containment_missing.gd"}],
		["cmd_read_script", {"script_path": "res://a/../mcp_containment_missing.gd"}],
		["cmd_read_shader", {"shader_path": "res://a/../mcp_containment_missing.gdshader"}],
		["cmd_read_resource", {"resource_path": "res://a/../mcp_containment_missing.tres"}],
	]
	for c: Array in cases:
		var body: Dictionary = router.call("handle", {"id": "2", "command": c[0], "params": c[1]})
		if str(body.get("error", "")) != "RESOURCE_NOT_FOUND":
			failures.append("%s contained path: expected RESOURCE_NOT_FOUND, got %s" % [c[0], str(body)])


## cmd_import_asset's `source` may be a real absolute path outside the project
## (that is the feature), but a res:// source is a project path and must be
## contained: an escaping one is refused before anything is copied in.
func _test_import_source(router: RefCounted, failures: Array[String]) -> void:
	var target := "res://mcp_containment_import_%d.png" % OS.get_process_id()
	for pair: Array in _escaping_paths(".png"):
		var path: String = pair[0]
		var probe: String = pair[1]
		if probe != "":
			_write(probe, PROBE_TEXT)
		var body: Dictionary = router.call("handle", {
			"id": "6", "command": "cmd_import_asset",
			"params": {"source": path, "target_path": target},
		})
		var label := "cmd_import_asset(source='%s')" % path
		if body.get("ok") != false or str(body.get("error", "")) != "VALIDATION_ERROR":
			failures.append("%s: expected VALIDATION_ERROR, got %s" % [label, str(body)])
		elif not str(body.get("hint", "")).contains("res://"):
			failures.append("%s: hint should name the res:// rule, got '%s'" % [label, str(body.get("hint", ""))])
		if FileAccess.file_exists(target):
			failures.append("%s: copied a file from outside the project into %s" % [label, target])
			DirAccess.remove_absolute(ProjectSettings.globalize_path(target))
		if probe != "":
			DirAccess.remove_absolute(probe)


## cmd_assign_shader_material refuses a non-shader path with VALIDATION_ERROR
## up front, like its read/create siblings, instead of a later RESOURCE_NOT_FOUND.
func _test_assign_shader_extension(router: RefCounted, failures: Array[String]) -> void:
	for path: String in ["", "res://mcp_containment_missing.png", "res://mcp_containment_missing"]:
		var body: Dictionary = router.call("handle", {
			"id": "7", "command": "cmd_assign_shader_material",
			"params": {"node_path": ".", "shader_path": path},
		})
		var label := "cmd_assign_shader_material(shader_path='%s')" % path
		if str(body.get("error", "")) != "VALIDATION_ERROR" or str(body.get("required", "")) != "shader_path":
			failures.append("%s: expected VALIDATION_ERROR naming shader_path, got %s" % [label, str(body)])


## optional_res_path_error passes "" ("not specified") and uid:// through
## unchecked; a handler then refuses a bogus uid at its existence check, not
## as a containment error.
func _test_optional_passthrough(router: RefCounted, failures: Array[String]) -> void:
	for path: String in ["", "uid://bogus", "uid://b1234567890"]:
		for script_path: String in ["res://addons/godot_mcp/mcp_paths.gd", "res://addons/godot_mcp/mcp_helpers.gd"]:
			var script: Script = load(script_path)
			var hint: String = script.call("optional_res_path_error", path)
			if not hint.is_empty():
				failures.append("%s optional_res_path_error('%s'): expected passthrough, got '%s'" % [script_path.get_file(), path, hint])
	for escaping: String in ["res://../x.gd", "user://x.gd"]:
		if MCPPaths.optional_res_path_error(escaping).is_empty():
			failures.append("optional_res_path_error('%s'): should still refuse" % escaping)
	var body: Dictionary = router.call("handle", {"id": "8", "command": "cmd_open_scene", "params": {"scene_path": "uid://bogus"}})
	if str(body.get("error", "")) != "RESOURCE_NOT_FOUND":
		failures.append("cmd_open_scene(scene_path='uid://bogus'): expected RESOURCE_NOT_FOUND, got %s" % str(body))


## The Object-property sink (cmd_set_node_property values, cmd_compose_node /
## cmd_batch_create_nodes properties) loads a res:// value through
## MCPTypeCoerce.object_from_json. The probe is a loadable resource, so a
## missing check would return ok with the outside resource loaded.
##
## Pinned at the coercion leaf, not through router.handle: every command that
## reaches this sink (set_node_property, compose_node, batch_create_nodes)
## refuses first with "No scene is open", and a --script SceneTree run has no
## edited scene. Those handlers have no other res:// load of the value; the
## live-editor e2e suite covers the command wiring.
func _test_object_from_json(failures: Array[String]) -> void:
	for pair: Array in _escaping_paths(".tres"):
		var path: String = pair[0]
		var probe: String = pair[1]
		if probe != "":
			_write(probe, PROBE_RESOURCE)
		var coerced: Dictionary = MCPTypeCoerce.object_from_json(path)
		var label := "object_from_json('%s')" % path
		if coerced.get("ok") != false or str(coerced.get("error", "")) != "VALIDATION_ERROR":
			failures.append("%s: expected VALIDATION_ERROR, got %s" % [label, str(coerced)])
		elif not str(coerced.get("hint", "")).contains("res://"):
			failures.append("%s: hint should name the res:// rule, got '%s'" % [label, str(coerced.get("hint", ""))])
		if probe != "":
			if FileAccess.get_file_as_string(probe) != PROBE_RESOURCE:
				failures.append("%s: touched a file outside the project" % label)
			DirAccess.remove_absolute(probe)


## A symlink inside the project can point outside it; the helper must refuse
## the path (and every handler that routes through it).
func _test_symlinks(router: RefCounted, failures: Array[String]) -> void:
	var target_name := "symlink_target.gd"
	var target_abs := _probe_dir.path_join(target_name)
	_write(target_abs, PROBE_TEXT)
	var suffix := "%d_%d" % [OS.get_process_id(), Time.get_ticks_usec()]
	var file_link_name := "mcp_containment_link_%s.gd" % suffix
	var dir_link_name := "mcp_containment_link_dir_%s" % suffix
	var root_dir := DirAccess.open("res://")
	if root_dir == null:
		failures.append("symlink: could not open res://")
		return
	var file_created := root_dir.create_link(target_abs, file_link_name) == OK
	var dir_created := root_dir.create_link(_probe_dir, dir_link_name) == OK
	if file_created:
		var file_path := "res://" + file_link_name
		var hint := MCPPaths.res_path_error(file_path)
		if hint.is_empty() or not hint.contains("res://"):
			failures.append("symlink file '%s': expected refusal, got '%s'" % [file_path, hint])
		var body: Dictionary = router.call("handle", {
			"id": "9", "command": "cmd_read_script", "params": {"script_path": file_path},
		})
		if body.get("ok") != false or str(body.get("error", "")) != "VALIDATION_ERROR":
			failures.append("symlink file '%s': expected VALIDATION_ERROR, got %s" % [file_path, str(body)])
		DirAccess.remove_absolute(ProjectSettings.globalize_path(file_path))
	if dir_created:
		var dir_path := "res://" + dir_link_name
		var child_path := dir_path + "/" + target_name
		var hint_dir := MCPPaths.res_path_error(child_path)
		if hint_dir.is_empty() or not hint_dir.contains("res://"):
			failures.append("symlink dir '%s': expected refusal, got '%s'" % [dir_path, hint_dir])
		var hint_dotdot := MCPPaths.res_path_error(dir_path + "/../escape.gd")
		if hint_dotdot.is_empty() or not hint_dotdot.contains("res://"):
			failures.append(
				"symlink dir '%s/../': expected refusal before .. collapse, got '%s'"
				% [dir_path, hint_dotdot]
			)
		var body: Dictionary = router.call("handle", {
			"id": "10", "command": "cmd_search_files",
			"params": {"directory": dir_path, "pattern": "*"},
		})
		if body.get("ok") != false or str(body.get("error", "")) != "VALIDATION_ERROR":
			failures.append("symlink dir '%s': expected VALIDATION_ERROR, got %s" % [dir_path, str(body)])
		var escaping_source := dir_path + "/../" + _probe_dir.get_file() + "/" + target_name
		var import_target := "res://mcp_containment_uid_import_%s.png" % suffix
		var import_body: Dictionary = router.call("handle", {
			"id": "12", "command": "cmd_import_asset",
			"params": {"source": escaping_source, "target_path": import_target, "overwrite": true},
		})
		if import_body.get("ok") != false or str(import_body.get("error", "")) != "VALIDATION_ERROR":
			failures.append(
				"symlink+.. import source '%s': expected VALIDATION_ERROR, got %s"
				% [escaping_source, str(import_body)]
			)
		if FileAccess.file_exists(import_target):
			failures.append("symlink+.. import source copied an outside file into the project")
			DirAccess.remove_absolute(ProjectSettings.globalize_path(import_target))
		var tree_body: Dictionary = router.call("handle", {
			"id": "11", "command": "cmd_get_filesystem_tree",
			"params": {"directory": "res://", "max_depth": 1},
		})
		var tree: Dictionary = tree_body.get("result", {}).get("tree", {}) if tree_body.get("result") is Dictionary else {}
		for child in tree.get("children", []):
			if child is Dictionary and str(child.get("path", "")) == dir_path:
				failures.append("symlink dir '%s' appeared in filesystem tree" % dir_path)
		var external_ref := _probe_dir.path_join("external_ref.gd")
		_write(external_ref, "const A = \"res://moved_probe.gd\"\n")
		var remap: Script = load("res://addons/godot_mcp/mcp_fs_remap.gd")
		var refs: Array = remap.call("find_referencing_files", "res://moved_probe.gd", "")
		for ref in refs:
			if str(ref).contains(dir_link_name):
				failures.append("symlink dir '%s' leaked into referencing files: %s" % [dir_path, str(ref)])
		DirAccess.remove_absolute(ProjectSettings.globalize_path(dir_path))
	# uid:// must resolve through the UID database and be containment-checked.
	var outside_id := ResourceUID.create_id()
	ResourceUID.add_id(outside_id, target_abs)
	var outside_uid := ResourceUID.id_to_text(outside_id)
	var uid_hint := MCPPaths.optional_res_path_error(outside_uid)
	if uid_hint.is_empty() or not uid_hint.contains("res://"):
		failures.append("uid mapping outside project '%s': expected refusal, got '%s'" % [outside_uid, uid_hint])
	var inside_id := ResourceUID.create_id()
	ResourceUID.add_id(inside_id, PROJECT_FILE)
	var inside_uid := ResourceUID.id_to_text(inside_id)
	var inside_hint := MCPPaths.optional_res_path_error(inside_uid)
	if not inside_hint.is_empty():
		failures.append("uid mapping inside project '%s': expected acceptance, got '%s'" % [inside_uid, inside_hint])


func _cleanup(failures: Array[String]) -> void:
	if FileAccess.get_file_as_bytes(PROJECT_FILE) != _project_bytes:
		failures.append("project.godot was modified by an escaping path; restored")
		var f := FileAccess.open(PROJECT_FILE, FileAccess.WRITE)
		if f != null:
			f.store_buffer(_project_bytes)
			f.close()
	for path: String in _created:
		if FileAccess.file_exists(path):
			DirAccess.remove_absolute(path)
	# Only empties are removed: this run's dir holds nothing it did not create.
	DirAccess.remove_absolute(_probe_dir)
	failures.append_array(_setup_errors)


func _write(abs_path: String, text: String) -> void:
	if not DirAccess.dir_exists_absolute(_probe_dir):
		DirAccess.make_dir_recursive_absolute(_probe_dir)
	var f := FileAccess.open(abs_path, FileAccess.WRITE)
	if f == null:
		_setup_errors.append("setup: could not write probe '%s' (error %d)" % [abs_path, FileAccess.get_open_error()])
		return
	f.store_string(text)
	f.close()
	if not abs_path in _created:
		_created.append(abs_path)
