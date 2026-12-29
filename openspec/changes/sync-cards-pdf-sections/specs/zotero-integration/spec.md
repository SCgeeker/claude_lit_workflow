## MODIFIED Requirements

### Requirement: profile 卡片編號
profile 輸出的卡片檔名 MUST 為 `{citekey}-NNN.md`（至少三位數的連續編號），並在 frontmatter 以 `zotero_annotation` 記錄對應的標注 key。新標注 MUST 依閱讀順序接在曾用過的最大編號之後；編號 MUST NOT 重用（卡片或標注刪除後亦同）；既有卡片 MUST NOT 重新編號，未加 `force` 時 MUST NOT 覆寫，「卡片隨 Zotero 自動更新」所定的情形除外。結果 MUST 以 `new_cards` 列出本次新編號的卡片。

#### Scenario: 新畫線接在最後
- **WHEN** 已有 `-001`、`-002` 兩張卡，之後在論文開頭新增一條畫線再重跑
- **THEN** 新卡為 `-003`，`-001`、`-002` 的檔名與內容不變

#### Scenario: 刪除過的編號
- **WHEN** 003 的畫線在 Zotero 刪除後又新增一條畫線
- **THEN** 新卡為 `-004`，003 列為孤兒

### Requirement: 卡片編號紀錄
標注 key 與編號的對應 MUST 記在不隨卡片資料夾搬走的編號紀錄（每篇書目一檔，以 item key 命名，位於 `CLAUDE_LIT_STATE_DIR` 或使用者資料夾的 `.claude_lit/card_numbers/`），含每張卡的編號、標題、引文、頁碼與所屬 PDF 附件的 key（`attachment`）。每次執行 MUST 依 Zotero 現況補齊或更正紀錄中所有標注的 `attachment`（不受本次類型、顏色與所選附件篩選影響）。紀錄 MUST 另記上次寫卡時的 Zotero 狀態（`synced`）與卡片內容指紋（`card_hash`）。重跑時輸出資料夾中帶 `zotero_annotation` 的卡片 MUST 先併入紀錄，紀錄已有的標注以紀錄為準。主筆記的卡片清單與 `card_count` MUST 涵蓋紀錄中的全部卡片。

#### Scenario: 先前直接寫進 vault 的卡片
- **WHEN** 卡片資料夾已有本工具先前產生的 001–002，紀錄檔不存在
- **THEN** 兩張卡併入紀錄，新畫線為 `-003`

#### Scenario: 舊紀錄補上附件 key
- **WHEN** 編號紀錄是升級前產生、沒有 `attachment`，只轉第 1 章後重跑
- **THEN** 紀錄中第 1、2 章所有卡片都記有各自附件的 key

### Requirement: 已交付的卡片不重建
已編號、但卡片不在輸出資料夾者，Zotero 標注自上次寫卡後未改變時 MUST NOT 重建，計入 `delivered`；Zotero 標注已改變時依「卡片隨 Zotero 自動更新」重新輸出。`force` 時 MUST 以原編號重新輸出。

#### Scenario: 輸出資料夾搬走後重跑
- **WHEN** 卡片已輸出 001–002，人把整個輸出資料夾搬進 vault，之後新增一條畫線再重跑
- **THEN** 只產生 `-003`；001–002 不重建（`delivered` 為 2）；主筆記清單仍列出 001–003

#### Scenario: 強制重新輸出
- **WHEN** 輸出資料夾已清空，以 `force` 重跑
- **THEN** 以原編號重新輸出全部卡片，`new_cards` 為空

### Requirement: 分章節的卡片
`generate_zotero_cards` 的參照為 PDF 附件時 MUST 只轉該 PDF 的標注；參照為書目時 MUST 轉全部 PDF 的標注。卡片編號 MUST 以整本書共用一份紀錄，孤兒判斷 MUST 看全部 PDF 的標注。書目有多個 PDF 時，`act` 格式卡片 MUST 在 frontmatter 加 `pdf`（附件名稱），出處行 MUST 標示附件名稱，主筆記卡片清單 MUST 依「主筆記依 PDF 分段」分段。

#### Scenario: 只轉一章
- **WHEN** 先轉第 1 章的畫線，再轉第 2 章
- **THEN** 第 2 章的卡片編號接在第 1 章之後，第 1 章的卡片不列為孤兒；出處行為 `[Book 2.pdf p. N](…)`

## ADDED Requirements

