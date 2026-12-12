# Proposal: parse-unlabeled-candidates

## Why

PR #4 本機實測（2026-12-12）：Gemini 有時只在第一段寫「原文：」，之後的 `===候選===` 區塊直接寫引文。有一次輸出 11 個區塊，只解析出 1 段，而且沒有警告。

## What Changes

- `parse_highlight_candidates`：區塊中第一個欄位標籤之前的無標籤文字，在該區塊沒有「原文」欄時視為原文。有「原文」欄時以它為準。
- `generate_highlight_guide`：解析出的段數少於區塊數時，在 `warnings` 回報「N 個候選區塊，只解析出 M 段」；全數解析失敗時，錯誤訊息附上區塊數。
- 新增 `candidate_blocks` 供計數。

## Impact

- 修改：`api/zotero.py`；測試：`tests/unit/test_zotero.py`
- 與 `extract-captions-running-heads`（PR #4）無檔案衝突以外的相依：兩者都改 `api/zotero.py`，但改的是不同函式。
