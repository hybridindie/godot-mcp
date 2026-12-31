@tool
class_name MCPCommandRouter
extends RefCounted
## Routes incoming command envelopes to cmd_* handlers (issues #3, #5).
##
## Pure dispatch + structured errors; every outcome is a JSON-safe response
## envelope — { id, ok, result } or { id, ok:false, error, hint[, required] } —
## never a raw error or crash (see .claude/rules/error-handling.md).
##
## Handlers receive the params dict and return a response *body* (without id) via
## the _ok / _fail builders; handle() stamps the id. Read-only inspection
## handlers (#5) read editor state through EditorInterface; safety/preconditions
## are owned by the MCP server, except the local guards needed to return a
## structured error instead of crashing.

const Inspect := preload("./scene_inspect.gd")
const Coerce := preload("./type_coerce.gd")
const SavePaths := preload("./mcp_save_paths.gd")

## The domain handler table (#522): adding a domain = one entry here, nothing
## else. Each script extends RefCounted, takes the router in _init, and exposes
## register(handlers) — the same contract every handler already satisfies.
## A handler that connects to a router signal must also expose
## drop_router_connections() and disconnect them there: dispose() calls it before
## clearing _instances, or the connection keeps the router/handler cycle alive.
## Order is irrelevant (registration is name-keyed); entries are alphabetical
## by file for readability.
const HANDLERS: Array = [
	preload("./handlers/animation.gd"),
	preload("./handlers/audio.gd"),
	preload("./handlers/batch.gd"),
	preload("./handlers/class_info.gd"),
	preload("./handlers/composite.gd"),
	preload("./handlers/debugger.gd"),
	preload("./handlers/editor.gd"),
	preload("./handlers/export.gd"),
	preload("./handlers/import_asset.gd"),
	preload("./handlers/input_map.gd"),
	preload("./handlers/input_recording.gd"),
	preload("./handlers/mesh_library.gd"),
	preload("./handlers/mutation.gd"),
	preload("./handlers/navigation.gd"),
	preload("./handlers/node_parity.gd"),
	preload("./handlers/particles.gd"),
	preload("./handlers/physics.gd"),
	preload("./handlers/profiling.gd"),
	preload("./handlers/project_fs.gd"),
	preload("./handlers/project_scaffold.gd"),
	preload("./handlers/project_tools.gd"),
	preload("./handlers/resources.gd"),
	preload("./handlers/runtime_inspect.gd"),
	preload("./handlers/runtime_session.gd"),
	preload("./handlers/scene_3d.gd"),
	preload("./handlers/scene_inspect.gd"),
	preload("./handlers/scene_session.gd"),
	preload("./handlers/scripts.gd"),
	preload("./handlers/shaders.gd"),
	preload("./handlers/theme_ui.gd"),
	preload("./handlers/tilemap.gd"),
	preload("./handlers/tileset.gd"),
	preload("./handlers/visual_shader.gd"),
]

var _handlers: Dictionary = {}
## The RefCounted handler instances (one per HANDLERS entry) — promoted to a
## member so they survive beyond _init(); dispose() clears it.
var _instances: Array = []
## The server's package version, learned from cmd_server_hello (issue #521) and
## surfaced here so the plugin entry can label the dock "godot-mcp <ver> / Godot".
var server_version := ""
## The server's enabled toolsets, learned from cmd_toolsets_update (#592) so the
## plugin entry can feed the dock's "Toolsets:" row. Empty until the first push.
var enabled_toolsets := PackedStringArray()
## False until the first cmd_toolsets_update arrives (#592): lets the dock show
## "(unknown)" for a server that predates the push, rather than the old lie
## "(none)" — an empty set and an unknown set are different states.
var toolsets_known := false
## The latest godot-mcp release the server found, learned from cmd_update_available
## (#629). Empty until a godot_check_for_updates finds one; the plugin reflects it
## into the dock's "Update:" row.
var latest_available := ""
## The server version the update check ran against (#629), for the "you have X" label.
var update_current := ""
## #978: the server's approval mode, pushed by cmd_approval_mode_update. Empty
## until the first push (an older server → the dock shows "(unknown)").
var approval_mode := ""
var approval_mode_known := false
## Set when an import had to defer its filesystem scan because one was already in
## flight (#628); the plugin re-issues a scan once the in-flight one finishes so the
## copied file is imported instead of silently missed.
var pending_rescan := false
# The EditorDebuggerPlugin that captures a played game's godot_mcp channel (issue #66).
# Set by the plugin entry; null in headless/unit contexts where there is no editor.
var _debugger: Object = null
# The EditorPlugin entry (issue #700): lets autoload handlers use the editor's
# add_autoload_singleton/remove_autoload_singleton (UndoRedo + panel refresh).
# Null in headless/unit contexts.
var _plugin: EditorPlugin = null
## The shared domain helpers (issue #522): handlers reach the shared logic
## through `_router._helpers` — no per-domain back-references, no cycle.
const MCPHelpers := preload("./mcp_helpers.gd")
var _helpers: MCPHelpers = null
## #978: mode ordering for validation + the dock's loosening guard.
const ApprovalModes := preload("./mcp_approval.gd")
## The consolidated runtime guards (#527).
const MCPGuards := preload("./mcp_guards.gd")
var _guards: MCPGuards = null

