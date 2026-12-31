@tool
extends SceneTree
## Headless behavior test for the overwrite confirm guards on file-writing
## handlers (create_scene/theme/tileset/mesh_library/material, import_asset).
##
## Run via: godot --headless --path godot/ --script res://tests/overwrite_confirm_smoke.gd
## Seeds existing files under res:// and asserts every overwrite-capable handler
## refuses without confirm=true, names `confirm`, and leaves the file untouched.
## Prints OVERWRITE_CONFIRM_TEST_OK.

const Router := preload("res://addons/godot_mcp/command_router.gd")

var _created: Array[String] = []


func _initialize() -> void:
	var failures: Array[String] = []
	var suffix := "%d_%d" % [OS.get_process_id(), Time.get_ticks_usec()]
	var scene_path := "res://mcp_overwrite_confirm_%s.tscn" % suffix
	var theme_path := "res://mcp_overwrite_confirm_%s.tres" % suffix
	var tileset_path := "res://mcp_overwrite_confirm_tileset_%s.tres" % suffix
	var mesh_path := "res://mcp_overwrite_confirm_mesh_%s.tres" % suffix
	var material_path := "res://mcp_overwrite_confirm_mat_%s.tres" % suffix
	var import_target := "res://mcp_overwrite_confirm_import_%s.png" % suffix
	var marker := "sentinel-%s" % suffix
	var seeded: Array[String] = [
		scene_path, theme_path, tileset_path, mesh_path, material_path, import_target,
	]
	for path: String in seeded:
		_write(path, marker)

	var router := Router.new()
	var cases: Array = [
		["cmd_create_scene", {"root_type": "Node", "scene_path": scene_path}, scene_path],
		["cmd_create_theme", {"node_path": ".", "save_path": theme_path}, theme_path],
		["cmd_create_tileset", {"save_path": tileset_path}, tileset_path],
		["cmd_create_mesh_library", {"save_path": mesh_path}, mesh_path],
		["cmd_create_material_from_textures", {"path": material_path}, material_path],
		[
			"cmd_import_asset",
			{"source": "res://project.godot", "target_path": import_target, "overwrite": true},
			import_target,
		],
	]
	for c: Array in cases:
		var command: String = c[0]
		var params: Dictionary = c[1]
		var path: String = c[2]
		var body: Dictionary = router.call("handle", {
			"id": "1", "command": command, "params": params,
		})
		if body.get("ok") != false or str(body.get("error", "")) != "PRECONDITION_FAILED":
			failures.append(
				"%s without confirm: expected PRECONDITION_FAILED, got %s" % [command, str(body)]
			)
		elif str(body.get("required", "")) != "confirm":
			failures.append(
				"%s without confirm: required should be 'confirm', got %s"
				% [command, str(body)]
			)
		if not FileAccess.file_exists(path) or FileAccess.get_file_as_string(path) != marker:
			failures.append("%s without confirm modified '%s'" % [command, path])
	router.dispose()

	for path: String in _created:
		DirAccess.remove_absolute(ProjectSettings.globalize_path(path))

	if failures.is_empty():
		print("OVERWRITE_CONFIRM_TEST_OK")
		quit(0)
	else:
		for f: String in failures:
			printerr("FAIL: %s" % f)
		print("OVERWRITE_CONFIRM_TEST_FAIL")
		quit(1)


func _write(path: String, text: String) -> void:
	_created.append(path)
	var file := FileAccess.open(path, FileAccess.WRITE)
	assert(file != null, "fixture write failed for '%s' (error %d)" % [path, FileAccess.get_open_error()])
	if file == null:
		return
	file.store_string(text)
	file.close()
