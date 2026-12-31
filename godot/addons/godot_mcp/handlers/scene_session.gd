@tool
class_name MCPSceneSessionHandlers
extends RefCounted
## Domain handler: scene session.
##
## Registered by the router on _init().  Each handler receives params dict and
## returns a response body (without id) via the router's _ok / _fail builders.

const Inspect := preload("../scene_inspect.gd")
const SaveGuard := preload("../mcp_save_guard.gd")
const SavePaths := preload("../mcp_save_paths.gd")

var _router: MCPCommandRouter


func _init(router: MCPCommandRouter) -> void:
	_router = router


func register(handlers: Dictionary) -> void:
	handlers["cmd_close_scene"] = _cmd_close_scene
	handlers["cmd_extract_scene"] = _cmd_extract_scene
	handlers["cmd_instance_scene"] = _cmd_instance_scene
	handlers["cmd_list_open_scenes"] = _cmd_list_open_scenes
	handlers["cmd_open_scene"] = _cmd_open_scene
	handlers["cmd_reload_scene"] = _cmd_reload_scene
	handlers["cmd_rescan_filesystem"] = _cmd_rescan_filesystem
	handlers["cmd_save_all_scenes"] = _cmd_save_all_scenes
	handlers["cmd_select_nodes"] = _cmd_select_nodes


# -- handlers ----------------------------------------------------------------

func _cmd_close_scene(params: Dictionary) -> Dictionary:
	var scene_path := str(params.get("scene_path", ""))
	var path_error := MCPHelpers.optional_res_path_error(scene_path)
	if path_error != "":
		return _router._fail("VALIDATION_ERROR", path_error, "scene_path")
	# Closes a scene tab, discarding unsaved changes (confirm is enforced
	# server-side; honored defensively here). EditorInterface.close_scene() (4.5+)
	# closes the currently active scene; to close a specific open scene by path
	# we activate it first via open_scene_from_path, then close.
	if not params.get("confirm", false):
		return _router._fail("PRECONDITION_FAILED", "close_scene discards unsaved changes. Set confirm=True to proceed (or call save_scene first).", "confirm")
	# #738: EditorInterface.close_scene() is 4.5+; call it dynamically so the addon
	# still parses on the 4.4 floor, and refuse honestly where it does not exist.
	if not EditorInterface.has_method("close_scene"):
		return _router._fail(
			"UNSUPPORTED",
			"Closing scene tabs needs Godot 4.5+; this editor is %s." % Engine.get_version_info().get("string", ""),
			"godot_version",
		)
	var root := EditorInterface.get_edited_scene_root()
	if root == null:
		return _router._fail("PRECONDITION_FAILED", "No scene is open.", "active_scene")
	# Resolve the path of the scene we will actually close.
	var target_path := scene_path
	if target_path.is_empty():
		target_path = root.scene_file_path
		if target_path.is_empty():
			return _router._fail("PRECONDITION_FAILED", "The active scene has no path on disk yet.", "scene_path")
	# If a specific path was requested and it isn't the active scene, activate it.
	if not scene_path.is_empty() and scene_path != root.scene_file_path:
		var open_paths: PackedStringArray = EditorInterface.get_open_scenes()
		var is_open := false
		for p in open_paths:
			if str(p) == scene_path:
				is_open = true
				break
		if not is_open:
			return _router._fail("PRECONDITION_FAILED", "Scene '%s' is not open. Open it first." % scene_path, "open_scene")
		# open_scene_from_path returns void (Godot 4.6 docs); re-read the active
		# scene root to confirm activation took effect before closing, so we
		# never close the wrong (previously active) scene if activation failed.
		EditorInterface.open_scene_from_path(scene_path)
		var activated := EditorInterface.get_edited_scene_root()
		if activated == null or activated.scene_file_path != scene_path:
			return _router._fail("INTERNAL_ERROR", "Failed to activate scene '%s' for closing." % scene_path)
	var err: int = EditorInterface.call("close_scene")
	if err != OK:
		return _router._fail("INTERNAL_ERROR", "Failed to close scene '%s' (error %d)." % [target_path, err])
	return _router._ok({"scene_path": target_path, "closed": true})