## Deferred responses (#906): a handler that cannot answer inside the frame
## returns defer()'s marker instead of a body, then calls complete(id, body)
## when its work finishes. The bridge sends the response on this signal, so the
## server still gets exactly one {id, ok, ...} envelope per request.
signal deferred_completed(command: String, response: Dictionary, exec_ms: float)
## #978: the server pushed a new approval mode; the plugin reflects it in the dock.
signal approval_mode_updated(mode: String)
## #978: a yolo bypass event; the plugin appends it to the dock log.
signal policy_event(tool: String, safety_class: String)
## The marker key. Single-producer invariant: only defer() (and handle(), which
## re-stamps an already-answered marker) mints a body carrying it. The bridge
## swallows any top-level body with this key and sends nothing, so a handler
## that echoed it (e.g. request params at the top level of its result) or
## hand-built a marker without registering would hang its request until the
## server's own timeout. Handlers return defer()'s marker verbatim, never build one.
const DEFERRED_KEY := "__godot_mcp_deferred"
## A little under the server's long-request timeout (#875, 120s) so the addon's
## TIMEOUT reaches the server before the server gives up on the id.
const DEFAULT_DEFERRED_TIMEOUT_SEC := 115.0
const _LONG_REQUEST_TIMEOUT_ENV := "GODOT_MCP_LONG_REQUEST_TIMEOUT"
## Seconds before a deferred request that never completes is failed with TIMEOUT.
var deferred_timeout_sec: float = _resolve_deferred_timeout()
# id -> {command, start_usec, token, timer}. The token tells a stale timer (from an
# earlier request that reused the id) apart from the live one.
var _pending_deferred: Dictionary = {}
var _deferred_token := 0
## Ids completed recently, bounded. A dispatch may be re-entered (a handler may
## call handle()), which resets _deferred_this_call; this set lets the outer
## dispatch still recognise a marker it already answered as legitimate (#938).
var _recently_completed: Dictionary = {}
const _RECENTLY_COMPLETED_MAX := 64
# The envelope being dispatched, so defer() knows which id it answers.
var _current_id := ""
var _current_command := ""
var _current_start_usec := 0
var _deferred_this_call := false
# True while cmd_run_commands dispatches a sub-command: the batch answers now,
# so defer() refuses before the handler starts any work.
var _in_batch := false
var _current_sub_command := ""


## Inject the MCPDebugger so runtime-inspection handlers can read cached live state.
func set_debugger(debugger: Object) -> void:
	_debugger = debugger


## Inject the EditorPlugin entry (issue #700). Null in headless contexts; autoload
## handlers fall back to ProjectSettings when no plugin is available.
func set_plugin(plugin: EditorPlugin) -> void:
	_plugin = plugin


func has_plugin() -> bool:
	return _plugin != null


## Register an autoload through the editor API so the Autoload panel refreshes and
## the action lands on the editor undo stack (issue #700).
func add_autoload_singleton(name: String, path: String) -> void:
	if _plugin != null:
		_plugin.add_autoload_singleton(name, path)


## Remove an autoload through the editor API (undo + panel refresh, issue #700).
func remove_autoload_singleton(name: String) -> void:
	if _plugin != null:
		_plugin.remove_autoload_singleton(name)


## Break the router/handler reference cycle so this cluster can actually be freed.
##
## Every handler keeps a `_router` back-reference, so neither side ever reaches a
## zero reference count; RefCounted cycles are never freed automatically (see the
## RefCounted class reference and weakref()). Called once from MCPBridge.dispose()
## on the plugin's exit path; commands arriving afterwards return the usual
## "Unknown command" error instead of dispatching.
func dispose() -> void:
	# #906: nothing pending may leak — answer it now, while the bridge can send.
	fail_pending_deferred("BRIDGE_DISCONNECTED", "The Godot MCP plugin shut down before this command finished. Re-enable the plugin and retry.")
	# #522: data-driven registration means there are no per-domain members to
	# clear — dropping the handler table + the helpers/guards references
	# frees the whole cluster (the handlers' only remaining back-reference
	# is via `_router` for the envelope builders, which dies with this object).
	_handlers.clear()
	_debugger = null
	_plugin = null
	# Let each handler drop the router signal connections it holds (see the
	# HANDLERS contract): a connection keeps its RefCounted target alive, so the
	# cycle dispose() exists to break would survive _instances.clear() (#939).
	for handler in _instances:
		if handler.has_method("drop_router_connections"):
			handler.drop_router_connections()
	_instances.clear()
	_helpers = null
	_guards = null

