@tool
class_name MCPHelpers
extends RefCounted
## The shared domain helpers the handlers consume (issue #522).
##
## The command router used to host all of this, which made it a helpers
## grab-bag rather than pure dispatch: file I/O, node resolution, the
## property-type cache, persistence truth (#458/#477), instantiation
## validation, the #523 batch-threshold decision, input validation, and
## project-info collectors. Handlers now reach for THIS module (via the
## router's `_helpers` reference, which carries no back-reference cycle into
## the handlers), and the router stays dispatch + envelope builders +
## router-owned commands.
##
## Everything returning to the bridge stays JSON-safe (see
## .claude/rules/addon.md); Godot type coercion lives in type_coerce.gd and
## is never duplicated here.

const Inspect := preload("./scene_inspect.gd")
const Coerce := preload("./type_coerce.gd")
const SaveGuard := preload("./mcp_save_guard.gd")

## The shared UndoRedo 20-node threshold (issue #523, extends #461): batches of
## property applies / node creates / node edits above this size bypass
## EditorUndoRedoManager for perf and MUST report `undoable: false` + a hint —
## the agent otherwise believes undo covers the whole batch. One const owns the
## value so a future retune updates the hint too (it interpolates this).
const UNDO_THRESHOLD := 20


# -- file system helpers (shared by scripts, shaders, resources) --------------

## "" when `path` is a res:// path contained in the project root, else a
## specific hint for a VALIDATION_ERROR (issue #909). The contract-C1 name the
## handlers call; the normaliser itself lives in the dependency-free leaf
## mcp_paths.gd (MCPPaths), so type_coerce.gd can use it without a cycle.
static func res_path_error(path: String) -> String:
	return MCPPaths.res_path_error(path)


## res_path_error, but "" for an empty ("not specified") or uid:// value.
static func optional_res_path_error(path: String) -> String:
	return MCPPaths.optional_res_path_error(path)


## Write text to a file (creating parent dirs) and tell the editor to re-import it.
## Used as the UndoRedo do/undo callback for script writes.
func write_file_text(path: String, text: String) -> void:
	if MCPPaths.res_path_error(path) != "":
		push_warning("Refusing file callback outside project containment: %s" % path)
		return
	var base_dir := path.get_base_dir()
	if not DirAccess.dir_exists_absolute(base_dir):
		DirAccess.make_dir_recursive_absolute(base_dir)
	var file := FileAccess.open(path, FileAccess.WRITE)
	if file != null:
		file.store_string(text)
		file.close()
	EditorInterface.get_resource_filesystem().update_file(path)


## Write raw bytes to a file (creating parent dirs) and re-import it. The UndoRedo
## undo callback for file deletion (#217), so binary resources round-trip exactly.
func write_file_bytes(path: String, bytes: PackedByteArray) -> void:
	if MCPPaths.res_path_error(path) != "":
		push_warning("Refusing file callback outside project containment: %s" % path)
		return
	var base_dir := path.get_base_dir()
	if not DirAccess.dir_exists_absolute(base_dir):
		DirAccess.make_dir_recursive_absolute(base_dir)
	var file := FileAccess.open(path, FileAccess.WRITE)
	if file != null:
		file.store_buffer(bytes)
		file.close()
	EditorInterface.get_resource_filesystem().update_file(path)


func remove_file(path: String) -> void:
	if MCPPaths.res_path_error(path) != "":
		push_warning("Refusing file callback outside project containment: %s" % path)
		return
	if FileAccess.file_exists(path):
		DirAccess.remove_absolute(path)
		EditorInterface.get_resource_filesystem().update_file(path)


## Remove a file and its Godot 4.4+ ".uid" sidecar (if present), so undoing a
## freshly-created resource leaves nothing orphaned.
func remove_file_with_uid(path: String) -> void:
	if MCPPaths.res_path_error(path) != "":
		push_warning("Refusing file callback outside project containment: %s" % path)
		return
	remove_file(path)
	var uid_path := path + ".uid"
	if FileAccess.file_exists(uid_path):
		DirAccess.remove_absolute(uid_path)
		EditorInterface.get_resource_filesystem().update_file(uid_path)


