@tool
class_name MCPCompositeHandlers
extends RefCounted
const Coerce := preload("../type_coerce.gd")
## Domain handler: composite/macro tools (issue #154).
##
## Each handler collapses a multi-step scene edit into ONE UndoRedo action and a
## single bridge round-trip. Registered by the router on _init().

const Inspect := preload("../scene_inspect.gd")
const SaveGuard := preload("../mcp_save_guard.gd")

var _router: MCPCommandRouter


func _init(router: MCPCommandRouter) -> void:
	_router = router


func register(handlers: Dictionary) -> void:
	handlers["cmd_compose_node"] = _cmd_compose_node
	handlers["cmd_batch_create_nodes"] = _cmd_batch_create_nodes
	handlers["cmd_apply_node_edits"] = _cmd_apply_node_edits


# -- helpers -----------------------------------------------------------------

## Instantiate `node_type`, set `name`, apply `properties`, attach `script_path` —
## all directly on the fresh (detached) instance before it enters the tree.
## Returns {"node": Node, "properties_set": Array} on success, or a structured
## error Dictionary (carrying "ok": false) which the caller forwards as-is.
func _build_node(
	node_type: String, node_name: String, properties: Dictionary, script_path: String
) -> Dictionary:
	# _cmd_compose_node already refuses every escaping script_path up front
	# (before the editor is touched); re-asserted here at the load sink so the
	# boundary holds for any future caller, not just today's two (#909).
	var path_error := MCPHelpers.optional_res_path_error(script_path)
	if path_error != "":
		return _router._fail("VALIDATION_ERROR", path_error, "script_path")
	if not ClassDB.class_exists(node_type) or not ClassDB.can_instantiate(node_type):
		return _router._fail(
			"VALIDATION_ERROR", "Unknown or non-instantiable node type '%s'." % node_type
		)
	var node: Node = ClassDB.instantiate(node_type)
	node.name = node_name
	var set_names: Array = []
	var property_values: Dictionary = {}
	for prop in properties:
		var prop_name := str(prop)
		var prop_type := _router._helpers.property_type(node, prop_name)
		if prop_type == -1:
			node.free()
			return _router._fail(
				"VALIDATION_ERROR", "'%s' has no property '%s'." % [node_type, prop_name]
			)
		var coerced: Variant = Coerce.from_json(properties[prop], prop_type)
		node.set(prop_name, coerced)
		# #756: only claim a property that the read-back says actually landed.
		if Coerce.values_equal(node.get(prop_name), coerced):
			set_names.append(prop_name)
			property_values[prop_name] = coerced
	if not script_path.is_empty():
		if not ResourceLoader.exists(script_path):
			node.free()
			return _router._fail("RESOURCE_NOT_FOUND", "No script at '%s'." % script_path)
		var script: Variant = load(script_path)
		if not (script is Script):
			node.free()
			return _router._fail("VALIDATION_ERROR", "'%s' is not a script resource." % script_path)
		node.set_script(script)
	return {"node": node, "properties_set": set_names, "property_values": property_values}


## Save the active scene after an edit that is already applied in the editor
## (#1056/#1057/#1060/#1062/#1064). Returns {"ok": true, "saved": bool,
## "report": Dictionary} or {"ok": false, "failure": envelope} — a failed
## requested save is a structured error that names the scene and states that
## the edit was already applied and remains unsaved.
func _maybe_save(
	params: Dictionary, root: Node, edit_summary: String, expect_change: bool = true
) -> Dictionary:
	if not bool(params.get("save", false)):
		return {"ok": true, "saved": false, "report": {}}
	var scene_path := root.scene_file_path if root != null else ""
	if scene_path.is_empty():
		return {
			"ok": false,
			"failure": _router._fail(
				"PRECONDITION_FAILED",
				"Save was requested, but the scene has no file path yet (untitled scene), so it was not saved. The edit was applied in the editor and remains unsaved: %s. Save the scene with a path first." % edit_summary,
				"scene_path",
			),
		}
	var helpers := _router._helpers
	var pre := SaveGuard.preflight_scene_save(scene_path, root)
	if not pre.get("ok", false):
		return {
			"ok": false,
			"failure": _router._fail(
				str(pre.get("error", "VALIDATION_ERROR")),
				"%s The edit was applied in the editor and remains unsaved: %s." % [str(pre.get("hint", "")), edit_summary],
				str(pre.get("required", "scene_path")),
			),
		}
	var err := EditorInterface.save_scene()
	if err != OK:
		return {
			"ok": false,
			"failure": _router._fail(
				"INTERNAL_ERROR",
				"Failed to save scene '%s' (error %d). The edit was applied in the editor and remains unsaved: %s."
					% [scene_path, err, edit_summary],
				"scene_path",
			),
		}
	var verdict := SaveGuard.verify_scene_save(pre["snapshot"], root, expect_change)
	if not verdict.get("ok", false):
		return {
			"ok": false,
			"failure": _router._fail(
				str(verdict.get("error", "INTERNAL_ERROR")),
				"%s The edit was applied in the editor and remains unsaved: %s." % [str(verdict.get("hint", "")), edit_summary],
				"scene_path",
			),
		}
	return {"ok": true, "saved": true, "report": verdict.get("unsaved", {})}