func _init() -> void:
	# Wire command strings are the cmd_<verb>_<noun> handler names (the matching MCP
	# tool drops the cmd_ prefix); see docs/architecture.md.
	_handlers["cmd_ping"] = _cmd_ping
	_handlers["cmd_get_project_info"] = _cmd_get_project_info
	# Server↔addon handshake (issue #530): addon version + Godot version + the
	# registered command list, consumed by the server's lazy handshake/cache and
	# surfaced in godot_get_server_info (fixes #521's never-assigned dock label).
	_handlers["cmd_get_addon_info"] = _cmd_get_addon_info
	# The server's half of the handshake (issue #521): it pushes its package
	# version right after fetching cmd_get_addon_info, so the dock can label the
	# connection "godot-mcp <calVer> / Godot <x.y.z>". Fire-and-forget from the
	# server (the response is ignored there); the addon stores + reflects it.
	_handlers["cmd_server_hello"] = _cmd_server_hello
	# Server-side toolset state for the dock's "Toolsets:" row (#592): the addon
	# has no view of the server's gating, so the server pushes the enabled set on
	# connect and after every toggle. Fire-and-forget, best-effort.
	_handlers["cmd_toolsets_update"] = _cmd_toolsets_update
	# Update notice (#629): fired when godot_check_for_updates finds a newer
	# release (opt-in, server-side). Fire-and-forget; the plugin reflects
	# `latest_available` into the dock's "Update:" row.
	_handlers["cmd_update_available"] = _cmd_update_available
	# #978: the server's approval mode, and yolo bypass events. Fire-and-forget
	# pushes from the server; the plugin reflects them into the dock.
	_handlers["cmd_approval_mode_update"] = _cmd_approval_mode_update
	_handlers["cmd_policy_event"] = _cmd_policy_event
	# Core: pop the current scene's undo history N steps (S4). Lives on the router
	# (not a domain handler) because it drives EditorUndoRedoManager directly.
	_handlers["cmd_undo"] = _cmd_undo
	# Core history parity + introspection (#529): redo mirrors undo; list_history
	# is the read-only orientation view of the same history. Same reason to live
	# on the router as cmd_undo — they drive EditorUndoRedoManager directly.
	_handlers["cmd_redo"] = _cmd_redo
	_handlers["cmd_list_history"] = _cmd_list_history
	# #760 checkpoints: the current undo-history pointer/depth, so the server can
	# mark a point and undo back to it without guessing the stack depth.
	_handlers["cmd_undo_state"] = _cmd_undo_state
	# Meta-command: execute a batch of sub-commands in one frame (issue #167).
	# Lives on the router (not a domain handler) because it re-dispatches via _route.
	_handlers["cmd_run_commands"] = _cmd_run_commands
	_helpers = MCPHelpers.new()
	_guards = MCPGuards.new(self)
	_history_override = null
	# Data-driven registration (#522): every domain handler is one HANDLERS
	# table entry, instantiated and registered in this single loop. Instances go
	# into _instances (a member) so the RefCounted handlers survive beyond
	# _init(); dispose() clears it.
	for handler_script in HANDLERS:
		var handler: RefCounted = handler_script.new(self)
		handler.register(_handlers)
		_instances.append(handler)


## Dispatch one envelope ({ id, command, params }) and return a response envelope.
##
## A deferred handler's marker comes back as-is (with the id stamped): the caller
## sends nothing now and waits for deferred_completed.
func handle(envelope: Dictionary) -> Dictionary:
	var request_id := str(envelope.get("id", ""))
	if not request_id.is_empty() and _pending_deferred.has(request_id):
		# The id still maps to a live deferred request: routing this one would put
		# two responses on one id (the server correlates by id), so refuse it once
		# without dispatching and leave the original as the id's only registration.
		var refused := _fail("VALIDATION_ERROR", "Request id '%s' is still waiting for a deferred response; send this command with a fresh id." % request_id)
		refused["id"] = request_id
		return refused
	# Dispatch state is reset here, not only where it is set: GDScript has no
	# finally, so an aborted dispatch (or batch) must not wedge the next one.
	_in_batch = false
	_current_sub_command = ""
	_current_id = request_id
	_current_command = str(envelope.get("command", ""))
	_current_start_usec = Time.get_ticks_usec()
	_deferred_this_call = false
	SavePaths.begin_dispatch()
	var body := _route(envelope)
	SavePaths.end_dispatch()
	var deferred_here := _deferred_this_call
	_current_id = ""
	_current_command = ""
	_current_start_usec = 0
	_deferred_this_call = false
	_in_batch = false
	_current_sub_command = ""
	if is_deferred(body):
		var marker_id := str(envelope.get("id", ""))
		var this_dispatch := str(body.get("id", "")) == marker_id
		if this_dispatch and (
			deferred_here or _pending_deferred.has(marker_id) or _recently_completed.has(marker_id)
		):
			body["id"] = marker_id
			return body
		# A hand-built marker that never registered would be swallowed by the
		# bridge, and the request would hang until the server's timeout (#938).
		body = _fail(
			"INTERNAL_ERROR",
			"'%s' returned a deferred marker it never registered; the request would hang. Call defer() and return its result." % str(envelope.get("command", "")),
		)
	if deferred_here:
		var id := str(envelope.get("id", ""))
		if not _pending_deferred.has(id):
			# complete() already answered this id: returning the body too would
			# send a second response, so hand back the (already answered) marker.
			return {DEFERRED_KEY: true, "id": id}
		# The handler deferred, then answered now anyway: this reply is the one
		# response, so drop the pending entry before its timer sends a second.
		_release_pending(id)
	if not body.has("ok"):
		# A handler that died on a GDScript error returns nothing. Answer now instead of
		# sending an ok-less body the server can only drop and time out on (#466).
		body = _fail("INTERNAL_ERROR", "'%s' failed inside the addon without producing a response (a GDScript error — see the editor Output panel)." % str(envelope.get("command", "")))
	body["id"] = str(envelope.get("id", ""))
	return body


