---
type: index
title: "Skills"
description: "The three AI skills — served over MCP via the Skills extension or installed client-side — what each teaches, how they auto-trigger, and the godot-expert reference guides."
created: 2026-09-30
updated: 2026-12-26
---

# Skills

Beyond tools, prompts, and resources, Godot Editor MCP ships **three AI skills**
under [`skills/`](https://github.com/hybridindie/godot-mcp/tree/main/skills).
A skill is knowledge — not an action — that the agent **auto-triggers** when it
recognises a matching task, then routes to the right prompts and tools.

Shipping skills alongside tools is deliberate: tools tell the model what it *can* do;
skills tell it how to do it *well*. A client that loads them inherits the gating
rules, the honesty-field discipline, and the Godot 4.x pitfalls without the user
writing a prompt for each.

The server serves the skills over MCP through the official **Skills extension**
(`io.modelcontextprotocol/skills`, SEP-2640): it advertises the extension in
`server/discover`, implements `skills/list` and `skills/get`, and serves each file
on demand through `resources/read` at `skill://<skill>/<path>` URIs. Clients without
extension support can still copy the folders into their skills directory.

## Skills vs prompts — different jobs

| | Prompts (`/mcp__godot__build_scene`) | Skills (`godot-getting-started`) |
|---|---|---|
| Who invokes | The user picks a slash command | The **agent** auto-loads on a matching task |
| Shape | A step-numbered recipe naming tools in order | Prose knowledge + rules + a map |
| Lives | In the server (rendered via `render_prompt`) | Served from the server via the Skills extension, or copied into the client's skill dir |
| Use for | "Do this specific procedure" | "Know how to work here at all" |

They compose: a skill teaches the model *how the surface works*, and points it
at the prompts for *specific procedures*.

## The three skills

### `godot-getting-started` — the MCP workflow

Read once at the start of any Godot session. Teaches:

- the bridge/version check (`godot_health_check`, `godot_get_server_info`)
- the **toolset-gating model** — enable a toolset before its tools exist
- the safety convention (`read_only` / `mutating` + `dry_run` / `destructive` +
  `confirm` / `runtime`)
- reading the honesty fields (`persisted`, `undoable`, `aborted_at`,
  `rescan_pending`)
- the `godot://` resource surface and the `read_resource` fallback
- round-trip economy (`run_commands`, batch setters)

Triggers on *"use godot-mcp", "drive Godot", "unknown tool from godot"*.

### `godot-playtest-and-debug` — the runtime loop

The two run modes (headless smoke vs live play session), registering the
runtime probe, playing and inspecting the live tree, simulating input,
assertions/stress/screenshots, and the debugger (breakpoints, stepping, frame
variables, expression evaluation). Triggers on *"play-test in Godot", "why does
my game crash", "debug the running scene"*.

### `godot-expert` — engine knowledge

The Godot 4.x rules and pitfalls an expert knows — Control vs Node2D rendering,
z-ordering, the autoload-children trap, input interception, collision
layers/masks, GDScript type inference, `.tscn` format, and the common-bug list.
Triggers on *"build a Godot game", "sprite not showing", "input not working"*.

## The `godot-expert` reference guides

The expert skill loads detail on demand from `references/` — 12 guides, each
"rule → pitfall → the MCP tool shape that applies it":

| Guide | Covers |
|-------|--------|
| `ui-hud.md` | CanvasLayer vs Node2D, anchors/presets, the input-blocking trap |
| `physics-collision.md` | body types, layer/mask convention, collision shapes |
| `autoload-architecture.md` | autoload lifecycle, the children-rendering trap, state machines |
| `scene-authoring.md` | `.tscn` format, disk vs bridge editing |
| `scene-templates.md` | ready-to-use `.tscn` templates |
| `testing-gut.md` | GUT setup, patterns, gotchas |
| `tileset-gridmap.md` | TileSet chain, GridMap + MeshLibrary authoring |
| `visual-shader.md` | VisualShader graph authoring (node ids, port wiring) |
| `shader-authoring.md` | text `.gdshader`, validate-before-assign |
| `theme-styling.md` | theme vs local override, per-state styleboxes |
| `particles-animation.md` | particles, Animation tracks/keyframes, Navigation |
| `common-bugs.md` | documented bugs — symptom, root cause, fix |

## Install

The three skills live in `skills/` in the repo and are served by the connected
server when the client supports the MCP Skills extension.

### From the MCP server (supported clients)

No copy is needed when your client implements `io.modelcontextprotocol/skills`:

- **Claude Code**: supports MCP skills from v2.1.331+ in interactive terminal,
  VS Code, JetBrains, and local Desktop Code tab sessions. Not supported in
  `claude -p`, GitHub Actions, the Agent SDK, and some connection/compliance
  setups. Skills appear as `<server>:<skill>` (for example
  `/godot:godot-getting-started`).
- **OpenCode V2**: supports the extension; skills appear as `<server>:<skill>`.
- Hosts may prompt for approval when loading a skill; approval binds to the file
  manifest, so changed skill files require re-approval. If a client's host doesn't
  reload its skill list, reconnect/restart that client.

Ask the assistant to list its skills and load `godot-getting-started` — it names
the version it documents, and `godot_health_check` names the server you actually
run (see [Which version?](which-version.md)).

### Copy install (clients without the extension)

For clients without MCP skills support, copy the three skill folders into the
**skills directory of the assistant you use**:

| Client | Skills directory |
|--------|------------------|
| OpenCode | `~/.config/opencode/skills/` |
| Claude Code | `~/.claude/skills/` |
| Another client | its skills directory — check its docs; a client without skills can still use the [always-on rules](#always-on-rules) |

```bash
# Clone (or download) the repo, then copy the three skill folders:
git clone --depth 1 https://github.com/hybridindie/godot-mcp /tmp/godot-mcp
cp -r /tmp/godot-mcp/skills/{godot-getting-started,godot-playtest-and-debug,godot-expert} \
  ~/.config/opencode/skills/   # Claude Code: ~/.claude/skills/
```

- **Copy, don't symlink.** Some clients don't list files under a symlinked skill
  directory, which hides `godot-expert/references/`.
- **Keep the whole folder**, including `godot-expert/references/`; its guides load on
  demand.
- **Verify:** `ls ~/.config/opencode/skills/` shows the three folders (Claude Code:
  `ls ~/.claude/skills/`). Then ask the assistant to open `godot-getting-started`.

Restart the client after a copy install; skills activate on their triggers.

## Always-on rules

Skills load only when the model decides to. [`skills/godot-rules.md`](https://github.com/hybridindie/godot-mcp/blob/main/skills/godot-rules.md)
is a one-page rule set for the agent's **always-on** instructions:
- `res://` vs disk paths;
- scripts edited directly and parse-checked, scenes and nodes changed only through MCP;
- save, then read the result back before reporting done;
- do only what was asked;
- GDScript 4.x essentials;
- which skill to load for what.

Wire it in once per project: OpenCode `instructions`, a `CLAUDE.md` import
(`@path/to/godot-rules.md`), a Cursor rule with `alwaysApply: true`, or append it to
`AGENTS.md`. `godot-rules.md` is a flat always-on rules file, not a directory skill,
so it is not served by the Skills extension — copy it separately. The
[skills README](https://github.com/hybridindie/godot-mcp/blob/main/skills/README.md#always-on-rules-godot-rulesmd)
has the table.

## These skills stay honest

The skills are part of the product surface and are **pinned to the live
toolsets** by `tests/unit/test_skills_metadata.py`:

- every `godot_*()` call a skill shows must resolve to a real tool
- the getting-started quick-map must name every registered toolset
- every registered prompt must appear in a workflow skill
- every `references/*.md` guide must be linked from its `SKILL.md`
- the served skill catalog and manifests match `skills/` (digests, sizes, frontmatter)
- `godot-rules.md` names only real tools and stays short enough to be always-on
- each skill description leads with when to use it and names concrete Godot work
- the skills and their README must name the current server version

So a surface change without a skills update fails the test suite — the skills
cannot silently drift from the tools they teach.