func _cmd_open_scene(params: Dictionary) -> Dictionary:
	var scene_path := str(params.get("scene_path", ""))
	var path_error := MCPHelpers.optional_res_path_error(scene_path)
	if path_error != "":
		return _router._fail("VALIDATION_ERROR", path_error, "scene_path")
	if scene_path.is_empty():
		return _router._fail("VALIDATION_ERROR", "scene_path is required.")
	if not FileAccess.file_exists(scene_path):
		return _router._fail("RESOURCE_NOT_FOUND", "No scene at '%s'." % scene_path)
	var open_paths: PackedStringArray = EditorInterface.get_open_scenes()
	var already_open := false
	for p in open_paths:
		if str(p) == scene_path:
			already_open = true
			break
	_router._helpers.open_scene_activated(scene_path)
	return _router._ok({"scene_path": scene_path, "opened": true, "already_open": already_open})



func _cmd_reload_scene(params: Dictionary) -> Dictionary:
	var scene_path := str(params.get("scene_path", ""))
	var path_error := MCPHelpers.optional_res_path_error(scene_path)
	if path_error != "":
		return _router._fail("VALIDATION_ERROR", path_error, "scene_path")
	if scene_path.is_empty():
		return _router._fail("VALIDATION_ERROR", "scene_path is required.")
	# confirm is a server-side safety gate; we honor it defensively addon-side too.
	if not params.get("confirm", false):
		return _router._fail("PRECONDITION_FAILED", "This call discards unsaved changes. Set confirm=True to proceed.", "confirm")
	var open_paths: PackedStringArray = EditorInterface.get_open_scenes()
	var is_open := false
	for p in open_paths:
		if str(p) == scene_path:
			is_open = true
			break
	if not is_open:
		return _router._fail("PRECONDITION_FAILED", "Scene '%s' is not open. Open it first." % scene_path, "open_scene")
	EditorInterface.reload_scene_from_path(scene_path)
	return _router._ok({"scene_path": scene_path, "reloaded": true})



## Resolve the open scene root for `scene_path`, using the active root first and
## EditorInterface.get_open_scene_roots() dynamically when the engine exposes it
## (4.7+); returns null on older engines for non-active scenes (their file text
## is still preflighted by the save guard).
func _open_scene_root(scene_path: String) -> Node:
	var active := EditorInterface.get_edited_scene_root()
	if active != null and active.scene_file_path == scene_path:
		return active
	if EditorInterface.has_method("get_open_scene_roots"):
		var roots: Variant = EditorInterface.call("get_open_scene_roots")
		if roots is Array:
			for item in (roots as Array):
				if item is Node and (item as Node).scene_file_path == scene_path:
					return item as Node
	return null


