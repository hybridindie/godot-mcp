extends SceneTree
## Headless behavior test for the delete undo byte cap (issue #910).
##
## Run via: godot --headless --path godot/ --script res://tests/delete_large_file_smoke.gd
## Pins: the cap is read from GODOT_MCP_UNDO_MAX_BYTES at call time (16 MiB when
## unset or malformed), and deleting a file over the cap through the router
## removes it (and its .uid) WITHOUT registering a byte-holding undo action,
## reporting undoable=false / reversible_by="vcs" with a VCS-backstop hint.
## Headless -s has no EditorInterface.get_editor_undo_redo, so the large-file
## path reaching its result without a SCRIPT ERROR is itself the proof that no
## undo action was created. When this smoke runs in an editor session, an extra
## branch captures the real UndoRedo version around a second over-cap delete and
## asserts it did not move. Prints DELETE_LARGE_TEST_OK, quits 0 on success.

const Router := preload("res://addons/godot_mcp/command_router.gd")
const FS := preload("res://addons/godot_mcp/handlers/project_fs.gd")

const ENV := "GODOT_MCP_UNDO_MAX_BYTES"
const PROBE := "res://tmp_e2e_large_delete_probe.bin"


func _initialize() -> void:
	var failures: Array[String] = []
	_test_cap_parsing(failures)
	_test_large_delete(failures)
	OS.unset_environment(ENV)
	for p: String in [PROBE, PROBE + ".uid"]:
		if FileAccess.file_exists(p):
			DirAccess.remove_absolute(p)
	if failures.is_empty():
		print("DELETE_LARGE_TEST_OK")
		quit(0)
	else:
		for f in failures:
			printerr("FAIL: %s" % f)
		print("DELETE_LARGE_TEST_FAIL")
		quit(1)


func _eq(failures: Array[String], label: String, got: Variant, want: Variant) -> void:
	if typeof(got) != typeof(want) or got != want:
		failures.append("%s: expected %s, got %s" % [label, str(want), str(got)])


func _test_cap_parsing(failures: Array[String]) -> void:
	OS.unset_environment(ENV)
	_eq(failures, "cap.default", FS.undo_max_bytes(), 16 * 1024 * 1024)
	OS.set_environment(ENV, "not-a-number")
	_eq(failures, "cap.malformed", FS.undo_max_bytes(), 16 * 1024 * 1024)
	OS.set_environment(ENV, "-5")
	_eq(failures, "cap.negative", FS.undo_max_bytes(), 16 * 1024 * 1024)
	OS.set_environment(ENV, "64")
	_eq(failures, "cap.env", FS.undo_max_bytes(), 64)


func _test_large_delete(failures: Array[String]) -> void:
	OS.set_environment(ENV, "64")
	_write_probe()

	var router: Variant = Router.new()
	var resp: Dictionary = router.handle({
		"id": "1", "command": "cmd_delete_resource_file", "params": {"path": PROBE},
	})
	_eq(failures, "large.ok", resp.get("ok"), true)
	var result: Dictionary = resp.get("result", {})
	_eq(failures, "large.deleted", result.get("deleted"), true)
	_eq(failures, "large.had_uid", result.get("had_uid"), true)
	_eq(failures, "large.undoable", result.get("undoable"), false)
	_eq(failures, "large.reversible_by", result.get("reversible_by"), "vcs")
	var hint := str(result.get("hint", ""))
	if not (hint.contains("vcs") and hint.contains(ENV)):
		failures.append("large.hint: expected a VCS-backstop hint naming %s, got '%s'" % [ENV, hint])
	_eq(failures, "large.file_gone", FileAccess.file_exists(PROBE), false)
	_eq(failures, "large.uid_gone", FileAccess.file_exists(PROBE + ".uid"), false)

	# Only an editor run can see the real undo history: a second over-cap delete
	# must not move the UndoRedo version. Headless -s has no editor undo manager.
	if Engine.is_editor_hint():
		_write_probe()
		# The manager hands out the UndoRedo histories; get_version() is on the
		# history, not the manager. It creates a history lazily on the first
		# action, so a null before/after is part of the comparison.
		var manager := EditorInterface.get_editor_undo_redo()
		var before := manager.get_history_undo_redo(EditorUndoRedoManager.GLOBAL_HISTORY)
		var version := before.get_version() if before != null else -1
		var again: Dictionary = router.handle({
			"id": "2", "command": "cmd_delete_resource_file", "params": {"path": PROBE},
		})
		_eq(failures, "large.no_undo.ok", again.get("ok"), true)
		var after := manager.get_history_undo_redo(EditorUndoRedoManager.GLOBAL_HISTORY)
		if (after == null) != (before == null) or (after != null and after.get_version() != version):
			failures.append("large.no_undo: the editor UndoRedo history changed on an over-cap delete")
		DirAccess.remove_absolute(ProjectSettings.globalize_path(PROBE))


func _write_probe() -> void:
	var payload := PackedByteArray()
	payload.resize(1024)
	payload.fill(7)
	var f := FileAccess.open(PROBE, FileAccess.WRITE)
	f.store_buffer(payload)
	f.close()
	var u := FileAccess.open(PROBE + ".uid", FileAccess.WRITE)
	u.store_string("uid://bmcplargeprobe\n")
	u.close()
