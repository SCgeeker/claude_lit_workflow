# Proposal: add-zotero-reading-flow

## Why

使用者的閱讀流程是「先在 Zotero reader 畫線、寫筆記，再轉成卡片」，但現行工具鏈有三個斷點：

1. 跨 app 步驟太多：PDF 要從 Zotero 找出路徑再餵給 `slides` / `zettel`，簡報輸出在 repo 的 `output/`，跟書目分離。
2. `zettel` 卡片的引文由 LLM 擷取，不是使用者在 PDF 上實際畫的原文；卡片數多、彼此重疊，累積後肥大化。
3. citekey 要靠匯出的 `.bib` 或 DOI 推斷，與使用者在 Zotero／Better BibTeX 裡的 key 不一致。

本 change 拆解 claude_lit_review 的功能，把三個部分改接到 Zotero（使用者核定的第 1 步，2026-12-11）：

- **1a**：簡報摘要改存成該書目的 Zotero 子筆記。
- **1b**：簡報模板改為「畫線候選提示」，列出值得畫線的原文段落，供在 Zotero reader 閱讀時參考。
- **1c**：依 PDF 上實際的畫線（與筆記）生成卡片，轉成 Markdown 存進 Obsidian vault。

## What Changes

- 新增 `integrations/zotero_client.py`：Zotero 桌面版 Local API（`localhost:23119/api/`）的最小客戶端。
  - 讀取（書目、PDF 附件、標注、本機 PDF 路徑）不需金鑰。
  - 寫入子筆記：Zotero 10+ 走 Local API（`ZOTERO_LOCAL_API_KEY` + `Zotero-Server-ID`）；否則退回 Web API（`ZOTERO_API_KEY` + `ZOTERO_LIBRARY_ID`）。
  - citekey 解析：`citationKey` 原生欄位 > Extra `Citation Key:` > Better BibTeX JSON-RPC > `Author-Year`。
  - item 參照接受 8 碼 item key、`zotero://select` 連結或 citekey；給附件／標注 key 時往上找到頂層書目。
- 新增 `api/zotero.py`：
  - `save_slides_note` / `slides_to_note_html`（1a）
  - `generate_highlight_guide`（1b）：新 prompt 模板 `highlight_guide_template.jinja2`；候選段落以既有 `grounding_checker.ground_card` 逐字比對逐頁抽取的全文，定位不到即丟棄，定位到者以原文 span 取代並標 PDF 頁序；中文無法驗證者保留但標「頁碼未定」。輸出 Markdown，可選存成 Zotero 子筆記（附 `zotero://open-pdf` 頁面連結）。
  - `generate_zotero_cards`（1c）：每條標注一張卡，引文 = `annotationText`（不經 LLM），筆記 = `annotationComment`；檔名 `{citekey}-{annotationKey}.md` 使重跑冪等；已存在卡片預設保留（人可能已編輯），`force` 才覆寫；Zotero 已刪除的標注只回報 orphans、不刪檔；另建 `{citekey}-index.md`。顏色可映射成語意標籤。
- `SlideRequest` 新增 `zotero_item`、`zotero_note`；`SlideResult` 新增 `zotero_item_key`、`zotero_note_key`。
- CLI：`slides` 新增 `--zotero`、`--zotero-note`；新增 `zotero-lit`（`auth` / `highlights` / `cards`）。
- MCP：新增 `zotero_highlight_guide`、`zotero_annotation_cards` tools；`generate_slides` 新增 `zotero_item`、`zotero_note`。
- 新模板：`templates/markdown/zotero_annotation_card.jinja2`、`zotero_annotation_index.jinja2`（cwd 可覆蓋，供各 vault 改格式）。

## Capabilities

### New Capabilities
- `zotero-integration`：Zotero 連線、畫線候選提示、由標注生成卡片。

### Modified Capabilities
- `slide-generation`：可由 Zotero 書目取 PDF，並把簡報摘要存成 Zotero 子筆記。
- `cli`：`slides --zotero/--zotero-note`、`zotero-lit` 指令。
- `mcp-server`：新增兩個 Zotero tools 與 `generate_slides` 參數。

## Impact

- **相依**：無新增（`requests`、`pdfplumber`、`jinja2`、`pyyaml` 皆既有）。
- **相容性**：既有 slides / zettel 行為不變；新欄位皆為選填。
- **協作分級**：卡片只寫入使用者指定的輸出目錄（建議 vault 暫存區），不覆寫已存在檔案、不刪檔；搬進正式資料夾由人決定。寫入 Zotero 的筆記帶 `claude-lit/*` 標籤並註明 AI 產出。
- **Non-Goals**：vault 端卡片規格與 ProgramVerse 匯入（原計畫第 2 步）、單一入口整合（第 3 步）、zettel 改用 Zotero 來源。
