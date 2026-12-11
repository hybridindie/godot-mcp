@tool
extends SceneTree
## Headless behavior test for the threaded, deferred navmesh bake (#906).
##
## Run via: godot --headless --path godot/ --script res://tests/deferred_bake_smoke.gd
## cmd_bake_navigation_mesh bakes on a thread and answers through the router's
## deferred response when the region's bake_finished fires: the immediate
## return is the deferred marker (nothing sent), readiness heartbeats keep
## flowing while frames are pumped, exactly one response arrives with the baked
## counts, a second bake of the same region is refused while one runs, a bake
## inside run_commands is refused before it starts, and undo restores the
## region's previous navigation mesh. Also: an empty 2D region answers
## synchronously with one response; a mid-bake property edit is not clobbered
## (baked:false, no undo step); a region sharing an in-flight mesh is refused;
## a region freed mid-bake is answered by TIMEOUT and its lock cleared; a freed
## region's lock never refuses a live region that reuses its instance id (and
## its pending request is answered then); a stale lock does not refuse a later
## bake and its bake_finished connection is dropped with it; a TIMEOUT answered
## while the bake is still running keeps the landed bake's undo step; a stale
## release waits for the queued frame so a late bake_finished gets its last
## word; a refusing persistence probe and a disposed router surface
## persisted:false with the right reason; dispose drops the handler's router
## connection.
##
## Headless -s has no edited scene and no EditorUndoRedoManager, so the smoke
## drives the handler's bake entry on a region it built (a test command in the
## router's table, the deferred_response_smoke pattern) and pins the undo
## history with the router's history seam. The live path is the e2e suite.
## Prints DEFERRED_BAKE_TEST_OK, quits 0 on success.

const Bridge := preload("res://addons/godot_mcp/mcp_bridge.gd")
const Router := preload("res://addons/godot_mcp/command_router.gd")

# Frames to wait for a bake before calling it hung (a tiny box bakes in a few).
const MAX_BAKE_FRAMES := 600
# The original mesh's hand-made polygon count, so undo is told apart from a bake.
const ORIGINAL_POLYGONS := 1
# Addon-side deferred timeout for cases that must complete (far above bake time).
const HEALTHY_TIMEOUT_SEC := 300.0
# The freed-region case relies on the TIMEOUT to answer, so it runs short.
const FREED_TIMEOUT_SEC := 0.3


func _initialize() -> void:
	Engine.max_fps = 120
	_run()


