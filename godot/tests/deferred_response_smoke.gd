@tool
extends SceneTree
## Headless behavior test for deferred command responses (#906).
##
## Run via: godot --headless --path godot/ --script res://tests/deferred_response_smoke.gd
## A handler may answer later: it returns the router's deferred marker, and
## MCPBridge sends the response when the router's completion signal fires —
## same id, same {id, ok, result} / {id, ok:false, error, hint} envelope, one
## command_completed with the real exec_ms. Exactly one response per id: a
## second complete() is refused, a never-completed request is failed with
## TIMEOUT by the addon-side timer, and dispose(), stop() or a dropped
## connection (or a PEER_REPLACED notice) fail whatever is pending. A
## re-dispatch of a still-pending id is refused, a second defer() in one
## dispatch is idempotent (even after its own complete()), and the marker
## carries the request id so handlers complete through the public API.
## Drives `_handle_text()` with a send-recording peer (no networking).
## Prints DEFERRED_RESPONSE_TEST_OK, quits 0 on success.

const Bridge := preload("res://addons/godot_mcp/mcp_bridge.gd")
const Router := preload("res://addons/godot_mcp/command_router.gd")

# Short addon-side timeout so the TIMEOUT path runs in a smoke, not in 115s.
const TEST_TIMEOUT_SEC := 0.1
# Cases that complete use a long timeout: the first frames' startup delta can
# exceed TEST_TIMEOUT_SEC and would time them out before they complete.
const COMPLETING_TIMEOUT_SEC := 30.0
# Id-reuse case: long enough that a slow frame on a loaded runner cannot blur the
# gap between the stale (1.0x) and live (1.6x) deadlines — every checkpoint sits
# at least 0.3x (450 ms) from the deadline on either side of it.
const REUSE_TIMEOUT_SEC := 1.5


func _initialize() -> void:
	# A wall-clock wait inside a frame-capped run: --quit-after counts frames, so
	# cap the rate to keep the frame budget well above the timeout under test.
	Engine.max_fps = 120
	_run()