# -- property & node helpers (shared by many handlers) ------------------------

## Apply JSON properties to an object, coercing each value to the property's type.
## Unknown properties are skipped. Used for freshly-created (not-yet-in-tree) nodes,
## where the whole add is one undoable action.
func apply_props(obj: Object, props: Dictionary) -> void:
	for key in props:
		var pt := property_type(obj, str(key))
		if pt != -1:
			obj.set(str(key), Coerce.from_json(props[key], pt))


## Add `child` under `parent` as one undoable action; return its scene-relative path.
func commit_add_child(parent: Node, child: Node, action_name: String) -> String:
	var root := EditorInterface.get_edited_scene_root()
	var ur := EditorInterface.get_editor_undo_redo()
	ur.create_action(action_name)
	ur.add_do_method(parent, "add_child", child)
	ur.add_do_method(child, "set_owner", root)
	ur.add_do_reference(child)
	ur.add_undo_method(parent, "remove_child", child)
	ur.commit_action()
	return Inspect.relative_path(child, root)


## #477: the same commit as :meth:`commit_add_child`, plus the persistence verdict
## for the create (the parent rule — probed BEFORE the child is added). Returns
## {path, persistence} so create-family handlers stamp their results uniformly.
func commit_add_child_with_persistence(
	parent: Node, child: Node, action_name: String
) -> Dictionary:
	var persistence := persistent_target(parent)
	var path := commit_add_child(parent, child, action_name)
	return {"path": path, "persistence": persistence}


## #528: the composite N-child variant — add every child under `parent` as ONE
## undoable action. Each child is its own undo step (add_child + set_owner on
## the do side, remove_child on the undo side, one add_do_reference per child
## so the undo history holds the references), matching commit_add_child's
## semantics for N nodes. When `own_subtrees` is true each child's whole
## subtree is owned by the root inside the same action (compose needs that;
## batch-create's children are flat). Returns the scene-relative paths in
## input order.
func commit_add_children(parent: Node, children: Array, action_name: String, own_subtrees := false) -> Array:
	var root := EditorInterface.get_edited_scene_root()
	var ur := EditorInterface.get_editor_undo_redo()
	ur.create_action(action_name)
	for child in children:
		ur.add_do_method(parent, "add_child", child)
		if own_subtrees:
			ur.add_do_method(self, "_own_subtree", child, root)
		else:
			ur.add_do_method(child, "set_owner", root)
		ur.add_do_reference(child)
		ur.add_undo_method(parent, "remove_child", child)
	ur.commit_action()
	var paths: Array = []
	for child in children:
		paths.append(Inspect.relative_path(child, root))
	return paths


## The recursive-own callback registered inside a commit_add_children action
## (a bound Callable target needs one object: the helpers module itself).
func _own_subtree(node: Node, root: Node) -> void:
	own_recursive(node, root)


## #477 per-target verdicts, single-sourced (#528): build the persistence entry
## list for `nodes` (one {node_path, persisted[, reason, hint]} per node) in
## the order given. `paths` carries the already-resolved scene-relative paths
## (the callers compute them once and reuse them for `applied`); pass an empty
## array to resolve the paths here. The one implementation batch + composite
## stamp from — a drift here previously shipped between batch_set_property and
## apply_node_edits.
func persistence_entries(nodes: Array, paths: Array = []) -> Array:
	var entries: Array = []
	for i in range(nodes.size()):
		var node: Node = nodes[i]
		var node_path: String = paths[i] if i < paths.size() else Inspect.relative_path(node, EditorInterface.get_edited_scene_root())
		var verdict := persistent_target(node)
		var entry := {"node_path": node_path, "persisted": bool(verdict.get("ok", false))}
		if not verdict.get("ok", false):
			entry["reason"] = str(verdict.get("reason", ""))
			entry["hint"] = str(verdict.get("hint", ""))
		entries.append(entry)
	return entries


