@tool
extends EditorPlugin
## godot-mcp EditorPlugin entry point.
##
## This is the ONLY layer that touches the Godot Editor API. It owns the
## read-only status dock (issue #2) and the WebSocket bridge (issue #3): a
## WebSocket client that dials the MCP server's localhost bridge listener and
## reconnects with backoff (#276), routes command envelopes to cmd_* handlers, and
## reflects connection state + recent commands in the dock. All safety/preconditions
## live in the MCP server, not here.
##
## API note: the status dock is registered through EditorDock/add_dock() on
## Godot 4.6+ (ClassDB-resolved, so this script still parses on 4.4/4.5), with
## the legacy add_control_to_bottom_panel() as the 4.4/4.5 fallback. The bottom
## dock is the natural home for a status/log display (alongside Output and
## Debug), not a tab competing with Scene/Import in the dock area.

const PLUGIN_NAME := "godot_mcp"
const MIN_GODOT_MAJOR := 4
const MIN_GODOT_MINOR := 4
const REFRESH_INTERVAL := 2.0  # seconds between connection-status polls
# #880: the resource URIs this plugin announces; keep in lockstep with
# mcp_server/resources/context.py.
const RESOURCE_SCENE_CURRENT := "godot://scene/current"
const RESOURCE_SCENE_TREE := "godot://scene/tree"
const RESOURCE_SELECTED_NODE := "godot://node/selected"

# #539: the cached status-icon textures (one per connection status, built
# lazily by the helper this module consumes).
const StatusIcons := preload("./mcp_status_icons.gd")
const AutoRefreshHelper: GDScript = preload("./mcp_auto_refresh.gd")
const ApprovalModes := preload("./mcp_approval.gd")

var _dock: MCPStatusDock
var _dock_button: Button
# #602: the EditorDock wrapper on Godot 4.6+ (null on the 4.4/4.5 legacy path).
# Typed Node, not EditorDock — that class does not exist on the 4.4 floor.
var _editor_dock: Node = null
var _bridge: MCPBridge
var _debugger: MCPDebugger
var _router: MCPCommandRouter
var _selection: EditorSelection
var _refresh_timer: Timer
var _server_version := ""
# The last update notice reflected into the dock (#629); mirrors router.latest_available.
var _latest_available := ""
# #978: the last approval mode reflected into the dock (the server's push).
var _approval_mode := ""
# Opt-in filesystem auto-refresh (issue #561): the timer fires AutoRefreshHelper.tick
# so external edits (agent/git/other tools) are picked up without editor focus.
# Off by default (env var or dock toggle); the env value seeds the checkbox.
var _auto_refresh_timer: Timer
# #802: debounced notice that the project filesystem changed, so the server can
# re-scan project-registered tools without an explicit call.
var _project_tools_timer: Timer
# #880: coalesced resource updates for open subscriptions/listen streams.
var _resource_timer: Timer
var _pending_resource_uris: Dictionary = {}
var _last_history_snapshot: Dictionary = {}
var _auto_refresh_enabled := false
# #539: the lazily-built, cached status-icon textures (a RefCounted helper, so
# the textures live exactly as long as the plugin).
var _status_icons: StatusIcons


