"""Self-built Agent Loop with max-steps guard, tool policy, HITL approval, and audit traces."""

from __future__ import annotations

import json
import os
import re
import time
import uuid
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

from agent.llm import LLMBackend, ToolCallSpec
from agent.mcp_client import MCPOrdersClient
from agent.policy import ToolPolicy, describe_high_risk_action
from rag.store import PolicyVectorStore

SessionStatus = Literal["running", "waiting_approval", "done", "max_steps_reached", "error"]
_CITATION_RE = re.compile(r"\[\d+\]")
_REFUSAL_HINTS = ("沒有相關資訊", "未提及", "查無相關", "分機 2088")

SEARCH_POLICY_SCHEMA: dict[str, Any] = {
    "type": "function",
    "function": {
        "name": "search_policy",
        "description": (
            "檢索晨星生活電商官方知識庫（退換貨政策、物流運費規則、會員點數與常見問題 FAQ），"
            "回傳附有編號 [1][2][3] 的政策片段，回答時須引用對應編號。"
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "query": {
                    "type": "string",
                    "description": "要查詢的政策關鍵字或問題，例如「七天鑑賞期」「生鮮食品退貨」「免運門檻」",
                },
                "top_k": {
                    "type": "integer",
                    "description": "回傳片段數量（1 到 5，預設 3）",
                    "default": 3,
                },
            },
            "required": ["query"],
        },
    },
}


@dataclass(slots=True)
class StepRecord:
    step: int
    tool: str
    arguments: dict[str, Any]
    decision: str
    status: str
    output_preview: str


@dataclass(slots=True)
class PendingApproval:
    tool_call_id: str
    tool_name: str
    arguments: dict[str, Any]
    risk_summary: str
    remaining_calls: list[dict[str, str]] = field(default_factory=list)


@dataclass(slots=True)
class AgentSession:
    session_id: str
    prompt_version: str
    max_steps: int
    status: SessionStatus = "running"
    steps: int = 0
    messages: list[dict[str, Any]] = field(default_factory=list)
    citations: list[dict[str, Any]] = field(default_factory=list)
    trace: list[StepRecord] = field(default_factory=list)
    pending_approval: PendingApproval | None = None
    final_answer: str = ""
    total_prompt_tokens: int = 0
    total_completion_tokens: int = 0

    def to_public_dict(self) -> dict[str, Any]:
        return {
            "session_id": self.session_id,
            "prompt_version": self.prompt_version,
            "status": self.status,
            "steps": self.steps,
            "max_steps": self.max_steps,
            "answer": self.final_answer,
            "citations": self.citations,
            "trace": [asdict(t) for t in self.trace],
            "pending_approval": (
                {
                    "tool_call_id": self.pending_approval.tool_call_id,
                    "tool_name": self.pending_approval.tool_name,
                    "arguments": self.pending_approval.arguments,
                    "risk_summary": self.pending_approval.risk_summary,
                }
                if self.pending_approval
                else None
            ),
            "usage": {
                "prompt_tokens": self.total_prompt_tokens,
                "completion_tokens": self.total_completion_tokens,
            },
        }


def load_system_prompt(prompt_version: str, prompts_dir: Path = Path("prompts")) -> str:
    path = prompts_dir / f"{prompt_version}.txt"
    if not path.exists():
        raise FileNotFoundError(f"Prompt file not found: {path}")
    return path.read_text(encoding="utf-8").strip()


