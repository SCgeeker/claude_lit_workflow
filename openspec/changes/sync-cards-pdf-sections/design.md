# Design: sync-cards-pdf-sections

## 判斷「Zotero 改過」

`synced = {text, comment, color, page}`：
- `text`：`annotationText` 壓縮空白後（同卡片 `description`）
- `comment`：`annotationComment` 去 HTML 後（同卡片標題與說明的來源）
- `color`：`annotationColor` 小寫 hex（色名相同但 hex 不同也算改）
- `page`：`annotationPageLabel`

標注的 Zotero 標籤不在比對範圍內（需求只列註解、畫線文字、顏色、頁碼）；標籤會在因其他原因重寫時一併更新。

## 判斷「卡片被人改過」

`card_hash`：卡片內容的 SHA-256 前 16 碼，計算前把換行統一為 LF、去掉 frontmatter 的 `created:` 行與行尾空白。不比對 `created`，是為了讓升級基準與重寫時的日期差異不影響判斷。

寫卡後記下寫入內容的指紋；重跑時讀輸出資料夾中的卡片計算指紋，不同即視為被人改過。

## 第一次升級

紀錄沒有 `synced` 的卡（升級前產生的紀錄、`import-numbers` 匯入、或從輸出資料夾併入）視為未建立基準：
- `synced` 取目前的 Zotero 狀態。
- `card_hash` 取「依目前 Zotero 狀態與目前模板會產生的卡片」的指紋，而不是現有檔案的指紋。現有檔案若與之不同（升級前被人改過，或以舊模板產生），之後 Zotero 再改時會列為衝突。寧可多報衝突，不覆寫人的修改。
- 這次執行不寫任何既有卡片。

只有這次執行實際讀到的標注（依類型、顏色、所選章節篩選後）會建立基準；其餘留到它們被處理時。

## 衝突與已交付

- 衝突時不更新 `synced`，所以每次重跑都會再回報；解法：`--force`（覆寫全部）、或把該卡移出輸出資料夾（下次即以「已移出」重新輸出並列入 `recopy`）。
- 已移出的卡片只有在 Zotero 改過時才重新輸出；Zotero 沒改仍算 `delivered`、不重建。
- `act` profile 直接寫進 vault，卡片一直「在輸出資料夾」，所以只會出現更新或衝突，不會有 `recopy`。

## 主筆記分段

- 是否分段：書目有多個 PDF（`src.multi_pdf`）。只有一個 PDF 時模板收到空的 `sections`，輸出與現在相同。
- 每張卡的附件：先看紀錄的 `attachment`；沒有時以紀錄的 `pdf` 名稱比對目前附件；都對不上歸「（未對應 PDF）」。
- 每次執行都掃過書目全部附件的標注（孤兒判斷原本就需要），順便把紀錄中所有標注的 `attachment`（與多 PDF 時的 `pdf`）更正為 Zotero 現況。
- 段落順序：附件名稱的自然排序（`Book 2.pdf` 在 `Book 10.pdf` 之前）。
- 標記中的名稱把 `"` 轉成 `&quot;`；vault 端可用正規式 `<!-- claude-lit:pdf key="([^"]*)" name="([^"]*)" -->` 取段。
- 主筆記重跑仍只替換 `claude-lit:cards` 標記區，分段標記都在區內，不影響人寫內容。

## 不做

- 顏色改變後不再符合成卡規則（例如黃改綠）：卡片不刪、不更新，與孤兒規則一致由人處理。
- `default` profile（舊格式 `{citekey}-{annotationKey}.md`）沒有編號紀錄，不加自動更新。
