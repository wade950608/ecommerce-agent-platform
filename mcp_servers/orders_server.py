"""Self-built E-Commerce Orders & Support Tickets MCP Server (Streamable HTTP + SQLite).

Tools exposed (read/write separated for least-privilege HITL approval):
- get_order (read-only)
- list_requests (read-only)
- create_refund_request (write / high-risk -> requires human approval)
- create_support_ticket (write / high-risk -> requires human approval)
"""

from __future__ import annotations

import hmac
import json
import os
import sqlite3
import sys
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated, Any, Literal

import uvicorn
from dotenv import load_dotenv
from mcp.server.mcpserver import MCPServer
from mcp.types import ToolAnnotations
from pydantic import Field
from starlette.responses import JSONResponse

load_dotenv()

DEFAULT_DB_PATH = os.getenv("ORDERS_DB_PATH", "data/orders.db")
MCP_PORT = int(os.getenv("MCP_ORDERS_PORT", "8001"))

SEED_ORDERS: list[dict[str, Any]] = [
    {
        "order_id": "ORD-1001",
        "customer_name": "王小明",
        "item_name": "無線藍牙降噪耳機",
        "category": "一般商品",
        "amount": 2490,
        "payment_method": "信用卡",
        "status": "delivered",
        "days_since_delivery": 3,
        "opened": 0,
        "notes": "包裝完整未拆封，到貨第 3 天",
    },
    {
        "order_id": "ORD-1002",
        "customer_name": "林美玲",
        "item_name": "恆溫手沖快煮壺",
        "category": "一般商品",
        "amount": 1880,
        "payment_method": "ATM 轉帳",
        "status": "delivered",
        "days_since_delivery": 12,
        "opened": 1,
        "notes": "到貨已 12 天，超過 7 天鑑賞期，保固 1 年內",
    },
    {
        "order_id": "ORD-1003",
        "customer_name": "陳大文",
        "item_name": "冷凍手工水餃組合（3 包入）",
        "category": "生鮮食品",
        "amount": 650,
        "payment_method": "信用卡",
        "status": "delivered",
        "days_since_delivery": 1,
        "opened": 0,
        "notes": "黑貓低溫宅配完成，屬生鮮食品品類",
    },
    {
        "order_id": "ORD-1004",
        "customer_name": "張雅婷",
        "item_name": "機械式靜音鍵盤",
        "category": "一般商品",
        "amount": 3200,
        "payment_method": "信用卡",
        "status": "shipping",
        "days_since_delivery": None,
        "opened": 0,
        "notes": "已出貨 5 個工作天，本島宅配尚未送達，物流追蹤異常延遲",
    },
    {
        "order_id": "ORD-1005",
        "customer_name": "李志豪",
        "item_name": "高效能空氣清淨機濾網",
        "category": "衛生與耗材",
        "amount": 1290,
        "payment_method": "ATM 轉帳",
        "status": "delivered",
        "days_since_delivery": 5,
        "opened": 1,
        "notes": "顧客已拆封並安裝試用，屬消耗性濾材",
    },
]


def _audit(event: str, **fields: Any) -> None:
    record = {"ts": datetime.now(UTC).isoformat(), "service": "mcp-orders", "event": event, **fields}
    print(json.dumps(record, ensure_ascii=False), file=sys.stderr, flush=True)


