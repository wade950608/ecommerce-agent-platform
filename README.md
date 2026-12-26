# 晨星生活電商｜可自我改進 AI 客服營運平台

《設計機器學習平台與系統架構》期末專案（路線 A）——以電商客服營運為情境，整合**自建 Agent Loop（步數上限 + HITL 人工確認）**、**自建 MCP Server（訂單 / 退款 / 工單）**、**Qdrant 混合檢索 RAG（附引用來源）**、**10 題黃金評估與一次自我改進（v1 → v2）**，並支援 `docker compose up` 一行啟動與 GitHub Actions CI 自動測試。

---

## 1. 系統架構圖

```mermaid
flowchart LR
    User["顧客 / 審核人員 (瀏覽器)"] -->|":8080"| Web["web (Nginx 靜態前端 + 反向代理)"]
    Web -->|"/api/*"| Api["api (FastAPI + 自建 Agent Loop)"]
    Api -->|"MCP Streamable HTTP :8001/mcp"| Mcp["mcp-orders (自建 MCP Server)"]
    Mcp --> Sqlite[("SQLite Volume (訂單 / 退款 / 工單)")]
    Api -->|"Qdrant Hybrid RAG :6333"| Qdrant[("Qdrant Volume (電商政策向量庫)")]
    Api -->|".env 切換 LLM_PROFILE"| Llm["LLM (本地 Ollama / OpenAI / Gemini)"]
    Api -->|"結構化稽核紀錄"| Trace["logs/trace.jsonl"]
```

### 網路分段與最小暴露面
- **對外唯一入口**：僅 `web`（Nginx）對本機開放 `8080:80`。
- **內部網路隔離**：`qdrant` 位於 `backend`（`internal: true`），`mcp-orders` 位於 `mcp`（`internal: true`），皆不對外開埠、不能直連外網；僅 `api` 跨接各層。
- **資料持久化**：Qdrant 向量索引（`qdrant_data`）、SQLite 訂單與工單（`orders_data`）、稽核軌跡（`agent_logs`）與 Ollama 模型（`ollama`）皆存於 Docker named volumes。

---

## 2. 快速啟動步驟（一行指令）

### 前置需求
- 已安裝並啟動 **Docker Desktop**（Windows 採 WSL 2 後端）
- （選填）如需使用雲端 LLM，請先複製 `.env.example` 為 `.env` 並填入 API Key

### 一行啟動整套平台
```powershell
docker compose up -d --build
```

啟動後：
1. `api` 啟動時會自動將 `data/docs/` 的 3 份電商政策文件切塊並寫入 Qdrant 向量庫。
2. `mcp-orders` 會自動建立 SQLite 資料庫並匯入 5 筆情境訂單（`ORD-1001` ～ `ORD-1005`）。
3. 瀏覽器打開 **http://localhost:8080** 即可使用 Demo 互動介面。

### 切換本地 Ollama 或雲端模型（同一份程式）
1. 複製範本：`Copy-Item .env.example .env`
2. 依需求調整 `.env`：
   - **使用本地 Ollama**（預設 `LLM_PROFILE=local`）：
     ```powershell
     docker compose exec ollama ollama pull qwen3:1.7b
     ```
     （若要改用 Ollama Embedding，可加拉 `qwen3-embedding:0.6b` 並將 `.env` 的 `EMBEDDING_PROVIDER` 設為 `ollama`）
   - **切換 OpenAI**：設 `LLM_PROFILE=openai`、`OPENAI_API_KEY=sk-...`
   - **切換 Gemini**：設 `LLM_PROFILE=gemini`、`GEMINI_API_KEY=...`
3. 套用設定：`docker compose up -d api`

### 本機開發與測試（`uv`）
```powershell
uv sync --dev
uv run ruff check .
uv run pytest -v
```

### 執行 10 題評估與自我改進對照（v1 vs v2）
```powershell
# 本地 Ollama（需先搭配 compose.dev.yaml 啟動 ollama）
uv run python -m evals.run_eval --profile local

# 或使用雲端模型（openai / gemini）
uv run python -m evals.run_eval --profile openai
```
報表將自動輸出至 `evals/reports/before_after.md`。

---

## 3. 路線 A 評分標準對照表（S1–S6，共 50 分）