## Save every dirty open scene honestly (#1056/#1057/#1062/#1063/#1064):
## - validate ALL scene targets + resources first; if any is refused, save nothing;
## - save via the editor, then verify each scene file on disk (containment
##   re-check, regular file, dirty cleared / content changed when expected);
## - report `count` = scenes actually saved and confirmed (clean scenes skipped
##   by the editor are not counted);
## - any failure returns a structured error naming the saved and unsaved scenes.
func _cmd_save_all_scenes(_params: Dictionary) -> Dictionary:
	var helpers := _router._helpers
	var open_raw: PackedStringArray = EditorInterface.get_open_scenes()
	var open_paths: Array[String] = []
	for raw_path in open_raw:
		var path := str(raw_path)
		if not path in open_paths:
			open_paths.append(path)
	if open_paths.is_empty():
		return _router._ok({
			"saved": true, "count": 0, "saved_scenes": [], "unsaved_scenes": [],
			"unsaved_scripts": [], "unsaved_resources": [], "hint": "",
		})
	# 1. Validate every open target + its resources before any write. A scene
	# without a file path is refused (the editor would otherwise open a save-as
	# dialog for it); the whole call saves nothing.
	var snapshots: Dictionary = {}
	for path in open_paths:
		if path.is_empty():
			return _router._fail(
				"PRECONDITION_FAILED",
				"An open scene has no file path yet (untitled scene), so save_all_scenes saved nothing. Save that scene with a path first.",
				"scene_path",
			)
		var root := _open_scene_root(path)
		var pre := SaveGuard.preflight_scene_save(path, root)
		if not pre.get("ok", false):
			return _router._fail(
				str(pre.get("error", "VALIDATION_ERROR")),
				"%s save_all_scenes saved nothing." % str(pre.get("hint", "")),
				str(pre.get("required", "scene_path")),
			)
		snapshots[path] = pre["snapshot"]
	# 2. Scenes that need saving: on 4.7+ dirty state excludes clean tabs from
	# the count. On 4.4-4.6 dirty state is unavailable (null) so every open
	# scene is treated as needing verification (documented limitation).
	var needed: Array[String] = []
	for path in open_paths:
		var snapshot: Dictionary = snapshots[path]
		var dirty: Variant = snapshot.get("dirty")
		if dirty is bool and not bool(dirty):
			continue
		needed.append(path)
	if not needed.is_empty():
		EditorInterface.save_all_scenes()
	# 3. Verify each scene that needed saving; never trust save_all_scenes()'s
	# void return value.
	var saved_scenes: Array[String] = []
	var unsaved_scenes: Array[String] = []
	var failure_details: Array[String] = []
	var failure_code := "INTERNAL_ERROR"
	var failure_required := "scene_path"
	for path in needed:
		var snapshot: Dictionary = snapshots[path]
		var root := _open_scene_root(path)
		var dirty_known: bool = snapshot.get("dirty") is bool
		var expect_change: bool = dirty_known and bool(snapshot.get("dirty"))
		var verdict := SaveGuard.verify_scene_save(snapshot, root, expect_change)
		if bool(verdict.get("ok", false)):
			# On 4.7+ dirty state tells us which scenes needed saving; on the
			# 4.4-4.6 floor (no get_unsaved_scenes) count only scenes whose file
			# actually changed, so clean untouched scenes are still excluded.
			if dirty_known or bool(verdict.get("changed", false)):
				saved_scenes.append(path)
		else:
			unsaved_scenes.append(path)
			failure_details.append("%s: %s" % [path, str(verdict.get("hint", ""))])
			if str(verdict.get("error", "")) == "VALIDATION_ERROR":
				failure_code = "VALIDATION_ERROR"
			if str(verdict.get("error", "")) == "PRECONDITION_FAILED":
				failure_required = "scene_path"
	if not unsaved_scenes.is_empty():
		var saved_text := "none" if saved_scenes.is_empty() else str(saved_scenes)
		return _router._fail(
			failure_code,
			"save_all_scenes saved %s but could not save %s. Saved scenes: %s. Unsaved scenes: %s. %s"
				% [saved_text, str(unsaved_scenes), str(saved_scenes), str(unsaved_scenes), " ".join(PackedStringArray(failure_details))],
			failure_required,
		)
	var result := {
		"saved": true,
		"count": saved_scenes.size(),
		"saved_scenes": saved_scenes,
		"unsaved_scenes": [],
		"unsaved_scripts": [],
		"unsaved_resources": [],
		"hint": "",
	}
	var report := SaveGuard.unsaved_report(EditorInterface.get_edited_scene_root(), "")
	var scripts: Array = report.get("unsaved_scripts", [])
	var resources: Array = report.get("unsaved_resources", [])
	result["unsaved_scripts"] = scripts
	result["unsaved_resources"] = resources
	var hint := SaveGuard.unsaved_hint(report)
	if not hint.is_empty():
		result["hint"] = hint
	return _router._ok(result)