## Parse {ok, value: Vector2i} from a JSON [x, y] array or {x, y} dict, or a structured
## VALIDATION_ERROR keyed by `field`. Rejects missing/short/invalid input rather than
## silently defaulting components to 0 (which would target the wrong cell).
func parse_vec2i(value: Variant, field: String, ok: Callable, fail: Callable) -> Dictionary:
	if value is Array and (value as Array).size() == 2:
		return ok.call(Vector2i(int(value[0]), int(value[1])))
	if value is Dictionary and value.has("x") and value.has("y"):
		return ok.call(Vector2i(int(value["x"]), int(value["y"])))
	return fail.call("VALIDATION_ERROR", "'%s' must be [x, y] integer coordinates." % field)


# -- instantiation helpers (shared by domain handlers) ------------------------

## Instantiate a class via ClassDB, validating it inherits from expected_base.
## Returns {ok: true, obj: Object} on success, or a VALIDATION_ERROR envelope;
## a type mismatch frees a non-RefCounted instance before failing (RefCounted
## resources are left to the caller / GC, as they can't be free()d directly).
## noun ("mesh", "shape", ...) is woven into the can-instantiate message.
## When expected_base is empty, only the can_instantiate + null checks run
## (useful for whitelist-validated types, or unions the caller checks itself).
## `fail` is the caller's envelope builder so error codes stay centralized.
func instantiate_validated(
	cls_name: String, fail: Callable, expected_base: String = "", noun: String = ""
) -> Dictionary:
	var label := "'%s'" % cls_name if noun.is_empty() else "%s '%s'" % [noun, cls_name]
	if not ClassDB.can_instantiate(cls_name):
		return fail.call("VALIDATION_ERROR", "Cannot instantiate %s." % label)
	var obj: Object = ClassDB.instantiate(cls_name)
	if obj == null:
		return fail.call("VALIDATION_ERROR", "Could not instantiate '%s'." % cls_name)
	if not expected_base.is_empty() and cls_name != expected_base and not ClassDB.is_parent_class(cls_name, expected_base):
		if not (obj is RefCounted):
			obj.free()
		return fail.call("VALIDATION_ERROR", "'%s' is not a %s." % [cls_name, expected_base])
	return {"ok": true, "obj": obj}


# -- resource helpers (shared by resources, theme_ui) ---------------------------

## Load a resource, set a property, and re-save — the UndoRedo callback for edits.
func set_and_save_resource(path: String, property: String, value: Variant) -> void:
	if MCPPaths.res_path_error(path) != "":
		push_warning("Refusing resource callback outside project containment: %s" % path)
		return
	var res: Resource = ResourceLoader.load(path)
	if res == null:
		return
	res.set(property, value)
	ResourceSaver.save(res, path)
	EditorInterface.get_resource_filesystem().update_file(path)


# -- scene-tree helpers (shared by mutations, node_parity) --------------------

## Set owner of a node and its whole subtree to the scene root so it is saved.
##
## #642: stop descending at an instanced sub-scene — a node with a non-empty
## ``scene_file_path``. Owning the instance's *internal* nodes would serialize the
## instance's internals as local nodes on save (duplicating them, or corrupting
## the scene). The instance root itself IS owned (done below); its children belong
## to the instanced scene, not this one. This matches the editor's Scene dock.
func own_recursive(node: Node, root: Node) -> void:
	if node != root:
		node.owner = root
	if not node.scene_file_path.is_empty():
		return  # an instanced sub-scene root: own it, never descend into its internals
	for child in node.get_children():
		own_recursive(child, root)


## Resolve a node by scene-relative path, returning {ok, node} or an error body.
## `fail` is the caller's envelope builder (the router's _fail) so error codes
## stay centralized there.
func resolve_node(raw_path: Variant, fail: Callable) -> Dictionary:
	var root := EditorInterface.get_edited_scene_root()
	if root == null:
		return fail.call("PRECONDITION_FAILED", "No scene is open.", "active_scene")
	var path_str := Inspect.normalize_node_path(str(raw_path))
	var node: Node = root.get_node_or_null(NodePath(path_str))
	if node == null:
		return fail.call("RESOURCE_NOT_FOUND", "No node at '%s'." % str(raw_path))
	return {"ok": true, "node": node}


