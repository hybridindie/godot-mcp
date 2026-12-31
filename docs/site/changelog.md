---
type: index
title: "Changelog"
description: "Release history for godot-mcp."
created: 2026-09-19
updated: 2026-12-31
---

# Changelog

## 2026.12.31 — Security hardening follow-up

Overwrite confirmation/approval hardening, addon and VCS containment follow-ups, and code-quality fixes. **Godot 4.4–4.8**, validated on **4.8-stable**; **208 tools** across **29 categories**; `CONTRACT_VERSION` stays `1`.

- **Overwrite safety:** tools that may overwrite or move existing files (`create_scene`, `create_theme`, `create_tileset`, `create_mesh_library`, `create_material_from_textures`, `import_asset`, `move_resource_file`) now require `confirm` for overwrites and are escalated to destructive confirm/consent/approval in the call policy (`run_commands` entries included); their MCP surface advertises `destructiveHint` and `consent`.
- **Addon containment/honesty:** `.import`/`.uid` sidecar paths are contained; project-wide link scans include hidden entries; play/autosave preflight validates the main scene; save verification handles no-op saves honestly; script-resource reads and custom validators check containment; scene creation and cross-scene saves reject project links; `uid://` resolutions are validated.
- **VCS/containment:** reject symlinked or pointer `.git` metadata and linked `.git` children; restore rejects symlink/submodule tree entries; snapshot ids are restricted to `vN`.
- **Code quality/fail-closed:** split save-path containment from save transactions; cache the project link scan per command and the git filter-driver lookup per VCS operation; surface refused undo/redo file callbacks as errors; fail closed on unexpected tool-lookup failures in the call policy and project-tool collision checks.
- **Dock:** the Recent Commands log scrolls in a bounded-height pane (closes #1007).

## 2026.12.30 — Security hardening release

Security hardening across tool gates, filesystem containment, transport, and save/play honesty. **Godot 4.4–4.8**, validated on **4.8-stable**; **208 tools** across **29 categories**; `CONTRACT_VERSION` stays `1`.

- **Containment:** strict link/junction and hardlink policy for VCS snapshots/restores and Python project paths; analysis scans no longer follow links or loop; addon symlink+`..`, recursive walks, scaffold targets, and `uid://` mappings are containment-checked; Windows reserved device names rejected.
- **Call policy:** coercion failures keep batch escalation; runtime/`executes_code` subcommands escalate approval; project tools and VCS are code-execution flagged; import-asset confirm guard hardened; batch preflight rejects non-string paths.
- **Network/transport:** non-loopback bridge requires a token; HTTP auth validation applies regardless of transport; import-asset downloads pin validated IPs with proxy env disabled; webhook/bridge URLs redacted from logs/health; export presets cannot start with `-`.
- **Save & play honesty:** scene saves validate targets and referenced resources before writing, verify writes after saving, report remaining unsaved scripts/resources, make `save_all_scenes` counts truthful, detect post-save redirects, and `run_test_scenario` distinguishes launched/loaded/unconfirmed/failed instead of returning false `played: true`.
- **VCS:** Git filter names containing `=` neutralized via env-config protocol; Git ≥ 2.31 required; inherited Git env sanitized.

Full release notes live on
[GitHub Releases](https://github.com/hybridindie/godot-mcp/releases). This page
summarizes the recent ones.

## 2026.12.28.1 — Docker image packaging fix

Patch release for the container image: `infra/Dockerfile` now copies the repo-root
`skills/` directory before `uv sync --no-dev`, so the wheel's `skills/ ->
mcp_server/skill_data` force-include resolves during the image build. No server,
addon, or contract changes.

## 2026.12.28 — MCP Skills, double-click input, and dock fixes

**Godot 4.4–4.8**, validated on **4.8-stable**; **208 tools** across **29
categories**; `CONTRACT_VERSION` stays `1`. All changes are additive.

### Skills over MCP

- **MCP Skills extension (#1006, #1008).** The server now serves the three bundled
  AI skills through the official Skills extension (`io.modelcontextprotocol/skills`,
  SEP-2640): it advertises the extension in `server/discover`, implements
  `skills/list` and `skills/get`, and serves `SKILL.md` and every reference file on
  demand through `resources/read` at `skill://<skill>/<path>` URIs.
- **Complete, verifiable manifests.** Each skill entry preserves its YAML
  frontmatter and lists every file with a `sha256:` digest and exact byte size;
  listings paginate, skill entries are atomic, and unknown skill URIs return
  `INVALID_PARAMS` (-32602). Text/JSON files are validated as UTF-8 and each entry
  carries its own MIME type.
- **Packaged for PyPI.** The repo-root `skills/` directory remains the source of
  truth and is included in the wheel as `mcp_server/skill_data/`; the server
  prefers the packaged copy when installed. `skills/README.md`, server
  instructions, `docs/site/reference-skills.md`, setup pages, and
  `docs/tool-contracts.md` document both MCP-served and copy-installed skills,
  including Claude Code and OpenCode V2 support and host approval behavior.

### Input and addon fixes

- **Double-click simulation and recording (#1004).**
  `godot_input_simulate_mouse(..., double_click=True)` sets
  `InputEventMouseButton.double_click` on the injected button event (what a Tree's
  `item_activated` and Control double-click handlers read), and recorded
  mouse-button events carry the flag so a recorded double-click replays as one.
- **Scrollable Recent Commands log (#1007).** The dock's command log is now a
  bounded-height `ScrollContainer` with word wrap and auto-scroll to the newest
  entry, so a full 50-entry log no longer grows the dock and pushes bottom-panel tabs
  off-screen.

### Docs and release channels

- **Beta channel retired.** The prerelease channel existed only for the Godot 4.8
  betas and is retired now that 4.8 is stable; `main` is documented as the
  development line and `stable` as the release line.
- **Client docs refreshed.** OpenCode V2 config examples use `mcp.servers`,
  `oauth: false` for bearer-token HTTP, and `{env:NAME}` substitution; the client
  tool-list refresh table and compatibility notes were updated for current clients
  (including Claude Code CLI and Zed support).

## 2026.12.11 — Godot 4.8 + the agent-trust release

The first stable release of the 4.8 line, and the largest surface change since the
stable channel began. **Godot 4.4–4.8**, validated on **4.8-stable**; **208 tools**
across **29 categories**; `CONTRACT_VERSION` stays `1`.

It also carries the **2026.11.04 stable-line batch** (documented under the
`2026.11.04b2` prerelease below): change receipts, executable `next_call` and
undeclared-argument refusal, `validate_project`, consent tokens, undo checkpoints,
project-defined tools, and the config/doctor/readiness work.

### Godot 4.8

- **4.8 is the validated target.** `godot_health_check` / `godot_get_server_info`
  report `validated` for 4.8, `supported` for 4.4–4.7, and `prerelease`/`newer`
  above 4.8; `verified_against` names `4.8-stable` until a newer prerelease is
  exercised.
- **The 4.8-only surface ships in stable:** engine support reporting, physics
  runtime read-back (`get_velocity_at_point`, `physics_space_query`), VisualShader
  node groups, and node metadata in the detail/tree views. Each reports a
  structured `UNSUPPORTED` on 4.4–4.7 rather than failing silently.
- **Scene-level metadata is not part of 4.8.** Godot reverted PackedScene metadata
  (GH-126014) before 4.8-stable; the `metadata` result field stays for contract
  compatibility and is `{}` on 4.8. Node metadata is unaffected.
- **The 4.8 live-editor lane gates** (pinned to 4.8-stable); the 4.7 lane remains
  the supported-version check, and the 4.4 floor is unchanged.

### Approvals and safety

- **Approval modes (ADR 0002, #903).** One operator choice — `ask`, `default`,
  `auto`, `yolo` — set with `GODOT_MCP_APPROVAL_MODE` or `--approval-mode`
  (CLI wins). `ask`/`auto` force the elicitation guard; `yolo` skips approval,
  audits every gated call, and stamps `auto_approved` on the receipt. Gating,
  preconditions, `dry_run`, and path containment still run in every mode.
  `godot_get_server_info` reports the effective policy.
- **One approval mechanism (#971, #972).** A consent token is bound to the exact
  tool and canonical args, expires, and is spent only when the tool runs. A
  consent secret alone is not a human: it never pre-clears an enabled guard; a
  webhook-minted token carries the human decision, and an unreachable webhook
  denies (fail closed).
- **Dock control (#978).** The editor dock shows the mode badge (`YOLO` in loud
  red) and can change it for the session; loosening needs the editor focused, and
  the server re-checks the change. Restart returns to the env/CLI mode.
- **Deprecated:** `GODOT_MCP_APPROVAL_REQUIRE` maps to `ask` for one release;
  prefer `GODOT_MCP_APPROVAL_MODE`.

### Agent feedback and inspection

- **Change receipts (#756).** Every mutating result reports what changed,
  before/after where available, and `reversible_by`.
- **Executable `next_call` (#757).** Unknown parameters are refused with the
  accepted names and a renamed retry — never silently dropped.
- **Resource subscriptions (#880).** `godot://` resources advertise
  `application/json`; a `2026-07-28` `subscriptions/listen` client can subscribe
  to scene/tree/selection updates after mutations, scene switches, selection
  changes, and undo-history changes. Best-effort and level-triggered; clients that
  ignore updates keep using `godot_read_resource`.
- **One tool transform (#879).** Annotations, consent requirements, and receipt
  metadata are derived once from the safety class, so a tool cannot advertise one
  thing and enforce another.

### Project-owned verification and tools

- **`validate_project` (#758).** Project-registered validators run in the editor
  or headlessly, with structured results.
- **Undo checkpoints (#760).** Mark the current history, then undo back to it
  (with a `dry_run` delta); `reversible_by` names the VCS backstop for writes the
  undo stack cannot restore.
- **Project-defined tools (#761, #802).** Annotate a statically typed GDScript
  function with `## @mcp_tool` and it becomes a safety-classed `godot_project_*`
  tool, re-scanned when the file changes.

### Setup, diagnostics, and remote access

- **Config generator + `doctor` + busy fail-fast (#762).** Generate a client
  entry, run a checklist with a fix per failure, and get `EDITOR_BUSY` when the
  editor is importing or modal instead of an opaque timeout.
- **Bind-failure diagnosis (#883).** `BRIDGE_DISCONNECTED` names the bind cause and
  the port to change when the server could not listen, instead of blaming the
  editor. Multi-client and multi-editor setups are documented.
- **Remote HTTP hardening (#882).** A non-loopback HTTP bind requires a bearer
  token **and** TLS (`GODOT_MCP_HTTP_TLS_CERT/KEY`, or an explicit
  `GODOT_MCP_HTTP_ALLOW_INSECURE=true` behind a trusted TLS proxy). The static
  token is compared in constant time; the docs point at FastMCP JWT/OAuth for
  multi-user deployments.

### Performance and reliability

- **Leaner listings (#955, #956).** Snapshot internals are flat, and the default
  tool listing has a budget with slack, so context stays predictable.
- **Scene-tab activation (#963, #1002).** Both open paths re-assert the tab switch
  for the full activation budget, so a busy editor cannot leave the previous tab
  active under a successful open.
- **Addon fixes:** input-map results mirror the applied shape and surface save
  failures; project-tool scans are cached and `run()` is gated to tagged tools;
  threaded bakes are hardened; deleting a large file no longer pins its bytes in
  undo.

### Documentation

- A single on-ramp per audience, one canonical skills-install block, and a
  **Which version?** page for stable vs beta.
- A symptom-first **Troubleshooting** hub, a **Glossary**, and nav that mirrors the
  mental model (Start here · Set up · Guides · Reference · Under the hood).
- A scanable toolset index with workflow bundles, and `llms.txt` / `llms-full.txt`
  now mirror the site's groups; drift tests pin counts, versions, and the nav ↔
  index parity.

### Upgrade notes

- The 4.8-only tools report `UNSUPPORTED` on Godot 4.4–4.7; the floor stays 4.4.
- The scene-level `metadata` result field is present but `{}` on 4.8 (engine revert).
- Prefer `GODOT_MCP_APPROVAL_MODE`; `GODOT_MCP_APPROVAL_REQUIRE` is deprecated.
- Remote HTTP now needs a token and TLS (or the explicit insecure opt-out for a
  loopback-published proxy).

## 2026.11.04b2 — Godot 4.8-beta2

**Prerelease**, verified against **Godot 4.8-beta2** (`4.8.beta2.official.cafc17a19`).
Install with `pip install --pre godot-editor-mcp`; the stable channel stays on
`2026.10.20.1` until the next stable. The 4.4 floor and the 4.7 validated target
are unchanged.

This release carries the stable-line batch below plus the first 4.8-only
surface. All of it is **additive** — `CONTRACT_VERSION` stays `1`.

### Godot 4.8 surface

- **Engine support reporting (#846)** — `godot_health_check` and
  `godot_get_server_info` report `godot_support` for the engine actually
  attached: `disconnected` / `unknown` / `below_floor` / `supported` /
  `validated` / `prerelease` / `newer`, against floor 4.4, validated 4.7, and
  `verified_against` 4.8-beta2. A prerelease engine is named, not assumed to be
  the validated target.
- **Scene and node metadata (#600)** — node metadata in the node detail view
  (and the detailed tree when present), scene-level metadata on
  `get_active_scene` / `get_scene_tree`. `_edit_*` editor state is filtered.
  `{}` on editors below 4.8.
- **Physics runtime read-back (#599)** — `get_velocity_at_point` and
  `physics_space_query` read the running game: velocity at an arbitrary point
  plus non-allocating `*_into` space queries (`intersect_ray`, `cast_motion`,
  `collide_shape`, …). Structured `UNSUPPORTED` below 4.8.
- **VisualShader groups (#601)** — create/rename/remove groups and add/remove
  group members, with UndoRedo and connection restore. Structured
  `UNSUPPORTED` below 4.8.

### Stable-line batch

The largest surface change since the stable line began: agent trust (receipts,
consent, readiness), project-owned verification, and project-defined tools.

### Project-defined tools (#761)

- **`godot_project_scan_tools`** discovers `## @mcp_tool` functions in `@tool`
  scripts and registers each as a `godot_project_*` tool in the gated `project`
  toolset. JSON Schema is derived from GDScript static types; untyped or
  unsupported parameters are rejected with a reason + line, and safety
  (`dry_run` / `confirm`) is enforced server-side. See `examples/project_tools/`.
- **Auto-refresh (#802)** — annotated functions are re-scanned when their files
  change on disk (debounced), so a new or removed `## @mcp_tool` updates the
  surface without calling `godot_project_scan_tools` again. The explicit scan
  remains the deterministic fallback.

### Verification you can trust

- **Change receipts (#756)** — every mutating result reports what changed,
  before/after where available, and `reversible_by`.
- **Consent tokens (#759)** — destructive calls can require a token bound to the
  exact tool + args, minted by `godot_describe_tool`.
- **Undo checkpoints + VCS backstop (#760)** — non-undoable changes say how to
  reverse them; checkpoint/restore tools cover editor history.
- **`validate_project` (#758, #778)** — project-registered validators under
  `res://.mcp/validators/`, plus built-ins for autoload targets, broken
  dependencies, and unloadable scripts. Runs headless so CI uses the same rules;
  `paths` scopes the run.
- **Readiness (#762)** — a busy or importing editor is refused with
  `EDITOR_BUSY` instead of timing out; `config`/`doctor` cover setup readiness.

### Testing

- **`run_tests` targeting (#775, #785)** — run one GUT script (`test_file`) or
  one `test_path` (file *or* folder). Missing targets and conflicting arguments
  return structured errors instead of a silent empty run.

### Agent guidance

- **Always-on rules (#783)** — `skills/godot-rules.md`, task-worded skill
  triggers, and copy-based install (symlinked skill dirs hide `references/`).
- **Leaner `godot-expert` (#788)** — a smaller core with explicit "before X, read
  `references/…`" pointers, so the reference guides load only when they are needed.

### Fixes

- **Tool-description headroom (#792)** — the catalog sits well under its budget
  again, and the budget test now enforces slack so routine edits cannot fail CI.
- **Error codes (#791)** — every emitted code is a member of `ErrorCode`, and
  the reference page lists all sixteen.
- **Honest diagnostics (#796)** — a probe failure now reports
  `SCENE TREE UNAVAILABLE` / `BRIDGE INFO UNAVAILABLE` with the cause instead of
  mislabelling it as "no active scene" or "bridge disconnected".

### Compatibility

- **Verified against Godot 4.8-beta2** (`4.8.beta2.official.cafc17a19`) on the
  advisory lane: the full addon/bridge/integration suite passes, including the
  `MeshLibrary` serialization that was broken in beta1
  ([godotengine/godot#124712](https://github.com/godotengine/godot/issues/124712),
  fixed upstream). The floor stays **Godot 4.4**; **4.7** is the validated
  stable target and `4.8-stable` is not claimed yet. The 4.8-only tools above
  are inert (`UNSUPPORTED`) on 4.4–4.7.
- **FastMCP 4.1.6** — the 4.1 line's fix/security releases (including the
  certificate-authority follow-up in 4.1.3). No tool-surface or envelope change;
  `CONTRACT_VERSION` stays `1`.

## 2026.10.21b2 — 4.8 shims in the beta

Prerelease over `2026.10.21b1`; same tool surface. This build includes the
post-b1 addon work:

- **EditorDock shim (#602)** — `EditorDock`/`add_dock` on Godot 4.6+, legacy
  bottom panel on the 4.4/4.5 floor.
- **FuzzySearch did-you-mean (#603)** — the engine matcher reranks plausible
  class names on 4.8+, with the local fallback unchanged on 4.4–4.7.
- **CI** — the setup-uv/uv binary stalls are fixed; the 4.4 floor, 4.7 e2e, and
  the advisory 4.8-beta lane are green.
- Verified on 4.8-beta1 (26 addon smokes, 87/87 integration) and 4.4/4.7.

## 2026.10.21b1 — Godot 4.8 beta verification prerelease

**Prerelease** (`pip install --pre godot-editor-mcp`). The stable install path
stays on `2026.10.20.1`; this build makes no tool or contract changes.

- **Verified against Godot 4.8-beta1** (`4.8.beta1.official.4d10419ca`) — the
  addon loads, the addon smokes and live bridge e2e pass, and the integration
  suite is 87/87 with the known upstream MeshLibrary assertion isolated.
- **Known upstream limitation** — `MeshLibrary` items are saved as an empty
  resource on 4.8-beta1 ([godotengine/godot#124712](https://github.com/godotengine/godot/issues/124712)).
  The persistence test asserts that beta1 shape; 4.7 and 4.8-stable keep the
  strict expectation.
- **4.8 beta CI lane** — the e2e workflow now runs an advisory, non-blocking
  4.8-beta1 lane alongside the stable 4.7 lane. The Godot 4.4 floor and the 4.7
  suites are unchanged.
- **Not claimed** — 4.8-stable support. The floor remains Godot 4.4 and 4.7 is
  the validated stable target; 4.8 remains a verification target.

## 2026.10.20.1 — Godot 4.4 floor + non-default addon installs

Patch release. Makes the shipped addon load on Godot 4.4–4.6 and work from
non-standard install paths; no tool or contract changes.

- **The addon loads on the 4.4 floor (#738)** — `EditorInterface.get_unsaved_scenes()`
  (4.7+) and `close_scene()` (4.5+) are now resolved dynamically, so no handler
  breaks parsing on 4.4–4.6. The output logger (`extends Logger`, 4.5+) is compiled
  from an embedded source string instead of shipping as a `.gd` file the 4.4 editor
  parses; `ActiveScene` gains `dirty_known`, and moving an open scene is refused when
  the engine cannot report dirty state.
- **Addon-relative paths (#742)** — `command_router.gd` and `mcp_bridge.gd` read
  `plugin.cfg` from their own `resource_path`, so installs under e.g.
  `res://godot/addons/godot_mcp/` report the real addon version.
- **CI** — a `godot-floor` job parses the addon in a real Godot 4.4 editor and runs
  the 26 headless smokes; the live-editor e2e now triggers only for addon-affecting
  changes.
- **Versioning** — same-day releases use a dotted CalVer revision
  (`YYYY.MM.DD.N`, e.g. this `2026.10.20.1`); the legacy `-N` spelling still parses
  and orders identically.

## 2026.10.20 — Editor API autoloads, atomic scaffolds, and replaced-editor recovery

Addon reliability release. Surface: **194 tools** across **29 categories**
(unchanged); all changes are additive — `contract_version` stays 1.

- **Autoloads use the editor API (#700)** — `register_autoload` and
  `unregister_autoload` now go through
  `EditorPlugin.add_autoload_singleton()` / `remove_autoload_singleton()`, so the
  Autoload settings panel refreshes and the change lands on the editor undo
  stack. Headless contexts keep the `ProjectSettings` fallback, and save errors
  are still surfaced.
- **`project_scaffold` is all-or-nothing (#700)** — it snapshots settings,
  files, and directories, validates `main_scene` as an identifier, defers the
  settings save to the end, and rolls back on any failure. A mid-scaffold
  failure now returns a structured `INTERNAL_ERROR` naming the failed step and
  whether rollback completed.
- **Replaced editors recover automatically (#702)** — after `PEER_REPLACED`,
  the addon no longer stays dark forever. It probes a non-displacing `/probe`
  path with a slow 5s→30s backoff; busy probes never displace the active
  editor, and a free probe is adopted as the same connection.
- **The addon ships its license (#728)** — `godot/addons/godot_mcp/LICENSE`
  carries the MIT license into the release/Asset Store zip, as Godot's Asset
  Library guidance recommends.
- **Docs & release workflow** — the compatibility contract is now a dedicated,
  corrected explainer; the docs use the **Godot Editor MCP** product name with
  explicit creator/developer tracks; the legacy Asset Library publish job was
  removed in favor of attaching the addon zip to the GitHub release for manual
  upload to the new store (#723/#725/#727/#734).

## 2026.10.15 — Security hardening, honest results, and a leaner agent surface

A deep review pass across the whole server and addon: the safety/permission model is now
enforced end to end, partial failures are reported honestly instead of as success, the
debugger tells the truth about what the engine cannot do, and the tool surface is easier
for an agent to select from. Surface: **194 tools** (unchanged). Shape is additive —
`contract_version` stays 1 — with one behavioural note below.

- **Security (#634–#638, #649, #650)** — `run_commands` now enforces each sub-command's own
  safety class; the bridge authenticates a new peer *before* evicting the active one; the
  WebSocket/HTTP listeners check `Origin`/`Host`; every file-path parameter is contained to
  `res://`; the safety-class audit reclassified six tools (`create_resource`, `set_setting`,
  `register_autoload`/`unregister_autoload`, `cross_scene_set_property`, `disconnect_signal`)
  as **`destructive`** and made code-execution/disk-write tools approval-gated with a
  **fail-closed** default; the publish workflow builds the tagged commit, gates on tests,
  and pins actions by SHA; every CI job guards against fork PRs.
- **Honest results (#640–#645, #670/#671)** — asset edits land in the scene undo history;
  `type_coerce` covers the full shape set and property writes are verified by read-back;
  `own_recursive` no longer descends into instanced sub-scenes; the over-threshold batch
  path marks the scene dirty; a timed-out mutation is flagged `may_have_applied`;
  `cross_scene_set_property` validates tabs and ownership; runtime and debugger reads are
  request-scoped so a stale reply cannot be mistaken for the current one.
- **Debugger & runtime (#677, #648)** — `evaluate_expression` runs in-game through the
  probe; `get_stack_frames`/`get_frame_variables` return a structured `UNSUPPORTED` on
  Godot 4.7 instead of a wrong answer; the probe stays parseable on the 4.4 floor.
- **Reliability & lifecycle (#655, #675, #647, #646, #683)** — bridge/runtime lifecycle
  leaks closed; the leaked runtime-probe autoload is removed from the project; addon scan
  re-entrancy, oversize replies, and property type names fixed; autoload names validated
  and save errors surfaced; visual-shader create is redoable.
- **Agent experience (#652, #653, #654, #691)** — every tool reference in hints and
  docstrings resolves; tool schemas gained description budgets and enums; known-shape
  `dict` params are typed; `enable_toolset` accepts a bundle (`author`/`playtest`/`ship`) or
  a comma-separated list, collapsing the setup loop to one call.
- **CI & docs (#651, #672, #656)** — live-editor e2e coverage closed and the play-session
  e2e runs under a virtual display; a portable hook plus a version-consistency test keep
  the CalVer copies in lockstep; docs, skills, and examples refreshed against the final
  surface.

> **Behavioural note:** the six tools moved to `destructive` now require `confirm=True`
> (default `False`). Calls that omitted it and previously succeeded must now pass it.

## 2026.10.12 — Version awareness, a resilient addon, and a friendlier site

The server can now tell you when it — or the addon — is out of date, the addon can no longer
silently drop an import, and the docs are rebuilt around getting you to a first working session
fast. Surface: **194 tools** (one new). Additive — `contract_version` stays 1.

- **Version drift & update check (#629)** — `godot_health_check` and `godot_get_server_info`
  report the connected addon's version and flag a server↔addon mismatch; a new
  `godot_check_for_updates` tool (opt-in via `GODOT_MCP_CHECK_UPDATES`, off by default — no
  silent phone-home) reports whether a newer release exists, and a known update is surfaced in
  `get_server_info` and the editor dock.
- **Reliable asset import (#628)** — `godot_asset_import_asset` no longer silently drops its
  filesystem scan when one is already in flight: the addon defers and re-issues it, so a
  freshly copied asset actually imports (and reports `scan_deferred` when it queued one).
- **The addon is "Godot Editor MCP - Addon"** — its in-editor plugin name and its Godot Asset
  Store listing now match.
- **A friendlier site** — a creator-first home, a getting-started path that leads with the
  **skill** (so your assistant enables toolsets itself), and a clearer split between the
  hands-on guides and the deep "Under the hood" reference. The `godot_*` calls are the
  assistant's; the docs no longer ask you to type them.

## 2026.10.10 — Gating that works on the sessionless protocol

Toolset gating now works end to end on the `2026-07-28` sessionless protocol, and the
server no longer trusts the client to refresh its tool list. Surface: **193 tools**
(unchanged). Additive — `contract_version` stays 1.

- **`subscriptions/listen` served and advertised (#620)** — the server registers a
  `ListenHandler` (backed by an in-memory bus) on FastMCP's low-level server, so the
  modern handshake advertises `tools.listChanged: true` and a subscribing client
  receives `notifications/tools/list_changed` after a toggle. Previously the flag was
  advertised as `false` on the modern era, so capable clients (Claude Code CLI) never
  subscribed.
- **Self-sufficient enable result (#621)** — `godot_enable_toolset` returns each enabled
  tool's name, description, and input schema, so a client that ignores the notification
  (most of them) can still call the tools straight from the result.
- **Fire-and-forget dock push (#624)** — the editor dock's toolset row is pushed with the
  new `Bridge.notify` (no awaited reply), so a silent addon no longer stalls
  `enable_toolset`/`disable_toolset` for the 10s request timeout.
- **MCP stack upgrade (#622)** — FastMCP `4.1.0` / `mcp` `2.3.0`, with
  `ResultValidationMiddleware` adapted to FastMCP 4.1's `_ToolBodyError` body-error tag so
  a result-shape mismatch stays a structured `INTERNAL_ERROR`.
- **Front-door README + cleanup** — the README is now a short landing pointing at this
  docs site; stale historical docs and non-OpenCode harness artifacts were dropped.

## 2026.09.30 — Dock feedback, peer-replacement notice, authoring docs

The editor dock becomes a trustworthy supervisor's view, plus two additive
bridge-contract changes and a documentation pass. Surface: **193 tools**
(unchanged). Additive — `contract_version` stays 1.

- **Dock logs command outcomes (#589)** — the recent-command log is fed from
  completion, not dispatch: `✓` on success, `✗ <ERROR_CODE>` on failure, so a
  failed command reads differently from a successful one.
- **Replaced-editor state (#593)** — when a second editor takes over the
  bridge, the server sends the replaced peer a `PEER_REPLACED` notice before
  closing it; the dock shows a distinct **"Replaced by another editor"** state
  (never a misleading green) and stops reconnecting. New additive error code
  `PEER_REPLACED`; reconnect attempts and auth refusals now land in the dock
  log too.
- **Visible UndoRedo guarantee (#590)** — a "Last action" row shows the most
  recent undoable change and how to revert (Ctrl+Z).
- **Dirty-scene + play/probe rows (#591)** — the scene row marks unsaved edits
  (`main.tscn ●`); a "Playing" row shows the running scene and probe state.
- **Toolsets row fed from the server (#592)** — `cmd_toolsets_update` pushes the
  enabled-set on connect and after every toggle, so the dock no longer shows a
  permanent `(none)` (unknown until the first push, honestly).
- **Dock log polish (#594)** — depth 10 → 50 (survives a 20-command batch), a
  *Copy recent commands* button, and a session-scoped command count.
- **Skills: correctness + authoring guides (#611, #614)** — dropped stale
  hardcoded counts (defer to the live inventory), documented the `godot://`
  resource surface, fixed the per-project addon guidance, and added five
  authoring reference guides to `godot-expert` (TileSet/GridMap, VisualShader,
  text shaders, theme/UI, particles/animation/navigation).

## 2026.09.28 — One-shot runtime reads, screenshot transport, probe hardening

Robustness and honesty pass over the runtime-session surface, plus one new
tool. Surface: **193 tools** (was 192; +`godot_runtime_read_property`). All
changes additive — `contract_version` stays 1.

- **Dedicated one-shot property read (#571)** — `godot_runtime_read_property`
  (`read_only`): reads a live property once without disturbing the monitor
  capture; mid-capture reads and stale-`request_id` polls are safe (#577).
- **Full-screenshot transport (#563)** — raised WebSocket buffer caps on both
  sides so full-resolution captures transfer instead of truncating.
- **Probe runs while paused (#565)** — the runtime probe keeps processing
  frames while the SceneTree is paused, so captures don't stall behind a
  `get_tree().paused` game.
- **Physical-keycode binding probe (#570)** — injected keys match
  physical-keycode (`KEY_`) bindings, not just keycode ones.
- **Result models are JSON-strict (#580)** — addon-produced fields on result
  models are strictly typed; malformed bridge payloads surface as
  `INTERNAL_ERROR` instead of passing through (#567).
- **`ui_elements` replies gated on the pending request_id (#577)** — a stale
  capture's late reply can no longer resolve the wrong waiter.
- **CI hardening (#579, #583, #587)** — setup-uv pinned (no manifest fetch),
  the e2e suite bounded with `timeout --kill-after`, stray godot processes
  reaped; previously-unverified smokes wired into CI.
- **Proactor `ConnectionResetError` demoted to DEBUG (#572)** — benign
  disconnect noise no longer logs at ERROR.
- **Timer-based filesystem auto-refresh (opt-in)** — the editor can pick up
  external edits on a timer; off by default.
- **Class info accepts Variant-shaped defaults (#564)** —
  `describe_class` no longer chokes on Variant-typed property defaults.

## 2026.09.23 — Prefab workflow, snapshot verification, C# authoring

Closes the authoring gaps: the editor's inverse moves, one-round-trip
verification, and C# authoring behind a capability gate. Surface: **192 tools**
(was 184). All changes additive — `contract_version` stays 1.

- **Extract subtree to PackedScene (#531)** — `godot_scene_edit_extract_scene`
  (`mutating`): the editor's "Save Branch as Scene" — packs a subtree into a
  reusable `.tscn`, optionally replacing it with an instance in one UndoRedo
  action; refuses non-owned/mixed-ownership subtrees (#477 family).
- **Move/rename project file (#532)** — `godot_project_move_file`
  (`mutating`): `res://` move with project-wide dependency remap (path + uid
  forms), `.uid` sidecar relocation, uid re-point; structured refusals for
  missing source / existing destination / open-and-unsaved scene; honest
  `undoable: false` with a recovery hint.
- **Snapshot + diff a subtree (#535)** — `godot_inspection_snapshot_subtree`
  + `godot_inspection_diff_snapshots` (both `read_only`): verify a batch
  mutation in one round-trip; server-side bounded LRU store; group changes
  surface as `property: "groups"`.
- **Push-on-change property sampling (#536)** — `monitor_property` dedupes
  unchanged values by default (epsilon-tolerant floats, recursively through
  Vector2/Color shapes); `requested`/`dropped_duplicates`/`sampling_usec`
  honesty stats; `on_change_only=False` restores legacy sampling.
- **Optional bridge auth token (#538)** — `GODOT_MCP_BRIDGE_TOKEN` on both
  sides; the addon authenticates as its first message; a mismatch is refused
  at the handshake with a structured envelope (reconnect loop shows the
  reason); unset = byte-identical no-auth path. Never logged.
- **C# Phase 1 (#207)** — language-aware script authoring: read/write/list
  accept `.cs` (default GDScript, contracts unchanged); `list` gains
  `language=gd|cs`; a `.cs` write carries a validate-via-build hint (never a
  false parse-OK); parse/patch refuse `.cs` until Phase 2 (#560);
  `get_server_info().bridge.backend` surfaces
  `{csharp_supported, csharp_project, csharp_build}`.
- **ClassDB discovery (#533)** — `godot_describe_class`: properties/methods/
  signals for agent discovery before setting.
- **Game console output (#534)** — `godot_runtime_get_game_output`: the
  running game's stdout/stderr/script errors from a bounded ring.
- **Server↔addon handshake (#530/#521)** — `cmd_get_addon_info` cached per
  peer; `get_server_info` exposes `addon_version`/`addon_commands` + a drift
  warning; the dock labels `godot-mcp <ver> / Godot <ver>`.
- **Peer identity (#537)** — the addon announces project path/Godot/addon
  versions at connect; peer replacement is logged naming both paths.
- **Undo/redo parity (#529)** — `godot_redo` + `godot_list_history`.
- Refactors: single-sourced add-child undo commits (#528), unified
  probe/break guards (#526), shared helpers extraction (#546), honest
  `command_completed` exec_ms (#520), prop-cache staleness fix (#540), dock
  status-icon texture cache (#539).

## 2026.09.19 — Persistence truth everywhere + verification tools

Completes the persistence-truth family, formalizes the readiness/reason
envelope, adds the verification tools the "advertised verification" trust gap
needed. Surface: **184 tools** (was 181). All changes additive —
`contract_version` stays 1.

- **Persistence truth for structural edits + batches (#477)** — parent rule for
  13 create-family handlers, destination rule for moves, node rule for
  deletes, per-target `persistence[]` verdicts for `batch_set_property` and
  `apply_node_edits`; live e2e asserts the saved file agrees with every verdict.
- **`godot_scene_edit_set_editable_children` (#487)** — the action the
  `instanced_child_not_editable` hints name; the tree marks instanced nodes
  with `owner` / `editable_children`.
- **Readiness/reason envelope (#456/#457/#459)** — every poll handler carries
  a stable `reason` token; `poll_ready` relays it in timeout errors.
- **`godot_shader_validate` (#423)** — real headless engine compile check;
  `get_parse_errors` documented as syntax-level.
- **Audio effect property echo (#427)** — `get_bus_layout` echoes per-effect
  `properties` (read/write parity).
- **AudioStreamWAV loop settings (#418)** — `import_asset` accepts
  `loop_mode`/`loop_begin`/`loop_end` for `.wav`; `loop_applied` verdict.
- **`godot_scene_edit_rescan_filesystem` (#486)** — pick up external file
  edits non-destructively.
- Skills teach the honesty semantics + round-trip economy (#501).

## 2026.09.17 — Honest reporting & trust-class fixes

- Timeout ≠ crash: no false `NON-ZERO EXIT`; `expected_timeout` param (#490).
- `run_commands` reports `aborted_at`/`skipped_count` on early stops (#437).
- `batch_set_property` reports `undoable` (false above 20 nodes) (#461).
- `set_setting` refuses unknown keys with a did-you-mean hint (#462).
- Input simulation refused while paused at a debugger break (#443).
- `get_parse_errors` gates on the editor's filesystem scan (`rescan_pending`) (#453).
- Addon RefCounted leak cycles fixed (#492, by Vincent Huang).
- `tools/list_changed` emitted on enable/disable (#491).
- Toolset-gating text reflects the effective `GODOT_MCP_DEFAULT_TOOLSETS` (#425).
- OpenWebUI setup guide (#484, by Randall Lasini).

## 2026.09.10 — Game frame capture + silent-failure hardening

- Live game screenshots/frames via the probe; silent-failure fixes across
  persistence previews (#458/#475/#476); debugger session hygiene (#454).

## Earlier

See the [releases page](https://github.com/hybridindie/godot-mcp/releases) for
the full history (2026.09.02 "First Stable", 2026.08.31b4, …).