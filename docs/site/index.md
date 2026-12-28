---
layout: home

hero:
  name: 'Godot Editor MCP'
  text: 'Build your Godot game by talking to your AI'
  tagline: 'Your AI assistant drives a live Godot editor — inspecting, editing, running, and double-checking its own work, with its changes on Godot''s undo stack. No more editing files blind.'
  actions:
    - theme: brand
      text: For creators
      link: ./for-creators
    - theme: alt
      text: For developers
      link: ./for-developers
    - theme: alt
      text: GitHub
      link: https://github.com/hybridindie/godot-mcp

features:
  - title: It works in your real editor
    details: Every action happens against the editor you have open — the scene you can see. Agent edits land on Godot's own undo stack, so Ctrl+Z works exactly like it does for you.
  - title: It tells the truth
    details: Results never fake success. Every edit says whether the save will really keep it, batches report what actually ran, and a timeout is never dressed up as a crash.
  - title: A small, sharp surface
    details: Only a handful of tools are on by default; the agent pulls in more only when a task needs them. A focused surface means better choices and fewer wasted calls.
  - title: Safe by construction
    details: Destructive actions ask first, previews are free, and every safety and permission decision lives on the server — never in the editor.
  - title: Built to build on
    details: A versioned compatibility contract, a game-agnostic core, and an extension point — annotate a typed GDScript function with @mcp_tool and it becomes a first-class, safety-classed tool for your game's own vocabulary.
  - title: Expertise included
    details: Three installable skills ship with it, including godot-expert — the Godot 4.x rules most people learn by hitting the bug. Any MCP client that installs them inherits correct Godot instincts.
---

::: info
These docs are built from the development line (`main`) and describe the **208-tool 4.8
surface**. The current release (`2026.12.28.1`) ships the same surface.
**[Which version?](./which-version)** · **[What's new](./changelog)**
:::

## See it in use

A real session — no mocked results, no hand-written captions. The agent asks for a spinning
gem; the editor on the left grows the node, receives its script, and saves the scene, while the
right pane shows the actual tool calls and what they returned.

<video controls autoplay muted loop playsinline poster="/demo/godot-mcp-demo-poster.png" style="width:100%;border-radius:12px">
  <source src="/demo/godot-mcp-demo.mp4" type="video/mp4" />
  <img src="/demo/godot-mcp-demo.gif" alt="An AI agent adds a spinning gem to a live Godot scene through Godot Editor MCP" />
</video>

<sub>[How this was recorded](https://github.com/hybridindie/godot-mcp/blob/main/docs/site/public/demo/README.md) — the prompt, the rig, and what was sped up.</sub>

## See it catch a mistake

Ask your assistant to add a node inside an instanced scene:

```text
> add a marker node under Relic/Cold

{ "node_path": "Relic/Cold/Marker", "created": true,
  "persisted": false,
  "reason": "instanced_child_not_editable",
  "hint": "'Relic/Cold' is inside the instanced scene 'Relic', which doesn't have
           Editable Children enabled — the change shows in the editor but won't be
           saved. Enable Editable Children on 'Relic', or target a node the scene owns." }
```

A file-blind agent would just say *"done."* Godot Editor MCP tells you **what will actually be saved** — and exactly how to fix it. That honesty is the whole point.

## Start in about two minutes

**Making a game?** Don't do these steps yourself. Paste the
[one-paste setup prompt](./getting-started-with-an-agent#step-2--ask-your-assistant-to-set-it-up)
into your AI assistant — it installs the server, the addon and the skills. You do
one manual click: enable **Godot Editor MCP - Addon** in *Project → Project
Settings → Plugins*. **[For creators](./for-creators)** walks it through.

**Building on the server?** Install it yourself:

1. **Add the addon** — install [Godot Editor MCP - Addon](https://store.godotengine.org/asset/john-d-studios/godot-editor-mcp-addon/) from the Godot Asset Store, then switch it on in *Project → Project Settings → Plugins*.
2. **Point your AI assistant at it** with one line in its MCP config (for Claude Code: `claude mcp add godot -- uvx godot-editor-mcp`).
3. **Install the [three skills](./reference-skills#install)** — they teach the assistant the gating workflow, the result verdicts, and the Godot 4.x pitfalls. That is the difference between a generic agent and one that knows this surface.
4. **Tell it what you want** — *"add a player that jumps"*, *"make the jump feel snappier"*, *"why does it crash on start?"*.

New to all this? **[For creators](./for-creators)** walks it through step by step — your
assistant does the installing. Prefer to do it yourself? **[Manual setup](./getting-started-install)**.
Which Godot version, and the matching addon? **[Which version?](./which-version)**.

## Choose your track

- **Here to make a game?** Hand the setup to your assistant, then build by describing
  what you want.
  → **[For creators](./for-creators)** — no terminal, no MCP knowledge required.
- **Here for the tool itself?** (you know MCP — and maybe want to integrate or contribute.)
  → **[For developers](./for-developers)** — architecture, contract, reference, and
  extension points.

## Where to go next

- **[Get started](./getting-started)** — install, connect, and drive your first session
- **[Guides](./guides)** — cookbook recipes, a full walkthrough, build a scene, play-test & debug, verify your work, ship
- **[Concepts](./concepts)** — how it works, and why it's built this way
- **[Reference](./reference)** — every tool, safety class, error code, and setting
- **[Comparison](./reference-compare)** — how this differs from four other Godot MCP servers, honestly
- **[Under the hood](./architecture/)** — the bridge, the envelope, gating, and safety

---

> **For AI agents.** This site ships [`llms.txt`](https://hybridindie.github.io/godot-mcp/llms.txt) (a page index) and [`llms-full.txt`](https://hybridindie.github.io/godot-mcp/llms-full.txt) (the whole site in one fetch).

> **One name, three identifiers.** **Godot Editor MCP** is the product; the repository and
> MCP server ID remain `godot-mcp` for wire compatibility, the package/CLI is
> `godot-editor-mcp`, and the in-editor plugin is **Godot Editor MCP - Addon**.
