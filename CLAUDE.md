# CLAUDE.md

本文件為 Claude Code 提供專案指引。

## 專案概述

**Claude Lit Workflow** 是以 Zotero 為起點的論文閱讀工作流套件（2026-12-13 維護者決定，openspec change `zotero-first-reading`）。
卡片來自使用者在 Zotero 親自畫的線與註解；簡報檔由 Zotero 書目或使用者的 Zotero 筆記產生。輸出純 Markdown，可直接匯入 Obsidian 等筆記工具。

### 核心功能（活躍開發）

- **Zotero 閱讀流程** (`uv run zotero-lit`): 畫線候選提示、Zotero 畫線 → 卡片（vault profile）、右鍵動作匯入檔
- **簡報檔與摘要筆記** (`uv run slides --zotero`): 版面感知抽取（`api.zotero.extract_pdf`）、參考文獻只從正文剝除、長論文分批（`api/slide_input.py`，`--max-chars`／`SLIDES_MAX_CHARS`，預設 120,000、最多 6 批）
- **筆記轉摘要** (`uv run zotero-lit notes-summary NOTE... [--note]`，`api/notes_summary.py`): 只根據 Zotero 筆記；每個重點附逐字引文（grounding checker 比對來源筆記，對不上即捨棄）、「我的註解」由程式附上；未畫線部分只列短詞。右鍵「筆記轉摘要」走此流程
- **筆記轉簡報檔** (`uv run slides --from-note [--zotero-note]`): 保留，但每次警告內容可能超出筆記（`deprecation.NOTES_SLIDES`）
- **全人工卡片**（vault profile，`human-written-cards`）: `title` = Zotero 註解第一行（無註解取畫線開頭＋`card/untitled`）、`description` = 畫線原文、`type` 由顏色決定；內文為引文 → 出處行 → `## 說明`（註解其餘部分，可空），沒有模型文字。顏色規則在 `config/vault_profiles.yaml`（黃紅洋紅紫成卡、藍有註解才成卡、綠橘灰留在 Zotero；`--colors` 優先）
- **分章節的書**（`chapter-pdf-attachments`）: ITEM 可為 PDF 附件 key，只處理該 PDF；書目有多個 PDF 時摘要與畫線候選報錯並列出附件（不猜）；生成筆記以附件區分、標題標示 PDF；卡片選附件只轉該章，編號整本共用
- **卡片編號紀錄** (`api/card_numbers.py`): `~/.claude_lit/card_numbers/{item_key}.json`（`CLAUDE_LIT_STATE_DIR`）；只增不減、已交付不重建；記附件 key；Zotero 改過時自動更新未經人改的卡片（被改過列衝突、已移出則重新輸出列需重新複製，`sync-cards-pdf-sections`）；多 PDF 時主筆記清單以 `claude-lit:pdf` 標記分段；`staging` profile 為右鍵預設（輸出到 `output/zotero_cards/`）；`zotero-lit import-numbers DIR` 唯讀匯入
- **簡報格式**：`slides` 預設 `comprehensive`；不加 Q&A／致謝／提問結尾頁（`api.slides.drop_closing_slides`）
- **設定助手** (`uv run setup`): 偵測 LLM 連線、給出設定建議
- **使用嚮導** (`uv run guide`): 導出工具使用說明，或用指定 LLM 依需求回覆建議指令
- **MCP server** (`uv run mcp-server`): 以 MCP 曝露工具給任何 LLM 平台（stdio + HTTP）

### 停止開發（功能照常）

- `zettel` 的所有用法；`slides` 的 `--pdf`、`--url`、`--from-kb`、`--analyze-first` 與只給主題
- MCP 的 `generate_zettel`、`zettel-prompt`、`slides-prompt`（指定 `zotero_item` 報錯），以及 `generate_slides` 的非 Zotero 來源
- CLI 在 stderr 提示一行、MCP 放進 `warnings`（文字集中在 `api/deprecation.py`）；不再為它們修正品質問題，移除另案決定

### 暫停功能

> 知識管理由筆記 App 接管，以下工具暫停開發。
> 根目錄入口腳本已歸檔（`archive/root_cli_scripts_20260708.zip`，git 歷史可查）；
> 核心模組保留於 `src/claude_lit/`（analyzers、knowledge_base、embeddings 等）。
> `slides --analyze-first` 依賴 analyze_paper.py，隨歸檔一併停用。

---

## 專案架構

```
claude_lit_workflow/
├── src/claude_lit/        # 正規 Python package（wheel 安裝即用）
│   ├── api/               # 核心 API（pydantic Request/Result、錯誤、進度）
│   ├── cli/               # CLI 薄殼（slides / zettel / setup_check）
│   ├── mcp_server/        # MCP server（stdio + Streamable HTTP）
│   ├── generators/        # SlideMaker / ZettelMaker
│   ├── extractors/        # PDF / URL 抽取
│   ├── resource_loader.py # 資源解析（cwd 覆蓋 > 套件內建）
│   ├── resources/         # 套件內建模板與預設設定
│   └── ...                # utils / knowledge_base / integrations（詳見 src/CLAUDE.md）
│
├── openspec/              # SDD 規格（specs = 行為真相來源）
├── pyproject.toml         # uv 專案配置（entry points 指向 claude_lit.*）
├── output/                # 輸出 → output/CLAUDE.md
├── templates/             # 模板（cwd 覆蓋層，可直接編輯）→ templates/CLAUDE.md
├── config/                # 配置（cwd 覆蓋層）→ config/CLAUDE.md
└── docs/                  # 本機文檔暫存（gitignore；僅 CLAUDE.md/TROUBLESHOOTING 隨 git）→ docs/CLAUDE.md
```