## Mark the request being dispatched as answered later (#906). A handler calls
## this before starting its async work and returns the result: the marker when
## the request is now pending, or a structured failure (no request id, the id
## already pending, no SceneTree for the timeout) that it returns as its body
## without starting anything. Check with is_deferred().
##
## The marker carries the request id (`marker["id"]`): keep it and pass it to
## complete() — it is the public way to learn which id to answer. A second
## defer() in the same dispatch is idempotent: it returns the marker again and
## never registers the id twice — even after this dispatch's own complete()
## answered it, when a fresh registration would arm a timer that later sends a
## second (TIMEOUT) response for the same id.
func defer() -> Dictionary:
	if _deferred_this_call:
		return {DEFERRED_KEY: true, "id": _current_id}
	if _in_batch:
		return _fail("VALIDATION_ERROR", "'%s' answers asynchronously and cannot run inside run_commands; call it on its own." % _current_sub_command)
	if _current_id.is_empty():
		return _fail("VALIDATION_ERROR", "A deferred command needs a request 'id' to answer later; send the envelope with an id.")
	if _pending_deferred.has(_current_id):
		return _fail("VALIDATION_ERROR", "Request id '%s' is already waiting for a deferred response; use a fresh id." % _current_id)
	var tree := Engine.get_main_loop() as SceneTree
	if tree == null:
		return _fail("INTERNAL_ERROR", "No SceneTree to time out a deferred response; this command cannot run here.")
	_deferred_token += 1
	# godot-async rule: a signal that may never fire gets a timeout. The timer
	# keeps running while the editor is paused and ignores time scale.
	var timer := tree.create_timer(deferred_timeout_sec, true, false, true)
	timer.timeout.connect(_on_deferred_timeout.bind(_current_id, _deferred_token))
	_pending_deferred[_current_id] = {
		"command": _current_command,
		"start_usec": _current_start_usec,
		"token": _deferred_token,
		"timer": timer,
		# The budget this deadline was armed with: the hint must name it even if
		# deferred_timeout_sec changes before the timer fires (#938).
		"timeout": deferred_timeout_sec,
	}
	_deferred_this_call = true
	return {DEFERRED_KEY: true, "id": _current_id}


func is_deferred(body: Dictionary) -> bool:
	return body.has(DEFERRED_KEY)


func has_pending(id: String) -> bool:
	return _pending_deferred.has(id)


## Answer a deferred request (#906). Returns false when the id is not pending
## (already completed, timed out, cancelled or disposed): exactly one response.
##
## Main thread only: the completion is emitted and sent synchronously on the
## caller's thread, and neither WebSocketPeer nor the pending registry is
## thread-safe. Work that finished on a worker thread must hop back first, e.g.
## `router.call_deferred("complete", id, body)`. NavigationRegion2D/3D's
## `bake_finished` already satisfies this: the engine re-dispatches
## `_bake_finished` with call_deferred when the bake thread finishes, so the
## signal (and a handler completing from it) runs on the main thread.
##
## A false return after TIMEOUT or dispose() does not mean the work was undone:
## the server was told it failed, yet the effect may still have landed. A handler
## must therefore still register (and keep) its UndoRedo action for that work,
## so the user can undo it.
func complete(id: String, body: Dictionary) -> bool:
	if not _pending_deferred.has(id):
		return false
	var entry: Dictionary = _release_pending(id)
	var response := body.duplicate()
	if not response.has("ok") or is_deferred(response):
		response = _fail("INTERNAL_ERROR", "'%s' finished inside the addon without producing a response (a GDScript error — see the editor Output panel)." % str(entry.get("command", "")))
	response["id"] = id
	var exec_ms := (Time.get_ticks_usec() - int(entry.get("start_usec", 0))) / 1000.0
	_recently_completed[id] = true
	if _recently_completed.size() > _RECENTLY_COMPLETED_MAX:
		_recently_completed.erase(_recently_completed.keys()[0])
	deferred_completed.emit(str(entry.get("command", "")), response, exec_ms)
	return true


# Drop a pending entry and retire its timer: disconnect the timeout, then let it
# expire on the next frame instead of lingering for the full budget.
func _release_pending(id: String) -> Dictionary:
	var entry: Dictionary = _pending_deferred.get(id, {})
	_pending_deferred.erase(id)
	var timer: SceneTreeTimer = entry.get("timer", null)
	if timer != null:
		for connection: Dictionary in timer.timeout.get_connections():
			timer.timeout.disconnect(connection["callable"] as Callable)
		timer.time_left = 0.0
	return entry


## Fail every pending deferred request with one structured error. Called on
## dispose() and by the bridge when its session ends (stop, connection drop, peer
## replacement): server ids restart per instance, so a reply that outlived its
## session could pair with an unrelated request in the next one.
func fail_pending_deferred(code: String, hint: String) -> void:
	for id: String in _pending_deferred.keys():
		complete(id, _fail(code, hint))


func _on_deferred_timeout(id: String, token: int) -> void:
	if not _pending_deferred.has(id):
		return
	var entry: Dictionary = _pending_deferred[id]
	if int(entry.get("token", -1)) != token:
		return
	complete(id, _fail("TIMEOUT", "'%s' did not finish within %.1fs in the addon; it may still be running in the editor. Check the editor, then retry." % [
		str(entry.get("command", "")), float(entry.get("timeout", deferred_timeout_sec)),
	]))


static func _resolve_deferred_timeout() -> float:
	var raw := OS.get_environment(_LONG_REQUEST_TIMEOUT_ENV)
	if raw.is_valid_float() and raw.to_float() > 0.0:
		var server_timeout := raw.to_float()
		return maxf(server_timeout - 5.0, server_timeout * 0.9)
	return DEFAULT_DEFERRED_TIMEOUT_SEC


func has_command(command: String) -> bool:
	return _handlers.has(command)


func _route(envelope: Dictionary) -> Dictionary:
	if not envelope.has("command"):
		return _fail("VALIDATION_ERROR", "Envelope is missing 'command'.")
	var command := str(envelope["command"])
	if not _handlers.has(command):
		return _fail("VALIDATION_ERROR", "Unknown command '%s'." % command)
	var raw_params: Variant = envelope.get("params", {})
	if typeof(raw_params) != TYPE_DICTIONARY:
		return _fail("VALIDATION_ERROR", "'params' must be an object.")
	var handler: Callable = _handlers[command]
	return handler.call(raw_params as Dictionary)