## Stamp the remaining-unsaved-content report + hint on a saved result.
func _stamp_saved(result: Dictionary, root: Node, outcome: Dictionary) -> Dictionary:
	var helpers := _router._helpers
	if not bool(outcome.get("saved", false)):
		return result
	var report: Dictionary = outcome.get("report", {})
	result["unsaved_scripts"] = report.get("unsaved_scripts", [])
	result["unsaved_resources"] = report.get("unsaved_resources", [])
	var hint := SaveGuard.unsaved_hint(report)
	if not hint.is_empty():
		var existing := str(result.get("hint", ""))
		result["hint"] = hint if existing.is_empty() else "%s %s" % [existing, hint]
	return result


# -- handlers ----------------------------------------------------------------

func _cmd_compose_node(params: Dictionary) -> Dictionary:
	# #909: every script_path (root and children) is checked up front, before
	# the editor is touched, so the refusal does not depend on an open scene.
	var script_paths: Array[String] = [str(params.get("script_path", ""))]
	for child in params.get("children", []):
		script_paths.append(str(child.get("script_path", "")))
	for script_path: String in script_paths:
		var path_error := MCPHelpers.optional_res_path_error(script_path)
		if path_error != "":
			return _router._fail("VALIDATION_ERROR", path_error)
	var root := EditorInterface.get_edited_scene_root()
	if root == null:
		return _router._fail("PRECONDITION_FAILED", "No scene is open.", "active_scene")
	var parent_found := _router._resolve(params.get("parent_path", "."))
	if not parent_found["ok"]:
		return parent_found
	var parent: Node = parent_found["node"]

	var built := _build_node(
		str(params.get("node_type", "")),
		str(params.get("name", "")),
		params.get("properties", {}),
		str(params.get("script_path", "")),
	)
	if built.has("ok"):
		return built  # structured error
	var node: Node = built["node"]

	# Children are parented to the new node before it enters the tree; freeing
	# `node` on a later error cascades to them, so no separate cleanup is needed.
	var child_names: Array = []
	var child_nodes: Array = []
	for child in params.get("children", []):
		var child_built := _build_node(
			str(child.get("node_type", "")),
			str(child.get("name", "")),
			child.get("properties", {}),
			str(child.get("script_path", "")),
		)
		if child_built.has("ok"):
			node.free()
			return child_built
		var child_node: Node = child_built["node"]
		node.add_child(child_node)
		child_nodes.append(child_node)

	# #477 (parent rule): a composed node under a non-editable instanced parent
	# (and its whole subtree) is lost on save. #528: one shared commit — the
	# N-child variant with whole-subtree ownership inside the same action (the
	# undo side removes the subtree root, which drops the whole subtree).
	var persistence := _router._helpers.persistent_target(parent)
	var paths: Array = _router._helpers.commit_add_children(
		parent, [node], "Compose %s" % node.name, true
	)
	var node_path: String = paths[0]
	var created_node: Node = root.get_node_or_null(NodePath(node_path))
	for child_node in child_nodes:
		child_names.append(String(child_node.name))
	if created_node == null:
		return _router._ok(_router._helpers.with_persistence({
			"node_path": node_path,
			"created": false,
			"children": child_names,
			"script_attached": false,
			"properties_set": built["properties_set"],
			"saved": false,
			"hint": "The editor did not keep the composed node.",
			"receipt": MCPReceipt.make("noop", []),
		}, persistence))
	var changes: Array = [
		MCPReceipt.change(
			node_path, "add", null,
			{"type": created_node.get_class(), "name": String(created_node.name)}
		),
	]
	for child_node in child_nodes:
		changes.append(MCPReceipt.change(
			Inspect.relative_path(child_node, root), "add", null,
			{"type": child_node.get_class(), "name": String(child_node.name)}
		))
	for prop_name in built["properties_set"]:
		var prop := str(prop_name)
		var after: Variant = created_node.get(prop)
		if not Coerce.values_equal(after, built["property_values"][prop]):
			continue
		changes.append(MCPReceipt.change(node_path, "set", null, after))
	var edit_summary := "composed node '%s'" % node_path
	if not child_names.is_empty():
		edit_summary += " with children %s" % str(child_names)
	var save_outcome := _maybe_save(params, root, edit_summary)
	if not save_outcome.get("ok", false):
		return save_outcome["failure"]
	var result := _router._helpers.with_persistence({
		"node_path": node_path,
		"created": true,
		"children": child_names,
		"script_attached": not str(params.get("script_path", "")).is_empty(),
		"properties_set": built["properties_set"],
		"saved": bool(save_outcome.get("saved", false)),
		"receipt": MCPReceipt.make("created", changes),
	}, persistence)
	result = _stamp_saved(result, root, save_outcome)
	return _router._ok(result)


