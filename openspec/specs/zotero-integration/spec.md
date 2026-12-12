# zotero-integration Specification

## Purpose
定義與 Zotero 的整合行為：解析書目、把生成內容寫入子筆記、產生畫線候選，以及由使用者的標注生成卡片。
## Requirements
### Requirement: Zotero 書目解析
系統 MUST 接受 8 碼 item key、`zotero://select/.../items/KEY` 連結或 citekey 作為書目參照，透過 Zotero Local API 解析出頂層書目；參照為附件或標注時 MUST 往上解析到頂層書目。citekey MUST 依序取自 `citationKey` 欄位、Extra 的 `Citation Key:` 行、Better BibTeX JSON-RPC，皆無時產生 `Author-Year`。

#### Scenario: 以 citekey 找書目
- **WHEN** 以 Extra 含 `Citation Key: barsalou1999perceptual` 的書目之 citekey 解析
- **THEN** 回傳該書目，citekey 為 `barsalou1999perceptual`

#### Scenario: Local API 未啟用
- **WHEN** Zotero 回應 403
- **THEN** 拋出錯誤，hint 指示到 Zotero 設定 → 進階 啟用

### Requirement: 寫入 Zotero 子筆記
系統 MUST 以 `ZOTERO_LOCAL_API_KEY`（附 `Zotero-Server-ID`）寫入 Local API；無 local key 時 MUST 改用 `ZOTERO_API_KEY` + `ZOTERO_LIBRARY_ID` 寫入 Web API；皆無時 MUST 拋錯並提示 `uv run zotero-lit auth`。

#### Scenario: local key 寫入
- **WHEN** 設有 local key 並建立子筆記
- **THEN** 請求帶 `Zotero-API-Key` 與 `Zotero-Server-ID`，回傳新筆記 key

### Requirement: 畫線候選提示
`generate_highlight_guide` MUST 對 LLM 提出的每段候選以 grounding checker 逐字比對 PDF 全文；verdict 為 erase 類者 MUST 丟棄，保留者 MUST 以原文 span 取代並標 PDF 頁序，依原文順序輸出。全數丟棄時 MUST 拋出 `LLMGenerationError`。`zotero_note=True` 時 MUST 存成書目子筆記並加 `claude-lit/highlight-guide` 標籤。

#### Scenario: 杜撰候選被丟棄
- **WHEN** LLM 輸出三段候選，其中一段不在原文
- **THEN** 結果保留兩段、`erased == 1`，每段標有頁碼

### Requirement: 由 Zotero 標注生成卡片
`generate_zotero_cards` MUST 為每條有文字或筆記、且類型與顏色符合條件的標注產生一張 Markdown 卡片，引文 MUST 逐字等於 `annotationText`，並含頁碼、`zotero://open-pdf` 回跳連結與使用者筆記。檔名 MUST 為 `{citekey}-{annotationKey}.md`。已存在的卡片 MUST 保留不覆寫，除非 `force=True`。輸出目錄中對應不到現存標注的卡片 MUST 回報於 `orphans` 且不刪除。

#### Scenario: 重跑保留人的編輯
- **WHEN** 生成後人改了某張卡片，再以 `force=False` 重跑
- **THEN** 該卡片內容不變，`skipped` 計入

#### Scenario: 圖片標注無文字無筆記
- **WHEN** 標注為 image 類且無 comment
- **THEN** 不產生卡片

### Requirement: 重跑時的生成筆記
寫入生成筆記（簡報摘要、畫線候選）時，若同書目已有本工具上次寫入、同標籤、且版本號未變（未被編輯）的筆記，系統 MUST 以 `If-Unmodified-Since-Version` 覆寫它；筆記已被編輯、無寫入紀錄或 Zotero 回應 412 時 MUST 另建新筆記，不得改動既有筆記。

#### Scenario: 編輯過的筆記不被覆寫
- **WHEN** 使用者編輯了上次生成的摘要筆記後重跑
- **THEN** 原筆記內容不變，另建一則新筆記

### Requirement: 旁文不切斷正文
抽取 PDF 文字時，下列「旁文」MUST 移出正文：比正文主字級小的字（圖內文字、小字圖說、註腳）、圖表標題（獨佔一行的 Figure/Fig./Table 標籤，與其後同字型、同字級、行距一致的說明行）、跨頁重複的頁首頁尾（比對時忽略數字）。全文 MUST 為各頁正文依序相接，旁文接在**全文末**，因此跨頁的正文句子 MUST 保持連續。旁文 MUST 保留以供比對，頁碼對應 MUST 讓旁文回報原頁碼。標籤與說明同行、或以「Figure N」開頭的正文句子 MUST NOT 被當成圖表標題移走。

#### Scenario: 小字圖說插在正文句子中間
- **WHEN** 頁面正文兩行之間插入一行字級較小的圖說
- **THEN** 抽取結果中正文兩行相連，圖說接在全文正文之後

#### Scenario: 全頁字級一致且無圖表標題與頁首時不改變抽取
- **WHEN** 頁面所有文字字級相同，且沒有圖表標題與跨頁重複的頁首頁尾
- **THEN** 抽取結果與直接抽取相同

#### Scenario: 跨頁句被頁首與同字級圖說隔開
- **WHEN** 一句話從第 1 頁底跨到第 2 頁，第 2 頁開頭依序是頁首、獨立一行的「Figure 2」、同字級斜體說明
- **THEN** 該句在全文中連續，以它為候選時 verdict 為 EXACT、頁碼為 1

#### Scenario: Figure N 開頭的正文不被移走
- **WHEN** 正文有一行以「Figure 3 illustrates」開頭
- **THEN** 該行留在正文中

#### Scenario: 旁文頁碼
- **WHEN** 查詢第 2 頁圖說在全文中的位置所屬頁碼
- **THEN** 回傳 2