func _run() -> void:
	# Nodes added in _initialize are not inside the tree yet; geometry parsing needs it.
	await process_frame
	var failures: Array[String] = []
	var router: MCPCommandRouter = Router.new()
	# Pin the addon-side timeout far above any bake here, so a loaded runner (or a
	# GODOT_MCP_LONG_REQUEST_TIMEOUT in the environment) cannot TIMEOUT a healthy bake.
	router.deferred_timeout_sec = HEALTHY_TIMEOUT_SEC
	var ur := UndoRedo.new()
	router.set_history_seam(ur)
	var nav: MCPNavigationHandlers = null
	for handler in router._instances:
		if handler is MCPNavigationHandlers:
			nav = handler
	if nav == null:
		_finish(["router has no MCPNavigationHandlers instance"])
		return
	# Headless: no edited scene to judge persistence against.
	nav.persistence_probe = func(_node: Node) -> Dictionary:
		return {"ok": true}

	var region := _build_region()
	var original: NavigationMesh = region.navigation_mesh
	# The node path is resolved against the edited scene in production; here the
	# test command hands the handler the region it built.
	router._handlers["cmd_test_bake"] = func(_params: Dictionary) -> Dictionary:
		return nav.start_bake(region, "Nav")

	var bridge: MCPBridge = TestBridge.new(router)
	var peer := Recorder.new()
	bridge._peer = peer
	bridge._active = true
	var completions: Array[Dictionary] = []
	bridge.command_completed.connect(
		func(command: String, exec_ms: float, ok: bool, error_code: String) -> void:
			completions.append({"command": command, "exec_ms": exec_ms, "ok": ok, "error": error_code})
	)
	# Connect (peer hello + first heartbeat), then start from a clean record.
	bridge._process(0.0)
	peer.sent.clear()

	# 1. The bake defers: no body now, the request is pending, the bake is running.
	bridge._handle_text(JSON.stringify({"id": "b1", "command": "cmd_test_bake", "params": {}}))
	_eq(failures, "bake: nothing sent at once (deferred)", _responses(peer, "b1").size(), 0)
	_eq(failures, "bake: request is pending", router.has_pending("b1"), true)
	_eq(failures, "bake: runs on a thread (region is baking)", bool(region.call("is_baking")), true)
	var working: NavigationMesh = region.navigation_mesh
	_eq(failures, "bake: the original mesh is not the bake target", working != original, true)

	# 2. A second bake of the same region while one runs is refused at once.
	bridge._handle_text(JSON.stringify({"id": "b2", "command": "cmd_test_bake", "params": {}}))
	var busy := _responses(peer, "b2")
	_eq(failures, "concurrent: one immediate reply", busy.size(), 1)
	if busy.size() == 1:
		_eq(failures, "concurrent: refused", busy[0].get("ok", true), false)
		_eq(failures, "concurrent: EDITOR_BUSY", str(busy[0].get("error", "")), "EDITOR_BUSY")
		if str(busy[0].get("hint", "")).is_empty():
			failures.append("concurrent: refusal carries no hint")
	_eq(failures, "concurrent: not left pending", router.has_pending("b2"), false)

	# 3. Pump frames until the bake answers; heartbeats keep flowing meanwhile.
	# Prime the cadence so the next frame owes a heartbeat (the bake is short).
	bridge._status_timer = 0.99
	var heartbeats_while_pending := 0
	var frames := 0
	while _responses(peer, "b1").is_empty() and frames < MAX_BAKE_FRAMES:
		# The editor's main loop keeps ticking the bridge while the bake runs.
		var pending := router.has_pending("b1")
		var before := _heartbeats(peer)
		bridge._process(0.02)
		if pending:
			heartbeats_while_pending += _heartbeats(peer) - before
		await process_frame
		frames += 1
	if heartbeats_while_pending < 1:
		failures.append("heartbeat: no cmd_editor_status sent while the bake was pending")
	var answers := _responses(peer, "b1")
	_eq(failures, "bake: exactly one response", answers.size(), 1)
	if answers.size() == 1:
		var r: Dictionary = answers[0]
		_eq(failures, "bake: ok", r.get("ok", false), true)
		var result: Dictionary = r.get("result", {})
		_eq(failures, "bake: node_path", str(result.get("node_path", "")), "Nav")
		_eq(failures, "bake: baked", result.get("baked", false), true)
		if int(result.get("polygon_count", 0)) <= 0:
			failures.append("bake: polygon_count should be > 0, got %s" % str(result.get("polygon_count")))
		if int(result.get("vertex_count", 0)) <= 0:
			failures.append("bake: vertex_count should be > 0, got %s" % str(result.get("vertex_count")))
		# The always-ok persistence seam above makes the correct verdict true.
		_eq(failures, "bake: result carries persistence", result.get("persisted", false), true)
	var bake_done := completions.filter(func(c: Dictionary) -> bool: return c["command"] == "cmd_test_bake" and c["ok"])
	_eq(failures, "bake: one successful command_completed", bake_done.size(), 1)
	_eq(failures, "bake: nothing pending after completion", router.has_pending("b1"), false)
	_eq(failures, "bake: the region holds the baked mesh", region.navigation_mesh == working, true)
	# No late duplicate (e.g. a stray timer or a second bake_finished).
	for i in 10:
		await process_frame
	_eq(failures, "bake: still exactly one response later", _responses(peer, "b1").size(), 1)

	# 4. Undo restores the previous navigation mesh; redo puts the baked one back.
	var undone: Dictionary = router.handle({"id": "u1", "command": "cmd_undo", "params": {"count": 1}})
	_eq(failures, "undo: ok", undone.get("ok", false), true)
	_eq(failures, "undo: restores the previous mesh", region.navigation_mesh == original, true)
	_eq(failures, "undo: previous mesh untouched by the bake", original.get_polygon_count(), ORIGINAL_POLYGONS)
	router.handle({"id": "r1", "command": "cmd_redo", "params": {"count": 1}})
	_eq(failures, "redo: the baked mesh is back", region.navigation_mesh == working, true)

	# 5. Inside run_commands the bake cannot answer later: refused before it starts.
	var before_batch: NavigationMesh = region.navigation_mesh
	var undo_depth := ur.get_history_count()
	bridge._handle_text(JSON.stringify({"id": "c1", "command": "cmd_run_commands", "params": {
		"commands": [{"command": "cmd_test_bake", "params": {}}],
	}}))
	_eq(failures, "batch: bake never started", bool(region.call("is_baking")), false)
	_eq(failures, "batch: region mesh untouched", region.navigation_mesh == before_batch, true)
	_eq(failures, "batch: no undo action", ur.get_history_count(), undo_depth)
	_eq(failures, "batch: nothing pending", router.has_pending("c1"), false)
	var batch := _responses(peer, "c1")
	_eq(failures, "batch: exactly one response", batch.size(), 1)
	if batch.size() == 1:
		var results: Array = (batch[0].get("result", {}) as Dictionary).get("results", [])
		if results.size() == 1:
			_eq(failures, "batch: sub-result refused", (results[0] as Dictionary).get("ok", true), false)
		else:
			failures.append("batch: expected one sub-result, got %d" % results.size())

	# 6. A region with no source geometry: one VALIDATION_ERROR (#413), the
	# previous mesh is put back, and no undo step is left behind.
	var empty := NavigationRegion3D.new()
	empty.name = "Empty"
	var empty_original := NavigationMesh.new()
	empty.navigation_mesh = empty_original
	root.add_child(empty)
	router._handlers["cmd_test_bake_empty"] = func(_params: Dictionary) -> Dictionary:
		return nav.start_bake(empty, "Empty")
	var depth_before_empty := ur.get_history_count()
	bridge._handle_text(JSON.stringify({"id": "e1", "command": "cmd_test_bake_empty", "params": {}}))
	frames = 0
	while _responses(peer, "e1").is_empty() and frames < MAX_BAKE_FRAMES:
		await process_frame
		frames += 1
	var empty_answers := _responses(peer, "e1")
	_eq(failures, "empty: exactly one response", empty_answers.size(), 1)
	if empty_answers.size() == 1:
		_eq(failures, "empty: refused", empty_answers[0].get("ok", true), false)
		_eq(failures, "empty: VALIDATION_ERROR", str(empty_answers[0].get("error", "")), "VALIDATION_ERROR")
		var hint := str(empty_answers[0].get("hint", ""))
		if not hint.contains("0 vertices"):
			failures.append("empty: hint should name the vertex count, got %s" % hint)
	_eq(failures, "empty: previous mesh put back", empty.navigation_mesh == empty_original, true)
	_eq(failures, "empty: no undo action", ur.get_history_count(), depth_before_empty)

	# 6b. 2D, empty region: the engine finishes an empty NavigationPolygon bake
	# synchronously inside bake_navigation_polygon(true), so complete() answers
	# inside the dispatch — still exactly one response, nothing left pending.
	var empty_2d := NavigationRegion2D.new()
	empty_2d.name = "Empty2D"
	var empty_2d_original := NavigationPolygon.new()
	empty_2d.navigation_polygon = empty_2d_original
	root.add_child(empty_2d)
	router._handlers["cmd_test_bake_empty_2d"] = func(_params: Dictionary) -> Dictionary:
		return nav.start_bake(empty_2d, "Empty2D")
	var depth_before_2d := ur.get_history_count()
	bridge._handle_text(JSON.stringify({"id": "e2", "command": "cmd_test_bake_empty_2d", "params": {}}))
	var sync_answers := _responses(peer, "e2")
	_eq(failures, "empty 2D: answered within the dispatch", sync_answers.size(), 1)
	_eq(failures, "empty 2D: nothing pending", router.has_pending("e2"), false)
	for i in 10:
		await process_frame
	sync_answers = _responses(peer, "e2")
	_eq(failures, "empty 2D: still exactly one response later", sync_answers.size(), 1)
	if sync_answers.size() == 1:
		_eq(failures, "empty 2D: VALIDATION_ERROR", str(sync_answers[0].get("error", "")), "VALIDATION_ERROR")
	_eq(failures, "empty 2D: previous polygon put back", empty_2d.navigation_polygon == empty_2d_original, true)
	_eq(failures, "empty 2D: no undo action", ur.get_history_count(), depth_before_2d)
	_eq(failures, "empty 2D: no bake lock left", nav._baking.has(empty_2d.get_instance_id()), false)

	# 7. The property changed mid-bake (the editor stays responsive): the bake
	# does not clobber the user's resource, registers no undo step, and says so.
	var drift := _build_region()
	drift.name = "Drift"
	router._handlers["cmd_test_bake_drift"] = func(_params: Dictionary) -> Dictionary:
		return nav.start_bake(drift, "Drift")
	var depth_before_drift := ur.get_history_count()
	bridge._handle_text(JSON.stringify({"id": "d1", "command": "cmd_test_bake_drift", "params": {}}))
	var users_mesh := NavigationMesh.new()
	drift.navigation_mesh = users_mesh
	frames = 0
	while _responses(peer, "d1").is_empty() and frames < MAX_BAKE_FRAMES:
		await process_frame
		frames += 1
	var drift_answers := _responses(peer, "d1")
	_eq(failures, "drift: exactly one response", drift_answers.size(), 1)
	if drift_answers.size() == 1:
		var dr: Dictionary = drift_answers[0].get("result", {})
		_eq(failures, "drift: reported, not an error", drift_answers[0].get("ok", false), true)
		_eq(failures, "drift: baked false", dr.get("baked", true), false)
		if not str(dr.get("hint", "")).contains("changed while the bake ran"):
			failures.append("drift: hint should say the property changed, got %s" % str(dr.get("hint", "")))
	_eq(failures, "drift: the user's mesh is kept", drift.navigation_mesh == users_mesh, true)
	_eq(failures, "drift: no undo action", ur.get_history_count(), depth_before_drift)

	# 8. A second region sharing the mesh that is being baked is refused: the
	# shared original is the first bake's undo value and must stay pristine.
	var shared_a := _build_region()
	shared_a.name = "SharedA"
	var shared_b := NavigationRegion3D.new()
	shared_b.name = "SharedB"
	shared_b.navigation_mesh = shared_a.navigation_mesh
	root.add_child(shared_b)
	router._handlers["cmd_test_bake_shared_a"] = func(_params: Dictionary) -> Dictionary:
		return nav.start_bake(shared_a, "SharedA")
	router._handlers["cmd_test_bake_shared_b"] = func(_params: Dictionary) -> Dictionary:
		return nav.start_bake(shared_b, "SharedB")
	bridge._handle_text(JSON.stringify({"id": "sa", "command": "cmd_test_bake_shared_a", "params": {}}))
	bridge._handle_text(JSON.stringify({"id": "sb", "command": "cmd_test_bake_shared_b", "params": {}}))
	var shared_refusal := _responses(peer, "sb")
	_eq(failures, "shared: second region refused at once", shared_refusal.size(), 1)
	if shared_refusal.size() == 1:
		_eq(failures, "shared: EDITOR_BUSY", str(shared_refusal[0].get("error", "")), "EDITOR_BUSY")
	_eq(failures, "shared: nothing pending for the refused bake", router.has_pending("sb"), false)
	frames = 0
	while _responses(peer, "sa").is_empty() and frames < MAX_BAKE_FRAMES:
		await process_frame
		frames += 1
	_eq(failures, "shared: the first bake answers", _responses(peer, "sa").size(), 1)

	# 9. The region is freed mid-bake, so bake_finished never fires: the TIMEOUT
	# answers the request once, and the bake lock is cleared with it (no
	# permanent EDITOR_BUSY, and a reused instance id is not blocked).
	router.deferred_timeout_sec = FREED_TIMEOUT_SEC
	var doomed := _build_region()
	doomed.name = "Doomed"
	var doomed_key := doomed.get_instance_id()
	router._handlers["cmd_test_bake_doomed"] = func(_params: Dictionary) -> Dictionary:
		return nav.start_bake(doomed, "Doomed")
	bridge._handle_text(JSON.stringify({"id": "f1", "command": "cmd_test_bake_doomed", "params": {}}))
	_eq(failures, "freed: request pending", router.has_pending("f1"), true)
	doomed.free()
	var deadline := Time.get_ticks_msec() + int(FREED_TIMEOUT_SEC * 4000.0)
	while _responses(peer, "f1").is_empty() and Time.get_ticks_msec() < deadline:
		await process_frame
	var freed_answers := _responses(peer, "f1")
	_eq(failures, "freed: exactly one response", freed_answers.size(), 1)
	if freed_answers.size() == 1:
		_eq(failures, "freed: TIMEOUT", str(freed_answers[0].get("error", "")), "TIMEOUT")
	_eq(failures, "freed: bake lock cleared", nav._baking.has(doomed_key), false)
	router.deferred_timeout_sec = HEALTHY_TIMEOUT_SEC

	# 9b. A region freed mid-bake while its request is still pending (the TIMEOUT
	# is far off), and a live region now holds the freed one's instance id (an
	# ObjectID can be recycled). The dead lock must not refuse the live region:
	# it is released at once, and its request answered now instead of at TIMEOUT.
	var ghost := _build_region()
	ghost.name = "Ghost"
	var ghost_key := ghost.get_instance_id()
	router._handlers["cmd_test_bake_ghost"] = func(_params: Dictionary) -> Dictionary:
		return nav.start_bake(ghost, "Ghost")
	bridge._handle_text(JSON.stringify({"id": "f2", "command": "cmd_test_bake_ghost", "params": {}}))
	_eq(failures, "recycled id: ghost request pending", router.has_pending("f2"), true)
	ghost.free()
	# Simulate the recycled id: move the dead lock under the live region's key.
	nav._baking[region.get_instance_id()] = nav._baking[ghost_key]
	nav._baking.erase(ghost_key)
	bridge._handle_text(JSON.stringify({"id": "h1", "command": "cmd_test_bake", "params": {}}))
	_eq(failures, "recycled id: the live region's bake starts (no EDITOR_BUSY)", _responses(peer, "h1").size(), 0)
	_eq(failures, "recycled id: live request pending", router.has_pending("h1"), true)
	var ghost_answers := _responses(peer, "f2")
	_eq(failures, "recycled id: the freed region's request answered at once", ghost_answers.size(), 1)
	if ghost_answers.size() == 1:
		_eq(failures, "recycled id: RESOURCE_NOT_FOUND", str(ghost_answers[0].get("error", "")), "RESOURCE_NOT_FOUND")
	_eq(failures, "recycled id: nothing pending for the freed region", router.has_pending("f2"), false)
	frames = 0
	while _responses(peer, "h1").is_empty() and frames < MAX_BAKE_FRAMES:
		await process_frame
		frames += 1
	var live_answers := _responses(peer, "h1")
	_eq(failures, "recycled id: the live bake answers once", live_answers.size(), 1)
	if live_answers.size() == 1:
		_eq(failures, "recycled id: the live bake succeeds", live_answers[0].get("ok", false), true)

	# 10. A lock whose request is gone and whose region is idle is stale: a new
	# bake proceeds instead of answering EDITOR_BUSY forever, and releasing the
	# lock also drops its bake_finished connection — left attached, it would fire
	# on this new bake and answer for the wrong request.
	var stale_fired: Array[int] = [0]
	var stale_cb := func() -> void:
		stale_fired[0] += 1
	region.bake_finished.connect(stale_cb, CONNECT_ONE_SHOT)
	nav._baking[region.get_instance_id()] = {"id": "gone", "region": weakref(region), "resources": [], "callable": stale_cb}
	bridge._handle_text(JSON.stringify({"id": "g1", "command": "cmd_test_bake", "params": {}}))
	_eq(failures, "stale lock: the bake starts (no EDITOR_BUSY)", _responses(peer, "g1").size(), 0)
	_eq(failures, "stale lock: request pending", router.has_pending("g1"), true)
	_eq(failures, "stale lock: its bake_finished connection is dropped", region.bake_finished.is_connected(stale_cb), false)
	frames = 0
	while _responses(peer, "g1").is_empty() and frames < MAX_BAKE_FRAMES:
		await process_frame
		frames += 1
	_eq(failures, "stale lock: the bake answers", _responses(peer, "g1").size(), 1)
	_eq(failures, "stale lock: the released connection never fired", stale_fired[0], 0)

	# 11. A TIMEOUT answered while the region is still genuinely baking, then the
	# bake lands: the undo step must still be registered (the documented
	# invariant), the landed mesh kept, the lock cleared, and one reply sent.
	var timeout_original: NavigationMesh = region.navigation_mesh
	var depth_before_timeout := ur.get_history_count()
	bridge._handle_text(JSON.stringify({"id": "t1", "command": "cmd_test_bake", "params": {}}))
	var timeout_target: NavigationMesh = region.navigation_mesh
	var timeout_token := int((router._pending_deferred.get("t1", {}) as Dictionary).get("token", -1))
	router._on_deferred_timeout("t1", timeout_token)
	var timeout_answers := _responses(peer, "t1")
	_eq(failures, "timeout-then-land: exactly one TIMEOUT reply", timeout_answers.size(), 1)
	if timeout_answers.size() == 1:
		_eq(failures, "timeout-then-land: TIMEOUT", str(timeout_answers[0].get("error", "")), "TIMEOUT")
	# The one-shot connection is what lets the landed bake keep its undo step.
	var timeout_cb: Callable = (nav._baking.get(region.get_instance_id(), {}) as Dictionary).get("callable", Callable())
	_eq(failures, "timeout-then-land: the bake_finished connection survives the answer",
		region.bake_finished.is_connected(timeout_cb), true)
	_eq(failures, "timeout-then-land: the bake is still running", nav._baking.has(region.get_instance_id()), true)
	frames = 0
	while nav._baking.has(region.get_instance_id()) and frames < MAX_BAKE_FRAMES:
		await process_frame
		frames += 1
	_eq(failures, "timeout-then-land: the lock clears when the bake lands", nav._baking.has(region.get_instance_id()), false)
	_eq(failures, "timeout-then-land: the landed mesh is kept", region.navigation_mesh == timeout_target, true)
	_eq(failures, "timeout-then-land: the undo step is kept", ur.get_history_count(), depth_before_timeout + 1)
	router.handle({"id": "tu1", "command": "cmd_undo", "params": {"count": 1}})
	_eq(failures, "timeout-then-land: undo restores the previous mesh", region.navigation_mesh == timeout_original, true)
	_eq(failures, "timeout-then-land: still exactly one reply", _responses(peer, "t1").size(), 1)

	# 12. A live-but-idle lock is released after the queued-frame flush, not inside
	# the answer, so an engine-queued bake_finished gets its last word (#939).
	nav._baking[region.get_instance_id()] = {
		"id": "queued",
		"region": weakref(region),
		"resources": [],
		"callable": Callable(),
	}
	nav._on_request_answered("cmd_test_bake", {"id": "queued"}, 0.0)
	_eq(failures, "queued release: the lock survives the answer", nav._baking.has(region.get_instance_id()), true)
	await process_frame
	_eq(failures, "queued release: the lock is released after the flush", nav._baking.has(region.get_instance_id()), false)

	# 13. The completion's persistence verdict comes from the probe, not a
	# constant: a refusing probe surfaces persisted:false with its reason.
	var refused := _build_region()
	refused.name = "Refused"
	router._handlers["cmd_test_bake_refused"] = func(_params: Dictionary) -> Dictionary:
		return nav.start_bake(refused, "Refused")
	nav.persistence_probe = func(_node: Node) -> Dictionary:
		return {"ok": false, "reason": "node_not_owned", "hint": "probe refused"}
	bridge._handle_text(JSON.stringify({"id": "p1", "command": "cmd_test_bake_refused", "params": {}}))
	frames = 0
	while _responses(peer, "p1").is_empty() and frames < MAX_BAKE_FRAMES:
		await process_frame
		frames += 1
	var refused_answers := _responses(peer, "p1")
	_eq(failures, "refusing probe: exactly one response", refused_answers.size(), 1)
	if refused_answers.size() == 1:
		var rr: Dictionary = refused_answers[0].get("result", {})
		_eq(failures, "refusing probe: baked", refused_answers[0].get("ok", false), true)
		_eq(failures, "refusing probe: persisted false", rr.get("persisted", true), false)
		_eq(failures, "refusing probe: reason rides through", str(rr.get("reason", "")), "node_not_owned")
		_eq(failures, "refusing probe: hint rides through", str(rr.get("hint", "")), "probe refused")
	nav.persistence_probe = func(_node: Node) -> Dictionary:
		return {"ok": true}

	# 14. The plugin shuts down mid-bake (the router's helpers are gone): the bake
	# still lands, its undo step is kept, and the reply carries a neutral verdict
	# instead of a null-instance error (#939).
	var orphan := _build_region()
	orphan.name = "Orphan"
	router._handlers["cmd_test_bake_orphan"] = func(_params: Dictionary) -> Dictionary:
		return nav.start_bake(orphan, "Orphan")
	bridge._handle_text(JSON.stringify({"id": "o1", "command": "cmd_test_bake_orphan", "params": {}}))
	var orphan_target: NavigationMesh = orphan.navigation_mesh
	var helpers := router._helpers
	router._helpers = null
	frames = 0
	while _responses(peer, "o1").is_empty() and frames < MAX_BAKE_FRAMES:
		await process_frame
		frames += 1
	var orphan_answers := _responses(peer, "o1")
	_eq(failures, "disposed: exactly one response", orphan_answers.size(), 1)
	if orphan_answers.size() == 1:
		var oa: Dictionary = orphan_answers[0].get("result", {})
		_eq(failures, "disposed: baked", orphan_answers[0].get("ok", false), true)
		_eq(failures, "disposed: the landed mesh is kept", orphan.navigation_mesh == orphan_target, true)
		_eq(failures, "disposed: persisted false", oa.get("persisted", true), false)
		_eq(failures, "disposed: plugin_disposed", str(oa.get("reason", "")), "plugin_disposed")
	router._helpers = helpers

	bridge.dispose()
	_eq(failures, "dispose: the navigation handler dropped its router connection",
		router.deferred_completed.is_connected(Callable(nav, "_on_request_answered")), false)
	bridge.free()
	ur.free()
	region.queue_free()
	empty.queue_free()
	empty_2d.queue_free()
	drift.queue_free()
	shared_a.queue_free()
	shared_b.queue_free()
	_finish(failures)


