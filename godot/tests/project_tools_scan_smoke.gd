@tool
extends SceneTree
## Headless behavior test for the project-tool scan cache and run() boundary
## (issue #908).
##
## Run via: godot --headless --path godot/ --script res://tests/project_tools_scan_smoke.gd
## Pins: a rescan re-reads only scripts whose (modified time, size) key changed,
## drops deleted scripts, and keeps scan() output identical for the rest; run()
## refuses an untagged function, a script under res://addons and a traversal
## path with VALIDATION_ERROR without calling anything. Writes its scripts under
## a temp res:// dir it deletes before quitting. Prints PROJECT_TOOLS_SCAN_TEST_OK,
## quits 0 on success.

const ProjectTools := preload("res://addons/godot_mcp/project_tools.gd")

const TMP_DIR := "res://tmp_e2e_project_tools_scan"
const A_PATH := TMP_DIR + "/tool_a.gd"
const B_PATH := TMP_DIR + "/tool_b.gd"
const ADDON_PATH := "res://addons/godot_mcp/project_tools.gd"

## Built at runtime so this file's own text never carries the tag: a real
## res:// scan would otherwise list the fixture functions as project tools.
const TAG_LINE := "## @" + "mcp_tool"

const A_SRC := """@tool
extends RefCounted

## Alpha tool.
%s safety=read_only
func alpha(count: int) -> Dictionary:
	return {"alpha": count}


func untagged() -> Dictionary:
	OS.set_environment("MCP_SCAN_SMOKE_CALLED", "1")
	return {"called": true}
"""

const B_SRC := """@tool
extends RefCounted

## Beta tool.
%s
func beta(label: String = "x") -> Dictionary:
	return {"beta": label}
"""

var _failures: Array[String] = []


func _initialize() -> void:
	DirAccess.make_dir_recursive_absolute(ProjectSettings.globalize_path(TMP_DIR))
	_write(A_PATH, A_SRC % TAG_LINE)
	_write(B_PATH, B_SRC % TAG_LINE)
	_check_cache()
	_check_run_refusals()
	_cleanup()
	if _failures.is_empty():
		print("PROJECT_TOOLS_SCAN_TEST_OK")
		quit(0)
	else:
		for failure in _failures:
			printerr("FAIL: " + failure)
		quit(1)


func _check_cache() -> void:
	ProjectTools.read_count = 0
	var first: Dictionary = ProjectTools.scan(TMP_DIR)
	_expect(ProjectTools.read_count == 2, "first scan reads both scripts (%d)" % ProjectTools.read_count)
	_expect((first["tools"] as Array).size() == 2, "first scan finds two tools: %s" % first)

	ProjectTools.read_count = 0
	var unchanged: Dictionary = ProjectTools.scan(TMP_DIR)
	_expect(ProjectTools.read_count == 0, "an unchanged rescan reads nothing (%d)" % ProjectTools.read_count)
	_expect(JSON.stringify(unchanged) == JSON.stringify(first), "unchanged rescan output is identical")

	# Appending a comment changes the size, so the key changes even inside one
	# modified-time tick.
	_write(B_PATH, B_SRC % TAG_LINE + "# edited\n")
	ProjectTools.read_count = 0
	var second: Dictionary = ProjectTools.scan(TMP_DIR)
	_expect(ProjectTools.read_count == 1, "only the changed script is re-read (%d)" % ProjectTools.read_count)
	_expect(JSON.stringify(second) == JSON.stringify(first), "rescan output is unchanged: %s" % second)

	DirAccess.remove_absolute(ProjectSettings.globalize_path(B_PATH))
	ProjectTools.read_count = 0
	var third: Dictionary = ProjectTools.scan(TMP_DIR)
	var names: Array = []
	for tool: Dictionary in third["tools"]:
		names.append(tool["name"])
	_expect(names == ["alpha"], "a deleted script drops out of the scan: %s" % [names])
	_expect(not ProjectTools.has_cached(B_PATH), "a deleted script's cache entry is dropped")
	_write(B_PATH, B_SRC % TAG_LINE)


func _check_run_refusals() -> void:
	OS.set_environment("MCP_SCAN_SMOKE_CALLED", "")
	var ok: Dictionary = ProjectTools.run(A_PATH, "alpha", {"count": 3})
	_expect(ok.get("result", {}) == {"alpha": 3}, "a tagged tool still runs: %s" % ok)

	var untagged: Dictionary = ProjectTools.run(A_PATH, "untagged", {})
	_expect_refused(untagged, "an untagged function")
	_expect(OS.get_environment("MCP_SCAN_SMOKE_CALLED") != "1", "the untagged function was not called")

	_expect_refused(
		ProjectTools.run(ADDON_PATH, "scan", {}), "a script under res://addons", "not a project tool script"
	)
	_expect_refused(
		ProjectTools.run("res://mcp_x/../addons/godot_mcp/project_tools.gd", "scan", {}),
		"a dotted path into res://addons",
		"not a project tool script"
	)
	_expect_refused(
		ProjectTools.run("res://.godot/x.gd", "alpha", {}),
		"a script under res://.godot",
		"not a project tool script"
	)
	_expect_refused(
		ProjectTools.run("res://Addons/godot_mcp/project_tools.gd", "scan", {}),
		"res://Addons",
		"not a project tool script"
	)
	_expect_refused(
		ProjectTools.run("res://.hidden/x.gd", "alpha", {}),
		"a dot-prefixed folder",
		"not a project tool script"
	)
	_expect_refused(ProjectTools.run("res://../outside.gd", "alpha", {}), "a traversal path")


func _expect_refused(outcome: Dictionary, what: String, hint_part := "") -> void:
	_expect(
		outcome.get("error", "") == "VALIDATION_ERROR"
		and str(outcome.get("hint", "")) != ""
		and (hint_part.is_empty() or str(outcome.get("hint", "")).contains(hint_part)),
		"%s is refused with VALIDATION_ERROR + hint: %s" % [what, outcome]
	)


func _write(path: String, text: String) -> void:
	var file := FileAccess.open(path, FileAccess.WRITE)
	file.store_string(text)
	file.close()


func _cleanup() -> void:
	for path in [A_PATH, B_PATH]:
		var err := DirAccess.remove_absolute(ProjectSettings.globalize_path(path))
		if err != OK and err != ERR_FILE_NOT_FOUND:
			push_warning("project_tools_scan_smoke: could not remove %s (%d)" % [path, err])
	var dir_err := DirAccess.remove_absolute(ProjectSettings.globalize_path(TMP_DIR))
	if dir_err != OK and dir_err != ERR_FILE_NOT_FOUND:
		push_warning("project_tools_scan_smoke: could not remove %s (%d)" % [TMP_DIR, dir_err])


func _expect(condition: bool, message: String) -> void:
	if not condition:
		_failures.append(message)