# -- scene tabs (#958) --------------------------------------------------------

## Generation of the newest open request; an older retry chain stops as soon as
## a new open supersedes it.
var _reassert_token := 0

## Re-assert cadence and budget for the tab switch (#958, #995). The live-editor
## helper waits up to 30 s for activation; the chain must not give up first, or a
## slow editor under load leaves the previous tab active and the caller sees a
## spurious timeout.
const REASSERT_INTERVAL := 0.2
const REASSERT_MAX_ATTEMPTS := 150  # 30 s at REASSERT_INTERVAL

## Open `scene_path` and keep re-asserting the switch for the caller's budget.
## `open_scene_from_path` returns before a just-written scene's tab is current
## (the editor's filesystem scan is asynchronous), which leaves the previous tab
## active even though the new scene is open. Re-opening an already-open tab
## activates it, so retry until it is the edited root (or give up).
func open_scene_activated(scene_path: String) -> void:
	# A newer open supersedes any running chain: otherwise two overlapping
	# chains would alternate the active scene across their ticks (a chain lives
	# REASSERT_MAX_ATTEMPTS x REASSERT_INTERVAL).
	_reassert_token += 1
	EditorInterface.open_scene_from_path(scene_path)
	_reassert_scene_active.call_deferred(scene_path, 0, _reassert_token)


func _reassert_scene_active(scene_path: String, attempt: int, token: int) -> void:
	if token != _reassert_token:
		return  # superseded by a newer open
	var root := EditorInterface.get_edited_scene_root()
	if root != null and root.scene_file_path == scene_path:
		return
	if attempt >= REASSERT_MAX_ATTEMPTS:
		push_warning(
			"MCPHelpers: scene '%s' did not become active after %d attempts; the editor may be busy"
				% [scene_path, attempt]
		)
		return
	# Re-open each tick: an already-open tab is activated, and a tab that never
	# appeared (async scan) gets another open attempt.
	EditorInterface.open_scene_from_path(scene_path)
	var tree := Engine.get_main_loop() as SceneTree
	if tree == null:
		return
	tree.create_timer(REASSERT_INTERVAL, true, false, true).timeout.connect(
		_reassert_scene_active.bind(scene_path, attempt + 1, token)
	)


# -- persistence truth (#458) -------------------------------------------------

## Whether a change to this node survives a scene save. Mirrors 4.7's
## SceneState::_parse_node: a node is packed only when its owner is the edited root or
## an editable instance, and a skipped node's subtree is never visited — so every node
## on the path up to the root must qualify. Returns {ok: true} or {ok: false, reason, hint}.
func persistent_target(node: Node) -> Dictionary:
	# A null node is never persisted regardless of scene state — checked before
	# the editor access so the guard holds even where the editor is absent
	# (headless tests; the editor hard-errors on get_edited_scene_root there).
	if node == null:
		return _not_persisted("node_not_owned", "No scene is open, so nothing can be saved.")
	var root := EditorInterface.get_edited_scene_root()
	if root == null:
		return _not_persisted("node_not_owned", "No scene is open, so nothing can be saved.")
	var current := node
	while current != root:
		if current == null:
			return _not_persisted("node_not_owned", "The target is not inside the edited scene, so changes to it are never saved.")
		var node_owner := current.owner
		if node_owner == null:
			return _not_persisted(
				"node_not_owned",
				"'%s' has no owner in the edited scene (e.g. it was added by a @tool script), so it is not saved — the change shows in the editor but is lost on reload." % root.get_path_to(current)
			)
		if node_owner != root and not root.is_editable_instance(node_owner):
			var instance := str(root.get_path_to(node_owner))
			return _not_persisted(
				"instanced_child_not_editable",
				"'%s' is inside the instanced scene '%s', which does not have Editable Children enabled — the change shows in the editor but will not be saved. Enable Editable Children on '%s', or target a node the scene owns." % [root.get_path_to(node), instance, instance]
			)
		current = current.get_parent()
	return {"ok": true}


func _not_persisted(reason: String, hint: String) -> Dictionary:
	return {"ok": false, "reason": reason, "hint": hint}


