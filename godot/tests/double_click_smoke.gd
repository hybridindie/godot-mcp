extends SceneTree
## Headless behavior test for double-click injection and recording.
##
## Run via: godot --headless --path godot/ --script res://tests/double_click_smoke.gd
##
## Godot marks a double-click with InputEventMouseButton.double_click. The OS
## layer sets that flag; Input.parse_input_event never derives it from two quick
## presses. So the probe's simulate_mouse must set it itself, or a Tree's
## item_activated (a double-click on a row) is unreachable from a play-test.
##
## Adds the real probe and a Tree with one row, dispatches simulate_mouse with
## double_click through the probe's real capture handler, and asserts the Tree
## emits item_activated. Also asserts the probe's recorder keeps the flag, so a
## recorded double-click replays as one. Prints DOUBLE_CLICK_TEST_OK, quits 0.

const Probe := preload("res://addons/godot_mcp/mcp_runtime_probe.gd")

var _frame := 0
var _activated := 0
var _tree: Tree
var _row: TreeItem


func _initialize() -> void:
	var probe := Node.new()
	probe.name = "MCPRuntimeProbe"
	probe.set_script(Probe)
	root.add_child(probe)

	_tree = Tree.new()
	_tree.hide_root = true
	_tree.size = Vector2(200, 200)
	root.add_child(_tree)
	_row = _tree.create_item(_tree.create_item())
	_row.set_text(0, "row")
	_tree.item_activated.connect(func() -> void: _activated += 1)


func _process(_delta: float) -> bool:
	_frame += 1
	if _frame < 3:
		return false  # let the Tree lay out its rows
	var probe := root.get_node("MCPRuntimeProbe")
	var at := _tree.get_global_rect().position + _tree.get_item_area_rect(_row).get_center()
	if _frame == 3:
		# An ordinary click (no flag) must not activate the row.
		probe._capture("simulate_mouse", [{"x": at.x, "y": at.y, "button": "left"}])
		probe._capture("simulate_mouse", [{"x": at.x, "y": at.y, "button": "left", "pressed": false}])
		return false
	if _frame == 5:
		_eq_failures.append_array(_check("single click does not activate", _activated, 0))
		probe._capture("simulate_mouse", [{"x": at.x, "y": at.y, "button": "left", "double_click": true}])
		return false
	if _frame < 7:
		return false

	var failures: Array[String] = _eq_failures
	failures.append_array(_check("double-click emits item_activated", _activated, 1))

	# Recording parity: the serialized event keeps the flag for replay.
	var ev := InputEventMouseButton.new()
	ev.button_index = MOUSE_BUTTON_LEFT
	ev.pressed = true
	ev.double_click = true
	var recorded: Dictionary = probe._serialize_event(ev)
	failures.append_array(_check("recorded double_click", recorded.get("double_click"), true))
	ev.double_click = false
	recorded = probe._serialize_event(ev)
	failures.append_array(_check("recorded single click", recorded.get("double_click"), false))

	if failures.is_empty():
		print("DOUBLE_CLICK_TEST_OK")
		quit(0)
	else:
		push_error("DOUBLE_CLICK_TEST_FAILURES: %s" % [str(failures)])
		quit(1)
	return false


var _eq_failures: Array[String] = []


func _check(what: String, got: Variant, expected: Variant) -> Array[String]:
	if got != expected:
		return ["%s: expected %s, got %s" % [what, str(expected), str(got)]]
	return []
