"""Unit & integration tests for the self-built mcp-orders MCP Server."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

from agent.mcp_client import MCPOrdersClient
from mcp_servers.orders_server import BearerAuthMiddleware, create_orders_mcp


def test_mcp_server_discovers_four_tools(tmp_path: Path) -> None:
    server = create_orders_mcp(tmp_path / "orders.db")
    client = MCPOrdersClient(in_memory_server=server)
    schemas = client.list_tool_schemas()
    names = {s["function"]["name"] for s in schemas}
    assert names == {
        "mcp__get_order",
        "mcp__search_orders",
        "mcp__list_requests",
        "mcp__create_refund_request",
        "mcp__create_support_ticket",
    }


def test_mcp_get_order_and_refund_workflow(tmp_path: Path) -> None:
    server = create_orders_mcp(tmp_path / "orders.db")
    client = MCPOrdersClient(in_memory_server=server)

    order = json.loads(client.call_tool("mcp__get_order", {"order_id": "ORD-1001"}))
    assert order["found"] is True
    assert order["amount"] == 2490
    assert order["days_since_delivery"] == 3

    created = json.loads(
        client.call_tool(
            "mcp__create_refund_request",
            {"order_id": "ORD-1001", "reason": "七天鑑賞期退貨", "amount": 2490},
        )
    )
    assert created["ok"] is True
    assert created["refund_id"].startswith("REF-")

    # Creating a support ticket should also persist to SQLite
    ticket = json.loads(
        client.call_tool(
            "mcp__create_support_ticket",
            {
                "order_id": "ORD-1004",
                "category": "物流異常",
                "priority": "high",
                "summary": "超過 4 工作天未送達，申請追件",
            },
        )
    )
    assert ticket["ok"] is True
    assert ticket["ticket_id"].startswith("TKT-")

    listed = json.loads(client.call_tool("mcp__list_requests", {}))
    assert len(listed["refund_requests"]) == 1

    order_after = json.loads(client.call_tool("mcp__get_order", {"order_id": "ORD-1001"}))
    assert order_after["already_refunded"] is True
    assert order_after["existing_refund_id"] == created["refund_id"]
    assert len(listed["support_tickets"]) == 1


def test_mcp_refund_rejects_excess_amount(tmp_path: Path) -> None:
    server = create_orders_mcp(tmp_path / "orders.db")
    client = MCPOrdersClient(in_memory_server=server)
    raw = client.call_tool(
        "mcp__create_refund_request",
        {"order_id": "ORD-1001", "reason": "超額退款測試", "amount": 99999},
    )
    assert "不可超過" in raw or "error" in raw.lower()


def test_mcp_refund_rejects_duplicate_order(tmp_path: Path) -> None:
    server = create_orders_mcp(tmp_path / "orders.db")
    client = MCPOrdersClient(in_memory_server=server)
    first = json.loads(
        client.call_tool(
            "mcp__create_refund_request",
            {"order_id": "ORD-1001", "reason": "首次退款", "amount": 2490},
        )
    )
    assert first["ok"] is True

    second_raw = client.call_tool(
        "mcp__create_refund_request",
        {"order_id": "ORD-1001", "reason": "重複退款測試", "amount": 2490},
    )
    assert "不可重複申請退款" in second_raw or "error" in second_raw.lower()

    listed = json.loads(client.call_tool("mcp__list_requests", {}))
    assert len(listed["refund_requests"]) == 1

    order_after = json.loads(client.call_tool("mcp__get_order", {"order_id": "ORD-1001"}))
    assert order_after["already_refunded"] is True
    assert order_after["existing_refund_id"] == first["refund_id"]


def test_mcp_refund_enforces_policy_rules_on_server(tmp_path: Path) -> None:
    server = create_orders_mcp(tmp_path / "orders.db")
    client = MCPOrdersClient(in_memory_server=server)

    # ORD-1002: delivered 12 days ago (> 7 days)
    o2 = json.loads(client.call_tool("mcp__get_order", {"order_id": "ORD-1002"}))
    assert o2["refund_eligible"] is False
    r2 = client.call_tool(
        "mcp__create_refund_request",
        {"order_id": "ORD-1002", "reason": "超期測試", "amount": 1880},
    )
    assert "超過 7 天" in r2 or "error" in r2.lower()

    # ORD-1003: fresh food exempt
    o3 = json.loads(client.call_tool("mcp__get_order", {"order_id": "ORD-1003"}))
    assert o3["refund_eligible"] is False
    r3 = client.call_tool(
        "mcp__create_refund_request",
        {"order_id": "ORD-1003", "reason": "生鮮測試", "amount": 650},
    )
    assert "生鮮食品" in r3 or "error" in r3.lower()

    listed = json.loads(client.call_tool("mcp__list_requests", {}))
    assert len(listed["refund_requests"]) == 0


def test_bearer_auth_middleware_blocks_unauthorized_and_allows_health() -> None:
    async def dummy_app(scope, receive, send):
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"ok"})

    mw = BearerAuthMiddleware(dummy_app, token="secret-token")

    async def call(path: str, auth: str | None = None) -> int:
        headers = [(b"authorization", auth.encode())] if auth else []
        scope = {"type": "http", "path": path, "headers": headers}
        status_holder: list[int] = []

        async def receive():
            return {"type": "http.request", "body": b""}

        async def send(msg):
            if msg["type"] == "http.response.start":
                status_holder.append(msg["status"])

        await mw(scope, receive, send)
        return status_holder[0]

    assert asyncio.run(call("/health")) == 200
    assert asyncio.run(call("/mcp")) == 401
    assert asyncio.run(call("/mcp", "Bearer wrong")) == 401
    assert asyncio.run(call("/mcp", "Bearer secret-token")) == 200


@pytest.mark.parametrize("bad_id", ["ORD-9999", "NOPE-000"])
def test_mcp_get_order_not_found(tmp_path: Path, bad_id: str) -> None:
    server = create_orders_mcp(tmp_path / "orders.db")
    client = MCPOrdersClient(in_memory_server=server)
    res = json.loads(client.call_tool("mcp__get_order", {"order_id": bad_id}))
    assert res["found"] is False