func _run() -> void:
	var failures: Array[String] = []
	# Engine.max_fps is load-bearing for the wall-clock waits and --quit-after's
	# frame budget; if headless ignored it, the run would be thousands of uncapped
	# frames. Fail loudly instead of dying mid-test with no diagnosis. Warm up
	# first so the cap has taken effect before the sample.
	for i in 5:
		await process_frame
	var pace_start := Time.get_ticks_usec()
	for i in 20:
		await process_frame
	var avg_frame_ms := (Time.get_ticks_usec() - pace_start) / 20_000.0
	if avg_frame_ms < 7.5:  # honored 120 fps pace is ~8.33ms — anything faster means the cap is off
		failures.append(
			"frame pacing: average %.1fms over 10 frames; the 120 fps cap is not honored, so the wall-clock waits and frame budget are invalid" % avg_frame_ms
		)
	var router: MCPCommandRouter = Router.new()
	router.deferred_timeout_sec = COMPLETING_TIMEOUT_SEC
	# Test handlers: one defers and is completed later by the test; one defers
	# and then answers immediately anyway (must not leak a later TIMEOUT).
	router._handlers["cmd_test_deferred"] = func(_params: Dictionary) -> Dictionary:
		return router.defer()
	# Defers and then answers immediately anyway (must not leak a later TIMEOUT).
	# Capture the armed timer inside the dispatch, while the entry still exists.
	var answer_timer: Array = [null]
	router._handlers["cmd_test_defer_then_answer"] = func(_params: Dictionary) -> Dictionary:
		var m: Dictionary = router.defer()
		var entry: Dictionary = router._pending_deferred.get(str(m.get("id", "")), {})
		answer_timer[0] = entry.get("timer", null)
		return router._ok({"answered": "now"})
	# Defers, completes synchronously, then returns a body too: one response only.
	router._handlers["cmd_test_complete_then_return"] = func(_params: Dictionary) -> Dictionary:
		var m: Dictionary = router.defer()
		if not router.is_deferred(m):
			return m
		router.complete(str(m["id"]), router._ok({"via": "complete"}))
		return router._ok({"via": "return"})
	# Records whether its work started, and completes synchronously when it does:
	# inside run_commands it must be refused before the work starts.
	var work_started: Array[bool] = [false]
	router._handlers["cmd_test_deferred_sync"] = func(_params: Dictionary) -> Dictionary:
		var m: Dictionary = router.defer()
		if not router.is_deferred(m):
			return m
		work_started[0] = true
		router.complete(str(m["id"]), router._ok({"done": true}))
		return m
	# Defers twice in one dispatch, propagating the second result the documented
	# way: the second defer() must hand back the live marker, not cancel it.
	router._handlers["cmd_test_double_defer"] = func(_params: Dictionary) -> Dictionary:
		var m: Dictionary = router.defer()
		if not router.is_deferred(m):
			return m
		return router.defer()
	# Defers, answers through complete(), then defers again in the same dispatch:
	# the id is already answered, so the second defer() must not register it anew.
	router._handlers["cmd_test_defer_complete_defer"] = func(_params: Dictionary) -> Dictionary:
		var m: Dictionary = router.defer()
		if not router.is_deferred(m):
			return m
		router.complete(str(m["id"]), router._ok({"via": "complete"}))
		return router.defer()
	var bridge: MCPBridge = Bridge.new(router)
	var peer := Recorder.new()
	bridge._peer = peer
	var completions: Array[Dictionary] = []
	bridge.command_completed.connect(
		func(command: String, exec_ms: float, ok: bool, error_code: String) -> void:
			completions.append({"command": command, "exec_ms": exec_ms, "ok": ok, "error": error_code})
	)

	# The marker is the router's own, not a body shape a handler could produce.
	var marker: Dictionary = router.defer()
	_eq(failures, "defer() with no request in flight is refused", bool(marker.get("ok", true)), false)

	# Reference shape: an immediate reply.
	bridge._handle_text(JSON.stringify({"id": "p1", "command": "cmd_ping", "params": {}}))
	var immediate := _parse(peer.sent[0]) if peer.sent.size() == 1 else {}
	peer.sent.clear()
	completions.clear()

	# 0. The marker carries the request id, so a handler completes through the
	# public API instead of reading router internals.
	var seen_marker: Array[Dictionary] = [{}]
	router._handlers["cmd_test_marker_id"] = func(_params: Dictionary) -> Dictionary:
		var m: Dictionary = router.defer()
		seen_marker[0] = m.duplicate()
		return m
	bridge._handle_text(JSON.stringify({"id": "m1", "command": "cmd_test_marker_id", "params": {}}))
	_eq(failures, "marker: carries the request id", str(seen_marker[0].get("id", "")), "m1")
	router.complete("m1", router._ok({}))
	peer.sent.clear()
	completions.clear()

	# 1. Deferred: nothing is sent until complete(); then exactly one response.
	bridge._handle_text(JSON.stringify({"id": "d1", "command": "cmd_test_deferred", "params": {}}))
	_eq(failures, "deferred: nothing sent before completion", peer.sent.size(), 0)
	_eq(failures, "deferred: no command_completed before completion", completions.size(), 0)
	_eq(failures, "deferred: request is pending", router.has_pending("d1"), true)
	var d1_timer: SceneTreeTimer = (router._pending_deferred.get("d1", {}) as Dictionary).get("timer", null)
	_eq(failures, "deferred: the pending entry holds its timeout timer", d1_timer != null, true)
	await _wait(0.01)
	var first: bool = router.complete("d1", router._ok({"baked": true}))
	_eq(failures, "complete() accepts the pending id", first, true)
	_eq(failures, "deferred: one response after completion", peer.sent.size(), 1)
	if peer.sent.size() == 1:
		var resp := _parse(peer.sent[0])
		_eq(failures, "deferred: same id", str(resp.get("id", "")), "d1")
		_eq(failures, "deferred: ok", resp.get("ok", false), true)
		_eq(failures, "deferred: result", resp.get("result", {}), {"baked": true})
		_eq(failures, "deferred: same envelope keys as an immediate reply", _sorted_keys(resp), _sorted_keys(immediate))
	_eq(failures, "deferred: one command_completed", completions.size(), 1)
	if completions.size() == 1:
		_eq(failures, "deferred completion command", completions[0]["command"], "cmd_test_deferred")
		_eq(failures, "deferred completion ok", completions[0]["ok"], true)
		if float(completions[0]["exec_ms"]) < 5.0:
			failures.append("deferred exec_ms should span defer→complete (>= 5ms), got %f" % completions[0]["exec_ms"])
	var second: bool = router.complete("d1", router._ok({"baked": "again"}))
	_eq(failures, "a second complete() for the same id is refused", second, false)
	_eq(failures, "still exactly one response for d1", peer.sent.size(), 1)
	if d1_timer != null:
		_eq(failures, "complete() disconnects the timeout timer", d1_timer.timeout.get_connections().size(), 0)
	peer.sent.clear()
	completions.clear()

	# 1b. Defer, complete() synchronously, then return a body: exactly one response.
	bridge._handle_text(JSON.stringify({"id": "c1", "command": "cmd_test_complete_then_return", "params": {}}))
	_eq(failures, "complete-then-return: exactly one response", peer.sent.size(), 1)
	if peer.sent.size() == 1:
		_eq(failures, "complete-then-return: the complete() body wins", _parse(peer.sent[0]).get("result", {}), {"via": "complete"})
	peer.sent.clear()
	completions.clear()

	# 1c. A second defer() in the same dispatch is idempotent: the live
	# registration survives and the later complete() is the one response.
	bridge._handle_text(JSON.stringify({"id": "dd1", "command": "cmd_test_double_defer", "params": {}}))
	_eq(failures, "double defer: nothing sent yet", peer.sent.size(), 0)
	_eq(failures, "double defer: still pending", router.has_pending("dd1"), true)
	_eq(failures, "double defer: complete() accepted", router.complete("dd1", router._ok({"late": true})), true)
	_eq(failures, "double defer: exactly one response", peer.sent.size(), 1)
	if peer.sent.size() == 1:
		_eq(failures, "double defer: the deferred result arrives", _parse(peer.sent[0]).get("result", {}), {"late": true})
	peer.sent.clear()
	completions.clear()

	# 1c2. defer() -> complete() -> defer() in one dispatch: exactly one response
	# and no pending entry (a re-registration would arm a timer that later sends
	# a TIMEOUT for an id that was already answered).
	bridge._handle_text(JSON.stringify({"id": "dcd1", "command": "cmd_test_defer_complete_defer", "params": {}}))
	_eq(failures, "defer-complete-defer: exactly one response", peer.sent.size(), 1)
	if peer.sent.size() == 1:
		_eq(failures, "defer-complete-defer: the complete() body", _parse(peer.sent[0]).get("result", {}), {"via": "complete"})
	_eq(failures, "defer-complete-defer: nothing pending", router.has_pending("dcd1"), false)
	_eq(failures, "defer-complete-defer: a later complete() is refused", router.complete("dcd1", router._ok({})), false)
	_eq(failures, "defer-complete-defer: still one response", peer.sent.size(), 1)
	peer.sent.clear()
	completions.clear()

	# 1d. Re-dispatching an id that is still pending is refused with one
	# VALIDATION_ERROR (never routed), and the original stays the id's only
	# live registration.
	bridge._handle_text(JSON.stringify({"id": "q1", "command": "cmd_test_deferred", "params": {}}))
	bridge._handle_text(JSON.stringify({"id": "q1", "command": "cmd_ping", "params": {}}))
	_eq(failures, "pending re-dispatch: one refusal sent", peer.sent.size(), 1)
	if peer.sent.size() == 1:
		var q := _parse(peer.sent[0])
		_eq(failures, "pending re-dispatch: same id", str(q.get("id", "")), "q1")
		_eq(failures, "pending re-dispatch: VALIDATION_ERROR", str(q.get("error", "")), "VALIDATION_ERROR")
		_eq(failures, "pending re-dispatch: not routed (no pong)", q.has("result"), false)
	_eq(failures, "pending re-dispatch: original still pending", router.has_pending("q1"), true)
	router.complete("q1", router._ok({"original": true}))
	_eq(failures, "pending re-dispatch: original answers once", peer.sent.size(), 2)
	peer.sent.clear()
	completions.clear()

	# 1e. handle() resets batch state left behind by an aborted dispatch: a stale
	# _in_batch must not wedge defer() into permanent refusal.
	router._in_batch = true
	router._current_sub_command = "cmd_stale"
	bridge._handle_text(JSON.stringify({"id": "w1", "command": "cmd_test_deferred", "params": {}}))
	_eq(failures, "stale batch flag: defer() still works", router.has_pending("w1"), true)
	_eq(failures, "stale batch flag: nothing sent", peer.sent.size(), 0)
	router.complete("w1", router._ok({}))
	peer.sent.clear()
	completions.clear()

	# 1f. A hand-built marker that never registered would be swallowed by the
	# bridge and hang until the server's timeout: refuse it at dispatch (#938).
	router._handlers["cmd_test_bogus_marker"] = func(_params: Dictionary) -> Dictionary:
		return {Router.DEFERRED_KEY: true, "id": "bogus"}
	bridge._handle_text(JSON.stringify({"id": "bm1", "command": "cmd_test_bogus_marker", "params": {}}))
	_eq(failures, "bogus marker: one reply instead of a swallowed marker", peer.sent.size(), 1)
	if peer.sent.size() == 1:
		var bm := _parse(peer.sent[0])
		_eq(failures, "bogus marker: INTERNAL_ERROR", str(bm.get("error", "")), "INTERNAL_ERROR")
		_eq(failures, "bogus marker: answers the request id", str(bm.get("id", "")), "bm1")
		_eq(failures, "bogus marker: not a deferred body", bm.has(Router.DEFERRED_KEY), false)
	_eq(failures, "bogus marker: nothing pending", router.has_pending("bm1"), false)
	peer.sent.clear()
	completions.clear()

	# 1g. A nested handle() resets the dispatch flags, but a marker this dispatch
	# completed is still legitimate: one response, not a bogus-marker error (#938).
	router._handlers["cmd_test_nested_dispatch"] = func(_params: Dictionary) -> Dictionary:
		var m: Dictionary = router.defer()
		router.handle({"id": "z1", "command": "cmd_ping", "params": {}})
		router.complete(str(m.get("id", "")), router._ok({"nested": true}))
		return m
	bridge._handle_text(JSON.stringify({"id": "n1", "command": "cmd_test_nested_dispatch", "params": {}}))
	_eq(failures, "nested dispatch: exactly one response", peer.sent.size(), 1)
	if peer.sent.size() == 1:
		_eq(failures, "nested dispatch: the completed body", _parse(peer.sent[0]).get("result", {}), {"nested": true})
	peer.sent.clear()
	completions.clear()

	# 2. Deferred then answered at once: one immediate reply, and the armed
	# timer is retired (a leaked timer would send a TIMEOUT after the smoke ends).
	bridge._handle_text(JSON.stringify({"id": "a1", "command": "cmd_test_defer_then_answer", "params": {}}))
	_eq(failures, "defer-then-answer: one immediate reply", peer.sent.size(), 1)
	_eq(failures, "defer-then-answer: nothing pending", router.has_pending("a1"), false)
	if answer_timer[0] == null:
		failures.append("defer-then-answer: handler never saw the armed timer")
	else:
		_eq(
			failures,
			"defer-then-answer: its timeout timer is retired",
			(answer_timer[0] as SceneTreeTimer).timeout.get_connections().size(),
			0,
		)

	peer.sent.clear()
	completions.clear()

	# 3. A deferred sub-command inside run_commands cannot answer later (the batch
	# answers now): defer() refuses it before the work starts, nothing is left
	# pending, and the batch sends its one reply with the refusal in the sub-result.
	bridge._handle_text(JSON.stringify({"id": "b1", "command": "cmd_run_commands", "params": {
		"commands": [{"command": "cmd_test_deferred_sync", "params": {}}],
	}}))
	_eq(failures, "batch: the deferred sub-command's work never started", work_started[0], false)
	_eq(failures, "batch: nothing pending", router.has_pending("b1"), false)
	_eq(failures, "batch: exactly one response for b1", peer.sent.size(), 1)
	if peer.sent.size() == 1:
		var b := _parse(peer.sent[0])
		_eq(failures, "batch: reply id", str(b.get("id", "")), "b1")
		var results: Array = (b.get("result", {}) as Dictionary).get("results", [])
		_eq(failures, "batch: one sub-result", results.size(), 1)
		if results.size() == 1:
			var r: Dictionary = results[0]
			_eq(failures, "batch: sub-result refused", r.get("ok", true), false)
			_eq(failures, "batch: sub-result VALIDATION_ERROR", str(r.get("error", "")), "VALIDATION_ERROR")
			if not str(r.get("hint", "")).contains("call it on its own"):
				failures.append("batch: sub-result hint should say to call it on its own, got %s" % str(r.get("hint", "")))
	peer.sent.clear()
	completions.clear()

	# 3b. Id reuse: request 1's timer is retired by complete(), so a reused id arms
	# a fresh timer. Pin the order synchronously (capture both timers and the stale
	# one's connections) and keep one wall-clock check for the single TIMEOUT.
	router.deferred_timeout_sec = REUSE_TIMEOUT_SEC
	bridge._handle_text(JSON.stringify({"id": "r1", "command": "cmd_test_deferred", "params": {}}))
	var stale_timer: SceneTreeTimer = (router._pending_deferred.get("r1", {}) as Dictionary).get("timer", null)
	_eq(failures, "id reuse: the first request armed a timer", stale_timer != null, true)
	router.complete("r1", router._ok({"first": true}))
	if stale_timer != null:
		_eq(failures, "id reuse: complete() retires the stale timer", stale_timer.timeout.get_connections().size(), 0)
	bridge._handle_text(JSON.stringify({"id": "r1", "command": "cmd_test_deferred", "params": {}}))
	var live_timer: SceneTreeTimer = (router._pending_deferred.get("r1", {}) as Dictionary).get("timer", null)
	_eq(failures, "id reuse: the reused id arms a fresh timer", live_timer != null and live_timer != stale_timer, true)
	_eq(failures, "id reuse: the live request is pending", router.has_pending("r1"), true)
	_eq(failures, "id reuse: only the first completion sent so far", peer.sent.size(), 1)
	var early := completions.filter(func(c: Dictionary) -> bool: return c["error"] == "TIMEOUT")
	_eq(failures, "id reuse: no TIMEOUT before the live deadline", early.size(), 0)
	await _wait(REUSE_TIMEOUT_SEC * 1.7)  # past the live deadline
	var r1_timeouts := completions.filter(func(c: Dictionary) -> bool: return c["error"] == "TIMEOUT")
	_eq(failures, "id reuse: exactly one TIMEOUT", r1_timeouts.size(), 1)
	_eq(failures, "id reuse: two responses in all (complete + TIMEOUT)", peer.sent.size(), 2)
	peer.sent.clear()
	completions.clear()
	router.deferred_timeout_sec = TEST_TIMEOUT_SEC

	# 4. Never completed: the addon-side timer fails it with TIMEOUT, once.
	bridge._handle_text(JSON.stringify({"id": "t1", "command": "cmd_test_deferred", "params": {}}))
	_eq(failures, "timeout: nothing sent yet", peer.sent.size(), 0)
	await _wait(TEST_TIMEOUT_SEC * 4.0)
	_eq(failures, "timeout: exactly one response", peer.sent.size(), 1)
	if peer.sent.size() == 1:
		var t := _parse(peer.sent[0])
		_eq(failures, "timeout: same id", str(t.get("id", "")), "t1")
		_eq(failures, "timeout: ok false", t.get("ok", true), false)
		_eq(failures, "timeout: TIMEOUT code", str(t.get("error", "")), "TIMEOUT")
		if str(t.get("hint", "")).is_empty():
			failures.append("timeout: response carries no hint")
	_eq(failures, "timeout: complete() after the timeout is refused", router.complete("t1", router._ok({})), false)
	_eq(failures, "timeout: still one response for t1", peer.sent.size(), 1)
	var timeouts := completions.filter(func(c: Dictionary) -> bool: return c["error"] == "TIMEOUT")
	_eq(failures, "timeout: one TIMEOUT command_completed", timeouts.size(), 1)
	peer.sent.clear()
	completions.clear()

	# 4a. The hint names the budget the deadline was armed with, not the live var
	# (the smoke changes deferred_timeout_sec between cases).
	router.deferred_timeout_sec = TEST_TIMEOUT_SEC
	bridge._handle_text(JSON.stringify({"id": "h1", "command": "cmd_test_deferred", "params": {}}))
	router.deferred_timeout_sec = COMPLETING_TIMEOUT_SEC  # changed after arming
	await _wait(TEST_TIMEOUT_SEC * 4.0)
	if peer.sent.size() == 1:
		var armed_hint := str(_parse(peer.sent[0]).get("hint", ""))
		if not armed_hint.contains("within 0.1s"):
			failures.append("armed timeout: hint should name the armed 0.1s, got '%s'" % armed_hint)
	else:
		failures.append("armed timeout: expected one TIMEOUT reply, got %d" % peer.sent.size())
	peer.sent.clear()
	completions.clear()

	# 4b. The connection drops (STATE_CLOSED): pending requests are failed now,
	# so a late complete() cannot send an old session's id into a new session.
	router.deferred_timeout_sec = COMPLETING_TIMEOUT_SEC
	bridge._handle_text(JSON.stringify({"id": "k1", "command": "cmd_test_deferred", "params": {}}))
	peer.state = WebSocketPeer.STATE_CLOSED
	bridge._active = true
	bridge._process(0.0)
	_eq(failures, "drop: nothing pending after STATE_CLOSED", router.has_pending("k1"), false)
	var dropped := completions.filter(func(c: Dictionary) -> bool: return c["error"] == "BRIDGE_DISCONNECTED")
	_eq(failures, "drop: one BRIDGE_DISCONNECTED completion", dropped.size(), 1)
	var fresh := Recorder.new()
	bridge._peer = fresh
	_eq(failures, "drop: a late complete() is refused", router.complete("k1", router._ok({"stale": true})), false)
	_eq(failures, "drop: the new session receives nothing for k1", fresh.sent.size(), 0)
	peer = fresh
	completions.clear()

	# 4c. stop() fails pending requests too, while the old peer can still send.
	bridge._handle_text(JSON.stringify({"id": "s1", "command": "cmd_test_deferred", "params": {}}))
	bridge.stop()
	_eq(failures, "stop: nothing pending", router.has_pending("s1"), false)
	_eq(failures, "stop: one failure sent before close", peer.sent.size(), 1)
	if peer.sent.size() == 1:
		var s := _parse(peer.sent[0])
		_eq(failures, "stop: same id", str(s.get("id", "")), "s1")
		_eq(failures, "stop: BRIDGE_DISCONNECTED", str(s.get("error", "")), "BRIDGE_DISCONNECTED")
	peer = Recorder.new()
	bridge._peer = peer
	completions.clear()

	# 4d. PEER_REPLACED: another editor took the bridge. This peer is still open
	# when the notice arrives, and once the probe starts _process never polls it
	# again — so pending requests are failed over it now, before the close.
	bridge._active = true
	bridge._handle_text(JSON.stringify({"id": "pr1", "command": "cmd_test_deferred", "params": {}}))
	bridge._handle_text(JSON.stringify({"ok": false, "error": "PEER_REPLACED", "hint": "another editor connected"}))
	_eq(failures, "replaced: nothing pending", router.has_pending("pr1"), false)
	_eq(failures, "replaced: the peer was closed", peer.state, WebSocketPeer.STATE_CLOSED)
	_eq(failures, "replaced: one failure sent before close", peer.sent.size(), 1)
	if peer.sent.size() == 1:
		var pr := _parse(peer.sent[0])
		_eq(failures, "replaced: same id", str(pr.get("id", "")), "pr1")
		_eq(failures, "replaced: BRIDGE_DISCONNECTED", str(pr.get("error", "")), "BRIDGE_DISCONNECTED")
	# Leave the probe loop so the remaining cases run on a plain connected bridge.
	bridge._probe_active = false
	bridge._clear_probe_peer()
	peer = Recorder.new()
	bridge._peer = peer
	completions.clear()
	router.deferred_timeout_sec = TEST_TIMEOUT_SEC

	# 5. dispose() fails what is still pending, once; the timer is then a no-op.
	bridge._handle_text(JSON.stringify({"id": "x1", "command": "cmd_test_deferred", "params": {}}))
	bridge.dispose()
	_eq(failures, "dispose: pending request failed", peer.sent.size(), 1)
	if peer.sent.size() == 1:
		var x := _parse(peer.sent[0])
		_eq(failures, "dispose: same id", str(x.get("id", "")), "x1")
		_eq(failures, "dispose: ok false", x.get("ok", true), false)
	_eq(failures, "dispose: nothing pending", router.has_pending("x1"), false)
	await _wait(TEST_TIMEOUT_SEC * 4.0)
	_eq(failures, "dispose: no late TIMEOUT after dispose", peer.sent.size(), 1)

	bridge.free()
	router = null

	if failures.is_empty():
		print("DEFERRED_RESPONSE_TEST_OK")
		quit(0)
	else:
		for f in failures:
			printerr("FAIL: %s" % f)
		print("DEFERRED_RESPONSE_TEST_FAIL")
		quit(1)