func _enter_tree() -> void:
	_warn_if_unsupported_version()
	_status_icons = StatusIcons.new()
	_dock = MCPStatusDock.new()
	_register_dock()
	# Feed static info the dock can show immediately.
	_dock.set_server_version(_server_version_label())
	_dock.set_bridge_url(_bridge_url())
	# #978: the dock requests a mode change; the plugin owns focus + the send.
	_dock.approval_mode_change_requested.connect(_on_approval_mode_change_requested)

	_debugger = MCPDebugger.new()
	add_debugger_plugin(_debugger)
	var router := MCPCommandRouter.new()
	router.set_debugger(_debugger)
	# #700: autoload handlers use the editor API (undo + Autoload panel refresh).
	router.set_plugin(self)
	_router = router  # kept for the cmd_server_hello version label (#521)
	# #978: the server's approval-mode + yolo-bypass pushes feed the dock.
	router.approval_mode_updated.connect(_on_approval_mode_updated)
	router.policy_event.connect(_on_policy_event)

	# Start the WebSocket bridge and reflect its state in the dock.
	_bridge = MCPBridge.new(router)
	_bridge.connection_changed.connect(_on_connection_changed)
	# #589: the dock logs command OUTCOMES (fed from completion), not dispatch —
	# a failed command must read differently from a successful one.
	_bridge.command_completed.connect(_on_command_completed)
	# #593: bridge lifecycle notices (reconnect attempts, auth refusal, peer
	# replacement) land in the same log, so a flapping or taken-over link is
	# explained rather than perceived as a bare red dot.
	_bridge.event_logged.connect(_on_bridge_event)
	add_child(_bridge)
	_bridge.start(_bridge_url())

	# Live editor state: refresh on selection and scene changes.
	_selection = EditorInterface.get_selection()
	_selection.selection_changed.connect(_on_selection_changed)
	scene_changed.connect(_on_scene_changed)

	# Auto-refresh: poll connection status periodically so a dropped
	# connection is visible without an editor action.
	_refresh_timer = Timer.new()
	_refresh_timer.wait_time = REFRESH_INTERVAL
	_refresh_timer.autostart = true
	_refresh_timer.timeout.connect(_on_refresh_timer)
	add_child(_refresh_timer)

	# Opt-in filesystem auto-refresh (issue #561): MCPAutoRefresh's env parsing
	# decides the default; the dock toggle overrides it at runtime. The timer
	# only ticks when enabled; the tick's is_scanning() guard keeps scan()
	# off an in-flight scan (re-entrancy, #417/#453 family).
	#
	# Why a timer and not EditorFileSystem.sources_changed (#561 review): that
	# signal fires only for editor-driven import changes — an external
	# DirAccess rename/move does not fire it (verified live: no signal on an
	# out-of-band rename), which is exactly the gap this timer closes. Wiring
	# the signal would also stack a scan on the editor's own in-flight import
	# scan — the is_scanning() guard makes that a no-op, so the signal adds
	# nothing the timer doesn't already cover.
	_auto_refresh_enabled = AutoRefreshHelper.enabled_from_env()
	_dock.set_auto_refresh(_auto_refresh_enabled)
	_dock.auto_refresh_toggled.connect(_on_auto_refresh_toggled)
	_auto_refresh_timer = Timer.new()
	_auto_refresh_timer.wait_time = AutoRefreshHelper.interval_from_env()
	_auto_refresh_timer.timeout.connect(_run_auto_refresh_tick)
	add_child(_auto_refresh_timer)
	if _auto_refresh_enabled:
		_auto_refresh_timer.autostart = true

	# #802: a filesystem change (the editor's own scan, or the opt-in auto-refresh
	# scan above) schedules one debounced project-tool rescan. The debounce
	# coalesces an import burst into a single notice; the server re-registers the
	# project tools and publishes tools/list_changed.
	_project_tools_timer = Timer.new()
	_project_tools_timer.one_shot = true
	_project_tools_timer.wait_time = 0.75
	_project_tools_timer.timeout.connect(_notify_project_tools_changed)
	add_child(_project_tools_timer)
	# #880: coalesce scene/selection/history changes into one resource event.
	_resource_timer = Timer.new()
	_resource_timer.one_shot = true
	_resource_timer.wait_time = 0.25
	_resource_timer.timeout.connect(_flush_resource_changes)
	add_child(_resource_timer)
	var filesystem := EditorInterface.get_resource_filesystem()
	if filesystem != null:
		filesystem.filesystem_changed.connect(_on_filesystem_changed)

	_refresh_all()


## #602: register the status dock through the 4.6+ EditorDock/add_dock API when
## available, falling back to the legacy bottom panel on the 4.4/4.5 floor.
##
## `EditorDock` is a 4.6+ class, so it is resolved through ClassDB (never a
## compile-time reference) — the plugin must keep parsing on 4.4. If the class
## or the slot enum is unavailable, the legacy path is used instead.
func _register_dock() -> void:
	if _supports_editor_dock():
		var slot: int = ClassDB.class_get_integer_constant("EditorDock", "DOCK_SLOT_BOTTOM")
		var dock_node: Node = ClassDB.instantiate("EditorDock") as Node
		if dock_node != null and slot >= 0:
			dock_node.set("title", "MCP")
			dock_node.set("default_slot", slot)
			dock_node.add_child(_dock)
			call("add_dock", dock_node)
			_editor_dock = dock_node
			if dock_node.has_method("make_visible"):
				dock_node.call("make_visible")
			_update_button_icon(MCPBridge.Status.DISCONNECTED)
			return
		if dock_node != null:
			dock_node.queue_free()
	# Legacy bottom panel: the only option on 4.4/4.5.
	_dock_button = add_control_to_bottom_panel(_dock, "MCP")
	if _dock_button != null:
		_dock_button.button_pressed = true
		_update_button_icon(MCPBridge.Status.DISCONNECTED)


