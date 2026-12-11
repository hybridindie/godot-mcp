# Reading result honesty fields

Read results as ground truth, not decoration (#916 moved this catalogue out of
the always-on skill).

- `receipt` — what changed, with before/after where available.
- `reversible_by` — `undo` / `vcs` / `none`. When it is `vcs`, take a
  `godot_vcs_snapshot()` before the next large non-undoable edit.
- `undoable` — `godot_batch_set_property` returns false above 20 nodes: undo will
  NOT revert that batch.
- `aborted_at` / `skipped_count` — `godot_composite_run_commands` halted early;
  trailing commands (like a final save) did not run.
- `may_have_applied` — a `TIMEOUT` on a mutating tool. The editor runs commands
  serially, so re-read state before retrying; never double-apply.
- `rescan_pending` — `godot_scripts_get_parse_errors` raced an in-flight scan; a
  fresh-`class_name` "Could not find type" may be stale cache. Re-check before
  fixing.
- `persisted` — false means the save will drop the change; `reason` + `hint` name
  the fix (usually `godot_scene_edit_set_editable_children` or retargeting to a
  node the scene owns).

## Verify mutations with snapshot + diff

Read-only, always available: `godot_inspection_snapshot_subtree(node_path)` before
a batch edit, `godot_inspection_diff_snapshots(before_id)` after — one call
returns `{added, removed, changed: [{node, property, before, after}]}` instead of
N re-reads. Snapshot ids are bounded (`s1`, `s2`, …); an evicted id says so —
re-snapshot.
