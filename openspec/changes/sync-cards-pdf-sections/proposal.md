# Proposal: sync-cards-pdf-sections

## Why

1. **分章節的書，主筆記清單混在一起**：書目掛多個章節 PDF 時，卡片清單只在每張卡加一行 `- **PDF**:`，各章交錯排列。IdeaVerse 要把卡片對回 `Books/01_input/` 的章節筆記、ProgramVerse 要依章閱讀，都得逐張看 PDF 欄位，vault 端腳本也無法可靠地只取某一章。
2. **編號紀錄沒有附件 key**：紀錄只在多 PDF 時記附件名稱；附件改名或兩章同名時無法對回附件，也無法依附件分段。
3. **Zotero 改過，卡片不會跟著改**：卡片產生後，在 Zotero 修正註解錯字、補寫筆記、改顏色或頁碼，重跑時已編號的卡片一律保留（或已交付不重建），只能 `--force` 全部重寫——會蓋掉人在卡片上的修改，也看不出哪些卡需要重新複製到 vault（2026-12-16 Poldrack-2026 001 卡的錯字即是一例）。

## What Changes

### 編號紀錄
- 每張卡記下所屬附件 key（`attachment`）；多 PDF 時仍記附件名稱（`pdf`）。每次執行依 Zotero 現況補齊或更正，舊紀錄不需手動遷移。
- 另記上次寫卡時的 Zotero 狀態（`synced`：畫線文字、註解、顏色、頁碼）與卡片內容指紋（`card_hash`），供自動更新判斷。

### 主筆記依 PDF 分段（只限書目有多個 PDF）
- 卡片清單（`<!-- claude-lit:cards -->` 標記區內）依 PDF 分段，每段以 `<!-- claude-lit:pdf key="附件key" name="檔名.pdf" -->` 與 `<!-- /claude-lit:pdf -->` 包住，段首為 `## 檔名.pdf` 標題；段落依檔名自然排序，段內依編號。
- 分段後不再逐卡列 `- **PDF**:`；卡片序號跨段連續。
- 對不回任何附件的紀錄放在最後一段「（未對應 PDF）」，不加 PDF 標記。
- 輸出結構不變：`{citekey}/{citekey}.md` + `cards/`，不改主筆記檔名、不做扁平輸出。只有一個 PDF 的書目清單與現在完全相同。

### 卡片自動更新（不需 `--force`）
已編號的標注重跑時，比對 Zotero 現況與紀錄的 `synced`：
- **Zotero 沒改**：照舊（卡片在就保留，不在就算已交付）。
- **Zotero 改了、卡片在輸出資料夾且未被人改過**（內容指紋與上次寫入相同）：以原編號重寫，列入 `updated_cards`。
- **Zotero 改了、卡片被人改過**：不寫入，列入 `conflicts`；紀錄維持舊狀態，所以之後仍會回報，直到以 `--force` 覆寫或把卡片移出輸出資料夾。
- **Zotero 改了、卡片已移出輸出資料夾**（已複製到 vault）：以原編號重新輸出，列入 `recopy`（需重新複製到 vault）。
- **第一次升級**（紀錄沒有 `synced`）：以目前的 Zotero 狀態為基準，不視為變更、不寫任何卡片；指紋以「依目前 Zotero 狀態會產生的卡片」為準，所以升級前已被人改過、或以舊模板產生的卡片，之後若 Zotero 再改，會列為衝突而不是被覆寫。
- 重寫時保留卡片原本的 `created`。

### 回報
- 結果加 `updated_cards`、`recopy`、`conflicts`；CLI 與右鍵彈窗列出編號，staging 提示改為「把新卡、更新的卡與需重新複製的卡複製到 vault」。

## Impact

- 程式：`api/card_numbers.py`、`api/zotero.py`（`_write_profile_cards`、`_write_main_note`）、`api/models.py`、`cli/zotero_lit.py`、`mcp_server/server.py`（說明）
- 右鍵動作：`resources/zotero_actions/action.js`（彈窗文字；需重新產生並匯入）、`scripts/zotero-actions/harness.mjs`
- 模板：`zotero_act_cards_block.jinja2`（兩份副本）
- 只有一個 PDF 的書目：主筆記與卡片輸出不變；Zotero 沒改的卡片行為不變
- `default` profile（舊格式）不受影響
