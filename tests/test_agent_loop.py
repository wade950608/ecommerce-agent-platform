"""Tests for the hand-crafted Agent Loop: step limits, policy rules, HITL pause/resume, traces."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

from agent.llm import LLMResponse, ToolCallSpec
from agent.loop import AgentHarness
from agent.mcp_client import MCPOrdersClient
from agent.policy import ToolPolicy
from mcp_servers.orders_server import create_orders_mcp
from rag.store import Embedder, PolicyVectorStore


class ScriptedLLM:
    """Deterministic fake LLM for repeatable offline CI testing."""

    profile = "fake"
    model = "scripted-test-model"

    def __init__(self, responses: list[LLMResponse]) -> None:
        self._responses = list(responses)
        self.calls = 0

    def complete(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        temperature: float = 0.0,
    ) -> LLMResponse:
        self.calls += 1
        if not self._responses:
            return LLMResponse(content="完成")
        return self._responses.pop(0)


def _make_harness(tmp_path: Path, llm: ScriptedLLM, max_steps: int = 6):
    store = PolicyVectorStore(qdrant_url=":memory:", embedder=Embedder(provider="local_hash"))
    store.ingest_dir(Path("data/docs"), recreate=True)
    mcp_server = create_orders_mcp(tmp_path / "orders.db")
    mcp_client = MCPOrdersClient(in_memory_server=mcp_server)
    harness = AgentHarness(
        llm=llm,
        vector_store=store,
        mcp_client=mcp_client,
        policy=ToolPolicy(),
        logs_dir=tmp_path / "logs",
        default_max_steps=max_steps,
    )
    return harness, mcp_client


def test_policy_precedence_deny_ask_allow() -> None:
    p = ToolPolicy()
    assert p.decide("search_policy", {"query": "退貨"}) == "allow"
    assert p.decide("mcp__get_order", {"order_id": "ORD-1001"}) == "allow"
    assert p.decide("mcp__create_refund_request", {"order_id": "ORD-1001"}) == "ask"
    assert p.decide("mcp__create_support_ticket", {"order_id": "ORD-1004"}) == "ask"
    assert p.decide("delete_all_orders", {"order_id": "ORD-1001"}) == "deny"
    assert p.decide("unknown_custom_tool", {}) == "ask"


def test_hitl_pause_and_approve_executes_mcp_write(tmp_path: Path) -> None:
    llm = ScriptedLLM(
        [
            LLMResponse(
                content="",
                tool_calls=[
                    ToolCallSpec(
                        id="c1",
                        name="search_policy",
                        arguments=json.dumps({"query": "七天鑑賞期退貨"}, ensure_ascii=False),
                    ),
                    ToolCallSpec(
                        id="c2",
                        name="mcp__get_order",
                        arguments=json.dumps({"order_id": "ORD-1001"}),
                    ),
                ],
            ),
            LLMResponse(
                content="",
                tool_calls=[
                    ToolCallSpec(
                        id="c3",
                        name="mcp__create_refund_request",
                        arguments=json.dumps(
                            {"order_id": "ORD-1001", "reason": "七天鑑賞期退貨", "amount": 2490},
                            ensure_ascii=False,
                        ),
                    )
                ],
            ),
            LLMResponse(content="已為訂單 ORD-1001 建立退款申請，依政策將於 7-10 工作天刷退 [1]。"),
        ]
    )
    harness, mcp_client = _make_harness(tmp_path, llm)

    # Step 1: should execute read-only tools and PAUSE before refund write
    paused = asyncio.run(harness.run("幫我查 ORD-1001 並申請退款", prompt_version="v2"))
    assert paused.status == "waiting_approval"
    assert paused.pending_approval is not None
    assert paused.pending_approval.tool_name == "mcp__create_refund_request"
    assert len(paused.citations) >= 1

    # Before approval, database must have ZERO refunds
    before = json.loads(mcp_client.call_tool("mcp__list_requests", {}))
    assert len(before["refund_requests"]) == 0

    # Step 2: approve and resume -> writes to SQLite and finishes
    done = asyncio.run(harness.resume(paused.session_id, approved=True, reviewer_note="OK"))
    assert done.status == "done"
    assert "[1]" in done.final_answer
    after = json.loads(mcp_client.call_tool("mcp__list_requests", {}))
    assert len(after["refund_requests"]) == 1
    assert after["refund_requests"][0]["order_id"] == "ORD-1001"
    assert (tmp_path / "logs" / "trace.jsonl").exists()


def test_hitl_rejection_blocks_write_and_logs_trace(tmp_path: Path) -> None:
    llm = ScriptedLLM(
        [
            LLMResponse(
                content="",
                tool_calls=[
                    ToolCallSpec(
                        id="c1",
                        name="mcp__create_refund_request",
                        arguments=json.dumps(
                            {"order_id": "ORD-1001", "reason": "測試拒絕", "amount": 2490},
                            ensure_ascii=False,
                        ),
                    )
                ],
            ),
            LLMResponse(content="很抱歉，該筆退款申請未獲人工審核核准。"),
        ]
    )
    harness, mcp_client = _make_harness(tmp_path, llm)
    paused = asyncio.run(harness.run("直接退款 ORD-1001"))
    assert paused.status == "waiting_approval"

    done = asyncio.run(harness.resume(paused.session_id, approved=False, reviewer_note="金額待覆核"))
    assert done.status == "done"
    listed = json.loads(mcp_client.call_tool("mcp__list_requests", {}))
    assert len(listed["refund_requests"]) == 0

    trace_text = (tmp_path / "logs" / "trace.jsonl").read_text(encoding="utf-8")
    assert "human_rejected" in trace_text


def test_max_steps_guard_stops_infinite_loop(tmp_path: Path) -> None:
    infinite_calls = [
        LLMResponse(
            content="",
            tool_calls=[
                ToolCallSpec(
                    id=f"c{i}",
                    name="mcp__get_order",
                    arguments=json.dumps({"order_id": "ORD-1001"}),
                )
            ],
        )
        for i in range(10)
    ]
    llm = ScriptedLLM(infinite_calls)
    harness, _ = _make_harness(tmp_path, llm, max_steps=3)

    session = asyncio.run(harness.run("一直查訂單"))
    assert session.status == "max_steps_reached"
    assert session.steps == 3
    assert "步數上限" in session.final_answer


def test_state_persistence_resumes_across_harness_restart(tmp_path: Path) -> None:
    """Verify interrupted/paused session reloads from disk and resumes in a brand-new Harness."""
    store = PolicyVectorStore(qdrant_url=":memory:", embedder=Embedder(provider="local_hash"))
    store.ingest_dir(Path("data/docs"), recreate=True)
    db_file = tmp_path / "orders.db"
    mcp_server = create_orders_mcp(db_file)
    mcp_client = MCPOrdersClient(in_memory_server=mcp_server)

    llm_before = ScriptedLLM(
        [
            LLMResponse(
                content="",
                tool_calls=[
                    ToolCallSpec(
                        id="p1",
                        name="mcp__create_support_ticket",
                        arguments=json.dumps(
                            {
                                "order_id": "ORD-1004",
                                "category": "物流異常",
                                "priority": "high",
                                "summary": "出貨逾 4 天未送達",
                            },
                            ensure_ascii=False,
                        ),
                    )
                ],
            )
        ]
    )
    harness_v1 = AgentHarness(
        llm=llm_before,
        vector_store=store,
        mcp_client=mcp_client,
        logs_dir=tmp_path / "logs",
    )
    paused = asyncio.run(harness_v1.run("ORD-1004 物流延遲請開高優先工單"))
    assert paused.status == "waiting_approval"
    session_file = tmp_path / "logs" / "sessions" / f"{paused.session_id}.json"
    assert session_file.exists()

    # Simulate container/process restart with a brand-new AgentHarness (empty in-memory cache)
    llm_after = ScriptedLLM([LLMResponse(content="已為 ORD-1004 建立高優先物流異常工單 [1]。")])
    harness_restarted = AgentHarness(
        llm=llm_after,
        vector_store=store,
        mcp_client=mcp_client,
        logs_dir=tmp_path / "logs",
    )
    resumed = asyncio.run(
        harness_restarted.resume(paused.session_id, approved=True, reviewer_note="重啟後核准")
    )
    assert resumed.status == "done"
    listed = json.loads(mcp_client.call_tool("mcp__list_requests", {}))
    assert len(listed["support_tickets"]) == 1
    assert listed["support_tickets"][0]["order_id"] == "ORD-1004"
