@tool
class_name MCPShadersHandlers
extends RefCounted
const Coerce := preload("../type_coerce.gd")
## Domain handler: shaders.
##
## Registered by the router on _init().  Each handler receives params dict and
## returns a response body (without id) via the router's _ok / _fail builders.

## Extensions cmd_assign_shader_material accepts: a text shader or a saved VisualShader.
const SHADER_EXTENSIONS := ["gdshader", "tres", "res"]

var _router: MCPCommandRouter


func _init(router: MCPCommandRouter) -> void:
	_router = router


func register(handlers: Dictionary) -> void:
	handlers["cmd_assign_shader_material"] = _cmd_assign_shader_material
	handlers["cmd_create_shader"] = _cmd_create_shader
	handlers["cmd_get_shader_param"] = _cmd_get_shader_param
	handlers["cmd_read_shader"] = _cmd_read_shader
	handlers["cmd_set_shader_param"] = _cmd_set_shader_param


# -- handlers ----------------------------------------------------------------

func _cmd_create_shader(params: Dictionary) -> Dictionary:
	var path := str(params.get("shader_path", ""))
	var path_error := MCPHelpers.res_path_error(path)
	if path_error != "":
		return _router._fail("VALIDATION_ERROR", path_error)
	if not path.ends_with(".gdshader"):
		return _router._fail("VALIDATION_ERROR", "shader_path must be a res:// .gdshader file.")
	var code := str(params.get("code", ""))
	if code.is_empty():
		return _router._fail("VALIDATION_ERROR", "'code' must be a non-empty shader source.")
	var before_state := MCPReceipt.file_state(path)
	var existed := FileAccess.file_exists(path)
	var old := FileAccess.get_file_as_string(path) if existed else ""
	var ur := EditorInterface.get_editor_undo_redo()
	ur.create_action("Create shader %s" % path, UndoRedo.MERGE_DISABLE, _router.asset_action_context())
	ur.add_do_method(_router, "_write_file_text", path, code)
	if existed:
		ur.add_undo_method(_router, "_write_file_text", path, old)
	else:
		# Undo a freshly-created shader: remove the file and its Godot 4.4+ .uid sidecar
		# so nothing is left orphaned.
		ur.add_undo_method(_router, "_remove_file_with_uid", path)
	ur.commit_action()
	if FileAccess.get_file_as_string(path) != code:
		return _router._ok({
			"shader_path": path,
			"created": false,
			"hint": "The editor did not keep the shader source.",
			"receipt": MCPReceipt.make("noop", []),
		})
	return _router._ok({
		"shader_path": path,
		"created": not existed,
		"receipt": MCPReceipt.make(
			"created" if not existed else "updated",
			[MCPReceipt.change(path, "write", before_state, MCPReceipt.file_state(path))],
		),
	})



func _cmd_read_shader(params: Dictionary) -> Dictionary:
	var path := str(params.get("shader_path", ""))
	var path_error := MCPHelpers.optional_res_path_error(path)
	if path_error != "":
		return _router._fail("VALIDATION_ERROR", path_error)
	if not path.ends_with(".gdshader"):
		return _router._fail("VALIDATION_ERROR", "shader_path must be a .gdshader file.")
	if not FileAccess.file_exists(path):
		return _router._fail("RESOURCE_NOT_FOUND", "No shader at '%s'." % path)
	return _router._ok({"shader_path": path, "code": FileAccess.get_file_as_string(path)})



