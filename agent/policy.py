"""Least-privilege tool permission policy (deny -> ask -> allow, default ask)."""

from __future__ import annotations

from dataclasses import dataclass, field
from fnmatch import fnmatch
from typing import Any, Literal

Decision = Literal["allow", "ask", "deny"]


@dataclass(slots=True)
class ToolPolicy:
    deny: list[str] = field(
        default_factory=lambda: [
            "delete_*:*",
            "*:*rm -rf*",
            "*:.env*",
            "*:*.git*",
            "run_shell:*",
        ]
    )
    ask: list[str] = field(
        default_factory=lambda: [
            "mcp__create_refund_request:*",
            "mcp__create_support_ticket:*",
        ]
    )
    allow: list[str] = field(
        default_factory=lambda: [
            "search_policy:*",
            "mcp__get_order:*",
            "mcp__search_orders:*",
            "mcp__list_requests:*",
        ]
    )

    @staticmethod
    def subject(tool_name: str, args: dict[str, Any]) -> str:
        target = (
            args.get("order_id")
            or args.get("query")
            or args.get("path")
            or args.get("command")
            or "*"
        )
        return f"{tool_name}:{target}"

    def decide(self, tool_name: str, args: dict[str, Any]) -> Decision:
        subj = self.subject(tool_name, args)
        if any(fnmatch(subj, pat) for pat in self.deny):
            return "deny"
        if any(fnmatch(subj, pat) for pat in self.ask):
            return "ask"
        if any(fnmatch(subj, pat) for pat in self.allow):
            return "allow"
        return "ask"


def describe_high_risk_action(tool_name: str, args: dict[str, Any]) -> str:
    if tool_name == "mcp__create_refund_request":
        return (
            f"即將為訂單 {args.get('order_id', '?')} 建立正式退款申請，"
            f"金額 NT${args.get('amount', '?')}，原因：{args.get('reason', '未提供')}"
        )
    if tool_name == "mcp__create_support_ticket":
        return (
            f"即將為訂單 {args.get('order_id', '?')} 開立客訴工單"
            f"（分類：{args.get('category', '?')}｜優先級：{args.get('priority', '?')}），"
            f"摘要：{args.get('summary', '未提供')}"
        )
    return f"即將執行受控工具 {tool_name}，參數：{args}"