## Stamp a persistence verdict onto a mutation result: always `persisted`, plus `reason`
## and `hint` when the applied change will not be saved.
func with_persistence(result: Dictionary, verdict: Dictionary) -> Dictionary:
	var persisted := bool(verdict.get("ok", false))
	result["persisted"] = persisted
	if not persisted:
		result["reason"] = str(verdict.get("reason", ""))
		result["hint"] = str(verdict.get("hint", ""))
	return result


# -- UndoRedo batch-threshold decision (#523) ---------------------------------

## Whether a batch of `count` applies bypasses the undo stack (perf) — the one
## decision site for the shared threshold, so all three batch tools agree.
func undoable_for_count(count: int) -> bool:
	return count <= UNDO_THRESHOLD


## The #461/#523 hint for a non-undoable batch: names the size and the shared
## threshold so a future retune updates one place. Single-sourced — every
## threshold-aware tool stamps this into its result verbatim.
func undo_threshold_hint(count: int, noun: String = "nodes") -> String:
	return (
		"%d %s exceeds the %d-node UndoRedo threshold: this batch was applied "
		+ "directly without undo support. Undo will not revert it."
	) % [count, noun, UNDO_THRESHOLD]


## Whether an edit to a resource the node uses survives a scene save. `chain` is the edited
## resource first, then each resource embedding it, out to the one the node holds; the first
## with a path decides. A sub-resource of the edited scene saves with the node. A resource
## file, or a sub-resource of a loaded non-scene file, is saved by the editor alongside the
## scene (EditorNode::_save_external_resources, 4.7) even when the node is not. A sub-resource
## of another scene is never re-saved. No path at all: embedded through the node itself.
func resource_persistence(node: Node, chain: Array) -> Dictionary:
	var root := EditorInterface.get_edited_scene_root()
	for item in chain:
		var resource := item as Resource
		if resource == null or resource.resource_path.is_empty():
			continue
		var container := resource.resource_path.get_slice("::", 0)
		if root != null and container == root.scene_file_path:
			break
		if not resource.resource_path.contains("::"):
			return {"ok": true}
		if ResourceLoader.has_cached(container) and not (ResourceLoader.get_cached_ref(container) is PackedScene):
			return {"ok": true}
		return _not_persisted(
			"embedded_in_other_resource",
			"This %s is embedded in '%s', which is not saved with the current scene — the change shows in the editor but is lost on reload. Edit it in '%s' directly, or give the node its own %s." % [resource.get_class(), container, container, resource.get_class()]
		)
	return persistent_target(node)


## Whether removing `group` from this node survives a save. The packer writes only the groups
## a node adds on top of the scenes it comes from (SceneState::_parse_node, 4.7), so a group an
## instanced or inherited scene gives the node is back after a reload.
func group_removal_persistence(node: Node, group: String) -> Dictionary:
	var verdict := persistent_target(node)
	if not verdict["ok"]:
		return verdict
	for entry in _base_states(node):
		var state: SceneState = entry[0]
		if group in state.get_node_groups(entry[1]):
			var source: String = state.get_path() if not state.get_path().is_empty() else "the scene it comes from"
			return _not_persisted(
				"group_from_base_scene",
				"'%s' gets group '%s' from '%s', so removing it is not saved — the group is back after a reload. Remove it in '%s' instead." % [EditorInterface.get_edited_scene_root().get_path_to(node), group, source, source]
			)
	return verdict


## The saved scene states this node comes from, as [SceneState, node index] pairs — the
## GDScript mirror of 4.7's PropertyUtils::get_node_states_stack, which the packer diffs a
## node against. Empty for a node only the edited scene defines. Node's own state accessors
## are not exposed to scripts, so each level's state is read from its (cached) PackedScene.
func _base_states(node: Node) -> Array:
	var root := EditorInterface.get_edited_scene_root()
	var states := []
	var current := node
	while current != null:
		var state: SceneState = null
		if current == root:
			if not root.scene_file_path.is_empty() and ResourceLoader.exists(root.scene_file_path):
				var own := load(root.scene_file_path) as PackedScene
				if own != null:
					state = own.get_state().get_base_scene_state()
		elif not current.scene_file_path.is_empty():
			var instanced := load(current.scene_file_path) as PackedScene
			if instanced != null:
				state = instanced.get_state()
		var relative := current.get_path_to(node)
		while state != null:
			for i in state.get_node_count():
				if str(state.get_node_path(i)).trim_prefix("./") == str(relative):  # SceneState paths read "./Label"
					states.append([state, i])
					break
			state = state.get_base_scene_state()
		if current == root:
			break
		current = current.owner
	return states


