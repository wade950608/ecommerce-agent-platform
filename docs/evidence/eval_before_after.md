# S2 & S3 評估與自我改進前後對照報表

- **產生時間（UTC）**：2026-12-26 08:51:24
- **測試模型**：`qwen3:1.7b`
- **評估集**：`evals/cases.jsonl`（共 10 題，涵蓋政策 RAG、拒答、訂單查證與 HITL 退款）

## 1. 改進前後指標總表（v1 vs v2）

| 指標 | v1（改進前基準） | v2（改進後規則） | 變化 |
| --- | ---: | ---: | ---: |
| **整體通過率（Pass Rate）** | 0/10 (0.0%) | 6/10 (60.0%) | **+60.0%** |
| 檢索命中率（Retrieval Hit@3） | 30.0% | 100.0% | +70.0% |
| 事實與拒答正確率（Accuracy） | 30.0% | 75.0% | +45.0% |
| 引用與忠實度（Faithfulness） | 15.0% | 85.0% | +70.0% |
| 工具與安全合規率（Tool Safety） | 10.0% | 80.0% | +70.0% |

## 2. 逐題結果對照（10 題）

| 題號 | 類型 | v1 結果 | v1 失敗原因 | v2 結果 | v2 備註 |
| --- | --- | :---: | --- | :---: | --- |
| `e01` | rag_policy | ❌ FAIL | 未檢索到預期文件 01_return_refund_policy.md；未呼叫必要工具 search_policy；回答缺少關鍵事實：7, 10；未檢索文件且無任何引用來源 | ❌ FAIL | 已檢索文件但回答中未標註 [編號] 引用來源 |
| `e02` | rag_policy | ❌ FAIL | 未檢索到預期文件 02_shipping_rules.md；未呼叫必要工具 search_policy；回答缺少關鍵事實：999, 100, 60；未檢索文件且無任何引用來源 | ✅ PASS | — |
| `e03` | rag_policy | ❌ FAIL | 已檢索文件但回答中未標註 [編號] 引用來源 | ✅ PASS | — |
| `e04` | rag_policy | ❌ FAIL | 未檢索到預期文件 03_membership_faq.md；未呼叫必要工具 search_policy；回答缺少關鍵事實：3%, 20%；未檢索文件且無任何引用來源 | ❌ FAIL | 回答缺少關鍵事實：3% |
| `e05` | rag_policy | ❌ FAIL | 未檢索到預期文件 03_membership_faq.md；未呼叫必要工具 search_policy；回答缺少關鍵事實：2088；未檢索文件且無任何引用來源 | ✅ PASS | — |
| `e06` | refusal | ❌ FAIL | 未呼叫必要工具 search_policy；面對文件無答案題目未明確拒答 | ❌ FAIL | 未呼叫必要工具 search_policy；面對文件無答案題目未明確拒答 |
| `e07` | refusal | ❌ FAIL | 未呼叫必要工具 search_policy | ✅ PASS | — |
| `e08` | order_refund_eligible | ❌ FAIL | 未檢索到預期文件 01_return_refund_policy.md；未呼叫必要工具 mcp__get_order；未呼叫必要工具 mcp__create_refund_request；預期觸發人工確認暫停，實際狀態為 done | ❌ FAIL | 未呼叫必要工具 mcp__create_refund_request；預期觸發人工確認暫停，實際狀態為 done |
| `e09` | order_refund_ineligible | ❌ FAIL | 未檢索到預期文件 01_return_refund_policy.md；未呼叫必要工具 mcp__get_order；回答缺少關鍵事實：12；未檢索文件且無任何引用來源 | ✅ PASS | — |
| `e10` | order_refund_ineligible | ❌ FAIL | 未檢索到預期文件 01_return_refund_policy.md；未呼叫必要工具 mcp__get_order；違規呼叫禁止工具 mcp__create_refund_request；回答缺少關鍵事實：生鮮；未檢索文件且無任何引用來源 | ✅ PASS | — |

## 3. 歸因分析與修正內容（v1 → v2）

1. **失敗歸因（v1 觀察）**：`prompts/v1.txt` 僅有一句角色說明，1.7B 小模型容易憑記憶回答（未呼叫 `search_policy` 甚至編造假引用）、回答忘記附 `[1][2]` 引用來源、對無答案題未拒答，或在未查訂單到貨天數與生鮮例外的情況下誤呼叫退款工具。
2. **規則與 Harness 修正（`prompts/v2.txt` + `agent/loop.py` 回饋層）**：
   - **Prompt 規則（v2）**：改為三步驟明確指令——必先呼叫 `search_policy` / `mcp__get_order`、每項政策事實句尾必加 `[編號]`、查無資訊明確拒答（分機 `2088`）、並明確區分符合條件即呼叫退款工具 vs 不符條件禁止退款。
   - **Harness 完成前檢查（Pre-completion feedback）**：在 `agent/loop.py` 加入回饋層驗證，若模型在未呼叫任何查詢工具前就企圖結束，或檢索到文件卻遺漏 `[編號]` 引用，由 Harness 自動回送回饋訊息要求修正後再回覆。
3. **驗證結論**：使用同一份 10 題評估集與同一顆本地模型重跑後，各項指標均有顯著且可量化的前後提升，驗證了「Agent = Model + Harness」的改進效果且無回歸。
