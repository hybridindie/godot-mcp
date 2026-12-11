@tool
class_name MCPInputMapHandlers
extends RefCounted
## Domain handler: input map.
##
## Registered by the router on _init().  Each handler receives params dict and
## returns a response body (without id) via the router's _ok / _fail builders.

const InputActionRead := preload("../input_action_read.gd")

var _router: MCPCommandRouter
# The last ProjectSettings.save() during an apply; the command handlers refuse
# with INTERNAL_ERROR when it failed, instead of reporting an unpersisted edit
# as success (#938).
var _last_save_error: Error = OK


func _init(router: MCPCommandRouter) -> void:
	_router = router


func register(handlers: Dictionary) -> void:
	handlers["cmd_add_input_action"] = _cmd_add_input_action
	handlers["cmd_add_input_event"] = _cmd_add_input_event
	handlers["cmd_clear_input_action_events"] = _cmd_clear_input_action_events
	handlers["cmd_remove_input_action"] = _cmd_remove_input_action
	handlers["cmd_get_input_action_events"] = _cmd_get_input_action_events


# -- handlers ----------------------------------------------------------------

## Read an input action's deadzone + events (issue #219 P2). The inverse of the
## input_map writers; delegates per-event serialization to MCPInputActionRead. Events
## come from ProjectSettings (project.godot), the same store the writers persist to.
func _cmd_get_input_action_events(params: Dictionary) -> Dictionary:
	var action_name := str(params.get("action", ""))
	if action_name.is_empty():
		return _router._fail("VALIDATION_ERROR", "action is required.")
	var setting_key := "input/" + action_name
	if not ProjectSettings.has_setting(setting_key):
		return _router._fail("RESOURCE_NOT_FOUND", "No input action '%s'." % action_name)
	var action_data: Dictionary = ProjectSettings.get_setting(setting_key)
	var deadzone := float(action_data.get("deadzone", 0.5))
	var events: Array = action_data.get("events", [])
	return _router._ok(InputActionRead.serialize(action_name, deadzone, events))


func _cmd_add_input_action(params: Dictionary) -> Dictionary:
	var action_name := str(params.get("name", ""))
	if action_name.is_empty():
		return _router._fail("VALIDATION_ERROR", "name is required.")
	var deadzone: float = float(params.get("deadzone", 0.5))
	var setting_key := "input/" + action_name
	if ProjectSettings.has_setting(setting_key):
		return _router._fail("VALIDATION_ERROR", "Action '%s' already exists." % action_name)
	var action_data: Dictionary = {"deadzone": deadzone, "events": []}
	var save_err := _commit_action_change("Add input action %s" % action_name, action_name, null, action_data)
	if save_err != OK:
		return _save_failed(action_name, save_err)
	return _router._ok({"name": action_name, "added": true, "deadzone": deadzone})



func _cmd_remove_input_action(params: Dictionary) -> Dictionary:
	var action_name := str(params.get("name", ""))
	if action_name.is_empty():
		return _router._fail("VALIDATION_ERROR", "name is required.")
	if not params.get("confirm", false):
		return _router._fail("PRECONDITION_FAILED", "This call removes an action and all its events. Set confirm=True to proceed.", "confirm")
	var setting_key := "input/" + action_name
	if not ProjectSettings.has_setting(setting_key):
		return _router._fail("RESOURCE_NOT_FOUND", "No input action '%s'." % action_name)
	var old_data: Dictionary = _read_action(setting_key)
	var save_err := _commit_action_change("Remove input action %s" % action_name, action_name, old_data, null)
	if save_err != OK:
		return _save_failed(action_name, save_err)
	return _router._ok({"name": action_name, "removed": true})



