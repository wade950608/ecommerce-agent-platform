# AI 使用說明（AI Usage Disclosure）

本專案開發過程依課程規範使用 AI 開發工具輔助實作與除錯，以下清楚說明使用範圍、人工設計決策與實際驗證修正過程。

---

## 一、使用的 AI 工具與模型
1. **Antigravity（AI Coding Agent）**：用於討論系統架構、協助撰寫程式碼初稿、撰寫單元測試、分析 Docker / MCP 錯誤日誌與整理技術文件。
2. **Ollama 本地模型（`qwen3:1.7b`）**：作為本平台系統執行期的本地推論模型，負責實際客服問答、工具呼叫與 10 題 `v1` vs `v2` 評估實測。

---

## 二、AI 工具協助的範圍
- **專案骨架與模組初稿**：協助建置 `agent/`、`mcp_servers/`、`rag/`、`evals/`、`web/`、`Dockerfile`、`compose.yaml` 與 `.github/workflows/ci.yml`。
- **測試與評估腳本**：協助建立 10 題黃金評估集評分邏輯（`evals/run_eval.py`）與 16 項離線自動化測試（`tests/`）。
- **文件整理**：協助繪製 Mermaid 系統架構圖並整理 `README.md`、`docs/GOVERNANCE.md` 與 `docs/DEMO_SCRIPT.md`。

---

## 三、人工決策、實測發現與修正驗證
所有功能皆於本機 Docker Desktop、瀏覽器（`http://localhost:8080`）與 GitHub Actions 實際驗證，以下關鍵問題皆由**親自實測發現並要求修正**：

1. **Docker 內部 MCP 連線修復**：實測 `docker compose up` 後發現 `/api/health` 回報 `mcp_ok: false`，查明為 `mcp 2.4.1` `Client(url, auth=...)` 參數限制與欄位 snake_case 差異，修正後成功動態載入全部 MCP 工具。
2. **本機 CPU 推論逾時與冷啟動修復**：實際於網頁輸入情緒性／無答案測試句時觸發 Nginx `504` 與 Client `Request timed out`，調高逾時並加上 `think: False`、`max_tokens: 512` 與 `keep_alive: "30m"` 後順利完成。
3. **未提供訂單編號時模型亂猜 `ORD-1001`**：實測輸入「我那個清淨機濾網有問題啊，我要退貨」發現模型誤查 `ORD-1001`，因而新增唯讀 MCP 工具 `search_orders(keyword)` 並禁止猜測編號。
4. **小模型只用文字叫人呼叫工具而不觸發 HITL**：實測按鈕 3 與按鈕 6 時發現右側寫入紀錄為空，查出是工具 docstring 寫法讓小模型過於保守；修改 docstring 並於 Harness 回饋層補上攔截後，成功穩定觸發黃色人工確認卡片。
5. **重複退款防呆修復**：預演時發現同一筆 `ORD-1001` 出現兩筆退款紀錄，於 MCP Server 新增防重複檢查並讓 `get_order` 回傳 `already_refunded` 與 `existing_refund_id`，確保重複申請被直接拒絕，並補齊單元測試驗證。
6. **GitHub 交付與隱私確認**：確認 `.env` 不進版控、所有 CI 測試（`ruff check` + `pytest`）皆於本機與 GitHub Actions 全數綠燈。