## #602: whether the running editor exposes the dock API (`EditorDock`/`add_dock`,
## Godot 4.6+). Method + class existence, never a compile-time symbol.
func _supports_editor_dock() -> bool:
	return ClassDB.class_exists("EditorDock") and has_method("add_dock")


func _exit_tree() -> void:
	if _refresh_timer != null:
		_refresh_timer.stop()
		_refresh_timer.queue_free()
		_refresh_timer = null

	if _project_tools_timer != null:
		_project_tools_timer.stop()
		_project_tools_timer.queue_free()
		_project_tools_timer = null
	if _resource_timer != null:
		_resource_timer.stop()
		_resource_timer.queue_free()
		_resource_timer = null
	var filesystem := EditorInterface.get_resource_filesystem()
	if filesystem != null and filesystem.filesystem_changed.is_connected(_on_filesystem_changed):
		filesystem.filesystem_changed.disconnect(_on_filesystem_changed)

	if _auto_refresh_timer != null:
		_auto_refresh_timer.stop()
		_auto_refresh_timer.queue_free()
		_auto_refresh_timer = null
	if _dock != null and _dock.auto_refresh_toggled.is_connected(_on_auto_refresh_toggled):
		_dock.auto_refresh_toggled.disconnect(_on_auto_refresh_toggled)
	if (
		_dock != null
		and _dock.approval_mode_change_requested.is_connected(_on_approval_mode_change_requested)
	):
		_dock.approval_mode_change_requested.disconnect(_on_approval_mode_change_requested)

	if _selection != null and _selection.selection_changed.is_connected(_on_selection_changed):
		_selection.selection_changed.disconnect(_on_selection_changed)
	if scene_changed.is_connected(_on_scene_changed):
		scene_changed.disconnect(_on_scene_changed)
	_selection = null

	if _router != null:
		if _router.approval_mode_updated.is_connected(_on_approval_mode_updated):
			_router.approval_mode_updated.disconnect(_on_approval_mode_updated)
		if _router.policy_event.is_connected(_on_policy_event):
			_router.policy_event.disconnect(_on_policy_event)
	if _bridge != null:
		# dispose() drops the router/handler references before the node goes away.
		_bridge.dispose()
		_bridge.queue_free()
		_bridge = null
	if _router != null:
		# Drop the test-only history seam after the bridge released its handlers.
		_router.set_history_seam(null)
	_router = null

	if _debugger != null:
		# dispose() drops the plugin's own references before it is unregistered.
		_debugger.dispose()
		remove_debugger_plugin(_debugger)
		_debugger = null

	if _editor_dock != null:
		# #602: remove_dock is 4.6+ (guarded by _register_dock); freeing the
		# wrapper also frees the MCPStatusDock child.
		call("remove_dock", _editor_dock)
		_editor_dock.queue_free()
		_editor_dock = null
		_dock = null
	elif _dock != null:
		remove_control_from_bottom_panel(_dock)
		_dock.queue_free()
		_dock = null
	_dock_button = null
	_status_icons = null


func _get_plugin_name() -> String:
	return PLUGIN_NAME


## Warn (don't hard-refuse) when the editor is older than the supported floor, so a user on
## an unsupported version gets a clear message instead of cryptic parse/runtime errors.
func _warn_if_unsupported_version() -> void:
	var info := Engine.get_version_info()
	var major := int(info.get("major", 0))
	var minor := int(info.get("minor", 0))
	if major < MIN_GODOT_MAJOR or (major == MIN_GODOT_MAJOR and minor < MIN_GODOT_MINOR):
		push_warning(
			"godot_mcp supports Godot %d.%d+ (running %s). Some features may misbehave on this version."
			% [MIN_GODOT_MAJOR, MIN_GODOT_MINOR, str(info.get("string", "unknown"))]
		)


## Push the full current editor state into the dock (used on enable).
func _refresh_all() -> void:
	_dock.set_project_path(ProjectSettings.globalize_path("res://"))
	_dock.set_bridge_url(_bridge_url())
	_dock.set_server_version(_server_version_label())
	_on_scene_changed(EditorInterface.get_edited_scene_root())
	_on_selection_changed()