func _cmd_list_open_scenes(_params: Dictionary) -> Dictionary:
	var paths: PackedStringArray = EditorInterface.get_open_scenes()
	var scenes: Array = []
	for p in paths:
		scenes.append({"path": str(p)})
	return _router._ok({"scenes": scenes})



func _cmd_select_nodes(params: Dictionary) -> Dictionary:
	var raw_paths: Variant = params.get("node_paths", [])
	if raw_paths is String:
		return _router._fail("VALIDATION_ERROR", "node_paths must be an array of scene-relative paths.")
	var node_paths: Array = raw_paths as Array
	if node_paths.is_empty():
		return _router._fail("VALIDATION_ERROR", "Provide at least one node path in node_paths.")
	var root := EditorInterface.get_edited_scene_root()
	if root == null:
		return _router._fail("PRECONDITION_FAILED", "No scene is open.", "active_scene")
	var selection := EditorInterface.get_selection()
	selection.clear()
	var selected: Array = []
	for raw_path in node_paths:
		var path_str := Inspect.normalize_node_path(str(raw_path))
		var node := root.get_node_or_null(NodePath(path_str))
		if node == null:
			return _router._fail("RESOURCE_NOT_FOUND", "No node at '%s'." % path_str)
		selection.add_node(node)
		selected.append(path_str)
	var scene_path := root.scene_file_path if not root.scene_file_path.is_empty() else ""
	return _router._ok({"scene_path": scene_path, "selected": selected, "count": selected.size()})



func _cmd_instance_scene(params: Dictionary) -> Dictionary:
	var scene_path := str(params.get("scene_path", ""))
	var path_error := MCPHelpers.optional_res_path_error(scene_path)
	if path_error != "":
		return _router._fail("VALIDATION_ERROR", path_error, "scene_path")
	var root := EditorInterface.get_edited_scene_root()
	if root == null:
		return _router._fail("PRECONDITION_FAILED", "No scene is open.", "active_scene")
	var parent_path := str(params.get("parent_path", "."))
	if parent_path.begins_with("/"):
		parent_path = parent_path.substr(1)
	if parent_path.is_empty():
		parent_path = "."
	var parent: Node = root.get_node_or_null(NodePath(parent_path))
	if parent == null:
		return _router._fail("RESOURCE_NOT_FOUND", "No node at '%s'." % parent_path)

	if not FileAccess.file_exists(scene_path):
		return _router._fail("RESOURCE_NOT_FOUND", "No scene at '%s'." % scene_path)
	var packed: PackedScene = load(scene_path)
	if packed == null:
		return _router._fail("VALIDATION_ERROR", "Failed to load PackedScene from '%s'." % scene_path)

	var instance: Node = packed.instantiate(PackedScene.GEN_EDIT_STATE_INSTANCE)
	var custom_name := str(params.get("name", ""))
	if not custom_name.is_empty():
		instance.name = custom_name
	# #477 (parent rule): instancing under a non-editable instanced child applies
	# live but the whole new instance is lost on save.
	var persistence := _router._helpers.persistent_target(parent)
	var ur := EditorInterface.get_editor_undo_redo()
	ur.create_action("Instance %s" % scene_path.get_file())
	ur.add_do_method(parent, "add_child", instance)
	ur.add_do_method(instance, "set_owner", root)
	ur.add_do_reference(instance)
	ur.add_undo_method(parent, "remove_child", instance)
	ur.commit_action()
	return _router._ok(_router._helpers.with_persistence({
		"node_path": Inspect.relative_path(instance, root),
		"scene_path": scene_path,
		"instanced": true,
	}, persistence))



