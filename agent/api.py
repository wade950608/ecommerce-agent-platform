"""FastAPI application layer exposing chat, HITL approval, orders, requests, and audit traces."""

from __future__ import annotations

import json
import os
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Literal

from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field

from agent.llm import get_llm
from agent.loop import AgentHarness
from agent.mcp_client import MCPOrdersClient
from rag.store import PolicyVectorStore

load_dotenv()

DOCS_DIR = Path(os.getenv("DOCS_DIR", "data/docs"))
LOGS_DIR = Path(os.getenv("LOGS_DIR", "logs"))
EVAL_REPORT_PATH = Path("evals/reports/before_after.md")


class ChatRequest(BaseModel):
    message: str = Field(min_length=1, max_length=2000)
    prompt_version: Literal["v1", "v2"] | None = None
    max_steps: int | None = Field(default=None, ge=1, le=12)


class ApprovalRequest(BaseModel):
    approved: bool
    note: str = Field(default="", max_length=300)


class AppState:
    def __init__(self) -> None:
        self.llm = get_llm()
        self.vector_store = PolicyVectorStore()
        self.mcp_client = MCPOrdersClient()
        self.harness = AgentHarness(
            llm=self.llm,
            vector_store=self.vector_store,
            mcp_client=self.mcp_client,
            logs_dir=LOGS_DIR,
        )


state: AppState | None = None


def _get_state() -> AppState:
    global state
    if state is None:
        state = AppState()
    return state


@asynccontextmanager
async def lifespan(_app: FastAPI):
    st = _get_state()
    if DOCS_DIR.exists() and not st.vector_store.collection_ready():
        try:
            count = st.vector_store.ingest_dir(DOCS_DIR, recreate=True)
            print(f"[startup] Auto-ingested {count} policy chunks into Qdrant.", flush=True)
        except Exception as exc:
            print(f"[startup] Qdrant auto-ingest skipped/deferred: {exc}", flush=True)
    yield


app = FastAPI(title="MorningStar Mart AI Agent Platform", lifespan=lifespan)


@app.get("/health")
async def health() -> dict[str, Any]:
    st = _get_state()
    mcp_tool_names: list[str] = []
    mcp_ok = False
    try:
        schemas = await st.mcp_client.alist_tool_schemas()
        mcp_tool_names = [s["function"]["name"] for s in schemas]
        mcp_ok = True
    except Exception:
        mcp_ok = False

    return {
        "status": "ok",
        "llm_profile": st.llm.profile,
        "llm_model": st.llm.model,
        "prompt_version": os.getenv("PROMPT_VERSION", "v2"),
        "max_steps": st.harness.default_max_steps,
        "rag_ready": st.vector_store.collection_ready(),
        "mcp_ok": mcp_ok,
        "mcp_tools": mcp_tool_names,
    }


@app.post("/rag/reindex")
async def reindex_rag() -> dict[str, Any]:
    st = _get_state()
    try:
        count = st.vector_store.ingest_dir(DOCS_DIR, recreate=True)
        return {"ok": True, "chunks": count}
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"RAG reindex failed: {exc}") from exc


@app.post("/chat")
async def chat(req: ChatRequest) -> dict[str, Any]:
    st = _get_state()
    if DOCS_DIR.exists() and not st.vector_store.collection_ready():
        try:
            st.vector_store.ingest_dir(DOCS_DIR, recreate=True)
        except Exception as exc:
            raise HTTPException(status_code=503, detail=f"向量資料庫尚未就緒：{exc}") from exc
    try:
        session = await st.harness.run(
            user_message=req.message,
            prompt_version=req.prompt_version,
            max_steps=req.max_steps,
        )
        return session.to_public_dict()
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Agent 執行失敗：{exc}") from exc


@app.post("/chat/{session_id}/decision")
async def decide(session_id: str, req: ApprovalRequest) -> dict[str, Any]:
    st = _get_state()
    try:
        session = await st.harness.resume(
            session_id=session_id,
            approved=req.approved,
            reviewer_note=req.note,
        )
        return session.to_public_dict()
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"續跑失敗：{exc}") from exc


@app.get("/requests")
async def list_requests() -> dict[str, Any]:
    st = _get_state()
    try:
        raw = await st.mcp_client.acall_tool("mcp__list_requests", {})
        return json.loads(raw)
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"MCP Server 連線失敗：{exc}") from exc


@app.get("/traces")
async def recent_traces(limit: int = 20) -> dict[str, Any]:
    trace_path = LOGS_DIR / "trace.jsonl"
    if not trace_path.exists():
        return {"traces": []}
    lines = trace_path.read_text(encoding="utf-8").splitlines()
    items = [json.loads(line) for line in lines[-max(1, min(100, limit)) :] if line.strip()]
    items.reverse()
    return {"traces": items}


@app.get("/eval-report")
async def eval_report() -> dict[str, Any]:
    if not EVAL_REPORT_PATH.exists():
        return {"available": False, "markdown": ""}
    return {"available": True, "markdown": EVAL_REPORT_PATH.read_text(encoding="utf-8")}