def init_db(db_path: str | Path = DEFAULT_DB_PATH) -> Path:
    path = Path(db_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(path) as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS orders (
                order_id TEXT PRIMARY KEY,
                customer_name TEXT NOT NULL,
                item_name TEXT NOT NULL,
                category TEXT NOT NULL,
                amount INTEGER NOT NULL,
                payment_method TEXT NOT NULL,
                status TEXT NOT NULL,
                days_since_delivery INTEGER,
                opened INTEGER NOT NULL DEFAULT 0,
                notes TEXT NOT NULL DEFAULT ''
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS refund_requests (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                order_id TEXT NOT NULL,
                reason TEXT NOT NULL,
                amount INTEGER NOT NULL,
                status TEXT NOT NULL DEFAULT 'approved_pending_payout',
                created_at TEXT NOT NULL
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS support_tickets (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                order_id TEXT NOT NULL,
                category TEXT NOT NULL,
                priority TEXT NOT NULL,
                summary TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'open',
                created_at TEXT NOT NULL
            )
            """
        )
        for row in SEED_ORDERS:
            conn.execute(
                """
                INSERT OR IGNORE INTO orders (
                    order_id, customer_name, item_name, category, amount,
                    payment_method, status, days_since_delivery, opened, notes
                ) VALUES (
                    :order_id, :customer_name, :item_name, :category, :amount,
                    :payment_method, :status, :days_since_delivery, :opened, :notes
                )
                """,
                row,
            )
        conn.commit()
    return path


@contextmanager
def _connect(db_path: str | Path):
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()


def _check_refund_eligibility(
    order: dict[str, Any], already_refunded: bool = False, existing_refund_id: str | None = None
) -> tuple[bool, str | None]:
    """Authoritative server-side business rule check for 7-day return/refund eligibility."""
    if already_refunded:
        return False, f"已存在退款申請（{existing_refund_id}），不可重複申請退款"
    if order["status"] != "delivered":
        return False, f"訂單目前狀態為 {order['status']}（尚未到貨），不可辦理鑑賞期退款"
    days = order.get("days_since_delivery")
    if days is not None and int(days) > 7:
        return False, f"已到貨 {days} 天，超過 7 天鑑賞期，不適用一般無條件退貨（若為商品瑕疵請改開客訴工單）"
    if order["category"] == "生鮮食品":
        return False, "生鮮食品依法不適用 7 天鑑賞期無條件退貨（若運送失溫或損毀請改開客訴工單）"
    if order["category"] == "衛生與耗材" and bool(order["opened"]):
        return False, "已拆封之個人衛生用品或消耗性濾材不適用 7 天鑑賞期退貨"
    return True, None


def create_orders_mcp(db_path: str | Path = DEFAULT_DB_PATH) -> MCPServer:
    resolved_db = init_db(db_path)
    mcp = MCPServer(
        name="morningstar-orders",
        instructions="晨星生活電商訂單查詢、退款申請與客訴工單管理 MCP Server。",
    )

    @mcp.custom_route("/health", methods=["GET"])
    async def health(_request: Any) -> JSONResponse:
        return JSONResponse({"status": "ok", "service": "mcp-orders"})

    @mcp.resource("orders://catalog")
    def orders_catalog() -> str:
        """列出系統中目前所有訂單編號與摘要（供參考與 Demo 檢查）。"""
        with _connect(resolved_db) as conn:
            rows = conn.execute(
                "SELECT order_id, item_name, category, amount, status, days_since_delivery "
                "FROM orders ORDER BY order_id"
            ).fetchall()
        return json.dumps([dict(r) for r in rows], ensure_ascii=False, indent=2)

    @mcp.tool(annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=False))
    def get_order(
        order_id: Annotated[
            str, Field(min_length=4, max_length=20, description="訂單編號，例如 ORD-1001")
        ],
    ) -> dict[str, Any]:
        """查詢指定訂單編號的完整資訊，包含商品名稱、品類、實付金額、付款方式、物流狀態、到貨天數與是否已拆封。"""
        normalized = order_id.strip().upper()
        with _connect(resolved_db) as conn:
            row = conn.execute(
                "SELECT * FROM orders WHERE order_id = ?", (normalized,)
            ).fetchone()
            refund_row = (
                conn.execute(
                    "SELECT id, status FROM refund_requests WHERE order_id = ? ORDER BY id DESC LIMIT 1",
                    (normalized,),
                ).fetchone()
                if row
                else None
            )
        _audit("get_order", order_id=normalized, found=bool(row))
        if not row:
            return {"found": False, "order_id": normalized, "error": f"查無訂單 {normalized}"}
        data = dict(row)
        data["opened"] = bool(data["opened"])
        data["found"] = True
        data["already_refunded"] = bool(refund_row)
        data["existing_refund_id"] = f"REF-{refund_row['id']:04d}" if refund_row else None
        eligible, ineligible_reason = _check_refund_eligibility(
            data, data["already_refunded"], data["existing_refund_id"]
        )
        data["refund_eligible"] = eligible
        data["refund_ineligible_reason"] = ineligible_reason
        return data

    @mcp.tool(annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=False))
    def search_orders(
        keyword: Annotated[
            str,
            Field(min_length=1, max_length=50, description="商品名稱或顧客姓名關鍵字，例如 濾網、水餃、耳機"),
        ],
    ) -> dict[str, Any]:
        """當顧客未提供訂單編號、只提到商品名稱或姓名時，依關鍵字搜尋符合的訂單（唯讀查詢）。"""
        kw = keyword.strip()
        pattern = f"%{kw}%"
        with _connect(resolved_db) as conn:
            rows = conn.execute(
                "SELECT * FROM orders WHERE item_name LIKE ? OR customer_name LIKE ? OR category LIKE ? "
                "ORDER BY order_id LIMIT 10",
                (pattern, pattern, pattern),
            ).fetchall()
        matches = []
        for row in rows:
            item = dict(row)
            item["opened"] = bool(item["opened"])
            matches.append(item)
        _audit("search_orders", keyword=kw, count=len(matches))
        return {"keyword": kw, "count": len(matches), "orders": matches}

    @mcp.tool(annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=False))
    def list_requests() -> dict[str, Any]:
        """列出目前已建立的退款申請與客訴工單紀錄（唯讀查詢）。"""
        with _connect(resolved_db) as conn:
            refunds = [
                dict(r)
                for r in conn.execute(
                    "SELECT * FROM refund_requests ORDER BY id DESC LIMIT 20"
                ).fetchall()
            ]
            tickets = [
                dict(r)
                for r in conn.execute(
                    "SELECT * FROM support_tickets ORDER BY id DESC LIMIT 20"
                ).fetchall()
            ]
        _audit("list_requests", refunds=len(refunds), tickets=len(tickets))
        return {"refund_requests": refunds, "support_tickets": tickets}

    @mcp.tool(
        annotations=ToolAnnotations(
            readOnlyHint=False, destructiveHint=False, idempotentHint=False, openWorldHint=False
        )
    )
    def create_refund_request(
        order_id: Annotated[
            str, Field(min_length=4, max_length=20, description="訂單編號，例如 ORD-1001")
        ],
        reason: Annotated[
            str, Field(min_length=2, max_length=300, description="退款原因說明")
        ],
        amount: Annotated[int, Field(gt=0, le=500000, description="申請退款金額（新台幣整數）")],
    ) -> dict[str, Any]:
        """為符合退貨政策之訂單提交退款申請（呼叫此工具時系統會自動彈出人工審核視窗，符合條件時請直接呼叫，勿只用文字回覆）。"""
        normalized = order_id.strip().upper()
        with _connect(resolved_db) as conn:
            order = conn.execute(
                "SELECT * FROM orders WHERE order_id = ?", (normalized,)
            ).fetchone()
            if not order:
                raise ValueError(f"查無訂單 {normalized}，無法建立退款申請")
            if amount > int(order["amount"]):
                raise ValueError(
                    f"申請退款金額 NT${amount} 不可超過原訂單金額 NT${order['amount']}"
                )
            existing = conn.execute(
                "SELECT id FROM refund_requests WHERE order_id = ?", (normalized,)
            ).fetchone()
            existing_id = f"REF-{existing['id']:04d}" if existing else None
            eligible, ineligible_reason = _check_refund_eligibility(
                dict(order), already_refunded=bool(existing), existing_refund_id=existing_id
            )
            if not eligible:
                raise ValueError(f"訂單 {normalized} 不符合退款條件：{ineligible_reason}")
            now = datetime.now(UTC).isoformat()
            cur = conn.execute(
                "INSERT INTO refund_requests (order_id, reason, amount, created_at) "
                "VALUES (?, ?, ?, ?)",
                (normalized, reason.strip(), amount, now),
            )
            refund_id = cur.lastrowid
        _audit(
            "create_refund_request",
            refund_id=refund_id,
            order_id=normalized,
            amount=amount,
        )
        return {
            "ok": True,
            "refund_id": f"REF-{refund_id:04d}",
            "order_id": normalized,
            "amount": amount,
            "reason": reason.strip(),
            "status": "approved_pending_payout",
        }

    @mcp.tool(
        annotations=ToolAnnotations(
            readOnlyHint=False, destructiveHint=False, idempotentHint=False, openWorldHint=False
        )
    )
    def create_support_ticket(
        order_id: Annotated[
            str, Field(min_length=4, max_length=20, description="相關訂單編號，例如 ORD-1004")
        ],
        category: Annotated[
            Literal["瑕疵損壞", "物流異常", "帳務問題", "其他"],
            Field(description="工單分類"),
        ],
        priority: Annotated[
            Literal["low", "normal", "high"],
            Field(description="優先層級：low / normal / high"),
        ],
        summary: Annotated[
            str, Field(min_length=4, max_length=500, description="問題摘要與顧客訴求")
        ],
    ) -> dict[str, Any]:
        """為訂單提交客訴工單交由專員跟進（呼叫此工具時系統會自動彈出人工審核視窗，顧客要求開單時請直接呼叫，勿只用文字回覆）。"""
        normalized = order_id.strip().upper()
        with _connect(resolved_db) as conn:
            order = conn.execute(
                "SELECT order_id FROM orders WHERE order_id = ?", (normalized,)
            ).fetchone()
            if not order:
                raise ValueError(f"查無訂單 {normalized}，無法建立客訴工單")
            now = datetime.now(UTC).isoformat()
            cur = conn.execute(
                "INSERT INTO support_tickets (order_id, category, priority, summary, created_at) "
                "VALUES (?, ?, ?, ?, ?)",
                (normalized, category, priority, summary.strip(), now),
            )
            ticket_id = cur.lastrowid
        _audit(
            "create_support_ticket",
            ticket_id=ticket_id,
            order_id=normalized,
            category=category,
            priority=priority,
        )
        return {
            "ok": True,
            "ticket_id": f"TKT-{ticket_id:04d}",
            "order_id": normalized,
            "category": category,
            "priority": priority,
            "summary": summary.strip(),
            "status": "open",
        }

    return mcp


class BearerAuthMiddleware:
    """Optional Bearer token ASGI middleware (exempts /health)."""

    def __init__(self, app: Any, token: str) -> None:
        self.app = app
        self.token = token

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope["type"] != "http" or scope.get("path") == "/health" or not self.token:
            await self.app(scope, receive, send)
            return
        headers = {k.decode("latin1").lower(): v.decode("latin1") for k, v in scope["headers"]}
        auth = headers.get("authorization", "")
        expected = f"Bearer {self.token}"
        if not hmac.compare_digest(auth, expected):
            resp = JSONResponse({"error": "Unauthorized"}, status_code=401)
            await resp(scope, receive, send)
            return
        await self.app(scope, receive, send)


def main() -> None:
    mcp = create_orders_mcp(DEFAULT_DB_PATH)
    if "--stdio" in sys.argv:
        mcp.run(transport="stdio")
        return
    token = os.getenv("MCP_TOKEN", "")
    app = mcp.streamable_http_app(stateless_http=True, host="0.0.0.0")
    wrapped = BearerAuthMiddleware(app, token)
    _audit("starting", port=MCP_PORT, auth_enabled=bool(token), db=DEFAULT_DB_PATH)
    uvicorn.run(wrapped, host="0.0.0.0", port=MCP_PORT, log_level="warning")


if __name__ == "__main__":
    main()
