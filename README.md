# Claude Lit Workflow

**語言**：繁體中文 ｜ [English](README.en.md)

![License](https://img.shields.io/badge/license-MIT-blue) ![Python](https://img.shields.io/badge/python-3.10%2B-blue)

以 Zotero 為起點的論文閱讀工作流套件 — 在 Zotero reader 畫線、寫筆記，再把畫線轉成 Obsidian 等筆記工具可用的 Markdown 卡片；也能從 Zotero 書目或你自己的 Zotero 筆記產生學術簡報檔。透過 CLI、Zotero 右鍵動作或 MCP server 皆可驅動。

## 核心功能

- **畫線候選** — 列出值得畫線的原文段落（逐字比對 PDF），存成 Zotero 筆記供閱讀時對照
- **摘要筆記與簡報檔** — 從 Zotero 書目產生簡報檔，摘要存成該書目的 Zotero 筆記；長論文自動分批整理
- **筆記轉摘要** — 只根據你的 Zotero 筆記（畫線與註解）寫摘要，每個重點附逐字引文與頁碼，對不上筆記的重點自動捨棄；用來確認自己的畫線是否正確呈現論文
- **畫線轉卡片** — Zotero 畫線與註解 → 每條一張 Markdown 卡片（逐字引文、頁碼、回跳連結），先輸出到專案 `output/` 再複製進 vault；重跑時編號穩定
- **Zotero 右鍵動作** — 以 Actions & Tags 在 Zotero 內一鍵執行，不必開終端機
- **MCP server** — 以 Model Context Protocol 曝露工具，任何支援 MCP 的 LLM 平台皆可呼叫（stdio + Streamable HTTP）
- **多供應商** — Google Gemini / OpenAI / Anthropic / Ollama / NVIDIA NIM

## 設計定位

```text
Zotero 書目（PDF）
  │
  ├─► 閱讀前：zotero-lit highlights  →  畫線候選（Zotero 筆記）
  │           slides --zotero        →  簡報檔＋摘要筆記
  │
  ├─► 閱讀時：在 Zotero reader 畫線、寫筆記（人）
  │
  └─► 閱讀後：zotero-lit notes-summary →  由你的 Zotero 筆記寫摘要（逐字引文，確認畫線）
              zotero-lit cards       →  Markdown 卡片 → 筆記 App（Obsidian / ProgramVerse）
```

卡片來自你親自畫的線與註解；知識管理（搜索、連結、圖譜）由筆記 App 負責。

## 快速開始

```bash
git clone https://github.com/SCgeeker/claude_lit_workflow.git
cd claude_lit_workflow
uv sync

cp .env.example .env   # Windows: copy .env.example .env；填入至少一個 API key
uv run setup           # 自動偵測可用供應商，顯示設定建議
```

使用（`ITEM` 為 Zotero item key、`zotero://select` 連結或 citekey）：

```bash
uv run zotero-lit highlights ITEM --note          # 畫線候選，存成 Zotero 筆記
uv run slides --zotero ITEM --zotero-note         # 簡報檔＋摘要存成 Zotero 筆記
uv run zotero-lit notes-summary NOTEKEY --note    # 由自己的 Zotero 筆記寫摘要（逐字引文），存成 Zotero 筆記
uv run zotero-lit cards ITEM --profile staging    # 畫線 → 卡片（輸出到 output/zotero_cards/，再複製進 vault）
uv run zotero-lit actions                         # 產生 Zotero 右鍵動作匯入檔
```

## LLM 供應商

在 `.env` 填入任一供應商的 API key：

| 供應商 | 環境變數 | 推薦模型 |
|--------|----------|----------|
| Google Gemini | `GOOGLE_API_KEY` | gemini-2.5-flash |
| Anthropic Claude | `ANTHROPIC_API_KEY` | claude-haiku-4-5 |
| OpenAI | `OPENAI_API_KEY` | gpt-4o-mini |
| Ollama（本地） | `OLLAMA_URL` | llama3.2 |
| NVIDIA NIM | `NVIDIA_API_KEY` | nvidia/nemotron-3-ultra-550b-a55b（預設，2026-12-13 實測可用） |

`--llm-provider auto` 自動選可用者。NVIDIA NIM（OpenAI 相容）以 `--llm-provider nvidia` 啟用，NVIDIA 會定期停用模型，出現 410 時可經 `NVIDIA_SLIDES_MODEL` / `NVIDIA_ZETTEL_MODEL` 或 `--model` 改用其他模型。

## CLI 指令總覽

| 指令 | 功能 |
|------|------|
| `uv run setup` | 偵測 LLM 連線，顯示設定建議 |
| `uv run guide` | 輸出工具使用說明（可貼給任何 LLM） |
| `uv run guide "需求" --provider X` | 用指定 LLM 依"需求"回覆建議的 CLI 指令 |
| `uv run slides --zotero ITEM --zotero-note` | PDF 直接取自 Zotero，產生簡報檔，摘要存成該書目的 Zotero 筆記 |
| `uv run zotero-lit notes-summary NOTE... [--note]` | 筆記轉摘要：只根據 Zotero 筆記，每個重點附逐字引文與頁碼；`--note` 存成 Zotero 筆記 |
| `uv run slides --from-note NOTE... [--zotero-note]` | 以 Zotero 筆記產生簡報檔（不讀 PDF）；內容可能超出筆記，每次都會提醒 |
| `uv run zotero-lit highlights ITEM --note` | 畫線候選提示（逐字比對 PDF），存成 Zotero 筆記供 reader 對照 |
| `uv run zotero-lit cards ITEM --out <vault 暫存區>` | 由 Zotero reader 的畫線與筆記生成 Markdown 卡片 |
| `uv run zotero-lit cards ITEM... --profile staging` | ACT 格式卡片輸出到專案 `output/zotero_cards/{citekey}/`（右鍵動作預設） |
| `uv run zotero-lit cards ITEM... --profile act` | 卡片直接寫進 vault 的 ACT 結構（`{citekey}/{citekey}.md` + `cards/`） |
| `uv run zotero-lit import-numbers DIR` | 從既有卡片資料夾（如 vault 的論文資料夾）匯入卡片編號，唯讀 |
| `uv run zotero-lit actions` | 產生 Zotero 右鍵動作（Actions & Tags）匯入檔 |
| `uv run mcp-server` | 啟動 MCP server（stdio；`--transport http` 為 Streamable HTTP） |

完整參數：執行 `uv run <指令> --help`，或 `uv run guide` 印出所有選項與風格清單；行為規格見 `openspec/`。

## Zotero 閱讀流程

先在 Zotero reader 畫線、寫筆記，再轉成卡片。`ITEM` 可為 Zotero item key、`zotero://select` 連結或 citekey；PDF 與 citekey 直接從本機 Zotero 取得，不必匯出 `.bib`。

1. **閱讀前**：`uv run zotero-lit highlights ITEM --note` 列出值得畫線的原文段落。候選以摘要為線索：先標定摘要每句的角色（背景／目的／方法／結果／結論，期刊已有標題時沿用），再從對應的內文段落挑選支撐它的句子，不選摘要本身；另保留四分之一名額給摘要沒提到的定義、限制與理論對比（`--extra-share` 可調整）。每段都會逐字比對 PDF，比對不到就丟棄；存成 Zotero 子筆記後可在 reader 側欄對照。需要整體概覽時，用 `uv run slides --zotero ITEM --zotero-note` 產生簡報檔，並把簡報摘要存成筆記。
2. **閱讀時**：在 Zotero reader 畫線，想法寫在標注的 comment。可用顏色區分語意（如黃色＝主張）。
3. **閱讀後**：`uv run zotero-lit cards ITEM --out <vault 暫存區> --color-label yellow=claim`。每條標注一張卡：逐字引文、頁碼、回跳 reader 的 `zotero://open-pdf` 連結、你的筆記；另有 `{citekey}-index.md` 索引。重跑時已存在的卡片不覆寫（`--force` 才覆寫），Zotero 已刪除的標注只回報不刪檔。重跑 `--zotero-note` / `--note` 時，上次生成且沒被你編輯過的筆記會直接覆寫；編輯過就另建新筆記。

4. **整理後**：先用 Zotero 的「從注釋新增筆記」把畫線做成筆記，再執行 `uv run zotero-lit notes-summary NOTE [NOTE ...] --note`（筆記轉摘要），確認自己的畫線是否正確呈現論文：
   - 只根據選取的筆記，不讀 PDF。重點依主題歸納，相關的畫線放在同一個重點下；每段引文附頁碼與各自的「我的註解」（你寫在畫線旁的文字，原樣附上、不經模型）。你自己寫的段落也算摘錄，沒有引用就不標頁碼；本工具產生的筆記（摘要等）標為「AI 摘要」。
   - 註解的對應：Zotero 10 把註解放在畫線之後的獨立段落，程式以畫線的標注 key 向 Zotero 查註解來對應（文字以筆記內的為準），查不到時改以緊接的段落判斷並提醒。模型沒有採用的畫線與註解，由程式原樣列在最後的「其他畫線與註解」，不會遺失。
   - **轉述核對**：摘要寫完後，再另外呼叫一次模型，逐點比對轉述與該重點的引文（只看這兩者；先列出雙方的「條件 → 結果」再判定，涵蓋方向、否定、限定條件、數字與引文沒有的內容）。不符的重點會附原因重寫一次再核對，仍不符就略去轉述，只留引文與註解並註明「轉述與原文不符，已略去」。比較在重點核對後也核對，不符或依據已略去的比較捨棄。核對失敗時照常輸出，但筆記開頭與警告列出未經核對的重點。核對仍由模型判斷、可能出錯，請對照引文；結果 JSON 有 `checked`、`rewritten`、`omitted`、`unchecked`。
   - 每段引文都逐字比對來源筆記（容許 PDF 的空白與換行連字差異，並換成筆記原文）；對不上的重點直接捨棄，警告註明數量；全部對不上時報錯，不寫任何檔案或筆記。
   - 沒畫線的部分（如研究方法）只以短詞列在「尚未畫線」，提醒回頭閱讀，不會補寫內容。多篇論文時依論文分段（分段內引文只標頁碼），另有「比較」：每項比較都要依據兩篇以上論文的重點，否則捨棄；沒有合格的比較時寫明「沒有可比較的重點」。
   - 輸出 Markdown 到 `output/notes_summary/`；加 `--note` 時存成第一個有書目的來源筆記所屬書目的子筆記「摘要（由筆記產生）」（標籤 `claude-lit/notes-slides`；不修改來源筆記、不覆寫摘要筆記；來源相同且未編修才覆寫）。
   - 來源若是本工具產生、尚未編修的筆記會提醒先編修；筆記中的圖片無法讀取也會提醒。

   `uv run slides --from-note NOTE [NOTE ...] [--zotero-note]` 仍可由筆記產生簡報檔，但簡報模板會讓模型補寫筆記沒有的內容（2026-12-13 實測曾把結論的條件對調），每次執行都會提醒，請對照筆記檢查。

**簡報格式**：`slides` 預設 `comprehensive`（每張 6–8 個重點；可用 `--detail` 調低），最後一張是內容（結論或研究限制），不加 Q&A、致謝、提問等結尾頁。

**摘要與簡報的輸入**：`slides --zotero` 與畫線候選共用版面感知抽取。參考文獻只從正文剝除，排在全文最後的圖說與表格註、參考文獻之後的附錄仍會送進模型。單次上限預設 120,000 字元，可用 `--max-chars` 或環境變數 `SLIDES_MAX_CHARS` 調低（供上下文較小的模型）；超過上限時在頁或段落邊界切成數批，每批先整理重點再合併成一份簡報或摘要，結果的警告會註明批數。某批重點若因模型輸出上限而中斷，會切小重做；任何一批失敗就整份停止，不輸出缺段的結果；超過 6 批（多為整本書）會在呼叫模型前停止，建議改用筆記產生。

PDF 抽取依頁面幾何判斷版面：支援單欄、雙欄、三欄，標題與摘要等全寬區塊先輸出，正文繞過頁中的全寬圖表；平台封面頁、下載浮水印、稿件行號不進正文。版面無法可靠判定的頁會列在警告中。本工具只處理可直接複製文字的 PDF：掃描檔（含加了 OCR 文字層者）與字型無法解碼（抽出的文字多為 `(cid:N)`）的 PDF 會直接報錯；帶浮水印的未定稿（Accepted Article、preprint 等）照常處理，但會提示改用正式出版的 PDF。抽取品質可用 `scripts/eval_layout.py` 對自己的 Zotero 庫評估（期刊 PDF 不進版控）。

設定：Zotero 設定 → 進階 → 勾選「允許此電腦上的其他應用程式與 Zotero 通訊」。寫入筆記需金鑰：Zotero 10+ 執行 `uv run zotero-lit auth`（每台電腦各自取得，`.env` 不要跨電腦同步；見 `scripts/zotero-actions/README.md`「多台電腦」），舊版填 `ZOTERO_API_KEY` + `ZOTERO_LIBRARY_ID`（見 `.env.example`）。**分章節的書**（一個書目掛多個 PDF）：請選要處理的章節 PDF 附件，或在該 PDF 的閱讀器中執行（CLI 可直接傳附件 key）；選書目會列出附件並停止，不會猜用哪個 PDF。筆記標題與檔名會標示所用的 PDF，各章的摘要各自保留；轉成卡片選章節 PDF 時只轉該章的畫線。citekey 依序取 Zotero 原生欄位 → Extra 的 `Citation Key:` → Better BibTeX → `Author-Year`。卡片與索引模板在 `templates/markdown/zotero_annotation_*.jinja2`，可依 vault 格式改寫。

**卡片輸出與編號**：`--profile staging`（右鍵動作預設）把 ACT 格式的卡片輸出到專案 `output/zotero_cards/{citekey}/`（`{citekey}.md` 主筆記 + `cards/{citekey}-NNN.md`），不需設定 vault 路徑，再由你把**新卡**（以及更新的卡、需重新複製的卡）複製進 vault；vault 中已編修的主筆記只需更新卡片清單區，不要整檔覆蓋。編號記在不隨卡片資料夾搬走的編號紀錄（`~/.claude_lit/card_numbers/{item_key}.json`，可用 `CLAUDE_LIT_STATE_DIR` 改位置），含每張卡的標題、引文與頁碼：
- 輸出資料夾清空或搬走後重跑，已交付的卡片不會重建（結果的「已交付」），新畫線接在最大編號之後；主筆記清單仍列出全部卡片。
- `--force` 以原編號重新輸出全部卡片；卡片或畫線刪除後，編號不重用。
- **卡片隨 Zotero 自動更新**（不需 `--force`）：在 Zotero 改了註解、畫線文字、顏色或頁碼後重跑，卡片若在輸出資料夾且你沒改過，就以原編號更新（結果的「更新」）；你改過的卡片不覆寫，列為「衝突」（手動合併，或把卡片移出輸出資料夾後重跑即重新輸出）；已複製走的卡片重新輸出，列為「需重新複製」。升級後第一次執行以當下的 Zotero 狀態為基準，不改任何卡片。
- **分章節的書**：書目有多個 PDF 時，主筆記清單依 PDF 分段，每段以 `<!-- claude-lit:pdf key="附件key" name="檔名.pdf" -->` 與 `<!-- /claude-lit:pdf -->` 包住，段首是 `## 檔名.pdf`；只有一個 PDF 的論文清單不變。編號紀錄也記下每張卡所屬的附件 key。
- vault 中已有的論文（例如先前用 `--profile act` 寫入的 `Guest-2025a/`）可先執行 `uv run zotero-lit import-numbers <論文資料夾>` 匯入既有編號（只讀取，不改檔），之後新畫線從下一號開始。

**卡片格式**（`act`、`ideaverse`、`staging` 共用，2026-12-15 起全人工）：卡片只含原文、你在 Zotero 寫的話與出處連結，沒有任何模型生成的文字。`title` 是 Zotero 筆記的第一行（建議寫成一句主張；沒寫筆記時取畫線開頭幾字，並加 `card/untitled` 標籤）、`description` 是畫線原文、`type` 由顏色決定。內文依序是畫線原文、一行出處（`— [[主筆記]]，[p. N](回跳 Zotero)`）、`## 說明`（放最後，只含筆記第一行以外的部分，可空）。**顏色決定是否成卡**：黃 claim、紅 finding、洋紅 contrast、紫 hypothesis 成卡；藍 definition 有寫筆記才成卡；綠 method、橘 limitation 與灰留在 Zotero（數量列在警告；`--colors` 可指定顏色，規則在 `config/vault_profiles.yaml`）。主筆記保留書目 frontmatter、Zotero 連結與卡片清單，之後是內容留空的「# 🗺️ 概念網絡圖」「# Connection Gear⚙️」標題（vault 端審閱腳本以它們定位；工具不寫內容，重跑只更新卡片清單）。主筆記標記區以外的部分不會被改動；既有卡片只在 Zotero 改過且你沒改過卡片時才更新，`--force` 才以新格式重新輸出全部卡片。

**vault profile**：`--profile act` 依 `config/vault_profiles.yaml` 把卡片寫進 ProgramVerse 的 ACT 結構（路徑由 `.env` 的 `PROGRAMVERSE_DIR` 決定）：主筆記 `{citekey}/{citekey}.md` 帶 `concept/anno`、`conn`、`geared`、`card_count`，卡片為 `cards/{citekey}-NNN.md`，frontmatter 的 `description` 為逐字引文、`zotero_annotation` 對應 Zotero 標注。重跑只更新主筆記標記區內的卡片清單與 `card_count`，新畫線接在最大編號之後、既有卡片不重新編號，你填的欄位與內文不動。主筆記已存在但不是本工具建立的（沒有標記）時，不寫入任何檔案並回報錯誤。另有 `ideaverse` profile（落在 `+/` 暫存區）。

**在 Zotero 右鍵執行**（[Actions & Tags](https://github.com/windingwind/zotero-actions-tags) 外掛）兩步完成：

1. 在本 repo 執行 `uv run zotero-lit actions`，產生 `output/zotero-actions/claude-lit-actions.yml`（已填好本機專案位置；`uv` 於執行時自動尋找，或以 `--uv` 指定）。
2. Zotero → 設定 → Actions & Tags → Import 匯入該檔，得到「摘要筆記」「畫線候選」「轉成卡片」（條目與閱讀器）「筆記轉摘要」五個右鍵動作。
   - 「轉成卡片」預設輸出到專案 `output/zotero_cards/`（`staging`），彈窗顯示輸出資料夾與新卡編號，提醒只複製新卡。要直接寫進 vault，產生匯入檔時加 `--profile act`（需設 `PROGRAMVERSE_DIR`；`--open-obsidian` 只對這類 profile 有效）。
   - 「筆記轉摘要」在選取 Zotero 筆記後執行（`zotero-lit notes-summary ... --note`），彈窗顯示重點數、捨棄數與 Markdown 位置；選取範圍含個別 PDF 畫線時 Zotero 不會執行外掛動作，請先「從注釋新增筆記」。
   - **2026-12-13 起「筆記轉簡報檔」改為「筆記轉摘要」、轉成卡片改輸出到 `output/`**：請重新執行 `uv run zotero-lit actions` 並匯入（相同 key 會覆蓋舊版）。

先前手動建立的動作請先刪除，否則選單會重複；專案搬家或更新後重新產生再匯入即可（會覆蓋舊版）。動作透過 `--json`（stdout 只輸出一行結果 JSON）呼叫 CLI。細節、實測清單與疑難排解見 [`scripts/zotero-actions/`](scripts/zotero-actions/README.md)。

## MCP Server

任何支援 MCP 的 LLM 平台（Claude Desktop / Claude Code / Cursor 等）皆可呼叫：

```bash
uv run mcp-server                                  # stdio（本機 client）
uv run mcp-server --transport http --port 8765     # Streamable HTTP（遠端平台）

# 註冊到 Claude Code：
claude mcp add lit-workflow -- uv --directory /path/to/claude_lit_workflow run mcp-server
```

提供 8 tools（generate_slides / zotero_notes_summary / generate_zettel / zotero_highlight_guide / zotero_annotation_cards / check_setup / list_options / read_output）、6 resources（模板、風格、自訂需求、脫敏設定）、2 prompts（渲染完成的提示詞，皆停止開發）。`generate_slides` 以 `zotero_item`（書目）或 `zotero_notes`（筆記 key 清單）為來源；`zotero_notes_summary` 只根據筆記寫附逐字引文的摘要。生成由伺服器端 LLM 完成，API key 只存在伺服器行程、不經協定傳輸；長時生成會發 progress notification（建議 client timeout ≥ 360 秒）。

## 停止開發的功能（仍可使用）

以 Zotero 為閱讀與筆記整理的起點後，下列功能停止新增功能與改善品質，但照常可用；執行時會在 stderr 顯示一行提示（不影響 stdout、`--json`、結束碼與輸出檔案），MCP 結果的 `warnings` 也會註明。是否移除另案決定，既有卡片與知識庫資料不受影響。

| 功能 | 改用 |
|------|------|
| `uv run zettel`（由模型直接從 PDF / URL / 知識庫產生卡片） | `uv run zotero-lit cards ITEM`（由你的 Zotero 畫線產生） |
| `uv run slides --pdf` / `--url` / `--from-kb` / `--analyze-first` / 只給主題 | `uv run slides --zotero ITEM`；自己的筆記用 `uv run zotero-lit notes-summary NOTE` |
| MCP `generate_zettel`、`zettel-prompt` | `zotero_annotation_cards` |
| MCP `slides-prompt`（指定 `zotero_item` 會報錯）、`generate_slides` 的 PDF / URL / 主題來源 | `generate_slides` 的 `zotero_item` 或 `zotero_notes` |

```bash
uv run slides --pdf paper.pdf --style teaching             # 舊來源，仍可使用
uv run zettel --pdf paper.pdf --detail comprehensive
uv run zettel --pdf paper.pdf --no-ground                  # 關閉逐字回溯驗證（預設啟用）
```

> **Grounding gate（zettel，預設啟用）**：每張卡片的「核心」須能逐字回溯原文，定位不到即**抹除**、中文定位不到則**隔離**至 `_needs_cjk_check/` 待審；旁存 `{card_id}.grounding.json` 記錄溯源。以 `--no-ground` 關閉。

## 模板與設定（cwd 覆蓋機制）

套件內建一份預設模板與設定（`src/claude_lit/resources/`，隨 wheel 發佈）。執行時依序解析：**明確傳入路徑 > 目前工作目錄的 `templates/`、`config/` > 套件內建**。

- 在 repo 目錄工作時，直接編輯 `templates/`、`config/custom_*.md` 即生效，不需重裝。
- wheel 安裝到其他機器、無覆蓋檔時自動用套件內建版。
- 使用者自訂檔（`config/custom_slides.md`、`custom_zettel.md`）填入你的領域術語；`--no-custom` 跳過、`--custom-file` 指定其他檔案。

## 筆記 App 整合（Obsidian QuickAdd）

透過 Templater user script（`*_wrapper.js`）+ `workflow-config.json` 讓 Obsidian QuickAdd 直接觸發生成：

- **Program_verse** — slides + zettel + import + guide 完整流程
- **Ideaverse_Growing** — slides only，輸出至 vault 的 `+/`

wrapper 讀 config、以 suggester 收集參數、`exec("uv run …")` 呼叫本工具，並以 `PYTHONIOENCODING=utf-8` 確保中文無亂碼。

## Citekey（輸出檔名）

輸出檔名採 `Author-Year`（如 `Barsalou-1999`）。使用 Zotero 等文獻管理工具者，可用 `--citekey` 直接指定你習慣的 key：

```bash
uv run zettel --pdf paper.pdf --citekey Barsalou-1999
```

未指定時自動從 DOI / CrossRef 解析。

## 輸出格式

```text
output/
├── slides/
│   └── {citekey}_{date}.md
└── zettelkasten_notes/
    └── zettel_{citekey}_{date}_{model}/
        ├── zettel_index.md
        └── zettel_cards/{citekey}-NNN.md
```

## 技術棧

Python 3.10+ / uv ｜ pydantic ｜ Jinja2（Prompt 模板）｜ FastMCP（MCP server）｜ LLM：Gemini / OpenAI / Anthropic / Ollama / NVIDIA NIM

規格與變更歷史見 `openspec/`（SDD 流程，specs 為行為真相來源）。

## 授權

MIT License — 見 [LICENSE](LICENSE)。Copyright (c) 2025-2026 Sau-Chin Chen。

---

**版本**：0.12.0 ｜ **更新**：2026-12-13（Zotero 優先：摘要改用版面感知抽取、長論文分批、筆記轉摘要、卡片編號紀錄；zettel 與非 Zotero 來源停止開發）