func _finish(failures: Array[String]) -> void:
	if failures.is_empty():
		print("DEFERRED_BAKE_TEST_OK")
		quit(0)
	else:
		for f in failures:
			printerr("FAIL: %s" % f)
		print("DEFERRED_BAKE_TEST_FAIL")
		quit(1)


# A region over a 10x10 static floor, holding a hand-made one-triangle mesh so
# the pre-bake state is recognisable after undo.
func _build_region() -> NavigationRegion3D:
	var region := NavigationRegion3D.new()
	region.name = "Nav"
	var mesh := NavigationMesh.new()
	mesh.geometry_parsed_geometry_type = NavigationMesh.PARSED_GEOMETRY_STATIC_COLLIDERS
	mesh.vertices = PackedVector3Array([Vector3.ZERO, Vector3(1, 0, 0), Vector3(0, 0, 1)])
	mesh.add_polygon(PackedInt32Array([0, 1, 2]))
	region.navigation_mesh = mesh
	var body := StaticBody3D.new()
	var shape := CollisionShape3D.new()
	var box := BoxShape3D.new()
	box.size = Vector3(10, 0.2, 10)
	shape.shape = box
	body.add_child(shape)
	region.add_child(body)
	root.add_child(region)
	return region


func _responses(peer: Recorder, id: String) -> Array[Dictionary]:
	var out: Array[Dictionary] = []
	for text in peer.sent:
		var d := _parse(text)
		if str(d.get("id", "")) == id and d.has("ok"):
			out.append(d)
	return out


func _heartbeats(peer: Recorder) -> int:
	var n := 0
	for text in peer.sent:
		if str(_parse(text).get("command", "")) == "cmd_editor_status":
			n += 1
	return n


func _parse(text: String) -> Dictionary:
	var parsed: Variant = JSON.parse_string(text)
	return parsed as Dictionary if typeof(parsed) == TYPE_DICTIONARY else {}


func _eq(failures: Array[String], what: String, got: Variant, expected: Variant) -> void:
	if got != expected:
		failures.append("%s: expected %s, got %s" % [what, str(expected), str(got)])


## Headless -s has no editor filesystem or base control to read readiness from;
## the heartbeat cadence under test is the bridge's own.
class TestBridge:
	extends "res://addons/godot_mcp/mcp_bridge.gd"

	func _detect_editor_status() -> String:
		return "ready"


## Minimal open WebSocketPeer stand-in recording send_text payloads.
class Recorder:
	extends RefCounted
	var sent: Array[String] = []

	func send_text(text: String) -> void:
		sent.append(text)

	func poll() -> void:
		pass

	func get_ready_state() -> int:
		return WebSocketPeer.STATE_OPEN

	func get_available_packet_count() -> int:
		return 0

	func close() -> void:
		pass