func _on_connection_changed(status: MCPBridge.Status) -> void:
	# MCPBridge.Status and MCPStatusDock.ConnectionStatus share ordering by design.
	_dock.set_connection_status(status as MCPStatusDock.ConnectionStatus)
	_update_button_icon(status)
	# #978: a reconnect may land on an older server that never pushes the mode;
	# forget the previous peer's badge (a modern server's connect push restores it).
	if status == MCPBridge.Status.CONNECTED:
		# #880: replay queued resource changes once the peer is back.
		if not _pending_resource_uris.is_empty() and _resource_timer != null:
			_resource_timer.start()
	else:
		if _router != null:
			_router.clear_approval_mode()
		_approval_mode = ""
		_dock.set_approval_mode("", false)
		# #880: keep the queue; retry when a peer returns.
		if _resource_timer != null:
			_resource_timer.stop()


## #593: a bridge lifecycle notice (reconnect, server refusal/replacement) —
## feed it to the dock's shared log so the human gets the same story the agent's
## structured envelope carries.
func _on_bridge_event(message: String) -> void:
	_dock.log_event(message)


## #978: the server pushed the applied mode; reflect it (never optimistic).
func _on_approval_mode_updated(mode: String) -> void:
	_approval_mode = mode
	if _dock != null:
		_dock.set_approval_mode(mode, true)


## #978: the dock requested a change. The server validates, applies and echoes;
## the badge stays the server's value until then. Loosening needs a focused
## editor — a stray-click guard, not a security boundary (the server re-checks).
func _on_approval_mode_change_requested(mode: String) -> void:
	if _router == null or not _router.approval_mode_known or _bridge == null:
		return
	var current := _router.approval_mode
	var focused := DisplayServer.window_is_focused()
	_dock.set_approval_mode(current, true)
	if not ApprovalModes.can_request(current, mode, focused):
		_dock.log_event(
			"approval: focus the editor to change from %s to %s" % [current, mode]
		)
		return
	if _bridge.get_status() != MCPBridge.Status.CONNECTED:
		_dock.log_event("approval: change not sent — the bridge is not connected")
		return
	_bridge.send_control(
		"cmd_set_approval_mode",
		{"mode": mode, "source": "dock", "window_focused": focused},
	)


## #978: a yolo bypass pushed by the server; one line in the human's log.
func _on_policy_event(tool: String, safety_class: String) -> void:
	_dock.log_event("policy: yolo auto-approved %s (%s)" % [tool, safety_class])


func _on_scene_changed(scene_root: Node) -> void:
	_dock.set_active_scene(_scene_label(scene_root))
	# #591: re-apply the dirty marker immediately (set_active_scene clears it).
	_update_editor_state_rows()
	# #880: scene/tree subscribers should refetch after a scene switch.
	_queue_resource_changed([RESOURCE_SCENE_CURRENT, RESOURCE_SCENE_TREE])
	# The history baseline belonged to the previous scene's UndoRedo; reset it
	# so the next poll re-baselines (and still publishes) in this scene.
	_last_history_snapshot = {}


## #802: restart the one-shot debounce; an import burst collapses to one notice.
func _on_filesystem_changed() -> void:
	if _project_tools_timer != null:
		_project_tools_timer.start()


## #802: tell the server the project tools may have changed. A control message —
## the server consumes it without replying and re-scans on its own debounce.
func _notify_project_tools_changed() -> void:
	if _bridge != null:
		_bridge.send_control("cmd_project_tools_changed", {})


## #880: queue a coalesced resource update for open listen streams.
func _queue_resource_changed(uris: Array[String]) -> void:
	for uri in uris:
		_pending_resource_uris[uri] = true
	# Leading-edge debounce: only the first event starts the window, so a
	# continuous selection/edit burst flushes every 250ms instead of starving.
	if _resource_timer != null and _resource_timer.is_stopped():
		_resource_timer.start()


## #880: one control message per burst; the server publishes ResourceUpdated.
## Keep the queue until `send_control` actually accepts the envelope, so a
## mid-reconnect flush is retried when the peer returns.
func _flush_resource_changes() -> void:
	if _pending_resource_uris.is_empty() or _bridge == null:
		return
	var uris := PackedStringArray(_pending_resource_uris.keys())
	if _bridge.send_control("cmd_resource_changed", {"uris": uris}):
		_pending_resource_uris.clear()


func _on_selection_changed() -> void:
	var nodes := _selection.get_selected_nodes()
	_dock.set_selected_node(nodes[0].name if not nodes.is_empty() else "")
	# #880: the selected-node resource changed.
	_queue_resource_changed([RESOURCE_SELECTED_NODE])