# -- property-type cache (batch-heavy paths) ----------------------------------

## The Variant.Type of an object's property, or -1 if it has no such property.
## Uses a per-object cache so repeated lookups (e.g. batch operations) are O(1)
## instead of O(n) over the property list. Cache refreshes automatically on a
## cache miss so attaching scripts / adding exported vars doesn't leave stale data.
## Entries carry a WeakRef to the cached object (#540): Godot reuses instance ids
## after free, so on a hit the ref is validated against the object being read —
## a dead or mismatched entry refreshes instead of serving stale property types.
var _prop_cache: Dictionary = {}  # {Object instance_id: {"obj": WeakRef, "props": {name: type}}}
const MAX_PROP_CACHE_SIZE := 256

func _prune_prop_cache() -> void:
	if _prop_cache.size() > MAX_PROP_CACHE_SIZE:
		_prop_cache.clear()

func property_type(obj: Object, property: String) -> int:
	var obj_id := obj.get_instance_id()
	var entry: Dictionary = _prop_cache.get(obj_id, {})
	var cached_obj: Variant = entry.get("obj")
	var valid_ref: bool = cached_obj is WeakRef and (cached_obj as WeakRef).get_ref() == obj
	var cache: Dictionary = entry.get("props", {}) if valid_ref else {}
	if not valid_ref or not cache.has(property):
		# Refresh on miss or dead/mismatched entry: the property list may have
		# changed (script attached, etc.), or the entry belonged to a freed
		# object whose id was reused (#540).
		cache = {}
		for prop_entry in obj.get_property_list():
			# #641: group/category/subgroup entries are headings, not settable
			# properties (their type is TYPE_NIL and set() silently no-ops) — skip
			# them so property_type reports "no property" instead of accepting them.
			var usage := int(prop_entry.get("usage", 0))
			if usage & (PROPERTY_USAGE_GROUP | PROPERTY_USAGE_CATEGORY | PROPERTY_USAGE_SUBGROUP):
				continue
			cache[prop_entry["name"]] = int(prop_entry["type"])
		_prop_cache[obj_id] = {"obj": weakref(obj), "props": cache}
		_prune_prop_cache()
	return cache.get(property, -1)


## Call after a batch operation that mutated many objects so stale caches don't leak.
func invalidate_prop_cache(obj: Object) -> void:
	_prop_cache.erase(obj.get_instance_id())


# -- input validation (shared by runtime_session) ------------------------------

const SIM_MOUSE_BUTTONS := ["left", "right", "middle", "wheel_up", "wheel_down"]


## A mouse button name is valid when empty (motion) or a known button.
func valid_mouse_button(name: String) -> bool:
	return name.is_empty() or name in SIM_MOUSE_BUTTONS


## Return a reason string if an input-sequence event is malformed, else "" (valid).
func invalid_input_event(event: Variant) -> String:
	if not (event is Dictionary):
		return "must be an object"
	match str(event.get("type", "")):
		"key":
			return "" if not str(event.get("key", "")).is_empty() else "'key' is required"
		"action":
			return "" if not str(event.get("action", "")).is_empty() else "'action' is required"
		"mouse":
			return "" if valid_mouse_button(str(event.get("button", ""))) else "invalid 'button'"
		_:
			return "'type' must be key/mouse/action"


# -- bitmask math (shared by physics, navigation) ------------------------------

## Shared by handlers that take 1-based bit indices (physics layers/mask,
## navigation layers). A valid value is an array of ints in [1, 32].
func valid_bits(value: Variant) -> bool:
	if not (value is Array):
		return false
	for bit in value:
		if typeof(bit) not in [TYPE_INT, TYPE_FLOAT]:
			return false
		var index := int(bit)
		if index < 1 or index > 32:
			return false
	return true