func _cmd_add_input_event(params: Dictionary) -> Dictionary:
	var action_name := str(params.get("action", ""))
	if action_name.is_empty():
		return _router._fail("VALIDATION_ERROR", "action is required.")
	var setting_key := "input/" + action_name
	if not ProjectSettings.has_setting(setting_key):
		return _router._fail("RESOURCE_NOT_FOUND", "No input action '%s'." % action_name)
	var old_data: Dictionary = _read_action(setting_key)
	var action_data: Dictionary = old_data.duplicate(true)
	var events: Array = action_data.get("events", [])
	var event_type := str(params.get("event_type", ""))
	var ev: InputEvent = null
	match event_type:
		"key":
			ev = InputEventKey.new()
			var code_str := str(params.get("keycode", ""))
			var phys_str := str(params.get("physical_keycode", ""))
			if not code_str.is_empty():
				ev.keycode = OS.find_keycode_from_string(code_str)
			elif not phys_str.is_empty():
				ev.physical_keycode = OS.find_keycode_from_string(phys_str)
			else:
				return _router._fail("VALIDATION_ERROR", "Set 'keycode' or 'physical_keycode' for key events.")
			if bool(params.get("shift", false)):
				ev.shift_pressed = true
			if bool(params.get("ctrl", false)):
				ev.ctrl_pressed = true
			if bool(params.get("alt", false)):
				ev.alt_pressed = true
			if bool(params.get("meta", false)):
				ev.meta_pressed = true
		"mouse":
			ev = InputEventMouseButton.new()
			var btn := str(params.get("button", ""))
			match btn:
				"left":
					ev.button_index = MOUSE_BUTTON_LEFT
				"right":
					ev.button_index = MOUSE_BUTTON_RIGHT
				"middle":
					ev.button_index = MOUSE_BUTTON_MIDDLE
				"wheel_up":
					ev.button_index = MOUSE_BUTTON_WHEEL_UP
				"wheel_down":
					ev.button_index = MOUSE_BUTTON_WHEEL_DOWN
				_:
					return _router._fail("VALIDATION_ERROR", "Unknown mouse button '%s'." % btn)
		"joypad_button":
			ev = InputEventJoypadButton.new()
			ev.device = int(params.get("device", 0))
			ev.button_index = int(params.get("joy_button_index", 0))
		"joypad_motion":
			ev = InputEventJoypadMotion.new()
			ev.device = int(params.get("device", 0))
			ev.axis = int(params.get("axis", 0))
			ev.axis_value = float(params.get("axis_value", 1.0))
		_:
			return _router._fail("VALIDATION_ERROR", "Unknown event_type '%s'. Use key/mouse/joypad_button/joypad_motion." % event_type)
	if ev == null:
		return _router._fail("INTERNAL_ERROR", "Failed to build input event.")
	events.append(ev)
	action_data["events"] = events
	var save_err := _commit_action_change("Add input event to %s" % action_name, action_name, old_data, action_data)
	if save_err != OK:
		return _save_failed(action_name, save_err)
	return _router._ok({"action": action_name, "event_index": events.size() - 1, "added": true})



func _cmd_clear_input_action_events(params: Dictionary) -> Dictionary:
	var action_name := str(params.get("action", ""))
	if action_name.is_empty():
		return _router._fail("VALIDATION_ERROR", "action is required.")
	if not params.get("confirm", false):
		return _router._fail("PRECONDITION_FAILED", "This call removes all events for '%s'. Set confirm=True to proceed." % action_name, "confirm")
	var setting_key := "input/" + action_name
	if not ProjectSettings.has_setting(setting_key):
		return _router._fail("RESOURCE_NOT_FOUND", "No input action '%s'." % action_name)
	var old_data: Dictionary = _read_action(setting_key)
	var action_data: Dictionary = old_data.duplicate(true)
	action_data["events"] = []
	var save_err := _commit_action_change("Clear input events of %s" % action_name, action_name, old_data, action_data)
	if save_err != OK:
		return _save_failed(action_name, save_err)
	return _router._ok({"action": action_name, "cleared": true})


# -- undo plumbing (issue #907) ------------------------------------------------

## A private copy of the stored action: ProjectSettings hands back the Dictionary
## it holds, so editing it in place would also rewrite the undo snapshot. The
## InputEvent objects are shared, which is fine — no writer mutates an event.
func _read_action(setting_key: String) -> Dictionary:
	var data: Dictionary = ProjectSettings.get_setting(setting_key)
	return data.duplicate(true)