func _on_refresh_timer() -> void:
	# Sync the dock's connection status with the bridge's actual state.
	# The bridge emits connection_changed on transitions, but if the server
	# process dies the bridge may not fire the signal — this poll catches that.
	if _bridge != null:
		var status := _bridge.get_status()
		_dock.set_connection_status(status as MCPStatusDock.ConnectionStatus)
		_update_button_icon(status)
	# Issue #521: the server pushes its version via cmd_server_hello after the
	# handshake; the router stores it in server_version. Reflect it on the next
	# tick so the dock label goes from "Godot x.y.z" to
	# "godot-mcp <calver> / Godot x.y.z" without a dedicated signal path.
	if _router != null and _router.server_version != _server_version:
		_server_version = _router.server_version
		_dock.set_server_version(_server_version_label())
	# #592: reflect the server's enabled-toolset push in the dock's Toolsets row
	# (the server owns gating; the addon just mirrors the last push it received).
	# Before the first push the set is unknown (an older server) — show that
	# honestly rather than the old permanent "(none)".
	if _router != null and _router.toolsets_known:
		_dock.set_enabled_toolsets(_router.enabled_toolsets)
	# #978: reflect the server-pushed approval mode. The signal updates the dock
	# immediately; this poll is the fallback after a reconnect.
	if _router != null and _router.approval_mode_known and _router.approval_mode != _approval_mode:
		_approval_mode = _router.approval_mode
		_dock.set_approval_mode(_approval_mode, true)
	# #629: reflect the server's update notice in the dock (set by
	# godot_check_for_updates when it finds a newer release).
	if _router != null and _router.latest_available != _latest_available:
		_latest_available = _router.latest_available
		_dock.set_update_available(_router.update_current, _router.latest_available)
	# #628: an import deferred its filesystem scan because one was already in flight
	# (Godot coalesces scan() calls). Re-issue it once the in-flight scan finishes so
	# the copied file actually imports.
	if _router != null and _router.pending_rescan:
		var fs := EditorInterface.get_resource_filesystem()
		if not fs.is_scanning():
			fs.scan()
			_router.pending_rescan = false
	# #590: keep the "Last action" row in step with the undo history (a redo,
	# a manual Ctrl+Z, or an action from another source all move it).
	var snapshot := _update_last_action()
	# #880: human edits and undo/redo move the history without a tool command;
	# publish a debounced scene/tree update when it changes.
	if not snapshot.is_empty() and snapshot != _last_history_snapshot:
		_last_history_snapshot = snapshot
		_queue_resource_changed([RESOURCE_SCENE_CURRENT, RESOURCE_SCENE_TREE])
	# #591: dirty-scene + play/probe state — one poll, no new timer cost.
	_update_editor_state_rows()


## #591: reflect two editor states the human cares about but the dock didn't
## show: whether the active scene has unsaved changes (an agent mutation holds
## edits until Ctrl+S), and whether a play session is running (and if the
## agent's runtime probe is attached). One poll on the existing 2s tick; the
## dock stays a dumb Control fed by these setters.
func _update_editor_state_rows() -> void:
	var root := EditorInterface.get_edited_scene_root()
	var scene := _scene_label(root)
	var dirty := false
	# #738: get_unsaved_scenes() is 4.7+; the helper returns null on 4.4–4.6, where
	# the dock shows the scene as clean (unknown) rather than guessing.
	var unsaved: Variant = _router._helpers.unsaved_scenes() if _router != null else null
	if root != null and not root.scene_file_path.is_empty():
		dirty = unsaved != null and root.scene_file_path in (unsaved as Array)
	_dock.set_scene_dirty(scene, dirty)

	var playing := EditorInterface.is_playing_scene()
	var probe := _debugger != null and _debugger.is_connected_to_probe()
	_dock.set_play_state(playing, probe, scene)


## #590: reflect the most recent undoable action in the dock — so the human sees
## what the agent changed and how to revert it (Ctrl+Z), not just that a command
## ran. Read-only (the dock is fed), refreshed on the poll tick and after each
## successful mutation. Returns the snapshot so the #880 history check can reuse it.
func _update_last_action() -> Dictionary:
	var snapshot: Dictionary = _router.history_snapshot() if _router != null else {}
	var action := str(snapshot.get("action", "")) if bool(snapshot.get("has_undo", false)) else ""
	_dock.set_last_action(action)
	return snapshot


