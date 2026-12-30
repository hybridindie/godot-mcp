"""WebSocket bridge to the Godot addon — the one path Python uses to talk to Godot
(issue #3; direction inverted in #276).

The MCP server is the **listener**: ``serve()`` binds the bridge port and waits for the
Godot addon (now the WebSocket *client*) to connect and reconnect to it. The editor is
the party that comes and goes, so it owns reconnection (see docs/architecture.md). A new
peer connection replaces the old one; the server keeps at most one active peer.

Every request carries an ``id`` and resolves to its own correlated response; many may be
in flight concurrently. Timeouts are driven by an injected ``sleep`` so behaviour is
deterministic under test (see .claude/rules/async-patterns.md). A failed or absent peer
yields a structured ``ResponseEnvelope`` (``BRIDGE_DISCONNECTED`` / ``TIMEOUT``), never
an exception escaping to the caller.

Tests inject a ``connector`` (a source for the fake addon peer); ``serve()``/``connect()``
then *attach* that peer instead of binding a socket, so the envelope contract can be
exercised with no editor and no sockets.
"""

from __future__ import annotations

import asyncio
import hmac
import json
import logging
import time
from collections.abc import Awaitable, Callable
from contextlib import suppress
from typing import Any

from mcp_server import __version__
from mcp_server.bridge_helpers import (
    Connection,
    Server,
    bind_target,
    default_serve,
    redact_url,
    supplied_token,
)
from mcp_server.config import BridgeConfig
from mcp_server.models.envelope import CommandEnvelope, ErrorCode, ResponseEnvelope

# Injectable transport seams (tests pass fakes; production uses the defaults).
Connector = Callable[[str], Awaitable[Connection]]
Serve = Callable[[Callable[[Connection], Awaitable[None]], str, int, int], Awaitable[Server]]
Sleep = Callable[[float], Awaitable[None]]

# Re-exported for existing importers (fakes, type aliases); the helpers module
# owns their definitions (#829).
__all__ = ["Bridge", "Connection", "Server"]

logger = logging.getLogger(__name__)

# #702: a replaced editor probes this path before reconnecting. The probe is
# refused with "busy" while another editor owns the bridge, so a replaced
# editor never displaces a healthy peer just to test it.
PROBE_PATH = "/probe"

# #762: an editor that has not sent a heartbeat (or completed a command) within
# this window is stale — fail fast instead of waiting out a request timeout.
_STALE_AFTER_SECONDS = 5.0