func _cmd_assign_shader_material(params: Dictionary) -> Dictionary:
	var shader_path := str(params.get("shader_path", ""))
	var path_error := MCPHelpers.optional_res_path_error(shader_path)
	if path_error != "":
		return _router._fail("VALIDATION_ERROR", path_error)
	# Like read/create_shader, refuse a non-shader path up front instead of letting
	# it fall through to a RESOURCE_NOT_FOUND. A VisualShader saves as .tres/.res,
	# and a uid:// reference carries no extension.
	if not (shader_path.begins_with("uid://") or shader_path.get_extension() in SHADER_EXTENSIONS):
		return _router._fail("VALIDATION_ERROR", "shader_path must be a .gdshader, or a .tres/.res VisualShader, file. Got: '%s'." % shader_path, "shader_path")
	var found := _router._resolve(params.get("node_path", ""))
	if not found["ok"]:
		return found
	var node: Node = found["node"]
	var prop := _material_property_for(node)
	if prop.is_empty():
		return _router._fail("VALIDATION_ERROR", "Node has no material slot (not a CanvasItem/GeometryInstance3D).")
	if not ResourceLoader.exists(shader_path):
		return _router._fail("RESOURCE_NOT_FOUND", "No shader at '%s'." % shader_path)
	var shader: Resource = ResourceLoader.load(shader_path)
	if not (shader is Shader):
		return _router._fail("VALIDATION_ERROR", "'%s' is not a Shader." % shader_path)
	var persistence := _router._helpers.persistent_target(node)
	var material := ShaderMaterial.new()
	material.shader = shader
	var prev: Variant = node.get(prop)
	var before_shader := ""
	if prev is ShaderMaterial and (prev as ShaderMaterial).shader != null:
		before_shader = (prev as ShaderMaterial).shader.resource_path
	var ur := EditorInterface.get_editor_undo_redo()
	ur.create_action("Assign shader material to %s" % node.name)
	ur.add_do_property(node, prop, material)
	ur.add_do_reference(material)
	ur.add_undo_property(node, prop, prev)
	if prev is Resource:  # keep the prior material alive for undo
		ur.add_undo_reference(prev)
	ur.commit_action()
	var landed_material: Variant = node.get(prop)
	if not (landed_material is ShaderMaterial) or (landed_material as ShaderMaterial).shader != shader:
		return _router._ok(_router._helpers.with_persistence({
			"node_path": str(params.get("node_path")),
			"shader_path": shader_path,
			"material_property": prop,
			"assigned": false,
			"hint": "The editor did not keep the shader material.",
			"receipt": MCPReceipt.make("noop", []),
		}, persistence))
	var already := before_shader == shader_path
	return _router._ok(_router._helpers.with_persistence({
		"node_path": str(params.get("node_path")),
		"shader_path": shader_path,
		"material_property": prop,
		"assigned": true,
		"receipt": MCPReceipt.make(
			"existed" if already else "updated",
			[] if already else [MCPReceipt.change(str(params.get("node_path")), "set", before_shader, shader_path)],
		),
	}, persistence))



