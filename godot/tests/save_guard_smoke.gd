@tool
extends SceneTree
## Headless behavior test for MCPSaveGuard (#1056/#1057/#1060/#1064).
##
## Run via: godot --headless --path godot/ --script res://tests/save_guard_smoke.gd
## Exercises the dependency-free save guard: scene target containment (missing,
## directory, escaping, symlinked components), resource target containment from
## text ext_resource entries, pre-save target preflight, and post-save redirect
## detection ("may have been written outside"). Prints SAVE_GUARD_TEST_OK.
## Fixtures live in res:// (sibling-smoke convention); a crash before _cleanup
## can leave mcp_save_guard_* files behind for the next run to ignore/replace.

const Guard := preload("res://addons/godot_mcp/mcp_save_guard.gd")
const SavePaths := preload("res://addons/godot_mcp/mcp_save_paths.gd")

var _paths: Array[String] = []
var _dirs: Array[String] = []


func _initialize() -> void:
	var failures: Array[String] = []
	var suffix := "%d_%d" % [OS.get_process_id(), Time.get_ticks_usec()]
	var probe_file := "res://mcp_save_guard_probe_%s.tscn" % suffix
	var probe_dir := "res://mcp_save_guard_dir_%s" % suffix
	var scene_text := "[gd_scene format=3]\n\n[node name=\"Root\" type=\"Node\"]\n"
	_write(probe_file, scene_text)
	_make_dir(probe_dir)

	# Contained regular file accepted; missing / directory / escape refused and
	# the message names the scene.
	_expect(failures, "valid.empty", SavePaths.scene_target_error(probe_file), "")
	_expect(failures, "new.empty", SavePaths.scene_target_error("res://mcp_save_guard_new_%s.tscn" % suffix, true), "")
	var no_path := SavePaths.scene_target_error("")
	if not no_path.contains("no file path"):
		failures.append("no-path hint: %s" % no_path)
	var missing := SavePaths.scene_target_error("res://mcp_save_guard_missing_%s.tscn" % suffix)
	if not missing.contains("res://mcp_save_guard_missing_%s.tscn" % suffix):
		failures.append("missing should name scene: %s" % missing)
	if not missing.contains("missing"):
		failures.append("missing hint: %s" % missing)
	var dir_err := SavePaths.scene_target_error(probe_dir)
	if not dir_err.contains("directory"):
		failures.append("dir hint: %s" % dir_err)
	var escape := SavePaths.scene_target_error("res://../evil_%s.tscn" % suffix)
	if not escape.contains("escapes the project root"):
		failures.append("escape hint: %s" % escape)
	_expect(failures, "escape.code", SavePaths.scene_target_error_code("res://../evil_%s.tscn" % suffix), "VALIDATION_ERROR")
	_expect(failures, "nopath.code", SavePaths.scene_target_error_code(""), "PRECONDITION_FAILED")

	# #1056: ext_resource paths in a text scene are collected and checked; a
	# resource via res://../ is refused, a contained one accepted.
	var ext_scene := "res://mcp_save_guard_ext_%s.tscn" % suffix
	_write(ext_scene, "[gd_scene load_steps=2 format=3]\n\n[ext_resource type=\"Resource\" path=\"res://../evil_%s.tres\" id=\"1\"]\n\n[node name=\"Root\" type=\"Node\"]\n" % suffix)
	var resources := SavePaths.resources_for_scene(ext_scene, null)
	if not resources.has("res://../evil_%s.tres" % suffix):
		failures.append("ext_resource not collected: %s" % str(resources))
	var res_err := SavePaths.resource_target_error(ext_scene, resources)
	if res_err.is_empty() or not res_err.contains("evil_%s.tres" % suffix) or not res_err.contains(ext_scene):
		failures.append("external resource should be refused naming scene+resource: %s" % res_err)
	var valid_scene := "res://mcp_save_guard_valid_%s.tscn" % suffix
	_write(valid_scene, "[gd_scene load_steps=2 format=3]\n\n[ext_resource type=\"Resource\" path=\"res://project.godot\" id=\"1\"]\n\n[node name=\"Root\" type=\"Node\"]\n")
	var valid_res := SavePaths.resources_for_scene(valid_scene, null)
	_expect(failures, "valid.rescount", valid_res.has("res://project.godot"), true)
	_expect(failures, "valid.reserror", SavePaths.resource_target_error(valid_scene, valid_res), "")

	# #1057: preflight refuses a directory/missing target before any write.
	var missing_pre := Guard.preflight_scene_save("res://mcp_save_guard_missing_%s.tscn" % suffix, null)
	_expect(failures, "preflight.missing", missing_pre.get("ok"), false)
	if not str(missing_pre.get("hint", "")).contains("Nothing was saved"):
		failures.append("preflight missing hint: %s" % str(missing_pre))
	var valid_pre := Guard.preflight_scene_save(probe_file, null)
	_expect(failures, "preflight.valid", valid_pre.get("ok"), true)
	var nopath_pre := Guard.preflight_scene_save("", null)
	_expect(failures, "preflight.nopath", nopath_pre.get("ok"), false)
	_expect(failures, "preflight.nopath.code", nopath_pre.get("error"), "PRECONDITION_FAILED")
	if not str(nopath_pre.get("hint", "")).contains("no file path"):
		failures.append("preflight no-path hint: %s" % str(nopath_pre))

	# #1064: a symlinked target after save is reported as may-have-written-outside.
	var symlink_created := _make_symlink(probe_file, probe_dir)
	if symlink_created:
		var post_err := SavePaths.post_save_target_error(probe_file)
		if post_err.is_empty() or not post_err.contains("may have been written outside"):
			failures.append("post-save symlink should warn outside write: %s" % post_err)
		# One project-link scan per dispatch: repeated checks share the result,
		# and the next dispatch sees the link removed.
		SavePaths.begin_dispatch()
		var first_scan := SavePaths.project_link_error()
		DirAccess.remove_absolute(ProjectSettings.globalize_path(probe_file))
		var cached_scan := SavePaths.project_link_error()
		SavePaths.end_dispatch()
		var fresh_scan := SavePaths.project_link_error()
		if first_scan.is_empty() or not first_scan.contains("symlink"):
			failures.append("dispatch link scan should find the symlink: %s" % first_scan)
		if cached_scan != first_scan:
			failures.append("dispatch link scan should be cached within one dispatch")
		if not fresh_scan.is_empty():
			failures.append("link scan after dispatch end should be fresh: %s" % fresh_scan)
	else:
		# Symlink creation is capability-dependent (e.g. Windows Developer Mode);
		# skip the redirect case when the host cannot create one.
		pass

	# #1062: unsaved-content report shape + honest hint when content remains
	# (headless has no editor ScriptEditor, so the known flags are false here).
	var report := Guard.unsaved_report(null)
	for key: String in ["unsaved_scenes", "unsaved_scripts", "unsaved_resources", "scenes_known", "scripts_known"]:
		if not report.has(key):
			failures.append("unsaved_report missing %s" % key)
	_expect(failures, "report.scenes_known", report.get("scenes_known"), false)
	_expect(failures, "report.scripts_known", report.get("scripts_known"), false)
	var hint := Guard.unsaved_hint({
		"unsaved_scripts": ["res://scripts/player.gd"],
		"unsaved_resources": ["res://data/level.tres"],
	})
	if not hint.contains("player.gd") or not hint.contains("level.tres") or not hint.contains("remaining unsaved"):
		failures.append("unsaved hint should name scripts+resources: %s" % hint)
	_expect(failures, "unsaved_hint.clean", Guard.unsaved_hint({}), "")

	_cleanup()
	if failures.is_empty():
		print("SAVE_GUARD_TEST_OK")
		quit(0)
	else:
		for f in failures:
			printerr("FAIL: %s" % f)
		print("SAVE_GUARD_TEST_FAIL")
		quit(1)


