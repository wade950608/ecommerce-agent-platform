# AGENTS.md — 晨星生活電商 AI 客服營運平台

## 專案結構
- `agent/` — 自建 Agent Loop、LLM 抽象層、工具權限規則、MCP Client、FastAPI 服務
- `mcp_servers/` — 自建訂單與工單 MCP Server（Streamable HTTP + SQLite）
- `rag/` — 中文文件切塊、Embedding、Qdrant 向量索引與檢索（含引用來源）
- `prompts/` — `v1.txt`（基準版）與 `v2.txt`（自我改進版）系統規則
- `evals/` — 10 題黃金評估集與前後比較報表
- `web/` — Nginx 靜態前端與反向代理
- `docs/` — 一頁治理說明（`GOVERNANCE.md`）與 10 分鐘 Demo 腳本（`DEMO_SCRIPT.md`）
- `tests/` — 離線可執行的單元測試與整合測試

## 開發環境
- Python 3.12，一律使用 `uv`，不要使用 `pip`
- 安裝相依：`uv sync --dev`
- 啟動整套系統：`docker compose up -d --build`

## 送出前必須通過
- `uv run ruff check .`
- `uv run pytest -q`

## 安全與規則
- 金鑰一律放在本機 `.env`，絕對不可提交至 Git 或寫進 Dockerfile
- `mcp__create_refund_request` 與 `mcp__create_support_ticket` 屬於高風險寫入工具，必須經過人工確認（`ask`）
- 任何政策回答必須先查詢 `search_policy` 並附上 `[編號]` 引用；查無資料必須明確拒答