---

## CLI 指令

### 環境設置

```bash
uv sync
cp .env.example .env   # 填入 API key
uv run setup           # 確認 LLM 連線
```

### 核心指令

```bash
# Zotero 閱讀流程（ITEM = item key / zotero://select 連結 / citekey）
uv run zotero-lit highlights ITEM --note
uv run slides --zotero ITEM --zotero-note
uv run zotero-lit notes-summary NOTEKEY [NOTEKEY ...] --note
uv run slides --from-note NOTEKEY [NOTEKEY ...]
uv run zotero-lit cards ITEM --profile staging   # 右鍵預設；act 直接寫進 vault
uv run zotero-lit import-numbers <論文資料夾>
uv run zotero-lit actions

# 停止開發（功能照常）
uv run slides --pdf paper.pdf
uv run zettel --pdf paper.pdf

# 設定檢查
uv run setup

# 使用嚮導（任何 terminal，不需 MCP client）
uv run guide                                       # 印出工具使用說明
uv run guide "把 paper.pdf 做成教學風格投影片" --provider nvidia

# MCP server（任何支援 MCP 的 LLM 平台皆可串接）
uv run mcp-server                                  # stdio
uv run mcp-server --transport http --port 8765     # Streamable HTTP
```

### 完整指令說明

執行 `uv run <指令> --help` 或 `uv run guide`（動態列出所有選項與風格）。使用總覽見 [README.md](README.md) / [README.en.md](README.en.md)。

---

## 技術棧

- **Python 3.10+** / **uv**
- **Jinja2**: Prompt 模板
- **LLM**: Gemini, OpenAI, Anthropic, Ollama

---

## 多 LLM 支援

| Provider | 模型 | 用途 |
|----------|------|------|
| **Google Gemini** | gemini-2.5-flash | 預設推薦 |
| **Anthropic** | claude-haiku-4-5 | 快速低成本 |
| **OpenAI** | gpt-4o-mini | 通用 |
| **Ollama** | llama3.2 | 本地運行 |
| **NVIDIA NIM** | nvidia/nemotron-3-ultra-550b-a55b（預設） | `--llm-provider nvidia`；可經 `NVIDIA_SLIDES_MODEL`/`NVIDIA_ZETTEL_MODEL` 或 `--model` 覆寫。NVIDIA 會定期停用模型（llama-3.1-8b、nemotron-3-super 已 410），預設值集中於 `slide_maker._NVIDIA_DEFAULT_MODEL` |

---

## 開發規範

### 新增功能

1. 在 `src/` 中實作模組
2. 在 `pyproject.toml` 中定義 CLI 入口（如需要）
3. 更新 `README.md` / `README.en.md`（指令總覽）

### Citekey 規範

- 預設格式: `Author-Year`（如 `Barsalou-1999`）
- 支援 `--citekey` 手動傳入（Zotero bib 場景）
- 無 bib 檔時走 DOI / CrossRef 自動解析

### 輸出規範

```
output/
├── slides/
│   └── {citekey}_{date}.md
└── zettelkasten_notes/
    └── zettel_{citekey}_{date}_{model}/
        ├── zettel_index.md
        └── zettel_cards/
            ├── {citekey}-001.md
            ├── {citekey}-001.grounding.json   # grounding sidecar（provenance）
            ├── ...
            └── _needs_cjk_check/              # CJK 定位不到、隔離待審的卡片
                ├── {citekey}-cjk-001.md
                └── {citekey}-cjk-001.grounding.json
```

### Grounding gate（P3，預設啟用）

Zettel 生成在寫檔前驗證每張卡片的「核心」能否**逐字回溯**原文：

- **定位到** → 保留，並以原文 span 修正空格/換行連字；旁存 `{card_id}.grounding.json`（verdict、coverage、char_offset、來源指紋）。
- **定位不到** → **抹除**（不落地、不入庫）。
- **中文定位不到**（CJK，多為 CID glyph 抽取失敗）→ **隔離**至 `_needs_cjk_check/` 待人工審，不 erase 也不混入正常卡。

關閉：`uv run zettel ... --no-ground`；MCP `generate_zettel` 傳 `ground=false`。
`ZettelResult` 回報 `grounded` / `erased` / `flagged`。normalize 規則須與 vault `quote_check.py` 逐字同步（跨 repo 無 CI 強制）。

---

## 筆記 App 整合

本工具輸出純 Markdown，可整合任何支援 Markdown 的筆記系統。

```
Claude Lit Workflow          筆記 App（Obsidian / ProgramVerse / 其他）
────────────────────         ──────────────────────────────────────────
output/slides/*.md      →   簡報筆記（Obsidian Slides Extended）
output/zettelkasten_notes/
        └──► 匯入腳本  →    Annotation / Zettelkasten 資料夾
```

---

**版本**: 0.12.0
**更新日期**: 2026-12-16（全人工卡片與顏色規則、分章節 PDF，見 openspec/changes/archive/2026-12-16-human-written-cards、2026-12-16-chapter-pdf-attachments）