## Fold an array of 1-based bit indices into a bitmask. Out-of-range bits are
## ignored; validate with valid_bits first to reject bad input.
func bitmask(bits: Variant) -> int:
	var mask := 0
	if bits is Array:
		for bit in bits:
			var index := int(bit)
			if index >= 1 and index <= 32:
				mask |= 1 << (index - 1)
	return mask


func scene_name(root: Node) -> String:
	if not root.scene_file_path.is_empty():
		return root.scene_file_path.get_file()
	return String(root.name)


# -- scene-save containment + honesty (#1056-#1064) ---------------------------

## Shared pre-save validation + snapshot (scene target, referenced resources).
func preflight_scene_save(scene_path: String, root: Node) -> Dictionary:
	return SaveGuard.preflight_scene_save(scene_path, root)


## Post-save containment + write verification; returns structured ok/fail.
func verify_scene_save(snapshot: Dictionary, root: Node, expect_change: bool = false) -> Dictionary:
	return SaveGuard.verify_scene_save(snapshot, root, expect_change)


## Unsaved script/resource/scene report for an honest save response (#1062).
func unsaved_report(root: Node = null, saved_scene_path: String = "") -> Dictionary:
	return SaveGuard.unsaved_report(root, saved_scene_path)


func unsaved_hint(report: Dictionary) -> String:
	return SaveGuard.unsaved_hint(report)


func post_save_target_error(scene_path: String, noun: String = "Scene") -> String:
	return SaveGuard.post_save_target_error(scene_path, noun)


func scene_target_error(scene_path: String, for_write_new: bool = false) -> String:
	return SaveGuard.scene_target_error(scene_path, for_write_new)


func resources_for_scene(scene_path: String, root: Node) -> Array[String]:
	return SaveGuard.resources_for_scene(scene_path, root)


func scene_resources_error(scene_path: String, root: Node) -> String:
	return SaveGuard.scene_resources_error(scene_path, root)


func resource_target_error(scene_path: String, resources: Array) -> String:
	return SaveGuard.resource_target_error(scene_path, resources)


func autosave_preflight_error(root: Node = null) -> String:
	return SaveGuard.autosave_preflight_error(root)


func project_link_error() -> String:
	return SaveGuard.project_link_error()


## Stamp `unsaved_scripts`/`unsaved_resources` on a successful scene-save
## result and append the honest hint when other unsaved content remains.
func stamp_save_report(result: Dictionary, root: Node, scene_path: String) -> Dictionary:
	var report := unsaved_report(root, scene_path)
	result["unsaved_scripts"] = report.get("unsaved_scripts", [])
	result["unsaved_resources"] = report.get("unsaved_resources", [])
	var hint := unsaved_hint(report)
	if not hint.is_empty():
		var existing := str(result.get("hint", ""))
		result["hint"] = hint if existing.is_empty() else "%s %s" % [existing, hint]
	return result


## #738: EditorInterface's get_unsaved_scenes() is Godot 4.7+ (the addon floor is
## 4.4). Call it dynamically so every handler still parses on 4.4–4.6; returns
## ``null`` there so callers can degrade honestly instead of claiming a scene is
## clean. 4.7+ returns the array of unsaved scene paths.
func unsaved_scenes() -> Variant:
	if not EditorInterface.has_method("get_unsaved_scenes"):
		return null
	return EditorInterface.call("get_unsaved_scenes")


func autoloads() -> Dictionary:
	var autoloads: Dictionary = {}
	for entry in ProjectSettings.get_property_list():
		var key: String = entry["name"]
		if key.begins_with("autoload/"):
			autoloads[key.trim_prefix("autoload/")] = str(ProjectSettings.get_setting(key, ""))
	return autoloads


func input_actions() -> Array:
	var actions: Array = []
	for entry in ProjectSettings.get_property_list():
		var key: String = entry["name"]
		if key.begins_with("input/"):
			actions.append(key.trim_prefix("input/"))
	return actions