func _write(path: String, text: String) -> void:
	if not path in _paths:
		_paths.append(path)
	var file := FileAccess.open(path, FileAccess.WRITE)
	assert(file != null, "fixture write failed for '%s' (error %d)" % [path, FileAccess.get_open_error()])
	if file == null:
		return
	file.store_string(text)
	file.close()


func _make_dir(path: String) -> void:
	DirAccess.make_dir_recursive_absolute(ProjectSettings.globalize_path(path))
	_dirs.append(path)


func _make_symlink(link_path: String, target_dir: String) -> bool:
	var root := DirAccess.open("res://")
	if root == null:
		return false
	var link_name := link_path.get_file()
	DirAccess.remove_absolute(ProjectSettings.globalize_path(link_path))
	return root.create_link(ProjectSettings.globalize_path(target_dir), link_name) == OK


func _expect(failures: Array[String], label: String, got: Variant, want: Variant) -> void:
	if typeof(got) != typeof(want) or got != want:
		failures.append("%s: expected %s, got %s" % [label, str(want), str(got)])


func _cleanup() -> void:
	for path in _paths:
		var abs := ProjectSettings.globalize_path(path)
		if FileAccess.file_exists(abs) or DirAccess.dir_exists_absolute(abs):
			DirAccess.remove_absolute(abs)
	for path in _dirs:
		var abs := ProjectSettings.globalize_path(path)
		if DirAccess.dir_exists_absolute(abs):
			DirAccess.remove_absolute(abs)
