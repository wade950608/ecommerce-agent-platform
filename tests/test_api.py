"""API endpoint smoke tests using FastAPI TestClient with in-memory Qdrant & MCP."""

from __future__ import annotations

import json
from pathlib import Path

from fastapi.testclient import TestClient

from agent import api as api_mod
from agent.llm import LLMResponse, ToolCallSpec
from agent.loop import AgentHarness
from agent.mcp_client import MCPOrdersClient
from mcp_servers.orders_server import create_orders_mcp
from rag.store import Embedder, PolicyVectorStore


class _DummyLLM:
    profile = "fake"
    model = "fake-api-model"

    def __init__(self) -> None:
        self._step = 0

    def complete(self, messages, tools=None, temperature=0.0) -> LLMResponse:
        self._step += 1
        if self._step == 1:
            return LLMResponse(
                content="",
                tool_calls=[
                    ToolCallSpec(
                        id="api-c1",
                        name="mcp__create_refund_request",
                        arguments=json.dumps(
                            {"order_id": "ORD-1001", "reason": "鑑賞期退貨", "amount": 2490},
                            ensure_ascii=False,
                        ),
                    )
                ],
            )
        return LLMResponse(content="退款申請已建立完成 [1]。")


def test_fastapi_health_chat_and_hitl_decision(tmp_path: Path, monkeypatch) -> None:
    store = PolicyVectorStore(qdrant_url=":memory:", embedder=Embedder(provider="local_hash"))
    store.ingest_dir(Path("data/docs"), recreate=True)
    mcp_server = create_orders_mcp(tmp_path / "api_orders.db")
    mcp_client = MCPOrdersClient(in_memory_server=mcp_server)
    llm = _DummyLLM()
    harness = AgentHarness(
        llm=llm,
        vector_store=store,
        mcp_client=mcp_client,
        logs_dir=tmp_path / "logs",
    )

    class _FakeState:
        pass

    fake = _FakeState()
    fake.llm = llm
    fake.vector_store = store
    fake.mcp_client = mcp_client
    fake.harness = harness

    monkeypatch.setattr(api_mod, "state", fake)
    monkeypatch.setattr(api_mod, "LOGS_DIR", tmp_path / "logs")

    client = TestClient(api_mod.app)
    health = client.get("/health")
    assert health.status_code == 200
    assert health.json()["mcp_ok"] is True
    assert len(health.json()["mcp_tools"]) == 5

    r1 = client.post("/chat", json={"message": "幫我退 ORD-1001", "prompt_version": "v2"})
    assert r1.status_code == 200
    body1 = r1.json()
    assert body1["status"] == "waiting_approval"
    sid = body1["session_id"]

    r2 = client.post(f"/chat/{sid}/decision", json={"approved": True, "note": "核准"})
    assert r2.status_code == 200
    assert r2.json()["status"] == "done"

    reqs = client.get("/requests").json()
    assert len(reqs["refund_requests"]) == 1

    traces = client.get("/traces").json()
    assert len(traces["traces"]) >= 2
