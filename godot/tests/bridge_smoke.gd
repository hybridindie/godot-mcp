@tool
extends SceneTree
## Headless behavior test for the addon command router (issue #3).
##
## Run via: godot --headless --path godot/ --script res://tests/bridge_smoke.gd
## Exercises MCPCommandRouter.handle() — envelope dispatch and structured errors
## — without any networking, so the command contract is verified deterministically.
## The transport (TCPServer/WebSocketPeer) is covered by the cross-process e2e
## test tests/integration/test_bridge_e2e.py.

const Router := preload("res://addons/godot_mcp/command_router.gd")
const ApprovalModes := preload("res://addons/godot_mcp/mcp_approval.gd")


func _initialize() -> void:
	var failures: Array[String] = []
	var router := Router.new()

	# ping → ok with {pong: true}, echoing the request id.
	var pong: Dictionary = router.handle({"id": "1", "command": "cmd_ping", "params": {}})
	if pong.get("id") != "1":
		failures.append("ping id not echoed: %s" % str(pong.get("id")))
	if pong.get("ok") != true:
		failures.append("ping not ok: %s" % str(pong))
	var result: Variant = pong.get("result")
	if not (result is Dictionary and result.get("pong") == true):
		failures.append("ping result missing pong: %s" % str(result))

	# Unknown command → structured VALIDATION_ERROR, never a crash.
	var unknown: Dictionary = router.handle({"id": "2", "command": "nope"})
	if unknown.get("ok") != false:
		failures.append("unknown command should fail")
	if unknown.get("error") != "VALIDATION_ERROR":
		failures.append("unknown error code: %s" % str(unknown.get("error")))
	if not (unknown.get("hint", "") as String).length() > 0:
		failures.append("unknown command missing hint")

	# Malformed envelope (no command) → structured error, never a crash.
	var malformed: Dictionary = router.handle({"id": "3"})
	if malformed.get("ok") != false:
		failures.append("malformed envelope should fail")
	if malformed.get("error") != "VALIDATION_ERROR":
		failures.append("malformed error code: %s" % str(malformed.get("error")))

	# Non-object params (untrusted JSON) → structured error, never a runtime crash.
	var bad_params: Dictionary = router.handle({"id": "4", "command": "cmd_ping", "params": "oops"})
	if bad_params.get("ok") != false:
		failures.append("non-object params should fail")
	if bad_params.get("error") != "VALIDATION_ERROR":
		failures.append("bad params error code: %s" % str(bad_params.get("error")))

	# A handler that dies on a GDScript error yields nothing; handle() must answer with
	# INTERNAL_ERROR naming the command, not an ok-less body the server drops (#466).
	# (The SCRIPT ERROR this prints is expected.)
	router._handlers["cmd_test_script_error"] = func(_params: Dictionary) -> Dictionary:
		var target: Variant = RefCounted.new()
		target.call("no_such_method")
		return {"ok": true, "result": {}}
	var crashed: Dictionary = router.handle({"id": "5", "command": "cmd_test_script_error", "params": {}})
	if crashed.get("id") != "5":
		failures.append("crashed handler id not echoed: %s" % str(crashed))
	if crashed.get("ok") != false or crashed.get("error") != "INTERNAL_ERROR":
		failures.append("crashed handler should be INTERNAL_ERROR: %s" % str(crashed))
	if not str(crashed.get("hint", "")).contains("cmd_test_script_error"):
		failures.append("crashed handler hint should name the command: %s" % str(crashed))

	# === #978: approval mode push + policy event + loosening guard ===
	var mode_updates: Array[String] = []
	var policy_events: Array[String] = []
	router.approval_mode_updated.connect(
		func(mode: String) -> void: mode_updates.append(mode)
	)
	router.policy_event.connect(
		func(tool: String, cls: String) -> void: policy_events.append("%s:%s" % [tool, cls])
	)
	var mode_push: Dictionary = router.handle(
		{"id": "6", "command": "cmd_approval_mode_update", "params": {"mode": "auto"}}
	)
	if mode_push.get("ok") != true:
		failures.append("approval push failed: %s" % str(mode_push))
	if router.approval_mode != "auto" or not router.approval_mode_known:
		failures.append("approval mode not stored: %s" % router.approval_mode)
	if mode_updates.size() != 1 or mode_updates[0] != "auto":
		failures.append("approval mode signal: %s" % str(mode_updates))
	var bad_mode: Dictionary = router.handle(
		{"id": "7", "command": "cmd_approval_mode_update", "params": {"mode": "bypass"}}
	)
	if bad_mode.get("ok") != false or bad_mode.get("error") != "VALIDATION_ERROR":
		failures.append("invalid approval mode should fail: %s" % str(bad_mode))
	if router.approval_mode != "auto":
		failures.append("invalid approval mode changed state: %s" % router.approval_mode)
	if mode_updates.size() != 1:
		failures.append("invalid approval mode emitted the update signal: %s" % str(mode_updates))
	router.clear_approval_mode()
	if router.approval_mode_known or not router.approval_mode.is_empty():
		failures.append("clear_approval_mode did not reset the state")
	var policy_push: Dictionary = router.handle(
		{
			"id": "8",
			"command": "cmd_policy_event",
			"params": {"tool": "godot_x", "safety_class": "destructive", "args_digest": "abc"},
		}
	)
	if policy_push.get("ok") != true:
		failures.append("policy event failed: %s" % str(policy_push))
	if policy_events.size() != 1 or policy_events[0] != "godot_x:destructive":
		failures.append("policy event signal: %s" % str(policy_events))
	# The pure loosening guard: only a higher rank needs focus.
	if not ApprovalModes.is_loosening("default", "auto"):
		failures.append("loosening: default->auto should be a loosening")
	if ApprovalModes.is_loosening("auto", "default"):
		failures.append("loosening: auto->default must be a tightening")
	if ApprovalModes.is_loosening("auto", "auto"):
		failures.append("loosening: equal modes are not a loosening")
	if not ApprovalModes.can_request("default", "yolo", true):
		failures.append("can_request: a focused loosening is allowed")
	if ApprovalModes.can_request("default", "yolo", false):
		failures.append("can_request: an unfocused loosening must be refused")
	if not ApprovalModes.can_request("yolo", "ask", false):
		failures.append("can_request: an unfocused tightening is allowed")

	router = null

	if failures.is_empty():
		print("BRIDGE_TEST_OK")
		quit(0)
	else:
		for f in failures:
			printerr("FAIL: %s" % f)
		print("BRIDGE_TEST_FAIL")
		quit(1)