## The auto-refresh timer tick (issue #561): the decision lives in MCPAutoRefresh
## (env-parsed opt-in + is_scanning re-entrancy guard, headless-testable); this
## just supplies the live EditorFileSystem and keeps the enabled flag in sync.
func _run_auto_refresh_tick() -> void:
	if AutoRefreshHelper.tick(_auto_refresh_enabled, EditorInterface.get_resource_filesystem()):
		_dock.log_command_result("auto-refresh: filesystem scanned", true, "")


## Dock toggle (issue #561): start/stop the timer. The env value seeds the
## checkbox; the toggle is the runtime override. Stopping a running timer
## keeps the tick from firing while disabled.
func _on_auto_refresh_toggled(enabled: bool) -> void:
	_auto_refresh_enabled = enabled
	if enabled:
		# Timer.start() waits one interval before the first tick — consistent
		# with the env path's autostart (PR #562 review). An immediate scan on
		# enable would be the scan-stacking case the is_scanning() guard
		# prevents anyway, so the delay is harmless.
		_auto_refresh_timer.start()
	else:
		_auto_refresh_timer.stop()


## Update the dock's internal status dot (always visible when the panel is open)
## and, on the legacy path only, the bottom-bar button icon.
func _update_button_icon(status: MCPBridge.Status) -> void:
	# Best-effort: set the legacy button icon (4.4/4.5; no-op on the 4.6+ dock).
	if _dock_button != null:
		# #539: three statuses → three immutable textures, built once (lazily)
		# and cached for the plugin's lifetime — the hot path only swaps a
		# reference (no per-status-change 256-pixel regeneration).
		_dock_button.icon = _status_icons.texture(status as int)


## Human-readable name for the active scene: its file name, else the root node
## name, else empty (the dock renders empty as a placeholder).
func _scene_label(scene_root: Node) -> String:
	if scene_root == null:
		return ""
	if not scene_root.scene_file_path.is_empty():
		return scene_root.scene_file_path.get_file()
	return scene_root.name


## The bridge URL from GODOT_MCP_BRIDGE_URL or the default ws://127.0.0.1:9080.
func _bridge_url() -> String:
	var url := OS.get_environment("GODOT_MCP_BRIDGE_URL")
	if url.is_empty():
		url = MCPBridge.DEFAULT_URL
	return url


## Server version label: "godot-mcp <version> / Godot <version>".
func _server_version_label() -> String:
	# The Python package version arrives via cmd_server_hello (issue #521),
	# sent by the server right after the cmd_get_addon_info handshake; the
	# router stores it in server_version. Until it lands, show Godot only.
	var gv := Engine.get_version_info()
	var godot_ver := "Godot %d.%d.%s" % [int(gv.get("major", 0)), int(gv.get("minor", 0)), str(gv.get("patch", ""))]
	if _server_version.is_empty():
		return godot_ver
	return "godot-mcp %s / %s" % [_server_version, godot_ver]


## Handle command completion: log the outcome in the dock (#589 — the human's
## copy of the same story the agent gets as a structured envelope), then update
## the dock's command statistics with the handler execution time from the
## bridge (#520: exec is the one honest number the addon can measure — the
## latency field was dead code reporting exec).
func _on_command_completed(command: String, exec_ms: float, ok: bool, error_code: String) -> void:
	_dock.log_command_result(command, ok, error_code)
	_dock.set_command_stats(_dock.get_command_count(), exec_ms)
	# #590: a mutating command has committed its UndoRedo action by the time its
	# response arrives — surface it as "Last action" immediately, without waiting
	# for the next poll tick. (The poll's duplicate scene/tree publish is harmless;
	# adopting the snapshot here could swallow a human edit made just before the
	# command completed.)
	_update_last_action()
	if command == "cmd_write_script" or command == "cmd_patch_script":
		# #417: a script write may introduce a new ``class_name`` global. The
		# parser's global class cache only refreshes on a filesystem scan, so
		# without one the agent's next get_parse_errors reports transient
		# "Could not find type" errors for correct code. Deferred (next frame)
		# and idempotent: scan() is re-entrant-unsafe against the command
		# handler that just returned, and consecutive writes coalesce.
		_rescan_after_script_write.call_deferred()


func _rescan_after_script_write() -> void:
	# #647: guard re-entrancy — a scan may already be in flight (cf. #628); a
	# second scan() stacks and the engine logs "scan already in progress".
	var fs := EditorInterface.get_resource_filesystem()
	if fs != null and not fs.is_scanning():
		fs.scan()
