@tool
extends SceneTree
## Headless behavior test for reading a NavigationRegion2D (#929).
##
## Run via: godot --headless --path godot/ --script res://tests/navigation_region_2d_smoke.gd
## cmd_get_navigation_region used to call NavigationPolygon.get_vertex_count(),
## which does not exist, so reading any 2D region with a polygon raised a
## script error. The read must count the polygon's vertex array instead.
##
## Headless -s has no edited scene to resolve a node path against, so the smoke
## routes a test command (the deferred_bake_smoke pattern) to the handler's read
## entry on a region it built. The node-path resolution is the e2e suite's job.
## Prints NAVIGATION_REGION_2D_TEST_OK, quits 0 on success.

const Router := preload("res://addons/godot_mcp/command_router.gd")

const VERTICES := 4


func _initialize() -> void:
	_run()


func _run() -> void:
	var failures: Array[String] = []
	var router: MCPCommandRouter = Router.new()
	var nav: MCPNavigationHandlers = null
	for handler in router._instances:
		if handler is MCPNavigationHandlers:
			nav = handler
	if nav == null:
		_finish(["router has no MCPNavigationHandlers instance"])
		return

	var region := NavigationRegion2D.new()
	region.name = "Nav"
	root.add_child(region)
	router._handlers["cmd_test_read_region"] = func(_params: Dictionary) -> Dictionary:
		return nav.describe_region(region, "Nav")

	# Case 1: no polygon yet reads as empty, not as an error.
	var empty := router._route({"command": "cmd_test_read_region", "params": {}})
	if not empty.get("ok", false):
		failures.append("empty region read failed: %s" % [empty])
	elif empty["result"].get("has_polygon", true) != false:
		failures.append("empty region reports a polygon: %s" % [empty])

	# Case 2: a square polygon reports its vertex count.
	region.navigation_polygon = _square_polygon()
	var read := router._route({"command": "cmd_test_read_region", "params": {}})
	if not read.get("ok", false):
		failures.append("polygon region read failed: %s" % [read])
	else:
		var result: Dictionary = read["result"]
		if result.get("has_polygon", false) != true:
			failures.append("has_polygon not true: %s" % [result])
		if int(result.get("vertex_count", -1)) != VERTICES:
			failures.append("vertex_count %s, expected %d" % [result.get("vertex_count"), VERTICES])
		if int(result.get("outline_count", -1)) != 1:
			failures.append("outline_count %s, expected 1" % [result.get("outline_count")])
		if int(result.get("polygon_count", -1)) != 1:
			failures.append("polygon_count %s, expected 1" % [result.get("polygon_count")])
		if result.get("node_path", "") != "Nav":
			failures.append("node_path %s, expected Nav" % [result.get("node_path")])

	region.queue_free()
	_finish(failures)


# A 100x100 square: one outline and one polygon over the same four vertices,
# set directly so no geometry parse or bake is needed.
func _square_polygon() -> NavigationPolygon:
	var square := PackedVector2Array([
		Vector2(0, 0), Vector2(100, 0), Vector2(100, 100), Vector2(0, 100),
	])
	var navpoly := NavigationPolygon.new()
	navpoly.add_outline(square)
	navpoly.vertices = square
	navpoly.add_polygon(PackedInt32Array([0, 1, 2, 3]))
	return navpoly


func _finish(failures: Array[String]) -> void:
	if failures.is_empty():
		print("NAVIGATION_REGION_2D_TEST_OK")
		quit(0)
	else:
		for f in failures:
			printerr("FAIL: %s" % f)
		print("NAVIGATION_REGION_2D_TEST_FAIL")
		quit(1)
