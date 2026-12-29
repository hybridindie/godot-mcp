@tool
class_name MCPPaths
extends RefCounted
## res:// containment, the GDScript mirror of the server's
## mcp_server/paths.py::escapes_res_root (issue #909).
##
## A dependency-free leaf: no preloads and no other addon classes, so any
## script (type_coerce.gd included) can call it without an import cycle.
## Defense in depth — the server's ResPath rejects these paths first.

const SCHEME := "res://"
const WINDOWS_RESERVED := [
	"CON", "PRN", "AUX", "NUL",
	"COM1", "COM2", "COM3", "COM4", "COM5", "COM6", "COM7", "COM8", "COM9",
	"LPT1", "LPT2", "LPT3", "LPT4", "LPT5", "LPT6", "LPT7", "LPT8", "LPT9",
]


## "" when `path` is a res:// path contained in the project root, else a hint
## for a VALIDATION_ERROR. Refused: a missing scheme, a backslash,
## any colon component (Windows drive/ADS), a component ending in a dot/space
## (Win32 strips them, so `.. ` aliases `..`), a Windows reserved device name
## (`CON`, `NUL`, `COM1.txt`, ...), an absolute rest (`res:///abs`),
## any `..` that climbs above root at any depth, and any symlinked component
## inside the project (a symlink can point outside the project root).
## `res://a/../b.gd` stays inside. NUL needs no branch here: Godot's
## String/JSON parsing replaces it with U+FFFD before a path reaches the addon
## (the server predicate still rejects it at the schema boundary).
##
## The lexical normaliser is a hand-rolled component walk rather than
## String.simplify_path(): how that collapses repeated leading `..` differs
## across engine versions, and on an older engine `res://../../x` could
## collapse to a contained-looking `x`. The walk matches posixpath.normpath.
static func res_path_error(path: String) -> String:
	if not path.begins_with(SCHEME):
		return "'%s' must be a res:// path inside the project." % path
	if path.contains("\\"):
		return "'%s' escapes the project root (res://): use '/' separators, not backslashes." % path
	var rest := path.substr(SCHEME.length())
	if rest.contains(":"):
		return "'%s' escapes the project root (res://): a Windows drive or colon is not allowed." % path
	if rest.begins_with("/"):
		return "'%s' escapes the project root (res://): the path after res:// is absolute." % path
	var root := ProjectSettings.globalize_path(SCHEME)
	var parts: Array[String] = []
	var current := root
	# Check symlinks in the original component order BEFORE collapsing `..`:
	# a symlinked component canceled by a later `..` still affects OS path
	# resolution (`link/..` resolves the link target's parent, not the project).
	for part: String in rest.split("/"):
		if part.is_empty() or part == ".":
			continue
		if part == "..":
			if parts.is_empty():
				return "'%s' escapes the project root (res://)." % path
			parts.pop_back()
			current = root
			for kept: String in parts:
				current = current.path_join(kept)
			continue
		if part.ends_with(".") or part.ends_with(" "):
			return "'%s' escapes the project root (res://): Windows ignores trailing dots/spaces." % path
		if WINDOWS_RESERVED.has(part.get_slice(".", 0).to_upper()):
			return "'%s' escapes the project root (res://): Windows reserved device names are not allowed." % path
		var dir := DirAccess.open(current)
		if dir != null and dir.is_link(part):
			return (
				"'%s' escapes the project root (res://): symlinked path components are not allowed."
				% path
			)
		parts.append(part)
		current = current.path_join(part)
	return ""


## res_path_error for an optional path-or-UID param: "" also for an empty value
## ("not specified"). A uid:// reference is resolved through the UID database
## and its target path is containment-checked like any other res:// path; an
## unknown uid passes through so the handler's existence check reports it.
static func optional_res_path_error(path: String) -> String:
	if path.is_empty():
		return ""
	if path.begins_with("uid://"):
		var id := ResourceUID.text_to_id(path)
		if id == -1 or not ResourceUID.has_id(id):
			return ""
		return res_path_error(ResourceUID.get_id_path(id))
	return res_path_error(path)