class Bridge:
    """A request/response WebSocket **listener** the Godot addon connects to."""

    def __init__(
        self,
        config: BridgeConfig | None = None,
        *,
        serve: Serve | None = None,
        connector: Connector | None = None,
        sleep: Sleep = asyncio.sleep,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._config = config or BridgeConfig()
        self._serve = serve or default_serve
        self._connector = connector
        self._sleep = sleep
        self._server: Server | None = None
        self._conn: Connection | None = None
        self._reader: asyncio.Task[None] | None = None
        self._pending: dict[str, asyncio.Future[ResponseEnvelope]] = {}
        # #762 readiness: the addon's heartbeat last reported status, the last
        # heartbeat time, and the in-flight command names/start times (a pending
        # mutating command is "busy"; see editor_status for the stale rule).
        self._clock = clock
        self._editor_status = "unknown"
        self._last_heartbeat: float | None = None
        self._pending_commands: dict[str, str] = {}
        self._pending_started: dict[str, float] = {}
        # #905: each pending request's own deadline (start + effective timeout),
        # so silence during a synchronous command reads busy until it expires.
        self._pending_deadline: dict[str, float] = {}
        self._counter = 0
        # Serialises peer adoption so two near-simultaneous editor connections can't
        # race to swap _conn/_reader and leave two readers resolving futures (#276 review).
        self._attach_lock = asyncio.Lock()
        # Server↔addon handshake cache (issue #530): the addon's self-description
        # from cmd_get_addon_info, fetched lazily on first use and reset whenever
        # the peer changes (a new editor = a new handshake). Dict or None.
        self._addon_info: dict[str, Any] | None = None
        # Serialises the lazy handshake so two concurrent addon_info() callers
        # can't both see an empty cache and both send the handshake (Qodo
        # review on PR #543: duplicate cmd_server_hello pushes otherwise).
        self._addon_info_lock = asyncio.Lock()
        # Peer identity (issue #537): the hello the addon sends right after
        # connecting (project_path / godot_version / addon_version). None when
        # the peer predates the hello (older addon) — identity-unknown, never
        # an error. Reset whenever the peer changes.
        self._peer_identity: dict[str, Any] | None = None
        # Bridge auth (issue #538): when a token is configured, each adopted peer
        # must authenticate before the bridge serves it. True once THIS peer
        # authenticated; reset whenever the peer changes.
        self._authed = False
        # Count of peer connection attempts (auth'd or refused) — diagnostics +
        # e2e polling: a refused peer (auth mismatch) never flips ``connected``,
        # so the e2e asserts on this instead.
        self.peer_attempts = 0
        # #563: the inbound message cap handed to the real listener (the injected
        # test ``serve`` ignores it — fakes have no transport limits to drop a frame).
        self._max_inbound_message_bytes = self._config.max_inbound_message_bytes
        # #592: called (once, awaited) right after each new peer is adopted and
        # its read loop is live, so the server can push state the addon's dock
        # needs — today the enabled toolset set. Injected by server.py; None in
        # unit tests that don't care.
        self.on_peer_ready: Callable[[], Awaitable[None]] | None = None
        # #978: the dock's approval-mode control is an addon→server control
        # message. Synchronous (it updates the policy and schedules the echo push),
        # so the read loop never blocks. Injected by server.py; None in unit tests.
        self.on_approval_mode_change: Callable[[dict[str, Any]], None] | None = None
        # #880: the addon reports a scene/selection change; the server publishes
        # resource updates to open listen streams. Synchronous (it schedules the
        # async fan-out) so the read loop never blocks. Injected by server.py.
        self.on_resource_changed: Callable[[list[str]], None] | None = None
        # #802: the addon sends a debounced control message when the project
        # filesystem changes; the server coalesces it into a project-tool rescan.
        # Synchronous on purpose (it only schedules a task) so the read loop never
        # blocks on a scan. Injected by server.py; None in unit tests.
        self.on_project_tools_changed: Callable[[], None] | None = None
        # #644: addon commands whose tool safety_class is mutating/destructive. A
        # TIMEOUT on one of these means the editor (single-threaded, drains serially)
        # may still run it AFTER the caller gave up — so the timeout envelope is
        # flagged `may_have_applied` to stop a blind retry double-applying. Set from
        # the registry at server build (empty until then / in bare unit tests).
        self._mutating_commands: frozenset[str] = frozenset()
        # #655: the last bind failure (e.g. another server owns the port), or None.
        # Surfaced in godot_health_check so a permanently-disconnected bridge is
        # diagnosable instead of a silent gap.
        self.bind_error: str | None = None

    def set_mutating_commands(self, commands: frozenset[str]) -> None:
        """Record which addon commands are mutating/destructive (issue #644)."""
        self._mutating_commands = commands

    @property
    def connected(self) -> bool:
        return self._conn is not None

    def disconnected_hint(self) -> str:
        """An actionable ``BRIDGE_DISCONNECTED`` hint (#883).

        When the listener never bound, name the bind cause and the fix instead
        of sending the agent to check an editor that cannot connect.
        """
        if self.bind_error:
            return (
                f"The bridge listener could not bind {redact_url(self.url)}: {self.bind_error}. "
                "Another godot-mcp server or process may own that port. Run one "
                "server per editor, or set GODOT_MCP_BRIDGE_URL to a free port on "
                "both the server and the editor. godot_health_check reports "
                "bridge_bind_error."
            )
        return (
            "Godot is not connected to the bridge. Open the editor with the "
            "godot_mcp addon enabled."
        )

    @property
    def url(self) -> str:
        return self._config.url

    @property
    def editor_status(self) -> str:
        """Readiness snapshot: ready/importing/modal/busy/stale/disconnected/unknown (#762).

        While heartbeats arrive, ``busy`` means a *mutating* command (one in
        ``_mutating_commands``) is in flight: the editor runs commands serially, so a
        second mutation is refused rather than queued behind it, and a pending read
        never makes the editor busy, so parallel read + mutate calls keep working
        (#874). When heartbeats stop, the editor is executing a command
        synchronously, so ``busy`` means *any* pending command (read or mutation)
        that is still within its own timeout; past that, or with nothing pending,
        it is ``stale`` (#905).
        """
        if not self.connected:
            return "disconnected"
        now = self._clock()
        if self._last_heartbeat is not None:
            # Heartbeats are the liveness signal: a slow in-flight command
            # (e.g. a 6s bake) is busy, not stale, while they keep arriving (#873).
            if now - self._last_heartbeat > _STALE_AFTER_SECONDS:
                # The addon sends heartbeats from the same main-thread frame that
                # runs commands, so silence while a command is in flight means the
                # editor is executing it: busy until its own deadline passes (#905).
                return "busy" if self._oldest_pending_within_deadline(now) else "stale"
            if self._mutation_pending():
                return "busy"
            return self._editor_status or "unknown"
        if self._pending_started:
            # No heartbeat ever seen (an older addon without them): the age of
            # the oldest pending command is the only liveness signal left.
            oldest = min(self._pending_started.values())
            if now - oldest > _STALE_AFTER_SECONDS:
                return "stale"
            return "busy" if self._mutation_pending() else "unknown"
        return "unknown"

    def _oldest_pending_within_deadline(self, now: float) -> bool:
        """True when the oldest in-flight command has not outlived its own timeout (#905)."""
        if not self._pending_started:
            return False
        oldest = min(self._pending_started, key=self._pending_started.__getitem__)
        deadline = self._pending_deadline.get(oldest)
        return deadline is not None and now <= deadline

    def _mutation_pending(self) -> bool:
        """True while any in-flight command is mutating/destructive (#874)."""
        return any(cmd in self._mutating_commands for cmd in self._pending_commands.values())

    @property
    def editor_heartbeat_age_ms(self) -> int | None:
        """Milliseconds since the last addon message, or None before the first."""
        if self._last_heartbeat is None:
            return None
        return int((self._clock() - self._last_heartbeat) * 1000)

    @property
    def peer_identity(self) -> dict[str, Any] | None:
        """The connected editor's announced identity (issue #537), or None.

        ``{project_path, godot_version, addon_version}`` once the hello landed;
        ``None`` = an older addon without the hello (identity unknown).
        """
        return self._peer_identity

    async def adopt_identity(self, identity: dict[str, Any]) -> None:
        """Record the connected peer's announced identity (issue #537).

        Called from the read loop when a ``cmd_peer_hello`` envelope arrives
        (and from tests). The replacement event itself is logged in ``_attach``
        (naming the old path); this records the new identity and logs it.
        """
        self._peer_identity = dict(identity or {})
        logger.info(
            "bridge peer identity",
            extra={"project_path": str((identity or {}).get("project_path", ""))},
        )

    async def addon_info(self) -> dict[str, Any] | None:
        """The connected addon's self-description (issue #530), or None.

        Lazily calls ``cmd_get_addon_info`` once per peer and caches the result:
        ``{ addon_version, godot_version, commands: [cmd_*] }``. Returns None when
        the addon is unreachable or predates the handshake (older addon), so
        callers degrade gracefully instead of failing.

        On the first successful handshake, pushes the server's package version
        back to the addon via ``cmd_server_hello`` (issue #521) — fire-and-forget,
        so the addon's dock can label the connection with both versions.

        Serialised by ``_addon_info_lock`` so concurrent callers see exactly one
        handshake per peer (the lock is only taken while the cache is empty —
        steady-state reads are lock-free).
        """
        if self._conn is None:
            return None
        if self._addon_info is None:
            async with self._addon_info_lock:
                # Double-check inside the lock: the first caller through may
                # have completed the handshake while we awaited the lock.
                if self._addon_info is None:
                    response = await self.send("cmd_get_addon_info", timeout=5.0)
                    if response.ok and isinstance(response.result, dict):
                        self._addon_info = response.result
                        # Best-effort push (issue #521): an old addon that lacks
                        # cmd_server_hello answers "Unknown command" — ignored
                        # here, the dock just keeps showing the Godot version.
                        await self.send("cmd_server_hello", {"version": __version__}, timeout=5.0)
        return self._addon_info

    async def serve(self) -> None:
        """Start listening for the addon to connect (it is the client now). Idempotent.

        With an injected ``connector`` (tests) the peer it yields is attached directly
        instead of binding a socket — the addon "connecting" to the listener."""
        if self._connector is not None:
            await self.connect()
            return
        if self._server is not None:
            return
        host, port = bind_target(self._config.url)
        self._server = await self._serve(
            self._handle_peer, host, port, self._max_inbound_message_bytes
        )
        logger.info("bridge listening", extra={"host": host, "port": port})

    async def connect(self) -> None:
        """Attach the peer from the injected ``connector`` (test/compat seam — simulates
        the addon connecting to the listener)."""
        if self._connector is None:
            raise RuntimeError("connect() requires an injected connector; production uses serve()")
        await self._attach(await self._connector(self._config.url))

    async def _handle_peer(self, conn: Connection) -> None:
        """Per-connection handler for the real listener: adopt the peer and stay until it
        disconnects, so ``websockets`` keeps the connection open for the read loop."""
        # #702: the replaced-editor probe path never displaces the active peer.
        # A real websockets peer exposes ``request.path``; fakes may expose
        # ``path`` directly.
        request = getattr(conn, "request", None)
        path = str(getattr(request, "path", "") or getattr(conn, "path", ""))
        if path.split("?", 1)[0].rstrip("/") == PROBE_PATH:
            await self._handle_probe(conn)
            return
        reader = await self._attach(conn)
        if reader is not None:
            await reader

    async def _handle_probe(self, conn: Connection) -> None:
        """Answer a replaced editor's bridge-availability probe (#702).

        Busy: answer ``{ok: true, busy: true}`` and close without touching the
        active peer. Free: answer ``busy: false`` and adopt the SAME connection,
        so there is no close/reconnect race that could let another editor slip
        in between the probe and the real connection.
        """
        if self._conn is not None:
            with suppress(Exception):
                await conn.send(json.dumps({"ok": True, "busy": True}))
            # The active peer can disconnect between the check and the close.
            # Give that a moment to land, then adopt this probe if the bridge
            # just became free (the addon waits for either busy:false or close).
            await asyncio.sleep(0.05)
            if self._conn is not None:
                await conn.close()
                return
            with suppress(Exception):
                await conn.send(json.dumps({"ok": True, "busy": False}))
        else:
            with suppress(Exception):
                await conn.send(json.dumps({"ok": True, "busy": False}))
        reader = await self._attach(conn)
        if reader is not None:
            await reader

    async def _attach(self, conn: Connection) -> asyncio.Task[None] | None:
        """Adopt ``conn`` as the active peer, replacing and failing out any previous one,
        and start its response reader.

        Authentication runs **first** (issue #635): an unauthenticated peer is refused
        before it can touch the active peer, so a bad/missing token can never evict the
        real editor. Only then are replacement and adoption performed as one atomic step
        under ``_attach_lock`` — two concurrent authed peers serialize, and the loser is
        cleanly replaced (never two readers owning the same futures). The replaced peer's
        reader is **fully stopped** (awaited after cancel) before the new one adopts
        ``self._conn``. Returns the new reader task, or ``None`` when the peer was refused.
        """
        # Count every attempt (auth'd or refused) — the e2e asserts on this for a
        # refused peer, which never flips ``connected`` (#538).
        self.peer_attempts += 1
        # Auth handshake (issue #538) BEFORE any disruption of the current peer.
        pre_auth: list[str | bytes] = []
        if self._config.auth_token is not None:
            ok, pre_auth = await self._auth_check(conn)
            if not ok:
                return None
        async with self._attach_lock:
            if self._conn is not None:
                old, old_reader = self._conn, self._reader
                self._conn = None
                self._reader = None
                if old_reader is not None:
                    old_reader.cancel()
                    with suppress(asyncio.CancelledError):
                        await old_reader
                self._fail_pending("BRIDGE_DISCONNECTED", "Replaced by a new editor connection.")
                self._editor_status = "unknown"
                self._last_heartbeat = None
                # #593: tell the replaced editor WHY its link went dark, before
                # closing it. Best-effort (a dead peer swallows the send) — the
                # addon consumes this ok-shaped notice and logs it, so an editor
                # that was silently replaced stops showing a green "Connected"
                # while its next command actually reaches the other editor.
                with suppress(Exception):
                    await old.send(
                        ResponseEnvelope.failure(
                            "peer_replaced",
                            ErrorCode.PEER_REPLACED,
                            "Another Godot editor connected to this server and took over the "
                            "bridge. Commands now go to that editor; reconnect this one (or "
                            "close it) if you expected it to keep serving.",
                        ).model_dump_json()
                    )
                await old.close()
                # #537: a replaced peer is never silent — the log names both
                # project paths (or "unknown" when the old peer predated the
                # hello), so the first editor's agent can see WHY it went dark.
                old_path = str((self._peer_identity or {}).get("project_path", ""))
                logger.info(
                    "bridge peer replaced",
                    extra={
                        "previous_peer": old_path or "(unknown)",
                        "new_peer": "(pending hello)",
                    },
                )
            # A new peer is a new addon: the cached handshake no longer describes it.
            self._addon_info = None
            # ...and neither does its announced identity (#537): the replacement
            # itself is logged at replacement time (above), the new identity
            # lands when its hello arrives.
            self._peer_identity = None
            # Auth state never leaks from one connection to the next (#538): a peer
            # that reached here authenticated (token mode) or the mode is token-free.
            self._authed = self._config.auth_token is not None
            # Atomic adoption: only now does this peer own the bridge.
            self._conn = conn
            # Control messages the handshake consumed ahead of the auth envelope
            # (e.g. the #537 peer hello pipelined alongside it) still belong to the
            # read loop — replay them so identity handling isn't skipped.
            for raw in pre_auth:
                self._resolve(raw if isinstance(raw, str) else raw.decode("utf-8"))
            self._reader = asyncio.create_task(self._read_loop(conn))
        logger.debug("bridge peer connected")
        self._editor_status = "unknown"
        self._last_heartbeat = None
        # #592: now that the peer is live, let the server push state the addon's
        # dock needs (the enabled toolset set). Best-effort — a failed push must
        # never fail adoption, so errors are logged, not raised.
        if self.on_peer_ready is not None:
            try:
                await self.on_peer_ready()
            except Exception:
                logger.warning("on_peer_ready push failed", exc_info=True)
        return self._reader

    async def _auth_check(self, conn: Connection) -> tuple[bool, list[str | bytes]]:
        """Require + verify the peer's auth envelope before adoption (issue #538).

        The addon sends ``{id, command: cmd_auth, params: {token}}`` as its first
        message when configured with a token. Within the handshake budget the
        check consumes up to a few messages and picks the FIRST ``cmd_auth``
        envelope — so a peer that pipelines its identity hello (or other control
        messages) alongside the auth can never have the hello consumed as the
        auth message (a false refusal; PR #558 review). Skipped control messages
        are returned for replay into the read loop. A missing/wrong token
        answers a structured refusal envelope, drops the peer, and returns
        False. Comparison is constant-time (``hmac.compare_digest``); the token
        is never logged.
        """
        expected = self._config.auth_token
        if expected is None:
            return True, []
        # A short handshake budget: the addon sends auth right after the
        # websocket opens (or never — that's the refusal case). A full request
        # timeout here would stall the listener on a silent peer.
        deadline = asyncio.get_running_loop().time() + min(2.0, self._config.request_timeout)
        skipped: list[str | bytes] = []
        while True:
            try:
                raw = await asyncio.wait_for(
                    conn.recv(), timeout=max(0.0, deadline - asyncio.get_running_loop().time())
                )
            except (TimeoutError, Exception) as exc:  # noqa: BLE001 — see hint text
                if isinstance(exc, asyncio.CancelledError):
                    raise  # never swallow shutdown cancellation
                logger.warning("bridge auth: no auth message from peer; refusing")
                with suppress(Exception):
                    await conn.close()
                return False, []
            supplied, is_auth = supplied_token(raw)
            if not is_auth:
                skipped.append(raw)  # replay after adoption (identity, etc.)
                continue
            if not hmac.compare_digest(
                supplied.encode("utf-8", "surrogatepass"),
                expected.encode("utf-8", "surrogatepass"),
            ):
                # Structured refusal at the handshake (never per-command, never
                # silent). The token itself is never logged.
                logger.warning("bridge auth: token mismatch; refusing peer")
                with suppress(Exception):
                    await conn.send(
                        ResponseEnvelope.failure(
                            "auth",
                            ErrorCode.VALIDATION_ERROR,
                            "Bridge auth failed: the GODOT_MCP_BRIDGE_TOKEN this editor sent does "
                            "not match the server's. Fix the env var on one side; reconnecting "
                            "will keep failing until they match.",
                            "bridge_token",
                        ).model_dump_json()
                    )
                with suppress(Exception):
                    await conn.close()
                return False, []
            logger.info("bridge peer authenticated")
            return True, skipped

    async def close(self) -> None:
        """Stop listening, drop the peer, and fail any in-flight requests.

        Runs on the lifespan-teardown path, so a Ctrl-C / shutdown can cancel the task
        while we await the peer's or listener's close. Suppress that ``CancelledError``
        so teardown still completes (server dropped, pending requests failed) instead of
        escaping as a traceback — the process is already on its way down."""
        if self._reader is not None:
            # #655: cancel AND await the reader so its teardown completes before we
            # proceed — a still-running read loop could otherwise touch freed state.
            reader, self._reader = self._reader, None
            reader.cancel()
            with suppress(asyncio.CancelledError):
                await reader
        if self._conn is not None:
            with suppress(asyncio.CancelledError):
                await self._conn.close()
            self._conn = None
        if self._server is not None:
            self._server.close()
            with suppress(asyncio.CancelledError):
                await self._server.wait_closed()
            self._server = None
        self._fail_pending("BRIDGE_DISCONNECTED", "Bridge closed.")
        self._addon_info = None
        self._peer_identity = None

    async def send(
        self,
        command: str,
        params: dict[str, Any] | None = None,
        timeout: float | None = None,
    ) -> ResponseEnvelope:
        """Send a command to the connected editor and await its correlated response.

        Returns a structured ``ResponseEnvelope`` for every outcome — no peer connected
        or a timed-out request included — never raising.
        """
        conn = self._conn
        if conn is None:
            return ResponseEnvelope.failure(
                "-", ErrorCode.BRIDGE_DISCONNECTED, self.disconnected_hint()
            )

        msg_id = self._next_id()
        envelope = CommandEnvelope(id=msg_id, command=command, params=params or {})
        future: asyncio.Future[ResponseEnvelope] = asyncio.get_running_loop().create_future()
        self._pending[msg_id] = future
        self._pending_commands[msg_id] = command
        self._pending_started[msg_id] = self._clock()
        effective_timeout = timeout if timeout is not None else self._config.request_timeout
        self._pending_deadline[msg_id] = self._pending_started[msg_id] + effective_timeout

        try:
            try:
                await conn.send(envelope.model_dump_json())
            except Exception:
                # The transport dropped mid-send: don't leak the waiter or raise.
                if not future.done():
                    future.cancel()
                # #635: fail the wider pending set only when THIS conn is still the
                # active peer; a stale send (replaced mid-flight) must not fail the
                # new peer's requests.
                if self._conn is conn:
                    self._conn = None
                    self._fail_pending("BRIDGE_DISCONNECTED", "Editor connection lost.")
                return ResponseEnvelope.failure(
                    msg_id, ErrorCode.BRIDGE_DISCONNECTED, "Lost connection to Godot while sending."
                )
            response = await self._await_response(msg_id, future, timeout)
        finally:
            # Every exit, including a caller cancelled while suspended in
            # conn.send or the await (CancelledError is a BaseException): a leaked
            # entry would otherwise decide editor_status (#905).
            self._forget_pending(msg_id)
        return self._flag_may_have_applied(command, response)

    def _forget_pending(self, msg_id: str) -> None:
        """Drop every trace of one request from the pending tables."""
        self._pending.pop(msg_id, None)
        self._pending_commands.pop(msg_id, None)
        self._pending_started.pop(msg_id, None)
        self._pending_deadline.pop(msg_id, None)

    def _flag_may_have_applied(self, command: str, response: ResponseEnvelope) -> ResponseEnvelope:
        """#644: a TIMEOUT on a mutating command may still apply — say so.

        The addon drains commands serially on the editor main thread, so a command
        that outlived the server timeout runs later; its late reply is dropped
        (unmatched id). Without a flag an agent would retry and double-apply. The
        timeout envelope therefore carries ``result.may_have_applied`` plus a hint
        to re-read state before retrying.
        """
        if (
            not response.ok
            and response.error == ErrorCode.TIMEOUT.value
            and command in self._mutating_commands
        ):
            response.result = {"may_have_applied": True}
            response.hint = (
                (response.hint or "")
                + " The command may still have applied — the editor runs commands "
                "serially, so re-read state before retrying."
            ).strip()
        return response

    async def notify(self, command: str, params: dict[str, Any] | None = None) -> None:
        """Send ``command`` without awaiting a response (fire-and-forget, #624).

        For best-effort server→addon pushes — the dock's toolset row (#592) — where
        a silent or slow peer must not stall the calling tool. No waiter is
        registered, so the addon's reply (if any) falls through the reader's
        unmatched-id path, exactly like the ``cmd_peer_hello`` control message
        (#537). Raises only when there is no peer or the transport drops mid-send.
        """
        conn = self._conn
        if conn is None:
            return
        envelope = CommandEnvelope(id=self._next_id(), command=command, params=params or {})
        try:
            await conn.send(envelope.model_dump_json())
        except Exception:
            # #635: only fail the active peer's pendings when THIS conn is still it.
            if self._conn is conn:
                self._conn = None
                self._fail_pending("BRIDGE_DISCONNECTED", "Editor connection lost.")
            raise

    async def ping(self) -> bool:
        """Liveness probe: ``cmd_ping`` should answer ``{pong: true}``."""
        response = await self.send("cmd_ping")
        return response.ok and bool(response.result and response.result.get("pong"))

    # --- internals -------------------------------------------------------

    async def _await_response(
        self,
        msg_id: str,
        future: asyncio.Future[ResponseEnvelope],
        timeout: float | None,
    ) -> ResponseEnvelope:
        deadline = timeout if timeout is not None else self._config.request_timeout
        timeout_task = asyncio.ensure_future(self._sleep(deadline))
        waitables: set[asyncio.Future[Any]] = {future, timeout_task}
        try:
            done, _ = await asyncio.wait(waitables, return_when=asyncio.FIRST_COMPLETED)
        finally:
            timeout_task.cancel()

        if future in done:
            return future.result()

        # Timed out: drop and cancel the waiter so it doesn't leak or warn on GC.
        self._pending.pop(msg_id, None)
        if not future.done():
            future.cancel()
        return ResponseEnvelope.failure(
            msg_id,
            ErrorCode.TIMEOUT,
            f"No response from Godot within {deadline}s; check the editor and bridge.",
        )

    async def _read_loop(self, conn: Connection) -> None:
        """Read responses and resolve their waiting futures by ``id``."""
        try:
            while True:
                raw = await conn.recv()
                self._resolve(raw if isinstance(raw, str) else raw.decode("utf-8"))
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.debug("bridge reader stopped; editor disconnected")
            # #635: only tear down the bridge when THIS conn is still the active
            # peer — a stale peer's disconnect must not fail the active peer's
            # in-flight requests.
            if self._conn is conn:
                self._conn = None
                self._fail_pending("BRIDGE_DISCONNECTED", "Editor connection lost.")

    def _resolve(self, raw: str) -> None:
        try:
            payload = json.loads(raw)
        except json.JSONDecodeError:
            logger.error("dropping unparseable bridge message")
            return
        # #762: any addon message is a liveness signal; a status heartbeat is a
        # control message (no waiting request), consumed here.
        self._last_heartbeat = self._clock()
        if isinstance(payload, dict) and payload.get("command") == "cmd_editor_status":
            params = payload.get("params")
            status = str(params.get("status", "")) if isinstance(params, dict) else ""
            if status in ("ready", "importing", "modal", "busy"):
                self._editor_status = status
            return
        # Peer identity hello (issue #537): a control message, not a response —
        # no waiter exists for it, so it must be consumed here rather than
        # falling through to the malformed-reply path.
        if isinstance(payload, dict) and payload.get("command") == "cmd_peer_hello":
            params = payload.get("params")
            if isinstance(params, dict):
                self._peer_identity = dict(params)
                logger.info(
                    "bridge peer identity",
                    extra={"project_path": str(params.get("project_path", ""))},
                )
            return
        # #802: filesystem-change notice from the addon (control message, no
        # waiter). The handler only schedules a debounced rescan.
        if isinstance(payload, dict) and payload.get("command") == "cmd_project_tools_changed":
            if self.on_project_tools_changed is not None:
                try:
                    self.on_project_tools_changed()
                except Exception:
                    logger.warning("project-tools change handler failed", exc_info=True)
            return
        # #978: the dock's approval-mode change (control message, no waiter).
        if isinstance(payload, dict) and payload.get("command") == "cmd_set_approval_mode":
            params = payload.get("params")
            if isinstance(params, dict) and self.on_approval_mode_change is not None:
                try:
                    self.on_approval_mode_change(params)
                except Exception:
                    logger.warning("approval-mode change handler failed", exc_info=True)
            return
        # #880: scene/selection resource change from the addon (control message,
        # no waiter). Only godot:// URIs are forwarded; bridge.py cannot import
        # the resource registry to membership-check them (resources.context
        # imports this module).
        if isinstance(payload, dict) and payload.get("command") == "cmd_resource_changed":
            params = payload.get("params")
            uris = params.get("uris") if isinstance(params, dict) else None
            if isinstance(uris, list) and self.on_resource_changed is not None:
                known = [uri for uri in uris if isinstance(uri, str) and uri.startswith("godot://")]
                if known:
                    try:
                        self.on_resource_changed(known)
                    except Exception:
                        logger.warning("resource-change handler failed", exc_info=True)
            return
        try:
            response = ResponseEnvelope.model_validate(payload)
        except ValueError:
            self._fail_malformed(payload)
            return
        self._pending_commands.pop(response.id, None)
        self._pending_started.pop(response.id, None)
        self._pending_deadline.pop(response.id, None)
        future = self._pending.pop(response.id, None)
        if future is not None and not future.done():
            future.set_result(response)

    def _fail_malformed(self, payload: Any) -> None:
        """Answer a reply that isn't a valid envelope but still names a waiting request.

        The addon did reply (typically a handler that hit a GDScript error), so the caller
        gets ``INTERNAL_ERROR`` now instead of waiting out the request timeout (#466).
        """
        msg_id = payload.get("id") if isinstance(payload, dict) else None
        if not isinstance(msg_id, str) or (future := self._pending.pop(msg_id, None)) is None:
            logger.error("dropping unparseable bridge message")
            return
        logger.error("malformed response envelope", extra={"id": msg_id})
        if not future.done():
            future.set_result(
                ResponseEnvelope.failure(
                    msg_id,
                    ErrorCode.INTERNAL_ERROR,
                    "Godot replied without a valid response envelope; the addon handler "
                    "most likely hit a GDScript error (see the editor Output panel).",
                )
            )

    def _fail_pending(self, error: str, hint: str) -> None:
        for msg_id, future in list(self._pending.items()):
            if not future.done():
                future.set_result(ResponseEnvelope.failure(msg_id, error, hint))
        self._pending.clear()
        self._pending_commands.clear()
        self._pending_started.clear()
        self._pending_deadline.clear()

    def _next_id(self) -> str:
        self._counter += 1
        return str(self._counter)