func _cmd_ping(_params: Dictionary) -> Dictionary:
	return _ok({"pong": true})


## The UndoRedo object behind the edited scene's history — the one prologue the
## three history commands (cmd_undo / cmd_redo / cmd_list_history) share: the
## scene's object history when a scene is open, else the global history (null
## ur is handled by each caller, not here).
## A test-only seam overrides this (see _history_override).
var _history_override: UndoRedo = null


func _scene_history_undo_redo() -> UndoRedo:
	if _history_override != null:
		return _history_override
	var manager := EditorInterface.get_editor_undo_redo()
	var root := EditorInterface.get_edited_scene_root()
	var history_id: int = manager.get_object_history_id(root) if root != null else EditorUndoRedoManager.GLOBAL_HISTORY
	return manager.get_history_undo_redo(history_id)


## The custom context for an undo action that edits a NON-scene asset (script /
## resource / shader / file). The manager deduces a history from the action's
## first bound object and puts a non-Node operation in the **global** history —
## so `godot_undo` (which reads the edited scene's history) would revert an
## earlier *scene* edit instead (#640). Passing the edited scene root as the
## context routes the action into the scene history the undo tools read; with no
## scene open it returns null, keeping the action on the global history.
func asset_action_context() -> Object:
	return EditorInterface.get_edited_scene_root()


## Test seam: pin the history commands to a specific UndoRedo object
## (godot/tests/history_smoke.gd, where the editor's manager is unavailable).
## Production never calls this; the plugin entry drops the seam on dispose.
func set_history_seam(ur: UndoRedo) -> void:
	_history_override = ur


## Read-only snapshot of the edited scene's undo history for the plugin's dock
## row (#590): whether an action can be undone and, if so, its name. This is the
## human's view of the same guarantee the agent has — the last agent action is
## reversible with Ctrl+Z (house rule #6) — instead of opening the editor's Undo
## History panel and guessing which entry the agent added. Not a command; the
## plugin's own dock consumes it on the refresh tick. `current`/`count` let the
## #880 resource-change detector tell two same-named commits apart.
func history_snapshot() -> Dictionary:
	var ur := _scene_history_undo_redo()
	if ur == null:
		return {"has_undo": false, "action": "", "current": -1, "count": 0}
	var has_undo := ur.has_undo()
	return {
		"has_undo": has_undo,
		"action": str(ur.get_current_action_name()) if has_undo else "",
		"current": ur.get_current_action(),
		"count": ur.get_history_count(),
	}


## Read-only undo-history state for checkpoints (#760): the current action index
## (get_current_action) and the history size. A checkpoint stores both; restoring
## undoes the delta. No scene → global history.
func _cmd_undo_state(_params: Dictionary) -> Dictionary:
	var ur := _scene_history_undo_redo()
	var root: Node = EditorInterface.get_edited_scene_root() if Engine.is_editor_hint() else null
	var scene_path := root.scene_file_path if root != null else ""
	if ur == null:
		return _ok({"available": false, "current": -1, "count": 0, "scene_path": scene_path})
	return _ok({
		"available": true,
		"current": ur.get_current_action(),
		"count": ur.get_history_count(),
		"scene_path": scene_path,
	})


## Undo the last `count` editor actions on the current scene's history (S4).
## Succeeds with `undone == 0` on an empty history (an empty-history undo is a
## no-op, not an error — the caller/reversibility ledger decides what that means).
func _cmd_undo(params: Dictionary) -> Dictionary:
	var count: int = int(params.get("count", 1))
	if count < 1:
		return _fail("VALIDATION_ERROR", "count must be >= 1")
	var dry_run: bool = bool(params.get("dry_run", false))
	var ur := _scene_history_undo_redo()
	if dry_run:
		# Preview only — the editor UndoRedo API can't report stack depth without
		# popping, so a dry-run reports whether an undo is available and the next
		# action's name, and performs nothing.
		var has_undo := ur != null and ur.has_undo()
		var next_action := ur.get_current_action_name() if has_undo else ""
		return _ok({"dry_run": true, "requested": count, "has_undo": has_undo, "would_undo_next": next_action})
	var undone := 0
	var last_action := ""
	var refusal := ""
	_helpers.clear_callback_refusal()
	while undone < count:
		if ur == null or not ur.has_undo():
			break
		last_action = ur.get_current_action_name()
		ur.undo()
		undone += 1
		refusal = _helpers.callback_refusal()
		if not refusal.is_empty():
			break
	if not refusal.is_empty():
		return _fail(
			"INTERNAL_ERROR",
			"Undo reached '%s', but %s. The editor state may be partially restored; check the project before continuing."
				% [last_action, refusal],
			"containment",
		)
	return _ok({"undone": undone, "requested": count, "last_action": last_action, "dry_run": false})


