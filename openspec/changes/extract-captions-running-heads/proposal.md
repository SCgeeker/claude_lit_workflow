# Proposal: extract-captions-running-heads

## Why

PR 3（`add-zotero-reading-flow`）實測時，Beller-2025 的畫線候選三次都輸出殘句 `predictions. matches the fine-grained structure…`。本機量測（2026-12-12）發現：

- 完整句「The IPE consistently ｜ matches the fine-grained structure of…」跨在第 8、9 頁之間。
- 兩段中間夾著頁首（與正文同字型、同字級）和 Figure 2 的圖說（同字級 11.96pt，斜體 LMRoman12-Italic；標籤 `Figure 2` 是獨立一行粗體）。
- 依字級分離旁文的規則（`730d08c`）對這篇無效。本機原型證實：要移走圖說與頁首，**並把旁文放到全文末**，完整句才會得到 EXACT。

## What Changes

- **圖表標題辨識**：整行只有標籤（`^(Figure|Fig\.|Table)\s+[A-Z]?\d+[A-Za-z]?[.:]?$`）時起算，往下收與第一行說明同字型、同字級的連續行；遇到字型改變，或行距超過第一個行距的 1.3 倍就停。不只靠斜體判斷。
- **頁首頁尾辨識**：每頁頂端／底端 10% 內的第一行／最後一行，忽略數字後若在 ≥2 頁重複，就移走。
- **旁文放全文末**：`extract_pages` 回傳的全文為各頁正文依序相接，之後才是各頁旁文（頁首頁尾、圖表標題、小字）。相鄰兩頁正文直接相接。
- **頁碼區段表**：`extract_pages` 改回傳 `[(起點, 頁碼)]`，旁文仍對應回原頁；`page_of` 相容舊式的各頁起點列表。
- 既有字級規則保留（處理圖內文字與小字圖說）。

## Impact

- 修改：`api/zotero.py`（`region_text`、`page_text`、`extract_pages`、`page_of`，新增 `caption_char_keys`、`running_heads`）
- 測試：`tests/unit/test_zotero.py` 新增跨頁句、頁首、同字級斜體圖說、「Figure 3 illustrates」正文保留的回歸測試
- 限制：
  - 標籤與說明同行（`Figure 1. 說明…`）不會命中，以免誤抓以「Figure 3 illustrates…」開頭的正文。
  - 標題後的表格內容不會一起移走。
  - 旁文排在全文末，超過 120000 字元的長文送進 prompt 時，旁文可能被截掉（比對仍用全文）。
- 規格：以 `MODIFIED` 修改 `add-zotero-reading-flow` 的「旁文不切斷正文」（旁文由「該區域正文之後」改為「全文末」，並納入圖表標題與頁首頁尾）。須在 `add-zotero-reading-flow` archive 之後再 archive 本 change。