func _cmd_batch_create_nodes(params: Dictionary) -> Dictionary:
	var root := EditorInterface.get_edited_scene_root()
	if root == null:
		return _router._fail("PRECONDITION_FAILED", "No scene is open.", "active_scene")
	var parent_found := _router._resolve(params.get("parent_path", "."))
	if not parent_found["ok"]:
		return parent_found
	var parent: Node = parent_found["node"]
	var node_type := str(params.get("node_type", ""))
	var names: Array = params.get("names", [])
	if names.is_empty():
		return _router._fail("VALIDATION_ERROR", "'names' must be a non-empty array.")
	var properties: Dictionary = params.get("properties", {})

	var nodes: Array = []
	for raw_name in names:
		var built := _build_node(node_type, str(raw_name), properties, "")
		if built.has("ok"):
			for created_node in nodes:
				created_node.free()
			return built
		nodes.append(built["node"])

	# #477 (parent rule): batch-created nodes under a non-editable instanced
	# parent are all lost on save — one verdict covers them (they share the
	# parent); a per-node verdict would repeat the same token.
	var persistence := _router._helpers.persistent_target(parent)
	# Dry-run defense-in-depth (PR #545 review): the MCP layer enforces preview
	# semantics (run_or_preview never sends this command with dry_run set), but
	# a raw envelope carrying dry_run: true must not mutate the tree either —
	# the batch_set_property handler honors the flag the same way.
	if bool(params.get("dry_run", false)):
		var planned: Array = []
		var planned_changes: Array = []
		for node in nodes:
			var p := Inspect.relative_path(node, root)
			planned.append(p)
			planned_changes.append(MCPReceipt.change(
				p, "add", null, {"type": node.get_class(), "name": String(node.name)}
			))
		return _router._ok({
			"created": [],
			"count": planned.size(),
			"saved": false,
			"dry_run": true,
			"undoable": _router._helpers.undoable_for_count(names.size()),
			"hint": "" if _router._helpers.undoable_for_count(names.size()) else _router._helpers.undo_threshold_hint(names.size()),
			"receipt": MCPReceipt.make("created", planned_changes),
		})
	# #523: batch creates share the UndoRedo threshold — the decision + hint
	# live on the router (one site), same honesty shape as batch_set_property.
	var undoable := _router._helpers.undoable_for_count(names.size())
	if not undoable:
		for node in nodes:
			parent.add_child(node)
			node.set_owner(root)
	else:
		# #528: one shared N-child commit (one undo action for the batch).
		_router._helpers.commit_add_children(parent, nodes, "Batch create %d %s" % [nodes.size(), node_type])

	var created: Array = []
	var changes: Array = []
	for node in nodes:
		var p := Inspect.relative_path(node, root)
		if root.get_node_or_null(NodePath(p)) == null:
			continue
		created.append(p)
		changes.append(MCPReceipt.change(
			p, "add", null, {"type": node.get_class(), "name": String(node.name)}
		))
	var edit_summary := "created nodes %s" % str(created)
	var save_outcome := _maybe_save(params, root, edit_summary)
	if not save_outcome.get("ok", false):
		return save_outcome["failure"]
	var result := _router._helpers.with_persistence({
		"created": created,
		"count": created.size(),
		"saved": bool(save_outcome.get("saved", false)),
		"undoable": undoable,
		"hint": "" if undoable else _router._helpers.undo_threshold_hint(names.size()),
		"receipt": MCPReceipt.make("created" if not created.is_empty() else "noop", changes),
	}, persistence)
	result = _stamp_saved(result, root, save_outcome)
	return _router._ok(result)


