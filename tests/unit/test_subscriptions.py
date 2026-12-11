"""Unit: the server subscription hub publishes typed events (#620/#880)."""

from __future__ import annotations

from typing import Any

from mcp.shared.subscriptions import ResourceUpdated, ToolsListChanged

from mcp_server.subscriptions import ServerSubscriptionHub


class _Bus:
    def __init__(self) -> None:
        self.events: list[Any] = []

    async def publish(self, event: Any) -> None:
        self.events.append(event)


class _FailingBus:
    async def publish(self, event: Any) -> None:
        raise RuntimeError("bus down")


async def test_publishes_resource_updated() -> None:
    bus = _Bus()
    hub = ServerSubscriptionHub(bus=bus)
    await hub.publish_resource_updated("godot://scene/tree")
    assert bus.events == [ResourceUpdated(uri="godot://scene/tree")]


async def test_publishes_tools_list_changed() -> None:
    bus = _Bus()
    hub = ServerSubscriptionHub(bus=bus)
    await hub.publish_tools_changed()
    assert bus.events == [ToolsListChanged()]


async def test_a_failing_bus_never_fails_the_caller() -> None:
    hub = ServerSubscriptionHub(bus=_FailingBus())
    await hub.publish_resource_updated("godot://scene/tree")  # must not raise