## Redo the last `count` undone actions on the current scene's history (#529) —
## the mirror of _cmd_undo: same history targeting, same dry-run preview shape
## (has_redo + would_redo_next), same empty-history-is-a-no-op honesty.
func _cmd_redo(params: Dictionary) -> Dictionary:
	var count: int = int(params.get("count", 1))
	if count < 1:
		return _fail("VALIDATION_ERROR", "count must be >= 1")
	var dry_run: bool = bool(params.get("dry_run", false))
	var ur := _scene_history_undo_redo()
	if dry_run:
		var has_redo := ur != null and ur.has_redo()
		# The action redo() would re-apply sits one past the undo pointer; 4.7
		# has no dedicated getter, so resolve it via get_action_name(cur + 1)
		# (guaranteed in-bounds whenever has_redo). Empty = nothing to redo.
		var next_action := str(ur.get_action_name(ur.get_current_action() + 1)) if has_redo else ""
		return _ok({"dry_run": true, "requested": count, "has_redo": has_redo, "would_redo_next": next_action})
	var redone := 0
	var last_action := ""
	var refusal := ""
	_helpers.clear_callback_refusal()
	while redone < count:
		if ur == null or not ur.has_redo():
			break
		# Name the action about to be redone (mirrors the undo loop's
		# get_current_action_name() before popping).
		last_action = str(ur.get_action_name(ur.get_current_action() + 1))
		ur.redo()
		redone += 1
		refusal = _helpers.callback_refusal()
		if not refusal.is_empty():
			break
	if not refusal.is_empty():
		return _fail(
			"INTERNAL_ERROR",
			"Redo reached '%s', but %s. The editor state may be partially restored; check the project before continuing."
				% [last_action, refusal],
			"containment",
		)
	return _ok({"redone": redone, "requested": count, "last_action": last_action, "dry_run": false})


## Read-only orientation view of the current scene's undo history (#529): the
## version counter (increments on every commit — a cheap change-detector),
## undo/redo availability, the current action name, and the recent action
## names via get_history_count + get_action_name (4.4+).
func _cmd_list_history(_params: Dictionary) -> Dictionary:
	var ur := _scene_history_undo_redo()
	var version := ur.get_version() if ur != null else 0
	var has_undo := ur != null and ur.has_undo()
	var has_redo := ur != null and ur.has_redo()
	var current := ur.get_current_action_name() if ur != null else ""
	var depth := ur.get_history_count() if ur != null else 0
	# Cap the orientation view: agents need the recent tail, not the whole stack.
	var recent: Array = []
	if ur != null:
		for i in range(depth):
			if recent.size() >= 20:
				break
			recent.append(str(ur.get_action_name(i)))
	return _ok({
		"version": version,
		"has_undo": has_undo,
		"has_redo": has_redo,
		# #529 ticket field (a literal-spec alias for has_redo, emitted so the
		# envelope matches the issue's documented field list).
		"can_redo": has_redo,
		"current_action": current,
		"depth": depth,
		"recent": recent,
	})


## Execute a batch of sub-commands in a single frame and return one response body
## per command (issue #167). The editor drains commands serially (~one frame each),
## so collapsing N round-trips into one is the main throughput lever for scripted
## harnesses. Each sub-command re-enters _route, so its own handler still registers
## UndoRedo. With stop_on_error (default true) the batch halts at the first failure.
## The outer envelope is always ok:true (the batch ran); inspect per-command "ok".
func _cmd_run_commands(params: Dictionary) -> Dictionary:
	var raw: Variant = params.get("commands", [])
	if typeof(raw) != TYPE_ARRAY:
		return _fail("VALIDATION_ERROR", "'commands' must be an array of {command, params}.")
	var stop_on_error := bool(params.get("stop_on_error", true))
	var results: Array = []
	var ok_all := true
	# #461: honest partial completion — when stop_on_error halts the batch, the
	# response names the failing index and the skipped trailing count (e.g. a
	# trailing save_scene silently never ran). Reported regardless of the flag.
	var aborted_at := -1
	for entry in (raw as Array):
		if typeof(entry) != TYPE_DICTIONARY:
			# Every sub-result carries a "command" key so the server's SubCommandResult
			# (which requires it) validates even for a malformed entry.
			var bad := _fail("VALIDATION_ERROR", "Each command must be a {command, params} object.")
			bad["command"] = ""
			results.append(bad)
			ok_all = false
			aborted_at = results.size() - 1
			if stop_on_error:
				break
			continue
		var entry_dict := entry as Dictionary
		var sub_command := str(entry_dict.get("command", ""))
		# Refuse to nest run_commands in itself: re-dispatching it would recurse
		# _cmd_run_commands -> _route -> _cmd_run_commands and crash the editor.
		var sub: Dictionary
		if sub_command == "cmd_run_commands" or sub_command == "run_commands":
			sub = _fail("VALIDATION_ERROR", "run_commands cannot be nested inside run_commands.")
		else:
			# #906: the batch answers now, so a sub-command cannot answer later;
			# defer() refuses under _in_batch before the handler starts its work.
			_in_batch = true
			_current_sub_command = sub_command
			sub = _route(entry_dict)
			_in_batch = false
			_current_sub_command = ""
			if is_deferred(sub):
				# Backstop for a handler that ignored defer()'s refusal.
				_deferred_this_call = false
				sub = _fail("VALIDATION_ERROR", "'%s' answers asynchronously and cannot run inside run_commands; call it on its own." % sub_command)
		sub["command"] = sub_command
		results.append(sub)
		if not bool(sub.get("ok", false)):
			ok_all = false
			aborted_at = results.size() - 1
			if stop_on_error:
				break
	var body := {"results": results, "ok_all": ok_all, "count": results.size()}
	if stop_on_error and aborted_at >= 0:
		var skipped := (raw as Array).size() - (aborted_at + 1)
		body["aborted_at"] = aborted_at
		body["skipped_count"] = skipped
		body["hint"] = (
			"Batch stopped at command %d; %d later commands were not run — the scene may be unsaved. Re-run the remaining commands with stop_on_error=false or fix the failing command first."
			% [aborted_at, skipped]
		)
	return _ok(body)