### Requirement: 主筆記依 PDF 分段
書目有多個 PDF 時，主筆記的卡片清單（`<!-- claude-lit:cards -->` 標記區內）MUST 依卡片所屬的 PDF 附件分段：每段 MUST 以 `<!-- claude-lit:pdf key="附件key" name="附件名稱" -->` 開始、`<!-- /claude-lit:pdf -->` 結束，段首為以附件名稱為標題的二級標題；段落 MUST 依附件名稱自然排序，段內依編號排序；卡片序號 MUST 跨段連續；分段後 MUST NOT 逐卡列出 PDF 名稱。名稱中的 `"` MUST 寫成 `&quot;`。對不回任何附件的卡片 MUST 放在最後一段「（未對應 PDF）」，該段不加 PDF 標記。書目只有一個 PDF 時清單 MUST NOT 分段，內容與未分段前相同。主筆記檔名與輸出結構（`{citekey}/{citekey}.md` 與 `cards/`）MUST NOT 改變。

#### Scenario: 兩章分段
- **WHEN** 書目有 `Book 1.pdf`、`Book 2.pdf`、`Book 12.pdf`，先轉第 12 章再轉第 1、2 章
- **THEN** 主筆記清單依序為 `Book 1.pdf`、`Book 2.pdf`、`Book 12.pdf` 三段，各段以帶該附件 key 與名稱的 `claude-lit:pdf` 標記包住，卡片序號 1–3 連續

#### Scenario: 單一 PDF 的論文
- **WHEN** 書目只有一個 PDF，轉成卡片
- **THEN** 主筆記清單沒有 `claude-lit:pdf` 標記與分段標題

### Requirement: 卡片隨 Zotero 自動更新
已編號的標注重跑時（未加 `force`），系統 MUST 比對 Zotero 現況的畫線文字、註解、顏色（hex）與頁碼和紀錄的 `synced`：
- 皆未改變：MUST 依原規則保留或計入 `delivered`。
- 有改變、卡片在輸出資料夾且內容指紋與 `card_hash` 相同（未被人改過）：MUST 以原編號重寫卡片，保留原本的 `created`，列入 `updated_cards`。
- 有改變、卡片內容指紋與 `card_hash` 不同（被人改過）：MUST NOT 寫入該卡片，列入 `conflicts`，且 MUST NOT 更新該卡的 `synced`。
- 有改變、卡片不在輸出資料夾（已移出）：MUST 以原編號重新輸出，列入 `recopy`。
內容指紋 MUST 不受換行字元、行尾空白與 frontmatter 的 `created` 影響。主筆記清單 MUST 反映更新後的標題與引文。

#### Scenario: 修正註解錯字
- **WHEN** 卡片 001 在輸出資料夾且未被改過，在 Zotero 修正其註解第一行後重跑
- **THEN** 001 的 `title` 為修正後的文字、`created` 不變，`updated_cards` 為 `[{citekey}-001]`，主筆記清單的標題同步

#### Scenario: 畫線文字、顏色或頁碼改變
- **WHEN** 分別只改一條畫線的文字、顏色（黃改紅）或頁碼後重跑
- **THEN** 該卡以原編號重寫，`description`、`type` 或出處頁碼隨之改變

#### Scenario: 卡片被人改過
- **WHEN** 人在輸出資料夾的 001 卡片補了說明，之後在 Zotero 改了該畫線的註解再重跑
- **THEN** 001 內容不變，`conflicts` 為 `[{citekey}-001]`；再重跑仍回報衝突

#### Scenario: 已複製到 vault 的卡片
- **WHEN** 001–002 已移出輸出資料夾，在 Zotero 改了 002 的註解後重跑
- **THEN** 只重新輸出 `-002`，`recopy` 為 `[{citekey}-002]`，001 計入 `delivered`

### Requirement: 自動更新的升級基準
紀錄中沒有 `synced` 的卡片（升級前產生的紀錄、`import-numbers` 匯入或由輸出資料夾併入者）MUST 以本次執行讀到的 Zotero 狀態為基準：記下 `synced`，`card_hash` MUST 取「依目前 Zotero 狀態與模板會產生的卡片」之指紋；本次執行 MUST NOT 因此改寫任何既有卡片，也 MUST NOT 列入 `updated_cards`、`recopy` 或 `conflicts`。

#### Scenario: 第一次升級
- **WHEN** 以升級前的紀錄（無 `synced`）重跑，即使 Zotero 的註解在升級前已改過
- **THEN** 沒有卡片被改寫，`updated_cards`、`recopy`、`conflicts` 皆為空；之後再改註解才會更新

#### Scenario: 升級前被人改過的卡片
- **WHEN** 升級前輸出的卡片已被人改過，第一次升級重跑後，在 Zotero 改了該畫線的註解再重跑
- **THEN** 該卡列為衝突，內容不變