func _wait(seconds: float) -> void:
	var deadline := Time.get_ticks_msec() + int(seconds * 1000.0)
	while Time.get_ticks_msec() < deadline:
		await process_frame


func _parse(text: String) -> Dictionary:
	var parsed: Variant = JSON.parse_string(text)
	return parsed as Dictionary if typeof(parsed) == TYPE_DICTIONARY else {}


func _sorted_keys(d: Dictionary) -> Array:
	var keys := d.keys()
	keys.sort()
	return keys


func _eq(failures: Array[String], what: String, got: Variant, expected: Variant) -> void:
	if got != expected:
		failures.append("%s: expected %s, got %s" % [what, str(expected), str(got)])


class Recorder:
	extends RefCounted
	## Minimal WebSocketPeer stand-in recording send_text payloads. Models the
	## real peer's close: close() moves to STATE_CLOSED and a send after it is
	## not delivered, so "sent before close" assertions can actually fail.
	var sent: Array[String] = []
	var refused_after_close := 0
	var state := WebSocketPeer.STATE_OPEN

	func send_text(text: String) -> int:
		if state != WebSocketPeer.STATE_OPEN:
			refused_after_close += 1
			return ERR_UNCONFIGURED
		sent.append(text)
		return OK

	func poll() -> void:
		pass

	func get_ready_state() -> int:
		return state

	func close() -> void:
		state = WebSocketPeer.STATE_CLOSED