func _cmd_set_shader_param(params: Dictionary) -> Dictionary:
	var found := _router._resolve(params.get("node_path", ""))
	if not found["ok"]:
		return found
	var node: Node = found["node"]
	var prop := _material_property_for(node)
	if prop.is_empty():
		return _router._fail("VALIDATION_ERROR", "Node has no material slot (not a CanvasItem/GeometryInstance3D).")
	var material: Variant = node.get(prop)
	if not (material is ShaderMaterial):
		return _router._fail("VALIDATION_ERROR", "Node has no ShaderMaterial assigned; assign one first.", "shader_material")
	var name := str(params.get("name", ""))
	if name.is_empty():
		return _router._fail("VALIDATION_ERROR", "'name' must be a non-empty string.")
	var value: Variant = _coerce_shader_value(params.get("value"), str(params.get("param_type", "")))
	# #474: refuse an undeclared name BEFORE building the undo action. The old
	# read-back check never fired — ShaderMaterial::set_shader_parameter caches
	# any name (declared or not), so the read-back of a non-null value is never
	# null, and the rejected set still became an undo step + a saved
	# shader_parameter/<name> cache entry. Declared names come from the shader
	# itself (#465/#470 read the same list for get_param).
	var shader: Variant = material.shader
	var uniform_names := PackedStringArray()
	if shader is Shader:
		for uniform in (shader as Shader).get_shader_uniform_list():
			uniform_names.append(str(uniform.get("name", "")))
	if not uniform_names.has(name):
		var expected := ", ".join(uniform_names) if uniform_names.size() > 0 else "(no uniforms)"
		return _router._fail(
			"VALIDATION_ERROR",
			"Uniform '%s' is not declared on the material's shader (declared: %s). Declare the uniform on the shader first; nothing was set." % [name, expected],
			"param",
		)
	var persistence := _router._helpers.resource_persistence(node, [material])
	var prev: Variant = material.get_shader_parameter(name)
	var ur := EditorInterface.get_editor_undo_redo()
	ur.create_action("Set shader param %s" % name)
	ur.add_do_method(material, "set_shader_parameter", name, value)
	ur.add_undo_method(material, "set_shader_parameter", name, prev)
	ur.commit_action()
	# #460: read-back after commit — set:true reflects the landed value, not the
	# requested one (the #414 pattern). Undeclared names are refused above, so a
	# non-null request always lands in the cache here.
	var landed: Variant = material.get_shader_parameter(name)
	var already := Coerce.values_equal(prev, landed)
	return _router._ok(_router._helpers.with_persistence({
		"node_path": str(params.get("node_path")),
		"name": name,
		"value": Coerce.to_json(landed),
		"set": true,
		"receipt": MCPReceipt.make(
			"existed" if already else "updated",
			[] if already else [MCPReceipt.change(str(params.get("node_path")), "set", prev, landed)],
		),
	}, persistence))


func _cmd_get_shader_param(params: Dictionary) -> Dictionary:
	var found := _router._resolve(params.get("node_path", ""))
	if not found["ok"]:
		return found
	var node: Node = found["node"]
	var prop := _material_property_for(node)
	if prop.is_empty():
		return _router._fail("VALIDATION_ERROR", "Node has no material slot (not a CanvasItem/GeometryInstance3D).")
	var material: Variant = node.get(prop)
	if not (material is ShaderMaterial):
		return _router._fail("VALIDATION_ERROR", "Node has no ShaderMaterial assigned; assign one first.", "shader_material")
	var name := str(params.get("name", ""))
	if name.is_empty():
		return _router._fail("VALIDATION_ERROR", "'name' must be a non-empty string.")
	# The uniform list lives on the Shader; ShaderMaterial has no list of its own (#465).
	var exists := false
	var shader: Shader = material.shader
	if shader != null:
		for uniform in shader.get_shader_uniform_list():
			if str(uniform.get("name", "")) == name:
				exists = true
				break
	var value: Variant = material.get_shader_parameter(name)
	return _router._ok({
		"node_path": str(params.get("node_path")),
		"name": name,
		"value": Coerce.to_json(value),
		"exists": exists,
	})


func _material_property_for(node: Node) -> String:
	if node is CanvasItem:
		return "material"
	if node is GeometryInstance3D:
		return "material_override"
	return ""


func _coerce_shader_value(value: Variant, param_type: String) -> Variant:
	match param_type:
		"float":
			return float(value)
		"int":
			return int(value)
		"bool":
			return bool(value)
		"color":
			return Coerce.from_json(value, TYPE_COLOR)
		"vector2":
			return Coerce.from_json(value, TYPE_VECTOR2)
		"vector3":
			return Coerce.from_json(value, TYPE_VECTOR3)
		"vector4":
			return Coerce.from_json(value, TYPE_VECTOR4)
		_:
			if value is Array:
				match (value as Array).size():
					2:
						return Coerce.from_json(value, TYPE_VECTOR2)
					3:
						return Coerce.from_json(value, TYPE_VECTOR3)
					4:
						return Coerce.from_json(value, TYPE_VECTOR4)
			if value is String and value.is_valid_html_color():
				return Color.html(value)
			return value