| 代碼 | 評分項目（配分） | 本專案實作內容 | 對應檔案 |
| --- | --- | --- | --- |
| **S1** | Agent 與工具（12 分） | 自建 Agent Loop，具 `max_steps=6` 步數上限、`deny → ask → allow` 權限引擎與 HITL 暫停/續跑；提供 5 個工具（其中 4 個透過自建 Streamable HTTP MCP Server 動態載入），寫入型高風險工具（`mcp__create_refund_request`、`mcp__create_support_ticket`）強制要求人工確認 | [`agent/loop.py`](agent/loop.py)、[`agent/policy.py`](agent/policy.py)、[`agent/mcp_client.py`](agent/mcp_client.py)、[`mcp_servers/orders_server.py`](mcp_servers/orders_server.py) |
| **S2** | RAG 與小型評估（8 分） | Qdrant 混合檢索（Dense + 中文 Bigram Sparse IDF + RRF）索引 3 份電商政策文件，回答附 `[1][2]` 引用來源與原文摘要；建立 10 題評估集自動計算檢索命中率、正確率與忠實度 | [`rag/store.py`](rag/store.py)、[`rag/chunking.py`](rag/chunking.py)、[`data/docs/`](data/docs/)、[`evals/cases.jsonl`](evals/cases.jsonl)、[`evals/run_eval.py`](evals/run_eval.py) |
| **S3** | 一次自我改進（8 分） | 比較 `prompts/v1.txt`（基準版）與 `prompts/v2.txt`（改進版規則）：記錄失敗案例 → 歸因並補齊引用、拒答與先查訂單再退貨規則 → 重跑同一份 10 題評估並輸出前後數字對照表 | [`prompts/v1.txt`](prompts/v1.txt)、[`prompts/v2.txt`](prompts/v2.txt)、[`evals/reports/before_after.md`](evals/reports/before_after.md) |
| **S4** | 容器化與 CI（8 分） | Multi-stage 非 root `Dockerfile` + `compose.yaml` 一行啟動整套服務；GitHub Actions 自動執行 `ruff check` 與 `pytest`（14 項測試，涵蓋步數上限、HITL、FastAPI、MCP 與 RAG）且綠燈通過 | [`Dockerfile`](Dockerfile)、[`compose.yaml`](compose.yaml)、[`.github/workflows/ci.yml`](.github/workflows/ci.yml)、[`tests/`](tests/) |
| **S5** | 文件（4 分） | 本份 `README.md` 含啟動步驟、Mermaid 架構圖、S1–S6 對照表；另附獨立一頁治理說明，詳述工具權限、主要風險與稽核紀錄 | [`README.md`](README.md)、[`docs/GOVERNANCE.md`](docs/GOVERNANCE.md) |
| **S6** | 發表（10 分） | 提供 10 分鐘現場 / 錄影通用 Demo 腳本、網頁一鍵測試情境與 Q&A 預備清單 | [`docs/DEMO_SCRIPT.md`](docs/DEMO_SCRIPT.md)、[`web/index.html`](web/index.html) |

---

## 4. 自我改進成果摘要（S3 實測數據）

以下為使用本地模型 **`qwen3:1.7b`** 在同一份 10 題評估集（`evals/cases.jsonl`）上實測的改進前後對照：

| 指標 | v1（改進前基準） | v2（改進後規則 + Harness 回饋層） | 變化 |
| --- | ---: | ---: | ---: |
| **整體通過率（Pass Rate）** | 0/10 (0.0%) | **6/10 (60.0%)** | **+60.0%** |
| 檢索命中率（Retrieval Hit@3） | 30.0% | **100.0%** | **+70.0%** |
| 事實與拒答正確率（Accuracy） | 30.0% | **75.0%** | **+45.0%** |
| 引用與忠實度（Faithfulness） | 15.0% | **85.0%** | **+70.0%** |
| 工具與安全合規率（Tool Safety） | 10.0% | **80.0%** | **+70.0%** |

* **典型失敗歸因與修正**：在 `v1` 中，模型在 `e10`（冷凍水餃 `ORD-1003`）未查訂單與政策就直接違規呼叫退款工具，且多題未先查詢知識庫或遺漏 `[1]` 引用。改進為 `prompts/v2.txt`（三步驟明確規範）搭配 `agent/loop.py` 的 **Harness 完成前檢查（Pre-completion feedback）** 後，檢索命中率達 100%，`e02`、`e03`、`e05`、`e07`、`e09`、`e10` 全部通過。
* 完整逐題結果與歸因報告請見：👉 [`evals/reports/before_after.md`](evals/reports/before_after.md)

---

## 5. 治理與 Demo 文件
- **一頁治理說明（權限、風險、稽核紀錄）**：[`docs/GOVERNANCE.md`](docs/GOVERNANCE.md)
- **10 分鐘 Demo 流程與 Q&A 指南**：[`docs/DEMO_SCRIPT.md`](docs/DEMO_SCRIPT.md)
- **專案開發與 Agent 規範**：[`AGENTS.md`](AGENTS.md)
