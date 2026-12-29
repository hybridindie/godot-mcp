"""FastMCP server factory (issue #4).

Builds the AI-facing MCP server: wires the Godot bridge, registers tools, and
manages the bridge lifecycle via the server lifespan. The server is
transport-agnostic — ``main.py`` chooses stdio (default) or Streamable HTTP.

No I/O happens at import time; the bridge connects on startup (best-effort, so a
missing editor never blocks the server) and closes on shutdown
(see .claude/rules/async-patterns.md).
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import fastmcp
import fastmcp_tasks  # noqa: F401  — importing enables Client-side task support (issue #315)
from fastmcp import FastMCP
from fastmcp_tasks import TasksExtension

from mcp_server.approval_middleware import GuardApprover
from mcp_server.approval_mode import ApprovalPolicy, is_loosening, parse_approval_mode
from mcp_server.bridge import Bridge
from mcp_server.bridge_helpers import redact_url
from mcp_server.call_policy import CallPolicyMiddleware, CallServices
from mcp_server.capabilities import STATIC_CAPABILITY, apply_capability
from mcp_server.config import ServerConfig
from mcp_server.consent import ConsentManager
from mcp_server.diagnostics import register_diagnostics
from mcp_server.http_auth import ConstantTimeStaticTokenVerifier
from mcp_server.logging_setup import install_proactor_reset_demotion, suppress_http_client_logging
from mcp_server.prompts import register_prompts
from mcp_server.resources.context import register_resources
from mcp_server.runtime import GodotRunner, Runner
from mcp_server.safety import ApprovalGate, register_safety_tools
from mcp_server.skills import register_skills
from mcp_server.subcommand_policy import mutating_commands
from mcp_server.subscriptions import ServerSubscriptionHub, install_subscriptions
from mcp_server.tool_surface import ToolSurfaceTransform
from mcp_server.tools.analysis import register_analysis
from mcp_server.tools.animation import register_animation
from mcp_server.tools.audio import register_audio
from mcp_server.tools.batch import register_batch
from mcp_server.tools.checkpoints import register_checkpoints
from mcp_server.tools.class_info import register_class_info
from mcp_server.tools.composite import register_composite
from mcp_server.tools.consent import register_consent_tool
from mcp_server.tools.debug_workflow import register_debug_workflow
from mcp_server.tools.debugger import register_debugger
from mcp_server.tools.editor import register_editor
from mcp_server.tools.export import register_export
from mcp_server.tools.health import register_health
from mcp_server.tools.import_asset import register_import_asset
from mcp_server.tools.input_map import register_input_map
from mcp_server.tools.input_sim import register_input_sim
from mcp_server.tools.inspection import register_inspection
from mcp_server.tools.mutation import register_mutation
from mcp_server.tools.navigation import register_navigation
from mcp_server.tools.node_ops import register_node_ops
from mcp_server.tools.particles import register_particles
from mcp_server.tools.physics import register_physics
from mcp_server.tools.profiling import register_profiling
from mcp_server.tools.project_fs import register_project_fs
from mcp_server.tools.project_scaffold import register_project_scaffold
from mcp_server.tools.project_tools import RUN_COMMAND as PROJECT_TOOL_RUN_COMMAND
from mcp_server.tools.project_tools import register_project_tools
from mcp_server.tools.resource_files import register_resource_files
from mcp_server.tools.runtime import register_runtime
from mcp_server.tools.runtime_inspect import register_runtime_inspect
from mcp_server.tools.runtime_session import register_runtime_session
from mcp_server.tools.scene_3d import register_scene_3d
from mcp_server.tools.scene_session import register_scene_session
from mcp_server.tools.scripts import register_scripts
from mcp_server.tools.shader import register_shader
from mcp_server.tools.testing import register_testing
from mcp_server.tools.theme_ui import register_theme_ui
from mcp_server.tools.tilemap import register_tilemap
from mcp_server.tools.undo import register_undo
from mcp_server.tools.updates import register_updates
from mcp_server.tools.validation import register_validation
from mcp_server.tools.vcs import register_vcs
from mcp_server.tools.visual_shader import register_visual_shader
from mcp_server.toolset_middleware import ToolsetMiddleware
from mcp_server.toolset_protocol import SERVER_INSTRUCTIONS
from mcp_server.toolsets import ToolsetManager, register_toolset_tools
from mcp_server.transforms import godot_tool_transform
from mcp_server.updates import UpdateChecker


async def register_tool_transform(mcp: FastMCP) -> None:
    """Register the ``godot_`` naming transform on the server.

    Normally called inside the server lifespan. Tests that need the transform
    without running the lifespan can call this directly.
    """
    mcp.add_transform(await godot_tool_transform(mcp))


logger = logging.getLogger(__name__)

SERVER_NAME = "godot-mcp"


def _apply_http_host_origin_protection(config: ServerConfig) -> None:
    """Push the HTTP Host/Origin guard default into FastMCP's global settings (#636).

    ``run(transport="http")`` and ``http_app()`` both fall back to
    ``fastmcp.settings.http_host_origin_protection`` when no explicit value is
    passed, so setting it here makes the Godot Editor MCP default ("auto": protect the
    loopback-bound server) effective on every HTTP path.
    """
    fastmcp.settings.http_host_origin_protection = config.http_host_origin_protection


def create_server(
    config: ServerConfig | None = None,
    bridge: Bridge | None = None,
    runner: Runner | None = None,
    approval: ApprovalGate | None = None,
    update_checker: UpdateChecker | None = None,
) -> FastMCP:
    """Create the FastMCP server, wiring the bridge and registering tools."""
    config = config or ServerConfig()
    # #1022: enforce the remote-HTTP token+TLS rule at server construction, not
    # only in main.py, so embedders cannot serve an unsafe HTTP config.
    config.validate_http_auth()
    config.bridge.validate_auth()
    # Embedders may not call configure_logging(); still keep webhook URLs out
    # of httpx2's INFO request log.
    suppress_http_client_logging()
    # #636: default the HTTP Host/Origin guard on before any HTTP app is built.
    _apply_http_host_origin_protection(config)
    bridge = bridge or Bridge(config.bridge)
    runner = runner or GodotRunner(config)
    # Human-in-the-loop approval gate (issue #153); no-op unless a webhook is set.
    # Centralized in the call-policy pipeline (ADR 0001) so the ``approval``
    # parameter never threads through register modules.
    approval = approval or ApprovalGate.from_config(config)
    consent = ConsentManager(
        secret=config.consent_secret.encode() if config.consent_secret else None
    )
    # One derivation for the pipeline, describe_tool and diagnostics keeps the
    # single-approval flow consistent (ADR 0001/0002). The policy is mutable so
    # the dock can change the mode at runtime (#978) and every reader sees it.
    policy = ApprovalPolicy.from_config(config, approval)
    # #880: one bus serves toolset changes (#620) and resource updates.
    subscription_hub = ServerSubscriptionHub()

    async def push_approval_mode() -> None:
        """Echo the live mode to the dock (#978); best-effort like #592."""
        if not bridge.connected:
            return
        try:
            await bridge.notify(
                "cmd_approval_mode_update",
                {
                    "mode": policy.mode.value,
                    "confirm_required": policy.confirm_required,
                    "token_required": policy.requires_token,
                },
            )
        except Exception:
            logger.warning("approval-mode push to addon failed", exc_info=True)

    # Retain the fire-and-forget push task (asyncio keeps only a weak reference);
    # the done-callback releases it once delivered.
    approval_push_tasks: set[asyncio.Task[None]] = set()

    def schedule_approval_push() -> None:
        task = asyncio.create_task(push_approval_mode())
        approval_push_tasks.add(task)
        task.add_done_callback(approval_push_tasks.discard)

    def on_approval_mode_change(params: dict[str, Any]) -> None:
        """Apply a dock request. The mode is never tool-settable (ADR 0002 §6)."""
        try:
            requested = parse_approval_mode(str(params.get("mode", "")))
        except ValueError:
            logger.warning(
                "ignoring an invalid approval mode from the dock",
                extra={"mode": str(params.get("mode", ""))},
            )
            return
        focused = bool(params.get("window_focused", False))
        if is_loosening(policy.mode, requested) and not focused:
            # A stray-click guard, not a security boundary: the server cannot
            # verify focus, but it refuses an unchecked loosening anyway.
            logger.warning(
                "refusing an approval-mode loosening while the editor is unfocused",
                extra={"from_mode": policy.mode.value, "to_mode": requested.value},
            )
            return
        previous = policy.mode
        if previous is requested:
            return
        policy.mode = requested
        logger.info(
            "approval_mode_changed",
            extra={
                "from_mode": previous.value,
                "to_mode": requested.value,
                "source": str(params.get("source", "dock")),
            },
        )
        # Echo the applied value so the dock reflects the server, not the click.
        schedule_approval_push()

    bridge.on_approval_mode_change = on_approval_mode_change

    resource_tasks: set[asyncio.Task[None]] = set()

    def on_resource_changed(uris: list[str]) -> None:
        """Publish addon scene/selection changes to resource subscribers (#880)."""

        async def publish() -> None:
            for uri in uris:
                await subscription_hub.publish_resource_updated(uri)

        task = asyncio.create_task(publish())
        resource_tasks.add(task)
        task.add_done_callback(resource_tasks.discard)

    bridge.on_resource_changed = on_resource_changed

    @asynccontextmanager
    async def lifespan(_server: FastMCP) -> AsyncIterator[None]:
        # #572: demote the benign Windows proactor ConnectionResetError inside
        # the running loop (anyio.run creates the loop, so it can't be set up
        # before server.run()); every other loop error keeps its ERROR path.
        install_proactor_reset_demotion(asyncio.get_running_loop())
        # Start the bridge listener; the Godot addon connects (and reconnects) to it
        # (#276). Best-effort: if the port can't be bound (another server owns it), boot
        # anyway and report disconnected via health_check rather than failing — but log
        # it so the conflict is diagnosable.
        # #655: retry a bind failure with backoff (a port can be briefly held by a
        # just-closed listener); if it still fails, record the cause on the bridge
        # so godot_health_check surfaces it instead of a silent permanent gap.
        bridge_url = redact_url(config.bridge.url)
        for attempt in range(1, 4):
            try:
                await bridge.serve()
                bridge.bind_error = None
                logger.info("bridge listening for the editor", extra={"url": bridge_url})
                break
            except OSError as exc:
                bridge.bind_error = str(exc)
                logger.warning(
                    "bridge could not bind %s (attempt %d/3; another server may own it): %s",
                    bridge_url,
                    attempt,
                    exc,
                )
                if attempt < 3:
                    await asyncio.sleep(float(attempt))
        # #644: tell the bridge which addon commands are mutating, so a timeout on
        # one is flagged may_have_applied (the editor runs commands serially).
        try:
            bridge.set_mutating_commands(await mutating_commands(mcp) | {PROJECT_TOOL_RUN_COMMAND})
        except Exception:
            logger.warning("failed to compute mutating commands (#644)", exc_info=True)
        try:
            mcp.add_transform(await godot_tool_transform(mcp))
        except Exception:
            logger.warning("failed to register tool transform", exc_info=True)
        try:
            yield
        finally:
            await bridge.close()

    # HTTP transport auth (issue #226): a StaticTokenVerifier gates the server
    # when a token is configured. Loopback without a token is allowed (validated
    # in main.py); non-loopback requires a token or main.py refuses to start.
    auth = None
    if config.auth_token:
        auth = ConstantTimeStaticTokenVerifier(
            tokens={config.auth_token: {"client_id": "godot-mcp-client"}},
        )

    mcp = FastMCP(
        SERVER_NAME,
        lifespan=lifespan,
        instructions=SERVER_INSTRUCTIONS,
        website_url="https://github.com/hybridindie/godot-mcp",
        auth=auth,
        # The dynamic fields (toolset_count / prompts / resources) are filled in
        # from the live registry after registration; see capabilities.apply_capability.
        experimental_capabilities={"godot_mcp": dict(STATIC_CAPABILITY)},
    )
    # One call-policy pipeline (ADR 0001, #967): the only FastMCP middleware on
    # the tools/call path. It resolves the tool once, then runs the explicit
    # ordered stages in ``call_policy.STAGES`` — coerce → toolset → undeclared →
    # readiness → consent → approval → invoke → receipt — and shapes any error
    # into the structured recovery envelope (#757).
    #
    # Toolset gating is server-global (issues #227/#364): a single process-wide
    # enabled set, not per-session, because Godot Editor MCP is a single-user
    # local server and the sessionless 2026-07-28 protocol made per-session
    # isolation dead code. Every client, and the addon dock's push (#592), reads
    # the same set.
    toolset_mw = ToolsetMiddleware()
    mcp.add_middleware(
        CallPolicyMiddleware(
            CallServices(
                toolset=toolset_mw,
                bridge=bridge,
                consent=consent,
                approval=approval,
                guard=GuardApprover(approval),
                policy=policy,
                resources=subscription_hub,
            )
        )
    )
    # Background tasks (issue #315): register the in-process TasksExtension so
    # tools marked ``task=True`` can return a handle immediately instead of
    # holding the MCP request open for the whole bridge op. Three long-running
    # tools are task-enabled (run_and_capture, export_project, bake_navigation_mesh);
    # their ctx.info/ctx.report_progress calls use safe_info/safe_progress
    # (tools/_progress.py) to no-op in the detached task session.
    mcp.add_extension(TasksExtension())
    # #1006: serve the bundled skills over MCP via the Skills extension
    # (skills/list, skills/get, and skill:// resources through resources/read).
    skill_resource_template = register_skills(mcp)

    register_health(mcp, bridge, config)
    register_undo(mcp, bridge)
    register_checkpoints(mcp, bridge)
    register_vcs(mcp, bridge, config)
    register_class_info(mcp, bridge)
    register_inspection(mcp, bridge)
    register_mutation(mcp, bridge)
    register_scene_session(mcp, bridge)
    register_node_ops(mcp, bridge)
    register_resource_files(mcp, bridge)
    register_project_fs(mcp, bridge)
    register_physics(mcp, bridge)
    register_animation(mcp, bridge)
    register_scene_3d(mcp, bridge)
    register_particles(mcp, bridge)
    register_navigation(mcp, bridge)
    register_audio(mcp, bridge)
    register_tilemap(mcp, bridge)
    register_theme_ui(mcp, bridge)
    register_shader(mcp, bridge, config, runner)
    register_visual_shader(mcp, bridge)
    register_editor(mcp, bridge)
    resource_uris = register_resources(mcp, bridge)
    register_runtime(mcp, bridge, config, runner)
    register_runtime_session(mcp, bridge)
    register_runtime_inspect(mcp, bridge)
    register_import_asset(mcp, bridge)
    register_input_sim(mcp, bridge)
    register_input_map(mcp, bridge)
    register_testing(mcp, bridge, config, runner)
    register_profiling(mcp, bridge)
    register_batch(mcp, bridge)
    # run_commands resolves each sub-command to its toolset and refuses entries
    # whose toolset is disabled (#634), so it needs the same gating source.
    register_composite(mcp, bridge, toolset_mw)
    register_debugger(mcp, bridge)
    register_analysis(mcp, bridge, config)
    register_validation(mcp, bridge, config)
    register_export(mcp, bridge, config, runner)
    register_scripts(mcp, bridge, config, runner)
    register_debug_workflow(mcp, bridge, config, runner)
    register_project_scaffold(mcp, bridge)
    register_safety_tools(mcp)
    register_consent_tool(
        mcp,
        consent,
        approval,
        token_approval_configured=policy.token_approval,
    )

    # #879: derive annotations / consent / receipt on every list/get, so
    # dynamically registered project tools (#761) and the no-lifespan test
    # surface match clients. The naming ToolTransform still needs the lifespan
    # (it builds its reverse map from the async registry).
    mcp.add_transform(ToolSurfaceTransform())

    # Gate the tool surface by category (server-global via the pipeline above).
    manager = ToolsetManager(mcp, bridge=bridge, middleware=toolset_mw)
    # #620: serve subscriptions/listen on the modern protocol and fan toolset
    # toggles out to subscribers, so the advertised tools.listChanged is true and
    # capable clients (Claude Code CLI) actually refresh.
    hub = install_subscriptions(mcp, subscription_hub)
    # #761: the scanner registers project tools at call time, so it needs the hub
    # to announce the changed surface.
    register_project_tools(mcp, bridge, hub)
    register_toolset_tools(mcp, manager, hub=hub)

    # #592: on every (re)connect push the enabled set so the addon dock's
    # "Toolsets:" row reflects reality instead of a permanent "(none)".
    # #978: push the current approval mode too, so the dock badge is right.
    async def on_peer_ready() -> None:
        await manager.push_enabled()
        await push_approval_mode()

    bridge.on_peer_ready = on_peer_ready

    # Comprehensive diagnostics: toolset counts, bridge state, troubleshooting.
    # Opt-in update check (#629): off unless GODOT_MCP_CHECK_UPDATES is set (or a
    # checker is injected for tests).
    update_checker = update_checker or UpdateChecker(enabled=config.check_updates)
    register_updates(mcp, bridge, update_checker)
    register_diagnostics(mcp, bridge, config, manager, checker=update_checker, policy=policy)

    # Register workflow prompts (instruction templates for the agent).
    prompt_names = register_prompts(mcp, bridge)

    # #879: annotations, destructive `consent` and the fallback receipt are
    # derived by ToolSurfaceTransform on every list/get (installed above), so
    # dynamically registered tools and the no-lifespan surface are covered.

    # Expose every tool as godot_<toolset>_<action> (issue #312). FastMCP 4.0's
    # ToolTransform renames tools as they flow to clients and reverse-maps public
    # names to the original handler on call_tool. Registered inside the async
    # lifespan (see above) so the public list_tools() API is available.

    # Fill the capabilities snapshot from the live registry so it can never drift
    # from the real toolset / prompt / resource catalog (issue #231/#233).
    apply_capability(mcp, manager, prompt_names, [*resource_uris, skill_resource_template])

    return mcp
