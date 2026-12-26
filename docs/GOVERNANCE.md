# 晨星生活電商 AI Agent 平台 — 一頁治理說明（Governance）

本文件說明平台之**工具權限邊界**、**主要風險與控制防線**，以及**系統留存之稽核紀錄**，作為上線審查與課堂 S5 治理依據。

---

## 一、工具權限矩陣（最小權限原則）

權限引擎（`agent/policy.py`）採 **`deny → ask → allow`** 優先順序比對，未命中任何規則者**預設為 `ask`**（不自動放行）。MCP Server 層亦嚴格執行**讀寫工具分離**與 Pydantic Schema 輸入驗證。

| 工具名稱 | 來源 | 性質 | 權限判定 | 說明與限制 |
| --- | --- | --- | :---: | --- |
| `search_policy` | 本機 RAG（Qdrant） | 唯讀檢索 | `ALLOW` | 僅查詢公開電商政策，回傳最多 5 段附編號引用 |
| `mcp__get_order` | 自建 MCP (`mcp-orders`) | 唯讀查詢 | `ALLOW` | 依訂單編號查詢品類、金額、狀態與到貨天數；參數化 SQL |
| `mcp__list_requests` | 自建 MCP (`mcp-orders`) | 唯讀查詢 | `ALLOW` | 列出最近 20 筆退款申請與客訴工單供查核 |
| `mcp__create_refund_request` | 自建 MCP (`mcp-orders`) | **高風險寫入** | **`ASK` (HITL)** | 涉及金流退款，Agent Loop 自動暫停並顯示金額/原因，須人工按「核准」才執行；Server 端驗證金額不可超過原訂單實付金額 |
| `mcp__create_support_ticket` | 自建 MCP (`mcp-orders`) | **寫入動作** | **`ASK` (HITL)** | 建立正式客訴工單，須人工審核分類、優先級與摘要後方可送出 |
| `delete_*` / `run_shell` / 存取 `.env` | 任意 | 危險 / 敏感 | **`DENY`** | 規則層直接拒絕，不允許執行亦不詢問 |

---

## 二、主要風險與縱深防禦對策

| 風險類別（對照 OWASP LLM Top 10） | 具體企業風險情境 | 平台防線設計 |
| --- | --- | --- |
| **過度授權與誤寫入（LLM06）** | 顧客要求對超期（>7 天）或生鮮商品退款，模型誤信話術直接送出退款單造成財務損失 | 1. 規則層 `v2` 要求先查訂單與政策再判斷<br>2. `create_refund_request` 強制 `ASK` 人工確認（HITL）<br>3. MCP Server 層檢查訂單存在性與退款金額上限 |
| **幻覺與編造政策（LLM09）** | 顧客詢問文件沒寫的規定（如門市停車折抵），模型自行捏造規則引發消費糾紛 | 1. RAG 檢索後強制標註 `[1][2]` 引用來源與原文預覽<br>2. 納入無答案拒答題進 10 題評估集定期驗證 |
| **無上限消耗與無限迴圈（LLM10）** | 模型反覆重複呼叫工具導致 API 費用暴衝或服務卡死 | Agent Loop 強制設定 `AGENT_MAX_STEPS=6` 硬性上限，超限自動中止並回報 `max_steps_reached` |
| **機密外洩與橫向移動（LLM02 / 網路隔離）** | API 金鑰外洩至 Git、或前端被攻破後直接存取向量庫與訂單資料庫 | 1. `.env` 納入 `.gitignore` 與 `.dockerignore`，不寫進 image<br>2. `qdrant` 與 `mcp-orders` 置於 `internal: true` 隔離網路且不開對外埠<br>3. MCP 端點啟用固定時間比對（`hmac.compare_digest`）Bearer Token 驗證 |
| **自我改進規則失控（Reward Hacking）** | 改寫 prompt 導致舊題退步或繞過安全規則 | 規則修改不自動上線：一律保留 `v1`/`v2` 版本檔、重跑同一份 10 題評估集並由人工檢視前後報表後合併 |

---

## 三、系統留存哪些紀錄（可追溯與稽核）

| 紀錄位置 | 格式 | 留存內容 | 用途 |
| --- | --- | --- | --- |
| `logs/trace.jsonl`（容器 `agent_logs` volume） | JSON Lines | 時間戳、`session_id`、規則版本、模型名稱、每步呼叫工具與參數、權限判定、`human_approved` / `human_rejected` 與審核備註、延遲與引用數 | 事故追責、異常行為稽核、計算工具合規率 |
| `logs/sessions/<session_id>.json` | JSON（原子寫檔） | 完整對話訊息、目前步數、待審批動作（`pending_approval`）與引用來源 | 支援 HITL 暫停/續跑與重現單一會話現場 |
| `data/orders.db`（容器 `orders_data` volume） | SQLite | `refund_requests`（退款單號、金額、原因、建立時間）與 `support_tickets`（工單編號、分類、優先級、建立時間） | 交易寫入留底與營運對帳 |
| `mcp-orders` 容器 `stderr` | 結構化 JSON Log | 每一次 MCP 工具呼叫事件、訂單編號與寫入結果 | 獨立服務層存取稽核 |
| `evals/reports/v1.json`、`v2.json`、`before_after.md` | JSON / Markdown | 10 題評估集逐題得分、失敗原因與改進前後對照表 | 證明每一次規則改進皆有數據依據且無回歸 |