func _cmd_apply_node_edits(params: Dictionary) -> Dictionary:
	var root := EditorInterface.get_edited_scene_root()
	if root == null:
		return _router._fail("PRECONDITION_FAILED", "No scene is open.", "active_scene")
	var edits: Array = params.get("edits", [])
	if edits.is_empty():
		return _router._fail("VALIDATION_ERROR", "'edits' must be a non-empty array.")

	var to_apply: Array = []  # each: {node, property, value, old}
	var edited_paths: Array = []
	var skipped: Array = []
	var persistence: Array = []  # #477: one verdict per edited node (#528: shared helper)
	var verdict_nodes: Array = []
	var verdict_paths: Array = []
	for edit in edits:
		var found := _router._resolve(edit.get("node_path", ""))
		if not found["ok"]:
			return found  # a specific bad path is a hard error
		var node: Node = found["node"]
		var properties: Dictionary = edit.get("properties", {})
		var applied_any := false
		for prop in properties:
			var prop_name := str(prop)
			var prop_type := _router._helpers.property_type(node, prop_name)
			if prop_type == -1:
				skipped.append({
					"node_path": str(edit.get("node_path")),
					"property": prop_name,
					"reason": "no such property",
				})
				continue
			to_apply.append({
				"node": node,
				"property": prop_name,
				"value": Coerce.from_json(properties[prop], prop_type),
				"old": node.get(prop_name),
			})
			applied_any = true
		if applied_any:
			var node_path := Inspect.relative_path(node, root)
			edited_paths.append(node_path)
			# #477: each edited node gets its own verdict — one aggregate ok
			# must never hide a target the save drops. Stamped by the shared
			# helper (#528).
			verdict_nodes.append(node)
			verdict_paths.append(node_path)
	persistence = _router._helpers.persistence_entries(verdict_nodes, verdict_paths)

	# Dry-run defense-in-depth (PR #545 review): the MCP layer enforces preview
	# semantics (run_or_preview never sends this command with dry_run set), but
	# a raw envelope carrying dry_run: true must not mutate the tree either.
	if bool(params.get("dry_run", false)):
		var preview_changes: Array = []
		var preview_changed := false
		for item in to_apply:
			if Coerce.values_equal(item["value"], item["old"]):
				continue
			preview_changed = true
			preview_changes.append(MCPReceipt.change(
				Inspect.relative_path(item["node"], root), "set", item["old"], item["value"]
			))
		return _router._ok({
			"edited": [],
			"skipped": skipped,
			"count": 0,
			"saved": false,
			"dry_run": true,
			"undoable": _router._helpers.undoable_for_count(to_apply.size()),
			"hint": "" if _router._helpers.undoable_for_count(to_apply.size()) else _router._helpers.undo_threshold_hint(to_apply.size(), "applies"),
			"persistence": persistence,
			"receipt": MCPReceipt.make(
				("updated" if preview_changed else "existed") if not to_apply.is_empty() else "noop",
				preview_changes,
			),
		})

	if not to_apply.is_empty():
		# #523: per-node property edits share the UndoRedo threshold — the
		# decision + hint live on the router (one site), same honesty shape as
		# batch_set_property.
		var undoable := _router._helpers.undoable_for_count(to_apply.size())
		if not undoable:
			for item in to_apply:
				item["node"].set(item["property"], item["value"])
			# #643: no UndoRedo commit here, so mark the scene dirty explicitly.
			EditorInterface.mark_scene_as_unsaved()
		else:
			var undo_redo := EditorInterface.get_editor_undo_redo()
			undo_redo.create_action("Apply %d node edits" % to_apply.size())
			for item in to_apply:
				undo_redo.add_do_property(item["node"], item["property"], item["value"])
				undo_redo.add_undo_property(item["node"], item["property"], item["old"])
			undo_redo.commit_action()
		for item in to_apply:
			_router._helpers.invalidate_prop_cache(item["node"])

	var changes: Array = []
	var changed := false
	for item in to_apply:
		var after: Variant = item["node"].get(item["property"])
		if Coerce.values_equal(after, item["old"]):
			continue
		changed = true
		changes.append(MCPReceipt.change(
			Inspect.relative_path(item["node"], root), "set", item["old"], after
		))
	var edit_summary := "edited nodes %s" % str(edited_paths)
	var save_outcome := _maybe_save(params, root, edit_summary, changed)
	if not save_outcome.get("ok", false):
		return save_outcome["failure"]
	var result := {
		"edited": edited_paths,
		"skipped": skipped,
		"count": edited_paths.size(),
		"saved": bool(save_outcome.get("saved", false)),
		"undoable": _router._helpers.undoable_for_count(to_apply.size()),
		"hint": "" if _router._helpers.undoable_for_count(to_apply.size()) else _router._helpers.undo_threshold_hint(to_apply.size(), "applies"),
		"persistence": persistence,
		"receipt": MCPReceipt.make(
			("updated" if changed else "existed") if not to_apply.is_empty() else "noop",
			changes,
		),
	}
	result = _stamp_saved(result, root, save_outcome)
	return _router._ok(result)