## Extract the subtree at `node_path` into a reusable .tscn prefab (issue #531),
## optionally replacing it with an instance of the new scene — the editor's own
## "Save Branch as Scene" move, driven from the bridge.
##
## Honesty rules the handler enforces before any mutation:
## - The subtree must be owned by the edited scene (owner == edited root, like the
##   #473 rename refusal): nodes from another scene (or an inherited base) are
##   refused with a hint naming the source scene, never silently partially packed.
## - The destination must not already exist (ResourceSaver would overwrite).
## - `preview=true` (the dry-run) runs the same refusals + counts the nodes the
##   real run would extract, and mutates nothing — a preview that would succeed
##   and then fail for real is a lie.
##
## replace_with_instance commits ONE UndoRedo action (remove original + add the
## instanced .tscn in place), so undo restores the original subtree wholesale.
## save_current saves the edited scene after the extract (prefab + tree on disk
## together). The persistence verdict keys on the subtree root (#477 family).
func _cmd_extract_scene(params: Dictionary) -> Dictionary:
	var scene_path := str(params.get("scene_path", ""))
	var path_error := MCPHelpers.optional_res_path_error(scene_path)
	if path_error != "":
		return _router._fail("VALIDATION_ERROR", path_error, "scene_path")
	var root := EditorInterface.get_edited_scene_root()
	if root == null:
		return _router._fail("PRECONDITION_FAILED", "No scene is open.", "active_scene")
	var node_path := Inspect.normalize_node_path(str(params.get("node_path", "")))
	var replace := bool(params.get("replace_with_instance", false))
	var save_current := bool(params.get("save_current", false))
	var preview := bool(params.get("preview", false))
	if node_path.is_empty() or scene_path.is_empty():
		return _router._fail("VALIDATION_ERROR", "'node_path' and 'scene_path' are required.")
	if not scene_path.ends_with(".tscn"):
		return _router._fail("VALIDATION_ERROR", "'scene_path' must be a res:// path ending in .tscn.", "scene_path")
	var node: Node = root.get_node_or_null(NodePath(node_path))
	if node == null:
		return _router._fail("RESOURCE_NOT_FOUND", "No node at '%s'." % node_path)
	# #477 honesty: refuse subtrees the edited scene does not own. Packing them
	# produces a .tscn, but the replace-with-instance drop (and any unsaved
	# original) would be a silent half-failure — same family as the rename refusal.
	# A null owner on a non-root node is an unowned editor artifact (@tool-script
	# add): it is never saved, so extraction would pack a phantom — refuse it too.
	if node != root:
		if node.owner == null:
			return _router._fail(
				"VALIDATION_ERROR",
				"Node '%s' has no owner in the edited scene (e.g. it was added by a @tool script), so it is not saved — extracting it would produce a prefab of a node that vanishes on reload. Save it first (set its owner), then extract." % root.get_path_to(node),
				"node_path",
			)
		if node.owner != root and not root.is_editable_instance(node.owner):
			var source := str(node.owner.scene_file_path)
			if source.is_empty():
				source = "the edited scene's root"
			return _router._fail(
				"VALIDATION_ERROR",
				"Node '%s' comes from the instanced scene '%s' (Editable Children is off) — extracting it would silently drop those nodes on save. Open '%s' and extract there, or enable Editable Children first." % [root.get_path_to(node), source, source],
				"node_path",
			)
		if node.owner == root and _has_foreign_owned_child(node, root):
			return _router._fail(
				"VALIDATION_ERROR",
				"The subtree at '%s' contains nodes owned by an instanced child scene — extracting it would pack a mixed-ownership prefab. Enable Editable Children on that instance and flatten it first, or extract a fully scene-owned subtree." % root.get_path_to(node),
				"node_path",
			)
	# #1057/#1064: the new prefab target must be a safe contained write target
	# (missing file allowed, directory/symlink/escape refused).
	var dest_error := SavePaths.scene_target_error(scene_path, true)
	if dest_error != "":
		return _router._fail("VALIDATION_ERROR", dest_error + " Nothing was extracted or written.", "scene_path")
	if FileAccess.file_exists(scene_path):
		return _router._fail(
			"VALIDATION_ERROR",
			"A scene already exists at '%s'. Pick another destination (or delete the existing file first)." % scene_path,
			"scene_path",
		)
	# #1057: with save_current, check the CURRENT scene target + resources before
	# any write or tree change (also in preview so the preview matches the real run).
	if save_current:
		var current_pre := SaveGuard.preflight_scene_save(root.scene_file_path, root)
		if not current_pre.get("ok", false):
			return _router._fail(
				str(current_pre.get("error", "VALIDATION_ERROR")),
				"%s Nothing was extracted or written and the scene tree was not changed." % str(current_pre.get("hint", "")),
				str(current_pre.get("required", "scene_path")),
			)
	var node_count := _count_subtree(node)
	if preview:
		# Read-only preview: the refusals ran above; report what WOULD happen.
		var preview_persistence := _router._helpers.persistent_target(node)
		return _router._ok(_router._helpers.with_persistence({
			"node_path": root.get_path_to(node),
			"scene_path": scene_path,
			"extracted": false,
			"replaced": false,
			"saved": false,
			"node_count": node_count,
		}, preview_persistence))
	# Pack a detached duplicate so the original tree is untouched if the save fails.
	var packed: PackedScene = PackedScene.new()
	var duplicate := node.duplicate()
	if node != root:
		_reown_subtree(duplicate, duplicate)
	var pack_err := packed.pack(duplicate)
	if pack_err != OK:
		duplicate.free()
		return _router._fail("INTERNAL_ERROR", "Failed to pack the subtree at '%s' (error %d)." % [root.get_path_to(node), pack_err])
	# #1056: resources the prefab references are written with it; refuse before
	# ResourceSaver touches disk if any target is external/linked/escaping.
	var prefab_resources := SavePaths.resources_for_scene(scene_path, duplicate)
	duplicate.free()
	var prefab_resource_error := SavePaths.resource_target_error(scene_path, prefab_resources)
	if prefab_resource_error != "":
		return _router._fail("VALIDATION_ERROR", prefab_resource_error, "resource_path")
	var save_err := ResourceSaver.save(packed, scene_path)
	if save_err != OK:
		return _router._fail("INTERNAL_ERROR", "Failed to save the prefab to '%s' (error %d)." % [scene_path, save_err])
	# #1064: re-check the new scene target after the write; a redirect during the
	# write is reported as a failure (the write cannot be undone).
	var prefab_post := SavePaths.post_save_target_error(scene_path, "Prefab")
	if prefab_post != "":
		return _router._fail(
			"VALIDATION_ERROR",
			"%s The prefab may have been written outside the project; the scene tree was not changed." % prefab_post,
			"scene_path",
		)
	if not FileAccess.file_exists(scene_path):
		return _router._fail(
			"INTERNAL_ERROR",
			"Failed to write the prefab to '%s': the editor reported success but the file is missing. The scene tree was not changed." % scene_path,
			"scene_path",
		)
	EditorInterface.get_resource_filesystem().scan()
	EditorInterface.get_resource_filesystem().update_file(scene_path)

	var persistence := _router._helpers.persistent_target(node)
	var instance_path := ""
	if replace:
		var parent := node.get_parent()
		if parent == null:
			return _router._fail("INTERNAL_ERROR", "The subtree root has no parent; it cannot be replaced with an instance.")
		var packed_scene: PackedScene = load(scene_path)
		if packed_scene == null:
			return _router._fail("INTERNAL_ERROR", "The prefab at '%s' could not be reloaded for instancing." % scene_path)
		var instance: Node = packed_scene.instantiate(PackedScene.GEN_EDIT_STATE_INSTANCE)
		instance.name = node.name
		var index := node.get_index()
		var ur := EditorInterface.get_editor_undo_redo()
		ur.create_action("Extract %s as %s" % [node.name, scene_path.get_file()])
		ur.add_do_method(parent, "remove_child", node)
		ur.add_do_method(parent, "add_child", instance)
		ur.add_do_method(parent, "move_child", instance, index)
		ur.add_do_method(instance, "set_owner", root)
		ur.add_do_reference(instance)
		ur.add_undo_method(parent, "remove_child", instance)
		ur.add_undo_method(parent, "add_child", node)
		ur.add_undo_method(parent, "move_child", node, index)
		ur.add_undo_method(node, "set_owner", node.owner)
		ur.commit_action()
		instance_path = Inspect.relative_path(instance, root)
	var after_write := "the subtree was replaced with an instance" if replace else "the scene tree was not changed"
	var saved_current := false
	if save_current:
		# Re-check the current target right before saving: the prefab write may
		# have taken time, and the target could have changed.
		var current_path := root.scene_file_path
		var pre := SaveGuard.preflight_scene_save(current_path, root)
		if not pre.get("ok", false):
			return _router._fail(
				str(pre.get("error", "VALIDATION_ERROR")),
				"%s The prefab was written to '%s' and %s, but the current scene '%s' was not saved; those changes remain in the editor as unsaved."
					% [str(pre.get("hint", "")), scene_path, after_write, current_path],
				str(pre.get("required", "scene_path")),
			)
		var save_err_current := EditorInterface.save_scene()
		if save_err_current != OK:
			return _router._fail(
				"INTERNAL_ERROR",
				"Failed to save the current scene '%s' (error %d). The prefab was written to '%s' and %s; the current-scene changes remain in the editor as unsaved."
					% [current_path, save_err_current, scene_path, after_write],
				"scene_path",
			)
		var verdict := SaveGuard.verify_scene_save(pre["snapshot"], root, replace)
		if not verdict.get("ok", false):
			return _router._fail(
				str(verdict.get("error", "INTERNAL_ERROR")),
				"%s The prefab was written to '%s' and %s; the current scene '%s' was not saved, and its changes remain in the editor as unsaved."
					% [str(verdict.get("hint", "")), scene_path, after_write, current_path],
				"scene_path",
			)
		saved_current = true
	var result := _router._helpers.with_persistence({
		"node_path": root.get_path_to(node),
		"scene_path": scene_path,
		"extracted": true,
		"replaced": replace,
		"saved": saved_current,
		"node_count": node_count,
		"instance_path": instance_path,
	}, persistence)
	if saved_current:
		result = SaveGuard.stamp_save_report(result, root, root.scene_file_path)
	return _router._ok(result)


