@tool
class_name MCPApprovalModes
extends RefCounted
## Approval-mode ordering for the dock control (ADR 0002, #978).
##
## The dock stays editor-free, so the "is this change a loosening?" decision is a
## pure helper the plugin and the headless tests share. `ask` is the most
## restrictive and `yolo` the least; loosening needs a focused editor (a
## stray-click guard, not a security boundary — the server re-checks the flag).

const MODES := ["ask", "default", "auto", "yolo"]


static func is_known(mode: String) -> bool:
	return MODES.has(mode)


static func rank(mode: String) -> int:
	# One source of truth: the list order is the rank (-1 for an unknown mode).
	return MODES.find(mode)


## True when `requested` lets more calls through than `current`. An unknown
## value on either side is not treated as a loosening; the server validates.
static func is_loosening(current: String, requested: String) -> bool:
	if not is_known(current) or not is_known(requested):
		return false
	return rank(requested) > rank(current)


## Whether the dock may send the request: tightening is always allowed; a
## loosening needs the editor focused. The server re-checks `window_focused`.
static func can_request(current: String, requested: String, focused: bool) -> bool:
	return focused or not is_loosening(current, requested)