class AgentHarness:
    """Transparent, hand-crafted Agent Loop implementing S1, S2, S3, and S5."""

    def __init__(
        self,
        llm: LLMBackend,
        vector_store: PolicyVectorStore,
        mcp_client: MCPOrdersClient,
        policy: ToolPolicy | None = None,
        prompts_dir: Path = Path("prompts"),
        logs_dir: Path = Path("logs"),
        default_max_steps: int | None = None,
    ) -> None:
        self.llm = llm
        self.vector_store = vector_store
        self.mcp_client = mcp_client
        self.policy = policy or ToolPolicy()
        self.prompts_dir = prompts_dir
        self.logs_dir = logs_dir
        self.sessions_dir = logs_dir / "sessions"
        self.trace_file = logs_dir / "trace.jsonl"
        self.default_max_steps = default_max_steps or int(os.getenv("AGENT_MAX_STEPS", "6"))
        self._sessions: dict[str, AgentSession] = {}

    def _log_audit(self, event: str, session: AgentSession, **extra: Any) -> None:
        self.logs_dir.mkdir(parents=True, exist_ok=True)
        record = {
            "ts": datetime.now(UTC).isoformat(),
            "event": event,
            "session_id": session.session_id,
            "prompt_version": session.prompt_version,
            "model": self.llm.model,
            "step": session.steps,
            "status": session.status,
            **extra,
        }
        with self.trace_file.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(record, ensure_ascii=False) + "\n")

    def _save_session(self, session: AgentSession) -> None:
        self._sessions[session.session_id] = session
        self.sessions_dir.mkdir(parents=True, exist_ok=True)
        target = self.sessions_dir / f"{session.session_id}.json"
        tmp = self.sessions_dir / f"{session.session_id}.tmp"
        payload = {
            "session_id": session.session_id,
            "prompt_version": session.prompt_version,
            "max_steps": session.max_steps,
            "status": session.status,
            "steps": session.steps,
            "messages": session.messages,
            "citations": session.citations,
            "trace": [asdict(t) for t in session.trace],
            "pending_approval": asdict(session.pending_approval)
            if session.pending_approval
            else None,
            "final_answer": session.final_answer,
            "total_prompt_tokens": session.total_prompt_tokens,
            "total_completion_tokens": session.total_completion_tokens,
        }
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(target)

    def get_session(self, session_id: str) -> AgentSession:
        if session_id in self._sessions:
            return self._sessions[session_id]
        path = self.sessions_dir / f"{session_id}.json"
        if not path.exists():
            raise KeyError(f"Session not found: {session_id}")
        raw = json.loads(path.read_text(encoding="utf-8"))
        pending = (
            PendingApproval(**raw["pending_approval"]) if raw.get("pending_approval") else None
        )
        session = AgentSession(
            session_id=raw["session_id"],
            prompt_version=raw["prompt_version"],
            max_steps=raw["max_steps"],
            status=raw["status"],
            steps=raw["steps"],
            messages=raw["messages"],
            citations=raw["citations"],
            trace=[StepRecord(**item) for item in raw["trace"]],
            pending_approval=pending,
            final_answer=raw.get("final_answer", ""),
            total_prompt_tokens=raw.get("total_prompt_tokens", 0),
            total_completion_tokens=raw.get("total_completion_tokens", 0),
        )
        self._sessions[session_id] = session
        return session

    async def _all_tool_schemas(self) -> list[dict[str, Any]]:
        mcp_tools = await self.mcp_client.alist_tool_schemas()
        return [SEARCH_POLICY_SCHEMA, *mcp_tools]

    async def _execute_tool(
        self, session: AgentSession, tool_name: str, args: dict[str, Any]
    ) -> str:
        if tool_name == "search_policy":
            query = str(args.get("query", "")).strip()
            top_k = max(1, min(5, int(args.get("top_k", 3) or 3)))
            hits = self.vector_store.search(query=query, top_k=top_k)
            # Re-index citations across the session so [1], [2], ... stay unique and consistent.
            formatted_blocks: list[str] = []
            for hit in hits:
                existing = next(
                    (
                        c
                        for c in session.citations
                        if c["source"] == hit.source and c["text"] == hit.text
                    ),
                    None,
                )
                if existing:
                    cid = existing["citation_id"]
                else:
                    cid = len(session.citations) + 1
                    item = hit.to_dict()
                    item["citation_id"] = cid
                    session.citations.append(item)
                formatted_blocks.append(
                    f"[{cid}] 來源：{hit.source}（{hit.section}，相似度 {hit.score:.2f}）\n{hit.text}"
                )
            if not formatted_blocks:
                return "查無相關政策文件。"
            return "\n\n".join(formatted_blocks)

        if tool_name.startswith(self.mcp_client.prefix):
            return await self.mcp_client.acall_tool(tool_name, args)

        return json.dumps({"error": f"未知工具：{tool_name}"}, ensure_ascii=False)

    async def _process_tool_calls(
        self,
        session: AgentSession,
        calls: list[ToolCallSpec],
        auto_approve: bool = False,
    ) -> bool:
        """Process a batch of tool calls; returns True if paused waiting for human approval."""
        for idx, tc in enumerate(calls):
            try:
                parsed_args = json.loads(tc.arguments) if tc.arguments else {}
                if not isinstance(parsed_args, dict):
                    parsed_args = {}
            except json.JSONDecodeError:
                parsed_args = {}

            decision = self.policy.decide(tc.name, parsed_args)

            if decision == "deny":
                output = json.dumps(
                    {"error": f"權限規則拒絕執行工具 {tc.name}"}, ensure_ascii=False
                )
                session.messages.append(
                    {"role": "tool", "tool_call_id": tc.id, "content": output}
                )
                session.trace.append(
                    StepRecord(
                        step=session.steps,
                        tool=tc.name,
                        arguments=parsed_args,
                        decision="deny",
                        status="blocked",
                        output_preview=output[:200],
                    )
                )
                self._log_audit("tool_denied", session, tool=tc.name, arguments=parsed_args)
                continue

            if decision == "ask" and not auto_approve:
                remaining = [
                    {"id": r.id, "name": r.name, "arguments": r.arguments}
                    for r in calls[idx + 1 :]
                ]
                session.status = "waiting_approval"
                session.pending_approval = PendingApproval(
                    tool_call_id=tc.id,
                    tool_name=tc.name,
                    arguments=parsed_args,
                    risk_summary=describe_high_risk_action(tc.name, parsed_args),
                    remaining_calls=remaining,
                )
                session.trace.append(
                    StepRecord(
                        step=session.steps,
                        tool=tc.name,
                        arguments=parsed_args,
                        decision="ask",
                        status="waiting_approval",
                        output_preview=session.pending_approval.risk_summary,
                    )
                )
                self._log_audit(
                    "approval_requested",
                    session,
                    tool=tc.name,
                    arguments=parsed_args,
                )
                self._save_session(session)
                return True

            output = await self._execute_tool(session, tc.name, parsed_args)
            truncated = output[:2500]
            session.messages.append(
                {"role": "tool", "tool_call_id": tc.id, "content": truncated}
            )
            session.trace.append(
                StepRecord(
                    step=session.steps,
                    tool=tc.name,
                    arguments=parsed_args,
                    decision=decision,
                    status="executed",
                    output_preview=truncated[:240],
                )
            )
            self._log_audit("tool_executed", session, tool=tc.name, arguments=parsed_args)
        return False

    @staticmethod
    def _pre_completion_feedback(session: AgentSession, candidate_answer: str) -> str | None:
        """Harness feedback layer (v2+): catch missing RAG lookup, missing citations, or text-only tool mentions."""
        if session.prompt_version == "v1":
            return None
        if not session.trace:
            return (
                "系統檢查未通過：你尚未呼叫任何查詢工具（search_policy 或 mcp__get_order）。"
                "請立刻使用工具呼叫查詢官方政策（不要輸出純文字或假引用），查完再回覆。"
            )

        called_tools = {t.tool for t in session.trace}
        user_msg = next((m["content"] for m in session.messages if m.get("role") == "user"), "")
        refund_ineligible = any(
            '"already_refunded": true' in str(m.get("content", "")).lower()
            or '"refund_eligible": false' in str(m.get("content", "")).lower()
            for m in session.messages
            if m.get("role") == "tool"
        )

        # Catch small models describing a write tool in prose instead of emitting a real tool_call.
        if (
            not refund_ineligible
            and "mcp__create_refund_request" not in called_tools
            and (
                "mcp__create_refund_request" in candidate_answer
                or (
                    "退款" in user_msg
                    and any(
                        kw in candidate_answer
                        for kw in ("符合退貨條件", "符合退貨政策", "可直接申請全額退款", "可申請退款")
                    )
                    and not any(
                        neg in candidate_answer for neg in ("不符合", "不適用", "無法申請", "不可退")
                    )
                )
            )
        ):
            return (
                "系統檢查未通過：你已確認訂單符合退款條件，請勿用文字說明叫使用者呼叫工具！"
                "請立刻直接發出 tool_call 呼叫 `mcp__create_refund_request`（傳入 order_id、reason、amount），"
                "系統會自動暫停並交由人工審核。"
            )

        if (
            "mcp__create_support_ticket" not in called_tools
            and (
                "mcp__create_support_ticket" in candidate_answer
                or (
                    "工單" in user_msg
                    and any(
                        kw in candidate_answer
                        for kw in ("開立「物流異常」", "開立客訴工單", "協助您進行工單建立", "可開立")
                    )
                )
            )
        ):
            return (
                "系統檢查未通過：顧客已要求開立工單，請勿只用文字建議！"
                "請立刻直接發出 tool_call 呼叫 `mcp__create_support_ticket`"
                "（傳入 order_id、category、priority、summary），系統會自動暫停並交由人工審核。"
            )

        if session.citations and not _CITATION_RE.search(candidate_answer):
            if not any(h in candidate_answer for h in _REFUSAL_HINTS):
                return (
                    "系統檢查未通過：你已檢索到官方文件，但回答中缺少 `[1]`、`[2]` 等引用編號。"
                    "請在引用政策事實的句子後方補上對應編號再回覆。"
                )
        return None

    async def _run_loop(self, session: AgentSession, auto_approve: bool = False) -> AgentSession:
        tools = await self._all_tool_schemas()
        session.status = "running"
        feedback_nudges = 0

        while True:
            if session.steps >= session.max_steps:
                session.status = "max_steps_reached"
                session.final_answer = (
                    f"已達系統設定的步數上限（{session.max_steps} 步），為避免失控與過度消耗已自動停止。"
                    "請縮小問題範圍或改由人工客服（分機 2088）接手處理。"
                )
                self._log_audit("max_steps_reached", session)
                self._save_session(session)
                return session

            session.steps += 1
            t0 = time.perf_counter()
            resp = self.llm.complete(messages=session.messages, tools=tools, temperature=0.0)
            elapsed_ms = int((time.perf_counter() - t0) * 1000)
            session.total_prompt_tokens += resp.prompt_tokens
            session.total_completion_tokens += resp.completion_tokens

            if not resp.tool_calls:
                feedback = (
                    self._pre_completion_feedback(session, resp.content)
                    if feedback_nudges < 2 and session.steps < session.max_steps
                    else None
                )
                if feedback:
                    feedback_nudges += 1
                    session.messages.append({"role": "assistant", "content": resp.content})
                    session.messages.append({"role": "user", "content": feedback})
                    self._log_audit("harness_feedback", session, reason=feedback[:120])
                    continue
                session.messages.append({"role": "assistant", "content": resp.content})
                session.final_answer = resp.content
                session.status = "done"
                self._log_audit(
                    "completed",
                    session,
                    latency_ms=elapsed_ms,
                    citations=len(session.citations),
                )
                self._save_session(session)
                return session

            assistant_msg: dict[str, Any] = {
                "role": "assistant",
                "content": resp.content or None,
                "tool_calls": [
                    {
                        "id": tc.id,
                        "type": "function",
                        "function": {"name": tc.name, "arguments": tc.arguments},
                    }
                    for tc in resp.tool_calls
                ],
            }
            session.messages.append(assistant_msg)
            paused = await self._process_tool_calls(
                session, resp.tool_calls, auto_approve=auto_approve
            )
            if paused:
                return session

    async def run(
        self,
        user_message: str,
        prompt_version: str | None = None,
        max_steps: int | None = None,
        auto_approve: bool = False,
    ) -> AgentSession:
        version = prompt_version or os.getenv("PROMPT_VERSION", "v2")
        system_prompt = load_system_prompt(version, self.prompts_dir)
        session = AgentSession(
            session_id=f"sess-{uuid.uuid4().hex[:10]}",
            prompt_version=version,
            max_steps=max_steps or self.default_max_steps,
            messages=[
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_message},
            ],
        )
        self._log_audit("session_started", session, user_message=user_message[:200])
        return await self._run_loop(session, auto_approve=auto_approve)

    async def resume(
        self,
        session_id: str,
        approved: bool,
        reviewer_note: str = "",
        auto_approve: bool = False,
    ) -> AgentSession:
        session = self.get_session(session_id)
        if session.status != "waiting_approval" or not session.pending_approval:
            raise ValueError(f"Session {session_id} is not waiting for approval")

        pending = session.pending_approval
        session.pending_approval = None

        if approved:
            output = await self._execute_tool(session, pending.tool_name, pending.arguments)
            truncated = output[:2500]
            session.messages.append(
                {"role": "tool", "tool_call_id": pending.tool_call_id, "content": truncated}
            )
            session.trace.append(
                StepRecord(
                    step=session.steps,
                    tool=pending.tool_name,
                    arguments=pending.arguments,
                    decision="ask",
                    status="approved_and_executed",
                    output_preview=truncated[:240],
                )
            )
            self._log_audit(
                "human_approved",
                session,
                tool=pending.tool_name,
                arguments=pending.arguments,
                note=reviewer_note,
            )
        else:
            rejection = json.dumps(
                {
                    "status": "rejected_by_human",
                    "message": "人工審核已拒絕此高風險操作，未執行寫入。",
                    "note": reviewer_note,
                },
                ensure_ascii=False,
            )
            session.messages.append(
                {"role": "tool", "tool_call_id": pending.tool_call_id, "content": rejection}
            )
            session.trace.append(
                StepRecord(
                    step=session.steps,
                    tool=pending.tool_name,
                    arguments=pending.arguments,
                    decision="ask",
                    status="rejected_by_human",
                    output_preview=rejection,
                )
            )
            self._log_audit(
                "human_rejected",
                session,
                tool=pending.tool_name,
                arguments=pending.arguments,
                note=reviewer_note,
            )

        if pending.remaining_calls:
            rest = [ToolCallSpec(**c) for c in pending.remaining_calls]
            paused = await self._process_tool_calls(session, rest, auto_approve=auto_approve)
            if paused:
                return session

        return await self._run_loop(session, auto_approve=auto_approve)