func _cmd_get_project_info(_params: Dictionary) -> Dictionary:
	return _ok({
		"name": ProjectSettings.get_setting("application/config/name", ""),
		"godot_version": Engine.get_version_info().get("string", ""),
		"main_scene": ProjectSettings.get_setting("application/run/main_scene", ""),
		"project_path": ProjectSettings.globalize_path("res://"),
		"autoloads": _autoloads(),
		"input_actions": _input_actions(),
		# Scripting backend probe (issue #207 Phase 1): lets agents branch before
		# authoring .cs. ``csharp_supported`` = the editor is a .NET build
		# (CSharpScript is only in Mono/.NET builds); ``csharp_project`` = a
		# .csproj exists in res:// (a C# project). Verified live on 4.7: a
		# non-.NET build has neither; the fields are absent on older addons.
		"csharp_supported": ClassDB.class_exists("CSharpScript"),
		"csharp_project": FileAccess.file_exists(_csproj_path()),
	})


## The C# project file for the edited project, or "" when none: the first
## *.csproj at res:// root (Godot names it after the project; searching by
## pattern covers renamed projects without parsing project.godot).
func _csproj_path() -> String:
	var dir := DirAccess.open("res://")
	if dir == null:
		return ""
	dir.list_dir_begin()
	var name := dir.get_next()
	while name != "":
		if name.ends_with(".csproj") and not dir.is_link(name):
			dir.list_dir_end()
			return "res://" + name
		name = dir.get_next()
	dir.list_dir_end()
	return ""


## Self-description for the server↔addon handshake (issue #530, fixes #521):
## the addon's version (read live from plugin.cfg), the Godot version it runs
## inside, and the full set of registered cmd_* handler names. The server calls
## this lazily on its first exchange with the addon, caches the result, and
## surfaces it in godot_get_server_info — so a server↔addon version drift shows
## up as a visible mismatch in the capability snapshot instead of opaque
## per-command "Unknown command" errors.
func _cmd_get_addon_info(_params: Dictionary) -> Dictionary:
	var addon_version := ""
	var cfg := ConfigFile.new()
	# #742: resolve next to THIS script — the addon may be installed at any res:// path.
	var cfg_path: String = get_script().resource_path.get_base_dir().path_join("plugin.cfg")
	if cfg.load(cfg_path) == OK:
		addon_version = str(cfg.get_value("plugin", "version", ""))
	return _ok({
		"addon_version": addon_version,
		"godot_version": Engine.get_version_info().get("string", ""),
		"commands": _handlers.keys(),
	})


## The server's half of the handshake (issue #521): store its package version
## so the plugin entry can label the dock "godot-mcp <ver> / Godot <x.y.z>".
## The server sends this fire-and-forget right after cmd_get_addon_info; the
## response envelope is ignored there (the addon needs no reply).
func _cmd_server_hello(params: Dictionary) -> Dictionary:
	server_version = str(params.get("version", ""))
	return _ok({"received": true})


## The server's enabled-toolset push for the dock's "Toolsets:" row (#592): the
## addon has no view of the server's gating, so it stores what the server sends
## and the plugin reflects it. Fire-and-forget from the server (the response is
## ignored there). `enabled` is a list of category names (core always present).
func _cmd_toolsets_update(params: Dictionary) -> Dictionary:
	var raw: Variant = params.get("enabled", [])
	var names := PackedStringArray()
	if typeof(raw) == TYPE_ARRAY:
		for entry in (raw as Array):
			var name := str(entry)
			if not name.is_empty():
				names.append(name)
	enabled_toolsets = names
	toolsets_known = true
	return _ok({"received": true, "count": names.size()})


## Update notice (#629): the server found a newer godot-mcp release. Store it so
## the dock can show "update available: <latest> (you have <current>)".
func _cmd_update_available(params: Dictionary) -> Dictionary:
	update_current = str(params.get("current", ""))
	latest_available = str(params.get("latest", ""))
	return _ok({"received": true})


## #978: the server's approval mode. Validate against the addon's known set so a
## malformed push cannot put a bogus badge on the dock; the server is the writer.
func _cmd_approval_mode_update(params: Dictionary) -> Dictionary:
	var mode := str(params.get("mode", ""))
	if not ApprovalModes.is_known(mode):
		return _fail(
			"VALIDATION_ERROR",
			"cmd_approval_mode_update needs a known mode, got '%s'." % mode
		)
	approval_mode = mode
	approval_mode_known = true
	approval_mode_updated.emit(mode)
	return _ok({"received": true, "mode": mode})


## #978: a new peer may predate the push; forget the previous server's mode so
## the dock shows "(unknown)" instead of a stale badge. The connect push restores
## it on a modern server.
func clear_approval_mode() -> void:
	approval_mode = ""
	approval_mode_known = false


## #978: a yolo bypass notification for the human's dock log.
func _cmd_policy_event(params: Dictionary) -> Dictionary:
	policy_event.emit(str(params.get("tool", "")), str(params.get("safety_class", "")))
	return _ok({"received": true})


# -- file system helpers (shared by scripts, shaders, resources) --------------

## Write text to a file (creating parent dirs) and tell the editor to re-import it.
## Used as the UndoRedo do/undo callback for script writes.
func _write_file_text(path: String, text: String) -> void:
	_helpers.write_file_text(path, text)


func _write_file_bytes(path: String, bytes: PackedByteArray) -> void:
	_helpers.write_file_bytes(path, bytes)


func _remove_file(path: String) -> void:
	_helpers.remove_file(path)


func _remove_file_with_uid(path: String) -> void:
	_helpers.remove_file_with_uid(path)