## Register one undoable action that swaps the `input/<action>` setting between
## `old_value` and `new_value` (null erases the setting). Godot's own Input Map
## editor makes these edits undoable the same way. The scene-root context puts the
## action on the history godot_undo reads (#640); with no scene it stays global.
## Returns the save error from the do-side apply, so the command can refuse
## instead of reporting an unpersisted edit as success (#938).
func _commit_action_change(label: String, action_name: String, old_value: Variant, new_value: Variant) -> Error:
	_last_save_error = OK
	var ur := EditorInterface.get_editor_undo_redo()
	ur.create_action(label, UndoRedo.MERGE_DISABLE, _router.asset_action_context())
	ur.add_do_method(self, "_apply_action", action_name, new_value)
	ur.add_undo_method(self, "_apply_action", action_name, old_value)
	ur.commit_action()
	return _last_save_error


func _save_failed(action_name: String, err: Error) -> Dictionary:
	return _router._fail(
		"INTERNAL_ERROR",
		(
			"'%s' was applied in memory but project.godot could not be saved (error %d); "
			+ "it will be lost on reload. It is still live for this session, so a retried "
			+ "add_input_action reports 'already exists' and a retried add_input_event "
			+ "appends a duplicate. Fix the save failure (file permissions, disk space, "
			+ "file in use), then undo, remove, or re-add."
		) % [action_name, err],
	)


## Both sides of every input-map action: write + persist the setting, then mirror
## it into the editor's runtime InputMap so the session stays consistent. The
## runtime shape follows the value being applied, never the current InputMap state
## (#938): an event-less action is settings-only, so a zero-event runtime action is
## removed rather than left behind by an undo or a clear.
func _apply_action(action_name: String, value: Variant) -> void:
	if value == null:
		ProjectSettings.set_setting("input/" + action_name, null)
		_save_settings()
		if InputMap.has_action(action_name):
			InputMap.erase_action(action_name)
		return
	# A fresh copy on every apply: the value bound into the undo history must never
	# be the object the setting or InputMap hold, or a later edit to the live action
	# would rewrite what undo/redo restores (#921 review).
	var data: Dictionary = _copy_action(value)
	ProjectSettings.set_setting("input/" + action_name, data)
	_save_settings()
	var events: Array = data.get("events", [])
	if events.is_empty():
		if InputMap.has_action(action_name):
			InputMap.erase_action(action_name)
		return
	if not InputMap.has_action(action_name):
		InputMap.add_action(action_name, float(data.get("deadzone", 0.5)))
	else:
		InputMap.action_erase_events(action_name)
		InputMap.action_set_deadzone(action_name, float(data.get("deadzone", 0.5)))
	for ev: Variant in events:
		if ev is InputEvent:
			InputMap.action_add_event(action_name, ev)


## Persist and remember the error: the undo path cannot fail the original command,
## but the command handlers read it before replying success (#938).
## Undo/redo executions also land here without a wrapping command, so a save
## failure there stays a push_error (the router's cmd_undo/cmd_redo replies have
## no per-handler error channel); the editor-initiated Ctrl+Z path is the same.
func _save_settings() -> void:
	_last_save_error = ProjectSettings.save()
	if _last_save_error != OK:
		push_error("input_map: could not save project.godot (error %d)" % _last_save_error)


## A deep copy of an input-action Dictionary: `duplicate(true)` copies the
## containers but shares Resources, so each InputEvent is duplicated as well.
func _copy_action(value: Dictionary) -> Dictionary:
	var data: Dictionary = value.duplicate(true)
	if not data.has("events"):
		return data  # keep the stored shape: never inject an empty events list
	# Walk the already deep-duplicated list (so other entries are copies too) and
	# duplicate each InputEvent, which duplicate(true) shares as a Resource.
	var events: Array = data["events"]
	for i in events.size():
		if events[i] is InputEvent:
			events[i] = (events[i] as InputEvent).duplicate()
	return data
