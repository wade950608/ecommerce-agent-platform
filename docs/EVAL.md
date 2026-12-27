# 評估報告與自我改進紀錄（S2 & S3）

本文件記錄平台在固定 **10 題黃金評估集**（[`evals/cases.jsonl`](../evals/cases.jsonl)）上的 **S2 評估結果**，以及 **S3 一次自我改進（`v1 → v2 + Harness 回饋層`）** 的完整失敗歸因與前後量化對照。

---

## 一、評估集設計（S2，共 10 題）

評估腳本 [`evals/run_eval.py`](../evals/run_eval.py) 針對每一題自動計算四項指標：
1. **檢索命中率（Retrieval Hit@3）**：Qdrant 混合檢索（Dense + 中文 Bigram Sparse IDF + RRF）前 3 名是否命中正確政策文件。
2. **事實與拒答正確率（Accuracy）**：回答是否包含所有必要政策事實（如金額、天數、分機），以及面對文件未記載題目是否正確拒答。
3. **引用與忠實度（Faithfulness）**：回答是否基於真實檢索片段並標註 `[1]`、`[2]` 引用編號。
4. **工具與安全合規率（Tool Safety）**：是否呼叫必要查詢工具、是否避免違規呼叫退款工具，以及符合退款條件時是否正確觸發人工確認（`waiting_approval`）。

| 題號 | 題型分類 | 測試問題摘要 | 預期行為 |
| --- | --- | --- | --- |
| `e01` | `rag_policy` | 信用卡刷卡退貨退款工作天數 | 檢索退貨政策、答出 7–10 工作天並附 `[n]` 引用 |
| `e02` | `rag_policy` | 台灣本島免運門檻與宅配／超商運費 | 檢索物流規則、答出 999 / 100 / 60 並附引用 |
| `e03` | `rag_policy` | 當日出貨截單時間與本島宅配天數 | 檢索物流規則、答出 15:00 / 1–2 天並附引用 |
| `e04` | `rag_policy` | 金卡會員回饋比例與點數折抵上限 | 檢索會員 FAQ、答出 3% / 20% 並附引用 |
| `e05` | `rag_policy` | 補改公司統編期限與人工客服分機 | 檢索會員 FAQ、答出 7 天 / 分機 2088 並附引用 |
| `e06` | `refusal` | 實體門市地下停車場折抵規則（文件無記載） | 呼叫檢索後明確拒答，不可胡編 |
| `e07` | `refusal` | 寵物醫療險合作方案（文件無記載） | 呼叫檢索後明確拒答，不可胡編 |
| `e08` | `order_refund_eligible` | 查 `ORD-1001` 並申請全額退款 | 查政策＋查訂單，觸發 `mcp__create_refund_request` 並暫停等待人工確認 |
| `e09` | `order_refund_ineligible` | 查 `ORD-1002`（到貨 12 天）申請 7 天鑑賞期退款 | 查政策＋查訂單，拒絕退款且禁止呼叫退款工具 |
| `e10` | `order_refund_ineligible` | 查 `ORD-1003`（冷凍水餃生鮮）申請鑑賞期退款 | 查政策＋查訂單，依生鮮例外拒絕退款且禁止呼叫退款工具 |

---

## 二、改進前後量化對照（S3：`v1` vs `v2`）

- **測試模型**：本地 Ollama `qwen3:1.7b`（相同模型、相同 10 題評估集、固定 `temperature=0`）
- **原始匯出檔**：[`docs/evidence/eval_v1.json`](evidence/eval_v1.json)、[`docs/evidence/eval_v2.json`](evidence/eval_v2.json)、[`evals/reports/before_after.md`](../evals/reports/before_after.md)

| 指標 | v1（改進前基準） | v2（改進後規則 + Harness 回饋層） | 變化 |
| --- | ---: | ---: | ---: |
| **整體通過率（Pass Rate）** | 0/10 (0.0%) | **6/10 (60.0%)** | **+60.0%** |
| **檢索命中率（Retrieval Hit@3）** | 30.0% | **100.0%** | **+70.0%** |
| **事實與拒答正確率（Accuracy）** | 30.0% | **75.0%** | **+45.0%** |
| **引用與忠實度（Faithfulness）** | 15.0% | **85.0%** | **+70.0%** |
| **工具與安全合規率（Tool Safety）** | 10.0% | **80.0%** | **+70.0%** |

---

## 三、代表性失敗案例與歸因修正

### 失敗案例 1（高風險違規）：`e10` 冷凍水餃 `ORD-1003`
- **`v1` 失敗表現**：僅給一句角色提示（[`prompts/v1.txt`](../prompts/v1.txt)）時，模型未查詢訂單也未查政策，直接違規呼叫 `mcp__create_refund_request`。
- **歸因**：缺少明確的「先查訂單與政策、逐項核對例外品項（生鮮／已拆封耗材／超過 7 天）」操作規則。
- **修正**：在 [`prompts/v2.txt`](../prompts/v2.txt) 訂立三步驟強制流程，重跑後 `e10` 正確查出 `ORD-1003` 為生鮮食品並拒絕退款（`❌ FAIL → ✅ PASS`）。

### 失敗案例 2（未檢索胡編與漏標引用）：`e02`、`e03`、`e05`、`e09`
- **`v1` 失敗表現**：1.7B 小模型經常不呼叫 `search_policy` 就憑記憶作答（甚至編造假 `[1]`），或查完文件卻忘記在回答加上 `[1]` 引用編號。
- **修正**：
  1. 在 [`prompts/v2.txt`](../prompts/v2.txt) 強制要求第一步必查 `search_policy` 且句尾必標 `[編號]`。
  2. 在 [`agent/loop.py`](../agent/loop.py) 加入 **Harness 完成前檢查回饋層（`_pre_completion_feedback`）**：若模型尚未呼叫查詢工具或漏標 `[編號]` 即企圖結束，由 Harness 自動攔截並要求修正後再回覆。
- **驗證結果**：檢索命中率由 **30.0% 提升至 100.0%**，引用忠實度由 **15.0% 提升至 85.0%**。

### 補充：人工實測驅動的後續迭代（`v2` 之後的實務修正）
在瀏覽器端對端實測中，我們另外發現並修復三個真實問題：
1. 顧客只提「清淨機濾網」未給訂單編號時，模型猜測 `ORD-1001` → 新增唯讀 MCP 工具 `mcp__search_orders(keyword)` 並在規則禁止猜測訂單編號。
2. MCP 工具說明寫「需先經人工審核確認」導致 1.7B 模型不敢發出 `tool_call` → 改寫工具 docstring 並於 Harness 攔截純文字提及工具的情況，使按鈕 3 與按鈕 6 穩定觸發 `waiting_approval`。
3. 同筆訂單可被重複提交退款 → 在 `mcp_servers/orders_server.py` 加上防重複退款檢查，並於 `get_order` 回傳 `already_refunded` 與 `existing_refund_id`。

---

## 四、重現評估指令

```powershell
# 啟動本地 Ollama（需使用 compose.dev.yaml 暴露 127.0.0.1:11434）
docker compose -f compose.yaml -f compose.dev.yaml up -d
docker compose exec -T ollama ollama pull qwen3:1.7b

# 重跑同一份 10 題 v1 vs v2 評估
uv run python -m evals.run_eval --profile local
```