## True when any node strictly inside `node`'s subtree (children down, not the
## node itself) is owned by something other than `owner` — i.e. part of the
## subtree belongs to an instanced child scene (#477 family). The subtree root's
## own ownership was already checked by the caller.
func _has_foreign_owned_child(node: Node, owner: Node) -> bool:
	for child in node.get_children():
		if child.owner != owner:
			return true
		if _has_foreign_owned_child(child, owner):
			return true
	return false


## Count the subtree rooted at `node` (itself included) for the result/preview.
func _count_subtree(node: Node) -> int:
	var count := 1
	for child in node.get_children():
		count += _count_subtree(child)
	return count


## Point every node in the duplicated subtree at `new_root` so PackedScene.pack()
## serializes the whole subtree (pack() only writes nodes owned by the pack root).
func _reown_subtree(node: Node, new_root: Node) -> void:
	node.owner = new_root
	for child in node.get_children():
		_reown_subtree(child, new_root)




## Trigger EditorFileSystem.scan() so external file edits (made by non-editor
## tools: other agents, scripts, git operations) are picked up (issue #486).
## Non-destructive: a scan reads the disk and refreshes the editor's view — it
## discards no editor state (unlike reload_scene, which discards unsaved changes
## and is confirm-gated). The scan is asynchronous: `scanning` in the response
## reports whether it is still in flight; the #459/#453 read-side (`scanning`
## on cmd_get_import_status, the parse-check gate) keys on the same state.
func _cmd_rescan_filesystem(_params: Dictionary) -> Dictionary:
	var fs := EditorInterface.get_resource_filesystem()
	fs.scan()
	return _router._ok({"scanned": true, "scanning": fs.is_scanning()})