# -- property & node helpers (shared by many handlers) ------------------------

## Apply JSON properties to an object, coercing each value to the property's type.
## Unknown properties are skipped. Used for freshly-created (not-yet-in-tree) nodes,
## where the whole add is one undoable action.
func _apply_props(obj: Object, props: Dictionary) -> void:
	_helpers.apply_props(obj, props)


func _commit_add_child(parent: Node, child: Node, action_name: String) -> String:
	return _helpers.commit_add_child(parent, child, action_name)


func _commit_add_child_with_persistence(
	parent: Node, child: Node, action_name: String
) -> Dictionary:
	var persistence := _persistent_target(parent)
	var path := _commit_add_child(parent, child, action_name)
	return {"path": path, "persistence": persistence}


## Parse {ok, value: Vector2i} from a JSON [x, y] array or {x, y} dict, or a structured
## VALIDATION_ERROR keyed by `field`. Rejects missing/short/invalid input rather than
## silently defaulting components to 0 (which would target the wrong cell).
func _parse_vec2i(value: Variant, field: String) -> Dictionary:
	return _helpers.parse_vec2i(value, field, _parse_vec2i_ok, _fail)


## The ok-continuation parse_vec2i hands the parsed vector to (keeps the
## delegate one-line while the helpers module stays router-agnostic).
func _parse_vec2i_ok(value: Vector2i) -> Dictionary:
	return {"ok": true, "value": value}


func _valid_mouse_button(name: String) -> bool:
	return _helpers.valid_mouse_button(name)


func _invalid_input_event(event: Variant) -> String:
	return _helpers.invalid_input_event(event)


func _require_debug_session() -> Dictionary:
	return _guards.require_debug_session()


func _require_live_probe() -> Dictionary:
	return _guards.require_live_probe()


# -- instantiation helpers (shared by domain handlers) ------------------------

## Instantiate a class via ClassDB, validating it inherits from expected_base.
## Returns {ok: true, obj: Object} on success, or a VALIDATION_ERROR envelope;
## a type mismatch frees a non-RefCounted instance before failing (RefCounted
## resources are left to the caller / GC, as they can't be free()d directly).
## noun ("mesh", "shape", ...) is woven into the can-instantiate message.
## When expected_base is empty, only the can_instantiate + null checks run
## (useful for whitelist-validated types, or unions the caller checks itself).
func _instantiate_validated(cls_name: String, expected_base: String = "",
		noun: String = "") -> Dictionary:
	return _helpers.instantiate_validated(cls_name, _fail, expected_base, noun)


# -- resource helpers (shared by resources, theme_ui) ---------------------------

## Load a resource, set a property, and re-save — the UndoRedo callback for edits.
func _set_and_save_resource(path: String, property: String, value: Variant) -> void:
	_helpers.set_and_save_resource(path, property, value)


# -- scene-tree helpers (shared by mutations, node_parity) --------------------

## Set owner of a node and its whole subtree to the scene root so it is saved.
func _own_recursive(node: Node, root: Node) -> void:
	_helpers.own_recursive(node, root)


func _resolve(raw_path: Variant) -> Dictionary:
	return _helpers.resolve_node(raw_path, _fail)


# -- persistence truth (#458) -------------------------------------------------

## Whether a change to this node survives a scene save. Mirrors 4.7's
## SceneState::_parse_node: a node is packed only when its owner is the edited root or
## an editable instance, and a skipped node's subtree is never visited — so every node
## on the path up to the root must qualify. Returns {ok: true} or {ok: false, reason, hint}.
func _persistent_target(node: Node) -> Dictionary:
	return _helpers.persistent_target(node)


func _not_persisted(reason: String, hint: String) -> Dictionary:
	return _helpers._not_persisted(reason, hint)


func _with_persistence(result: Dictionary, verdict: Dictionary) -> Dictionary:
	return _helpers.with_persistence(result, verdict)


# -- UndoRedo batch-threshold decision (#523) ---------------------------------

## Whether a batch of `count` applies bypasses the undo stack (perf) — the one
## decision site for the shared threshold, so all three batch tools agree.
func _undoable_for_count(count: int) -> bool:
	return _helpers.undoable_for_count(count)


func _undo_threshold_hint(count: int, noun: String = "nodes") -> String:
	return _helpers.undo_threshold_hint(count, noun)


func _resource_persistence(node: Node, chain: Array) -> Dictionary:
	return _helpers.resource_persistence(node, chain)


func _group_removal_persistence(node: Node, group: String) -> Dictionary:
	return _helpers.group_removal_persistence(node, group)


func _base_states(node: Node) -> Array:
	return _helpers._base_states(node)


func _property_type(obj: Object, property: String) -> int:
	return _helpers.property_type(obj, property)


func _invalidate_prop_cache(obj: Object) -> void:
	_helpers.invalidate_prop_cache(obj)


func _valid_bits(value: Variant) -> bool:
	return _helpers.valid_bits(value)


func _bitmask(bits: Variant) -> int:
	return _helpers.bitmask(bits)


func _scene_name(root: Node) -> String:
	return _helpers.scene_name(root)


func _autoloads() -> Dictionary:
	return _helpers.autoloads()


func _input_actions() -> Array:
	return _helpers.input_actions()


# -- response builders --------------------------------------------------------

func _ok(result: Dictionary) -> Dictionary:
	return {"ok": true, "result": result}


func _fail(code: String, hint: String, required: String = "") -> Dictionary:
	var body: Dictionary = {"ok": false, "error": code, "hint": hint}
	if not required.is_empty():
		body["required"] = required
	return body
