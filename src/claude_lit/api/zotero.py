# -*- coding: utf-8 -*-
"""Zotero 整合 API：簡報摘要回寫、畫線候選提示、由實際畫線生成卡片

三個功能對應「先在 Zotero reader 畫線，再轉成卡片」的閱讀流程：

1. `save_slides_note`：把簡報摘要存成該書目的 Zotero 子筆記（generate_slides 呼叫）
2. `generate_highlight_guide`：列出值得畫線的原文段落，逐字比對 PDF 後才輸出
3. `generate_zotero_cards`：讀 Zotero 標注（畫線＋筆記）→ 每條一張 Markdown 卡片，
   引文就是使用者畫的原文，不經 LLM

呈現（print）不在此層；進度以 ProgressEvent 回報。
"""

import html
import json
import logging
import os
import re
from bisect import bisect_right
from collections import Counter
from dataclasses import dataclass
from html.parser import HTMLParser
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import yaml
from jinja2 import Template

from claude_lit.checkers.grounding_checker import ground_card
from claude_lit.integrations.zotero_client import (
    ZoteroClient,
    ZoteroClientError,
    open_pdf_link,
)
from claude_lit.resource_loader import resolve_resource

from .abstract_guide import (
    PREFERRED,
    ROLES,
    SENTENCE_BREAK,
    AbstractInfo,
    after_heading,
    cut_spans,
    find_abstract,
    is_abbreviation,
    mask_spans,
    parse_refs,
    parse_section,
    references_spans,
    section_at,
    section_index,
    split_labels,
)
from .errors import ExtractionError, LLMGenerationError, ProviderUnavailableError, ZoteroError
from .models import (
    AbstractSentence,
    HighlightCandidate,
    HighlightGuideRequest,
    HighlightGuideResult,
    ZoteroCardsRequest,
    ZoteroCardsResult,
)
from .pdf_layout import (
    PageLayout,
    analyze_page,
    contains_center,
    detect_draft,
    find_gutters,
    in_any,
    is_scanned_pdf,
    page_signature,
)
from .progress import ProgressCallback, ProgressEvent
from .vault_profiles import get_profile, resolve_base, vault_name, vault_root

logger = logging.getLogger("claude_lit_workflow.api.zotero")

SUMMARY_TAG = "claude-lit/summary"
HIGHLIGHT_GUIDE_TAG = "claude-lit/highlight-guide"
NOTES_SLIDES_TAG = "claude-lit/notes-slides"   # 筆記轉簡報；與摘要筆記分開，互不覆寫
# 與 zettel 相同的上限（api.prompts._ZETTEL_MAX_CHARS）：整篇論文含討論都能進入挑選範圍
_GUIDE_MAX_CHARS = 120000
_ILLEGAL_FILENAME_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')

# Zotero reader 預設標注色盤
ZOTERO_COLORS = {
    "#ffd400": "yellow",
    "#ff6666": "red",
    "#5fb236": "green",
    "#2ea8e5": "blue",
    "#a28ae5": "purple",
    "#e56eee": "magenta",
    "#f19837": "orange",
    "#aaaaaa": "gray",
}


def _rgb(hex_color: str) -> Optional[Tuple[int, int, int]]:
    h = hex_color.lstrip("#")
    if len(h) == 3:
        h = "".join(ch * 2 for ch in h)
    if not re.fullmatch(r"[0-9a-f]{6}", h):
        return None
    return int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)


def color_name(hex_color: Optional[str]) -> str:
    """標注色 → 色名；不在 Zotero 色盤的自訂色對應到最接近的色名（RGB 距離）。"""
    c = (hex_color or "").strip().lower()
    if not c:
        return "none"
    if not c.startswith("#"):
        c = "#" + c
    if c in ZOTERO_COLORS:
        return ZOTERO_COLORS[c]
    rgb = _rgb(c)
    if rgb is None:
        return c.lstrip("#")
    return min(
        ZOTERO_COLORS.items(),
        key=lambda kv: sum((a - b) ** 2 for a, b in zip(rgb, _rgb(kv[0]))),
    )[1]


def _safe_filename(name: str, max_len: int = 80) -> str:
    cleaned = _ILLEGAL_FILENAME_CHARS.sub("_", name).strip(". ")
    return cleaned[:max_len] or "untitled"


# ── Zotero 來源解析 ───────────────────────────────────────────────────────────


@dataclass
class ZoteroSource:
    item: Dict[str, Any]
    item_key: str
    title: str
    cite_key: Optional[str]
    attachments: List[Dict[str, Any]]
    pdf_path: Optional[Path] = None
    # 實際處理的 PDF 附件：使用者指定的附件（選章節 PDF、在閱讀器執行），或書目唯一的 PDF
    attachment: Optional[Dict[str, Any]] = None
    attachment_selected: bool = False   # 使用者明確指定了附件

    @property
    def multi_pdf(self) -> bool:
        return len(self.attachments) > 1

    @property
    def attachment_key(self) -> Optional[str]:
        return self.attachment["key"] if self.attachment else None

    @property
    def pdf_name(self) -> Optional[str]:
        return attachment_name(self.attachment) if self.attachment else None

    @property
    def label(self) -> str:
        """標題；書目有多個 PDF 時附上所用的 PDF（如「書名（Poldrack-2026 1.pdf）」）。"""
        if self.multi_pdf and self.pdf_name:
            return f"{self.title}（{self.pdf_name}）"
        return self.title


def attachment_name(att: Dict[str, Any]) -> str:
    """附件顯示名稱：檔名優先（章節 PDF 的附件標題常都是「Full Text PDF」）。"""
    return (att.get("filename") or att.get("title") or att.get("key") or "").strip()


def _zotero_call(fn, *args, **kwargs):
    try:
        return fn(*args, **kwargs)
    except ZoteroClientError as e:
        raise ZoteroError(str(e), hint=e.hint) from e


def _multi_pdf_error(title: str, attachments: List[Dict[str, Any]]) -> ZoteroError:
    names = [attachment_name(a) for a in attachments]
    shown = "、".join(names[:8]) + (f" 等 {len(names)} 個" if len(names) > 8 else "")
    return ZoteroError(
        f"「{title}」有 {len(names)} 個 PDF 附件：{shown}",
        hint="請改選要處理的 PDF 附件（例如某一章），或在該 PDF 的閱讀器中執行；CLI 可直接傳附件的 key",
    )


def resolve_zotero_source(
    ref: str, client: ZoteroClient, *, need_pdf_path: bool = True
) -> ZoteroSource:
    """item key / select 連結 / citekey → 書目、PDF 附件、本機 PDF 路徑、citekey。

    ref 是 PDF 附件（或其畫線）時只用該附件；檔案不在本機或不是 PDF 即報錯，不改用其他附件。
    ref 是書目時：只有一個 PDF 就用它；有多個 PDF 且需要 PDF 路徑時報錯並列出附件（不猜）。
    """
    item, selected = _zotero_call(client.resolve_ref, ref)
    if selected is not None and selected is item:   # 獨立附件，沒有書目
        raise ZoteroError(
            f"附件「{attachment_name(selected)}」不屬於任何書目",
            hint="請先在 Zotero 為它建立上層書目（右鍵 → 從附件建立上層條目）",
        )
    key = item["key"]
    attachments = _zotero_call(client.pdf_attachments, key)
    src = ZoteroSource(
        item=item,
        item_key=key,
        title=item.get("title") or key,
        cite_key=_zotero_call(client.citekey, item),
        attachments=attachments,
    )
    if selected is not None:
        if selected.get("contentType") != "application/pdf":
            raise ZoteroError(
                f"指定的附件「{attachment_name(selected)}」不是 PDF（{selected.get('contentType') or '未知類型'}）",
                hint="請選 PDF 附件，或選書目",
            )
        src.attachment, src.attachment_selected = selected, True
    elif len(attachments) == 1:
        src.attachment = attachments[0]
    if need_pdf_path:
        if not attachments and src.attachment is None:
            raise ZoteroError(
                f"「{src.title}」沒有 PDF 附件", hint="請先在 Zotero 為此書目加入 PDF"
            )
        if src.attachment is None:
            raise _multi_pdf_error(src.title, attachments)
        src.pdf_path = _zotero_call(client.attachment_path, src.attachment)
        if src.pdf_path is None:
            raise ZoteroError(
                f"找不到「{src.label}」的 PDF 檔案位置",
                hint="在 .env 設定 ZOTERO_DATA_DIR（Zotero 資料目錄，內含 storage/），或確認檔案已下載到本機",
            )
    return src


# ── 1a：簡報摘要 → Zotero 子筆記 ───────────────────────────────────────────────

_BULLET_PAT = re.compile(r"^\s*(?:[•\-\*·]|\d+[.)])\s+")
_BOLD_PAT = re.compile(r"\*\*(.+?)\*\*")


# LaTeX：$$...$$（區塊）與 $...$（行內）。行內需含 LaTeX 特徵或為單一字母，避免誤吃金額
_DISPLAY_MATH = re.compile(r"\$\$(.+?)\$\$", re.DOTALL)
_INLINE_MATH = re.compile(r"(?<![\\$])\$(?!\s)([^$\n]+?)(?<!\s)\$(?!\d)")
_LATEX_HINT = re.compile(r"[\\^_{}=<>±×≤≥≈]|^[A-Za-z]$")


def _inline(text: str) -> str:
    """純文字 → 筆記 HTML：跳脫、粗體，LaTeX 轉成 Zotero 筆記的數學節點。

    Zotero 筆記以 <span class="math">$…$</span>（行內）與 <pre class="math">$$…$$</pre>（區塊）
    儲存數學式，寫入後即渲染，不必在 Zotero 內手動轉換。
    """
    maths: List[str] = []

    def stash(markup: str) -> str:
        maths.append(markup)
        return f"\x00{len(maths) - 1}\x00"

    def display(m):
        return stash(f'<pre class="math">$${html.escape(m.group(1).strip())}$$</pre>')

    def inline(m):
        body = m.group(1)
        if not _LATEX_HINT.search(body):
            return m.group(0)
        return stash(f'<span class="math">${html.escape(body)}$</span>')

    text = _DISPLAY_MATH.sub(display, text.strip())
    text = _INLINE_MATH.sub(inline, text)
    out = _BOLD_PAT.sub(r"<strong>\1</strong>", html.escape(text))
    return re.sub("\x00(\\d+)\x00", lambda m: maths[int(m.group(1))], out)


def slides_to_note_html(title: str, slides: List[Dict[str, str]], *, provider: str = "",
                        heading: str = "簡報摘要") -> str:
    """把 parse_slides 的結果轉成 Zotero 筆記 HTML（標題頁略過，每張投影片一節）。"""
    stamp = datetime.now().strftime("%Y-%m-%d")
    parts = [
        f"<h1>{html.escape(heading)}：{html.escape(title)}</h1>",
        f"<p><em>claude-lit 生成 · {stamp}{' · ' + html.escape(provider) if provider else ''}"
        f"（AI 產出，請對照原文）</em></p>",
    ]
    for s in slides:
        if s.get("type") == "title":
            continue
        heading = re.sub(r"^投影片\s*\d+\s*", "", s.get("title", "")).strip() or s.get("title", "")
        body = s.get("content", "")
        # 跨行的 $$…$$ 先併成一行，才能整塊轉成數學節點
        body = _DISPLAY_MATH.sub(lambda m: "$$" + " ".join(m.group(1).split()) + "$$", body)
        lines = [ln for ln in body.splitlines() if ln.strip()]
        sub_title = None
        if lines and re.match(r"^\s*標題[：:]", lines[0]):
            sub_title = re.sub(r"^\s*標題[：:]\s*", "", lines.pop(0))
        lines = [ln for ln in lines if not re.match(r"^\s*內容[：:]\s*$", ln)]
        parts.append(f"<h2>{_inline(sub_title or heading)}</h2>")
        # 依原順序輸出：連續條列併成一個 <ul>；獨立數學式自成區塊，不包在 <p> 裡
        bullets: List[str] = []

        def flush():
            if bullets:
                parts.append("<ul>" + "".join(f"<li>{b}</li>" for b in bullets) + "</ul>")
                bullets.clear()

        for ln in lines:
            if _BULLET_PAT.match(ln):
                bullets.append(_inline(_BULLET_PAT.sub("", ln)))
                continue
            flush()
            rendered = _inline(ln)
            parts.append(rendered if rendered.startswith("<pre") else f"<p>{rendered}</p>")
        flush()
    return "\n".join(parts)


# ── 生成筆記的重跑：沒被人改過才覆寫 ─────────────────────────────────────────


def _note_state_path() -> Path:
    base = os.getenv("CLAUDE_LIT_STATE_DIR")
    return (Path(base) if base else Path.home() / ".claude_lit") / "zotero_notes.json"


def _load_note_state() -> Dict[str, Any]:
    path = _note_state_path()
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _save_note_state(state: Dict[str, Any]) -> None:
    path = _note_state_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
    except OSError as e:  # 記錄失敗只影響下次能否覆寫，不中斷
        logger.warning("無法寫入筆記狀態檔 %s：%s", path, e)


def note_text_hash(note_html: str) -> str:
    """筆記正規化後純文字的雜湊：忽略 HTML 結構與空白差異（如 Zotero 編輯器重存加上的外層 div）。"""
    import hashlib

    text, _ = note_html_to_text(note_html or "")
    return hashlib.sha256(" ".join(text.split()).encode("utf-8")).hexdigest()


def _unchanged_since_write(note: Dict[str, Any], rec: Dict[str, Any]) -> bool:
    """本工具寫入後沒被人改過：版本號相同，或版本號不同但文字雜湊相同（只是編輯器重存）。"""
    if note.get("version") == rec.get("version"):
        return True
    h = rec.get("text_hash")
    return bool(h) and note_text_hash(note.get("note") or "") == h


def upsert_generated_note(
    client: ZoteroClient, item_key: str, note_html: str, tag: str,
    *, sources: Optional[List[str]] = None, attachment: Optional[str] = None, multi_pdf: bool = False,
) -> Tuple[str, bool]:
    """寫入工具生成的筆記；回傳 (筆記 key, 是否為覆寫)。

    本工具上次寫入的同類筆記（同書目、同標籤）若版本號仍與當時相同，表示沒被人改過，
    就直接覆寫；改過、找不到紀錄或 Zotero 拒絕（412）時一律另建新筆記，不動人改過的內容。
    寫入後的版本號記在 ~/.claude_lit/zotero_notes.json（可用 CLAUDE_LIT_STATE_DIR 改位置）。
    sources：產生此筆記的來源筆記 key（筆記轉簡報用）；來源不同時不覆寫、另建新筆記，
    來源筆記本身也絕不被覆寫。
    attachment：產生此筆記所用的 PDF 附件 key；只覆寫同一附件的筆記（分章節的書，各章各一則）。
    舊紀錄沒有附件 key 時，書目有多個 PDF（multi_pdf）就不覆寫、另建新筆記。
    """
    state = _load_note_state()
    notes = _zotero_call(client.children, item_key, item_type="note")
    for note in notes:
        rec = state.get(note.get("key", ""))
        tags = {t.get("tag") for t in note.get("tags") or []}
        if not rec or tag not in tags or rec.get("tag") != tag:
            continue
        if sources is not None and (note.get("key") in sources or rec.get("sources") != sources):
            continue
        if attachment is not None:
            if rec.get("attachment") is not None and rec["attachment"] != attachment:
                continue  # 另一個 PDF（另一章）的筆記
            if rec.get("attachment") is None and multi_pdf:
                continue  # 舊紀錄不知道用哪個 PDF，不冒險覆寫
        if not _unchanged_since_write(note, rec):
            continue  # 人改過
        # 以目前版本號送出（Zotero 編輯器重存只改版本、不改文字時也能覆寫）
        if _zotero_call(client.update_note, note["key"], note_html, note["version"]):
            key, updated = note["key"], True
            break
    else:
        key = _zotero_call(client.create_child_note, item_key, note_html, [tag])
        updated = False
    try:
        version = _zotero_call(client.get_item, key).get("version")
    except ZoteroError:
        version = None
    if version is not None:
        state[key] = {"parent": item_key, "tag": tag, "version": version, "text_hash": note_text_hash(note_html)}
        if sources is not None:
            state[key]["sources"] = sources
        if attachment is not None:
            state[key]["attachment"] = attachment
        _save_note_state(state)
    return key, updated


def save_slides_note(
    client: ZoteroClient, item_key: str, title: str, slides: List[Dict[str, str]],
    *, provider: str = "", attachment: Optional[str] = None, multi_pdf: bool = False,
) -> Tuple[str, bool]:
    note_html = slides_to_note_html(title, slides, provider=provider)
    return upsert_generated_note(client, item_key, note_html, SUMMARY_TAG,
                                 attachment=attachment, multi_pdf=multi_pdf)


# ── Zotero 筆記 → 簡報來源 ───────────────────────────────────────────────────

GENERATED_NOTE_TAGS = (SUMMARY_TAG, HIGHLIGHT_GUIDE_TAG, NOTES_SLIDES_TAG)
_BLOCK_TAGS = {"p", "div", "blockquote", "section", "article", "figure", "figcaption", "table", "hr"}


class _NoteText(HTMLParser):
    """Zotero 筆記 HTML → 純文字：保留標題層級（#）、條列（- / 1.）、數學式（$…$、$$…$$）。"""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.out: List[str] = []
        self.lists: List[List[Any]] = []   # [標籤, 下一個編號]
        self.pre = 0
        self.images = 0

    def _break(self, n: int = 2):
        self.out.append("\n" * n)

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if re.fullmatch(r"h[1-6]", tag):
            self._break()
            self.out.append("#" * int(tag[1]) + " ")
        elif tag in _BLOCK_TAGS:
            self._break()
        elif tag == "br":
            self._break(1)
        elif tag in ("ul", "ol"):
            self.lists.append([tag, 1])
        elif tag == "li":
            depth = max(len(self.lists), 1)
            kind = self.lists[-1] if self.lists else ["ul", 1]
            mark = f"{kind[1]}. " if kind[0] == "ol" else "- "
            if kind[0] == "ol":
                kind[1] += 1
            self._break(1)
            self.out.append("  " * (depth - 1) + mark)
        elif tag == "pre":
            self.pre += 1
            self._break()
        elif tag == "img":
            self.images += 1
        elif tag in ("strong", "b"):
            self.out.append("**")
        elif tag == "tr":
            self._break(1)
        elif tag in ("td", "th"):
            self.out.append(" | ")

    def handle_endtag(self, tag):
        if re.fullmatch(r"h[1-6]", tag) or tag in _BLOCK_TAGS:
            self._break()
        elif tag in ("ul", "ol"):
            if self.lists:
                self.lists.pop()
            self._break(1)
        elif tag == "pre":
            self.pre = max(self.pre - 1, 0)
            self._break()
        elif tag in ("strong", "b"):
            self.out.append("**")

    def handle_data(self, data):
        self.out.append(data if self.pre else re.sub(r"\s+", " ", data))

    def text(self) -> str:
        raw = "".join(self.out).replace("****", "")
        lines = [ln.rstrip() for ln in raw.split("\n")]
        # 行首的多餘空白（條列縮排以外）去掉
        lines = [ln if re.match(r"^ *(?:- |\d+\. )", ln) else ln.strip() for ln in lines]
        text = "\n".join(lines)
        return re.sub(r"\n{3,}", "\n\n", text).strip()


def note_html_to_text(note_html: str) -> Tuple[str, int]:
    """回傳 (純文字, 圖片數)。"""
    parser = _NoteText()
    parser.feed(note_html or "")
    parser.close()
    return parser.text(), parser.images


@dataclass
class NoteSource:
    """一則來源筆記與它所屬的書目。"""

    key: str
    parent_key: Optional[str]
    label: str          # 出處：作者 (年份). 題名；獨立筆記為筆記標題
    title: str          # 書目題名（獨立筆記為筆記第一行）
    html: str = ""      # 筆記原始 HTML（筆記轉摘要解析畫線引文用）
    generated: bool = False   # 本工具產生的筆記（帶 GENERATED_NOTE_TAGS），筆記轉摘要標為「AI 摘要」


@dataclass
class NotesInput:
    title: str
    text: str
    note_keys: List[str]
    parent_key: Optional[str]          # 第一個有書目的筆記所屬書目（存成 Zotero 筆記的位置）
    warnings: List[str]
    sources: List[NoteSource]
    paper_count: int = 1               # 涉及的書目數（獨立筆記各算一篇）

    @property
    def multi_paper(self) -> bool:
        return self.paper_count > 1


def _is_unedited_generated(note: Dict[str, Any]) -> bool:
    """本工具產生、且寫入後沒被人改過（版本號或文字雜湊相同）；沒有寫入紀錄時保守視為未編修。"""
    tags = {t.get("tag") for t in note.get("tags") or []}
    tag = next((t for t in GENERATED_NOTE_TAGS if t in tags), None)
    if not tag:
        return False
    rec = _load_note_state().get(note.get("key", ""))
    if rec and rec.get("version") is not None:
        return _unchanged_since_write(note, rec)
    return True


def _first_author(item: Dict[str, Any]) -> str:
    authors = [c for c in item.get("creators") or [] if c.get("creatorType", "author") == "author"]
    if not authors:
        return ""
    last = authors[0].get("lastName") or authors[0].get("name") or ""
    if len(authors) == 2:
        last += " & " + (authors[1].get("lastName") or authors[1].get("name") or "")
    elif len(authors) > 2:
        last += " et al."
    return last


def paper_label(item: Dict[str, Any]) -> str:
    """出處標題：作者 (年份). 題名。"""
    author, year, title = _first_author(item), _year(item), item.get("title") or item.get("key", "")
    head = " ".join(x for x in (author, f"({year})" if year else "") if x)
    return f"{head}. {title}" if head else title


def read_zotero_notes(refs: List[str], client: ZoteroClient) -> NotesInput:
    """讀取一則或多則 Zotero 筆記（依指定順序），轉成簡報來源文字。不讀 PDF。

    筆記來自多篇論文時，主題列出所有論文，每篇的筆記前加上出處標題（作者、年份、題名），
    同一篇的筆記排在一起（依各篇第一則筆記的選取順序）。

    Raises:
        ZoteroError: key 無效、不是筆記，或筆記沒有文字
    """
    from claude_lit.integrations.zotero_client import parse_item_ref

    texts: Dict[str, List[str]] = {}
    order: List[str] = []          # 各篇（書目 key 或獨立筆記 key）首次出現的順序
    sources: List[NoteSource] = []
    keys: List[str] = []
    warnings: List[str] = []
    parents: Dict[str, Dict[str, Any]] = {}
    for ref in refs:
        key = parse_item_ref(ref)
        if not key:
            raise ZoteroError(
                f"「{ref}」不是 Zotero 筆記的 key",
                hint="請給 8 碼的筆記 key 或 zotero://select 連結（在 Zotero 選取筆記後執行右鍵動作即可）",
            )
        if key in keys:
            continue
        note = _zotero_call(client.get_item, key)
        if note.get("itemType") != "note":
            raise ZoteroError(
                f"{key} 不是筆記（類型：{note.get('itemType') or '未知'}）",
                hint="請選取 Zotero 筆記；要從書目的 PDF 產生簡報請改用 --zotero",
            )
        text, images = note_html_to_text(note.get("note") or "")
        if not text.strip():
            raise ZoteroError(f"筆記 {key} 沒有文字內容", hint="請先在筆記中寫下內容，或改選其他筆記")
        if images:
            warnings.append(f"筆記 {key} 含 {images} 張圖片，無法讀取，輸出不含圖片內容")
        if _is_unedited_generated(note):
            warnings.append(
                f"筆記 {key} 是本工具產生、尚未編修的筆記；摘要的摘要會放大錯誤，建議先對照原文編修再使用"
            )
        parent = note.get("parentItem")
        first_line = text.splitlines()[0].lstrip("#").strip()
        if parent and parent not in parents:
            try:
                parents[parent] = _zotero_call(client.get_item, parent)
            except ZoteroError:
                parents[parent] = {"key": parent}
        generated = bool({t.get("tag") for t in note.get("tags") or []} & set(GENERATED_NOTE_TAGS))
        if parent:
            item = parents[parent]
            src = NoteSource(key, parent, paper_label(item), item.get("title") or first_line or key,
                             note.get("note") or "", generated)
        else:
            src = NoteSource(key, None, first_line or key, first_line or key, note.get("note") or "", generated)
        group = parent or key
        if group not in texts:
            texts[group] = []
            order.append(group)
        texts[group].append(text)
        sources.append(src)
        keys.append(key)

    by_group = {s.parent_key or s.key: s for s in reversed(sources)}   # 各篇第一則筆記
    parent_key = next((s.parent_key for s in sources if s.parent_key), None)
    if len(order) == 1:
        title = sources[0].title
        body = "\n\n---\n\n".join(texts[order[0]])
    else:
        title = "；".join(by_group[g].label for g in order)
        body = "\n\n".join(
            f"# 論文 {i}：{by_group[g].label}\n\n" + "\n\n---\n\n".join(texts[g])
            for i, g in enumerate(order, 1)
        )
    return NotesInput(title, body, keys, parent_key, warnings, sources, len(order))


def notes_slides_html(title: str, slides: List[Dict[str, str]], notes: "NotesInput",
                      *, provider: str = "") -> str:
    """筆記轉簡報的 Zotero 筆記：簡報內容之後列出來源筆記與論文。"""
    body = slides_to_note_html(title, slides, provider=provider, heading="簡報（由筆記產生）")
    items = "".join(
        f"<li>{html.escape(s.label)}（筆記 {html.escape(s.key)}）</li>" for s in notes.sources
    )
    return body + f"\n<h2>來源筆記</h2>\n<ul>{items}</ul>"


def save_notes_slides_note(
    client: ZoteroClient, notes: "NotesInput", title: str, slides: List[Dict[str, str]],
    *, provider: str = "",
) -> Tuple[Optional[str], bool, Optional[str]]:
    """存成第一個有書目的來源筆記所屬書目的子筆記。回傳 (筆記 key, 是否覆寫, 警告)。

    使用獨立標籤，不覆寫摘要筆記；只在來源筆記相同且上次產生的筆記沒被編修時覆寫，
    其餘情況另建新筆記。來源筆記本身不會被修改。
    """
    if not notes.parent_key:
        return None, False, "來源都是獨立筆記（沒有所屬書目），只產生簡報檔，未存成 Zotero 筆記"
    note_html = notes_slides_html(title, slides, notes, provider=provider)
    key, updated = upsert_generated_note(
        client, notes.parent_key, note_html, NOTES_SLIDES_TAG,
        sources=list(notes.note_keys),
    )
    return key, updated, None


# ── 1b：畫線候選提示 ──────────────────────────────────────────────────────────


# pdfplumber 預設 x_tolerance=3 會吞掉窄字距排版的詞間空格；調小以保留空格
_X_TOLERANCE = 1.5
def find_gutter(words: List[Dict[str, Any]], width: float) -> Optional[float]:
    """雙欄頁的欄間位置；不是雙欄回 None（相容舊介面，判定規則見 pdf_layout.find_gutters）。"""
    gutters, _ = find_gutters(words, width)
    return gutters[0] if len(gutters) == 1 else None


# 比正文字級小這麼多（pt）的字視為圖說、註腳、頁首等「旁文」
_SMALL_FONT_DELTA = 0.75
_SMALL_FONT_MAX_SHARE = 0.3

# 圖表標題：整行只有標籤（如「Figure 2」「Fig. 3a:」「Table S1.」）
_CAPTION_LABEL = re.compile(r"^(?:Figure|Fig\.|Table)\s+[A-Z]?\d+[A-Za-z]?[.:]?$")
_CAPTION_SPACING_RATIO = 1.3
# 頁首頁尾：頁面頂端／底端這個比例內的行才列入候選
_MARGIN_SHARE = 0.1

PageMap = List[Tuple[int, int]]  # [(全文起始位置, 頁碼)]，依起始位置排序


def _size_bucket(char: Dict[str, Any]) -> float:
    return round(float(char.get("size", 0)) * 2) / 2


def _char_key(c: Dict[str, Any]) -> Tuple[float, float, str]:
    return (round(float(c["x0"]), 2), round(float(c["top"]), 2), c.get("text", ""))


def _line_font(line: Dict[str, Any]) -> Tuple[str, float]:
    chars = [c for c in line.get("chars", []) if (c.get("text") or "").strip()]
    if not chars:
        return ("", 0.0)
    return Counter((c.get("fontname", ""), _size_bucket(c)) for c in chars).most_common(1)[0][0]


def _text_lines(region) -> List[Dict[str, Any]]:
    try:
        return region.extract_text_lines(return_chars=True, x_tolerance=_X_TOLERANCE)
    except Exception:  # 舊版 pdfplumber 或特殊頁面：不做行層級辨識
        return []


def caption_char_keys(region) -> set:
    """圖表標題的字：標籤行，加上其後與第一行說明同字型同字級、行距一致的連續行。

    標籤必須獨佔一行，避免把「Figure 3 illustrates …」開頭的正文當成圖說。
    """
    lines = _text_lines(region)
    keys: set = set()
    i = 0
    while i < len(lines):
        if not _CAPTION_LABEL.match((lines[i].get("text") or "").strip()):
            i += 1
            continue
        block = [lines[i]]
        j = i + 1
        if j < len(lines):
            font = _line_font(lines[j])
            block.append(lines[j])
            spacing = None
            k = j + 1
            while k < len(lines) and _line_font(lines[k]) == font:
                gap = float(lines[k]["top"]) - float(lines[k - 1]["top"])
                if spacing is None:
                    spacing = gap
                elif gap > _CAPTION_SPACING_RATIO * spacing:
                    break
                if gap <= 0:
                    break
                block.append(lines[k])
                k += 1
            j = k
        for ln in block:
            keys.update(_char_key(c) for c in ln.get("chars", []))
        i = j
    return keys


def _margin_lines(page) -> List[Dict[str, Any]]:
    """頁面最上與最下的一行（在頁緣 _MARGIN_SHARE 範圍內者）。"""
    lines = _text_lines(page)
    if not lines:
        return []
    h = float(page.height)
    out = []
    if float(lines[0]["top"]) < h * _MARGIN_SHARE:
        out.append(lines[0])
    if len(lines) > 1 and float(lines[-1]["bottom"]) > h * (1 - _MARGIN_SHARE):
        out.append(lines[-1])
    return out


def _margin_signature(text: str) -> str:
    return re.sub(r"\d+", "#", " ".join((text or "").split())).lower()


def running_heads(pages) -> List[set]:
    """跨頁重複的頁首頁尾（忽略頁碼數字）→ 每頁要移走的字。"""
    per_page = [_margin_lines(p) for p in pages]
    counts = Counter(
        sig for lines in per_page for sig in {_margin_signature(ln.get("text")) for ln in lines} if sig
    )
    result = []
    for lines in per_page:
        keys: set = set()
        for ln in lines:
            if counts[_margin_signature(ln.get("text"))] >= 2:
                keys.update(_char_key(c) for c in ln.get("chars", []))
        result.append(keys)
    return result


def region_text(
    region, remove: Optional[set] = None, body_size: Optional[float] = None
) -> Tuple[str, str]:
    """抽取一個區域（整頁或單欄），回傳 (正文, 旁文)。

    旁文包括：頁首頁尾（remove）、圖表標題、比正文主字級小的字（圖內文字、註腳）。
    插在句子中間的旁文若照位置抽取，會把正文句子切斷；分開後兩者都保留，旁文仍可比對。
    小字占比過高時視為版面特殊，只移走頁首頁尾與圖表標題。
    body_size：正文字級；分區抽取時由整頁決定，避免只有圖內小字的區域把小字當正文。
    """
    aside_keys = set(remove or ()) | caption_char_keys(region)
    chars = [c for c in region.chars if (c.get("text") or "").strip()]
    if not chars:
        return region.extract_text(x_tolerance=_X_TOLERANCE) or "", ""
    if body_size is None:
        sizes = Counter(_size_bucket(c) for c in chars if _char_key(c) not in aside_keys)
        body_size = sizes.most_common(1)[0][0] if sizes else None
    small = {
        _char_key(c) for c in chars
        if body_size is not None and _size_bucket(c) < body_size - _SMALL_FONT_DELTA
    }
    if small and len(small) / len(chars) <= _SMALL_FONT_MAX_SHARE:
        aside_keys |= small

    if not aside_keys:
        return region.extract_text(x_tolerance=_X_TOLERANCE) or "", ""

    def is_aside(obj) -> bool:
        return obj.get("object_type") == "char" and _char_key(obj) in aside_keys

    main = region.filter(lambda o: not is_aside(o)).extract_text(x_tolerance=_X_TOLERANCE) or ""
    aside = region.filter(is_aside).extract_text(x_tolerance=_X_TOLERANCE) or ""
    return main, aside


_RULE_MIN_WIDTH = 30          # 腳註分隔線的寬度下限（pt）
_RULE_MAX_SHARE = 0.5         # 與上限（相對所在區域寬度）；更寬的多為表格線
_FOOTNOTE_TOP_SHARE = 0.35    # 分隔線須在頁面這個高度以下
_FOOTNOTE_MARK = re.compile(r"[\d*∗†‡§¶]")
_FOOTNOTE_INDENT = 20         # 標號與分隔線左端的水平距離上限（pt）


_GUTTER_WIDTH = 8             # 欄間空白的寬度下限（pt）


_LOOK_ABOVE = 60              # 往分隔線上方檢查欄邊界的高度（pt）


def _char_rows(chars: List[Dict[str, Any]]) -> List[List[Dict[str, Any]]]:
    """依高度把字分成行（容許 3pt 的基線差）。"""
    rows: List[List[Dict[str, Any]]] = []
    for c in sorted(chars, key=lambda c: float(c["top"])):
        if rows and float(c["top"]) - float(rows[-1][0]["top"]) <= 3:
            rows[-1].append(c)
        else:
            rows.append([c])
    return rows


def _crosses(c: Dict[str, Any], x0: float, x1: float) -> bool:
    return float(c["x0"]) < x1 and float(c["x1"]) > x0


def _column_limits(chars: List[Dict[str, Any]], x_from: float) -> Optional[Tuple[float, float]]:
    """分隔線以下的文字若其實分成兩欄，回傳 (欄間空白的位置, 分欄到哪個高度為止)；單欄回傳 None。

    雙欄首頁有時被判成單欄、整頁一區，不能把另一欄的正文當成腳註。頁底的頁碼與跨欄文字
    會跨過欄間，所以只看第一個跨過欄間的行以上；右側至少兩行左端對齊才算另一欄。
    """
    rows = _char_rows(chars)
    best: Optional[Tuple[float, float]] = None
    x, right = x_from, max(float(c["x1"]) for c in chars)
    while x + _GUTTER_WIDTH < right:
        end = x + _GUTTER_WIDTH
        stop, starts, left = float("inf"), [], 0
        for row in rows:
            if any(_crosses(c, x, end) for c in row):
                stop = float(row[0]["top"])
                break
            beyond = [float(c["x0"]) for c in row if float(c["x0"]) >= end]
            starts += [min(beyond)] if beyond else []
            left += any(float(c["x1"]) <= x for c in row)
        aligned = any(sum(abs(a - b) <= 2 for b in starts) >= 2 for a in starts)
        if left and aligned and (best is None or stop > best[1]):
            best = (x, stop)
        x += 2
    return best


def footnote_char_keys(page, layout: Optional[PageLayout] = None) -> set:
    """腳註的字：短的水平分隔線以下、且以上標標號開頭的文字。

    腳註字級與正文相同時無法用字級分辨，會插在跨頁的句子中間；移到旁文後句子才接得上。
    """
    keys: set = set()
    boxes = [r.bbox for r in layout.regions] if layout and layout.regions else []
    for rule in list(page.lines) + list(page.rects):
        x0, x1, top, bottom = (float(rule[k]) for k in ("x0", "x1", "top", "bottom"))
        if bottom - top > 2 or x1 - x0 < _RULE_MIN_WIDTH or top < float(page.height) * _FOOTNOTE_TOP_SHARE:
            continue
        center = {"x0": x0, "x1": x1, "top": top, "bottom": bottom}
        box = next((b for b in boxes if contains_center(center, b)), tuple(float(v) for v in page.bbox))
        if x1 - x0 > _RULE_MAX_SHARE * (box[2] - box[0]):
            continue
        below = [c for c in page.chars if (c.get("text") or "").strip() and float(c["top"]) >= top - 1
                 and box[0] <= (float(c["x0"]) + float(c["x1"])) / 2 <= box[2]
                 and (float(c["top"]) + float(c["bottom"])) / 2 <= box[3]]
        # 腳註分隔線從欄的左緣開始，左側應是頁邊或欄間空白。表格線、圖的格線與分數線在行中間，
        # 上方或緊接的下一行會有文字跨過這道空白。
        edge = (x0 - _GUTTER_WIDTH, x0 - 1)
        if any(_crosses(c, *edge) for c in page.chars
               if (c.get("text") or "").strip() and top - _LOOK_ABOVE <= float(c["top"]) < top - 1):
            continue
        # 下方遇到跨過空白的行（置中頁碼、跨欄文字）就停；左邊的文字屬於另一欄
        stop = next((float(row[0]["top"]) for row in _char_rows(below) if any(_crosses(c, *edge) for c in row)),
                    float("inf"))
        below = [c for c in below if float(c["x0"]) >= x0 - 1 and float(c["top"]) < stop]
        if not below:
            continue
        limits = _column_limits(below, x1)
        if limits:
            below = [c for c in below if float(c["x0"]) < limits[0] and float(c["top"]) < limits[1] - 1]
        if not below:
            continue
        first_top = min(float(c["top"]) for c in below)
        size = Counter(_size_bucket(c) for c in below).most_common(1)[0][0]
        band = [c for c in below if float(c["top"]) < first_top + size]
        mark = min(band, key=lambda c: float(c["x0"]))
        if first_top - top <= 2.5 * size and _FOOTNOTE_MARK.fullmatch(mark["text"]) \
                and _size_bucket(mark) <= 0.85 * size and abs(float(mark["x0"]) - x0) <= _FOOTNOTE_INDENT:
            keys.update(_char_key(c) for c in below)
    return keys


def _body_size(page, remove: set) -> Optional[float]:
    sizes = Counter(
        _size_bucket(c) for c in page.chars
        if (c.get("text") or "").strip() and _char_key(c) not in remove
    )
    return sizes.most_common(1)[0][0] if sizes else None


def page_layout(page, page_index: int = 0, n_pages: int = 1, after_cover: bool = False) -> PageLayout:
    words = page.extract_words(x_tolerance=_X_TOLERANCE)
    return analyze_page(
        words, tuple(float(v) for v in page.bbox),
        page_index=page_index, n_pages=n_pages, after_cover=after_cover,
    )


def page_text(
    page, remove: Optional[set] = None, layout: Optional[PageLayout] = None
) -> Tuple[str, str]:
    """抽取單頁 (正文, 旁文)，依版面分區後照閱讀順序相接。

    全寬區（標題、摘要）先、各欄由左至右、頁中與頁底的全寬區最後；
    浮水印與稿件行號丟掉，旋轉的側邊文字移到旁文；平台封面頁整頁不輸出。
    """
    layout = layout or page_layout(page)
    if layout.cover:
        return "", ""
    if layout.simple:
        return region_text(page, remove)

    remove = set(remove or ())
    # 旋轉文字的範圍只套用在旋轉的字：範圍與正文行首重疊時不能連正文一起移走
    if layout.aside:
        remove |= {_char_key(c) for c in page.chars
                   if not c.get("upright", True) and in_any(c, layout.aside)}

    def dropped(o) -> bool:
        if layout.drop and in_any(o, layout.drop):
            return True
        return bool(layout.drop_rotated) and o.get("object_type") == "char" \
            and not o.get("upright", True) and in_any(o, layout.drop_rotated)

    base = page.filter(lambda o: not dropped(o)) if (layout.drop or layout.drop_rotated) else page
    if len(layout.regions) <= 1:
        return region_text(base, remove)

    size = _body_size(base, remove)
    mains, asides = [], []
    for region in layout.regions:
        box = region.bbox
        part = base.filter(lambda o, box=box: contains_center(o, box))
        if not any((c.get("text") or "").strip() for c in part.chars):
            continue
        m, a = region_text(part, remove, body_size=size)
        if m.strip():
            mains.append(m)
        if a.strip():
            asides.append(a)
    return "\n".join(mains), "\n".join(asides)


@dataclass
class ExtractedPDF:
    """PDF 抽取結果：全文、頁碼區段表、版面警告與各頁版面。"""

    text: str
    page_map: "PageMap"
    warnings: List[str]
    layouts: List[PageLayout]
    draft: Optional[str] = None  # 未定稿種類（Accepted Article、arXiv preprint 等）


def _page_list(pages: List[int]) -> str:
    return "、".join(str(p) for p in pages[:10]) + ("…" if len(pages) > 10 else "")


# 字型無法解碼時 pdfplumber 輸出 (cid:N)；佔比過高的 PDF 比照掃描檔停止
_CID = re.compile(r"\(cid:\d+\)")
_CID_ERROR_SHARE = 0.2
_CID_WARN_SHARE = 0.02

def undecodable_share(text: str) -> float:
    """無法解碼的字形佔全部字形的比例。

    一個 (cid:N) 算一個字形（不以其字串長度計，否則比例會被放大約 9 倍）；
    分母 = 去掉代碼與空白後的字元數 + 代碼數。
    """
    if not text:
        return 0.0
    codes = len(_CID.findall(text))
    if not codes:
        return 0.0
    readable = len(re.sub(r"\s+", "", _CID.sub("", text)))
    return codes / (readable + codes)


def _check_undecodable(text: str) -> Optional[str]:
    """佔比過高 → ExtractionError；少量 → 回傳警告文字。"""
    share = undecodable_share(text)
    if share >= _CID_ERROR_SHARE:
        raise ExtractionError(
            f"PDF 的字型無法解碼（{share:.0%} 的文字是 (cid:N) 亂碼），無法取得可用的全文",
            hint="請改用出版社的其他版本 PDF，或在 Zotero 重新下載原生 PDF",
        )
    if share >= _CID_WARN_SHARE:
        return f"PDF 有 {share:.0%} 的文字因字型無法解碼而成為 (cid:N) 亂碼，相關段落可能缺漏"
    return None


def extract_pdf(pdf_path: Path, max_pages: Optional[int] = None) -> ExtractedPDF:
    """逐頁抽取 PDF 文字（版面感知），回傳全文、頁碼區段表與版面警告。

    全文 = 各頁正文依序相接，之後才是各頁旁文（頁首頁尾、圖表標題、腳註、小字、側邊文字）。
    跨頁的句子因此不會被頁首、圖說或腳註切斷。頁碼區段表記錄每段文字的起點與所屬頁碼，
    旁文雖排在全文末，仍對應回原頁；封面頁沒有文字，但不影響其他頁的頁碼。
    max_pages：只抽前幾頁（評估腳本用）。
    掃描檔（含加了 OCR 文字層者）直接報錯，不輸出品質不明的結果。
    帶浮水印的未定稿（Accepted Article、preprint 等）只在 warnings 建議改用正式版，不阻擋。
    """
    import pdfplumber

    if is_scanned_pdf(pdf_path):
        raise ExtractionError(
            "這是掃描檔，本工具只處理可直接複製文字的 PDF",
            hint="請改用出版社的原生 PDF；OCR 文字層的品質無法保證逐字比對",
        )
    try:
        with pdfplumber.open(str(pdf_path)) as pdf:
            pages = list(pdf.pages)[:max_pages] if max_pages else list(pdf.pages)
            n = len(pdf.pages)
            layouts: List[PageLayout] = []
            for i, p in enumerate(pages):
                layouts.append(page_layout(p, i, n, after_cover=bool(layouts) and layouts[-1].cover))
            heads = running_heads(pages)
            heads = [h | footnote_char_keys(p, lay) for h, p, lay in zip(heads, pages, layouts)]
            parts = [page_text(p, heads[i], layouts[i]) for i, p in enumerate(pages)]
            draft = detect_draft([page_signature(p.chars) for p in pages])
    except Exception as e:
        raise ExtractionError(f"PDF 抽取失敗：{e}", hint="請確認 PDF 未加密且非純掃描影像") from e

    cid_warning = _check_undecodable("\n".join(m + "\n" + a for m, a in parts))

    chunks: List[str] = []
    page_map: PageMap = []
    pos = 0

    def add(text: str, page_no: int):
        nonlocal pos
        page_map.append((pos, page_no))
        chunks.append(text)
        pos += len(text) + 2  # "\n\n" 分隔

    for i, (main, _) in enumerate(parts, 1):
        add(main, i)
    for i, (_, aside) in enumerate(parts, 1):
        if aside.strip():
            add(aside, i)

    warnings: List[str] = []
    if cid_warning:
        warnings.append(cid_warning)
    if draft:
        warnings.append(draft[1])
    covers = [i for i, lay in enumerate(layouts, 1) if lay.cover]
    if covers:
        warnings.append(f"第 {_page_list(covers)} 頁判定為出版平台封面，未納入正文")
    unsure = [i for i, lay in enumerate(layouts, 1) if lay.ambiguous]
    if unsure:
        warnings.append(
            f"第 {_page_list(unsure)} 頁版面無法可靠判定，可能有欄序交錯；"
            "這些頁的文字仍保留，若斷句異常請對照 PDF"
        )
    return ExtractedPDF("\n\n".join(chunks), page_map, warnings, layouts, draft[0] if draft else None)


def extract_pages(pdf_path: Path) -> Tuple[str, PageMap]:
    """逐頁抽取 PDF 文字，回傳 (全文, 頁碼區段表)；版面警告見 extract_pdf。"""
    res = extract_pdf(pdf_path)
    return res.text, res.page_map


def page_of(offset: int, page_map) -> Optional[int]:
    """全文位置 → 頁碼。page_map 為 [(起點, 頁碼)]；也接受舊式「各頁起點」整數列表。"""
    if not page_map:
        return None
    if isinstance(page_map[0], int):
        return bisect_right(page_map, offset)  # 1-based
    starts = [s for s, _ in page_map]
    idx = bisect_right(starts, offset) - 1
    return page_map[max(idx, 0)][1]


# 分隔線：含「候選」者沿用寬鬆規則（可夾在粗體、編號或同一行內容之間）；
# 其他文字（模型偶爾寫成 ===Locate===）須獨立成行；只有等號的 ====== 不算
_CAND_SPLIT = re.compile(
    r"===[ \t]*(?:候選|CANDIDATE)[^=\n]*===|^[ \t]*===[ \t]*[^=\s][^=\n]*===[ \t\r]*$",
    re.IGNORECASE | re.MULTILINE,
)
# 結尾標記（===END=== 等）之後的說明文字不是候選
_CAND_END = re.compile(r"^[ \t]*===[ \t]*(?:END|結束|完)[ \t]*===", re.IGNORECASE | re.MULTILINE)
# 標籤前容許 1–2 個雜字（實測出現過 I類型：）
_LABEL_PREFIX = r"^\s*[^\s：:]{0,2}?"
_FIELD_PATS = {
    # 標籤後容許最多 4 個雜字（實測出現過 原文D：、原文N:）
    "quote": re.compile(_LABEL_PREFIX + r"(?:原文|Quote)[^：:\n]{0,4}[：:]\s*(.*)$", re.IGNORECASE),
    "category": re.compile(_LABEL_PREFIX + r"(?:類型|Type|Category)\s*[：:]\s*(.*)$", re.IGNORECASE),
    "refs": re.compile(_LABEL_PREFIX + r"(?:對應|Supports)\s*[：:]\s*(.*)$", re.IGNORECASE),
    "section": re.compile(_LABEL_PREFIX + r"(?:段落|Section)\s*[：:]\s*(.*)$", re.IGNORECASE),
    "reason": re.compile(_LABEL_PREFIX + r"(?:理由|Reason)\s*[：:]\s*(.*)$", re.IGNORECASE),
}


def candidate_blocks(llm_output: str) -> List[str]:
    """切出 ===候選=== 區塊（去掉空白與只有裝飾符號的區塊；===END=== 之後不算）。"""
    end = _CAND_END.search(llm_output)
    if end:
        llm_output = llm_output[:end.start()]
    return [b for b in _CAND_SPLIT.split(llm_output)[1:] if b.strip(" \t\r\n*=")]


_HAN = re.compile(r"[\u4e00-\u9fff]")
_LATIN_LINE = re.compile(r"^\s*[\"“(\[]?[A-Z][^\u4e00-\u9fff]{40,}$")
# 「原文」後面漏了冒號、直接接西文引文；或接在上一段理由的同一行
_BARE_QUOTE = re.compile(
    r"(?P<pre>[^\n]{3})?原文(?:[^：:\n]{0,4}[：:])?\s*(?=[\"“(\[]?[A-Z][^\n\u4e00-\u9fff]{40})")


def _split_inline_quotes(block: str) -> str:
    """把漏了冒號或沒有換行的「原文」整理成獨立一行的「原文：」。"""
    def fix(m):
        pre = m.group("pre") or ""
        return f"{pre}\n原文：" if pre else "原文："
    return _BARE_QUOTE.sub(fix, block)


def parse_highlight_candidates(llm_output: str) -> List[Dict[str, str]]:
    """解析 ===候選=== 區塊；欄位可跨行（續行併入上一欄）。

    - 模型有時只在第一段寫「原文：」，之後的區塊直接寫引文：區塊中第一個欄位標籤之前的
      無標籤文字，在沒有「原文」欄時視為原文。
    - 同一區塊再次出現已填過的欄位（多為漏了分隔線），從該處拆成新的一段，不覆寫前一段，
      避免類型與理由配到別段、或整段遺失。
    """
    out: List[Dict[str, str]] = []

    def emit(fields: Dict[str, str], preamble: List[str]):
        if not fields.get("quote") and preamble:
            fields["quote"] = " ".join(preamble)
        quote = fields.get("quote", "").strip().strip("「」\"“”")
        if quote:
            out.append({
                "quote": quote,
                "category": fields.get("category", "").strip().strip("[]"),
                "reason": fields.get("reason", "").strip(),
                **{k: fields[k].strip() for k in ("refs", "section") if k in fields},
            })

    for block in candidate_blocks(llm_output):
        fields: Dict[str, str] = {}
        preamble: List[str] = []
        current = None
        quote_first: Optional[bool] = None   # 這個區塊是否以原文起頭
        for line in _split_inline_quotes(block).splitlines():
            matched = False
            for name, pat in _FIELD_PATS.items():
                m = pat.match(line)
                if m:
                    if quote_first is None:
                        quote_first = name == "quote" or bool(preamble)
                    # 欄位重複 → 前一段結束。以原文起頭的區塊中，「原文」一定是新的一段：
                    # 沒有原文的殘段要捨棄，不可把它的類型與理由配給下一段
                    if name in fields or (name == "quote" and quote_first and fields):
                        emit(fields, preamble)
                        fields, preamble = {}, []
                    current = name
                    fields[name] = m.group(1).strip()
                    matched = True
                    break
            if matched or not line.strip() or re.fullmatch(r"\s*[=*]+\s*", line):
                continue  # 空行、只有等號或星號的裝飾線（如粗體分隔線殘留的 **）
            if current == "reason" and _HAN.search(fields["reason"]) and _LATIN_LINE.match(line):
                # 中文理由後面接一整行西文：漏了分隔線與標籤的下一段原文
                emit(fields, preamble)
                fields, preamble, current = {}, [line.strip()], None
            elif current:
                fields[current] = (fields[current] + " " + line.strip()).strip()
            else:
                preamble.append(line.strip())
        emit(fields, preamble)
    return out


_WORD_CHAR = re.compile(r"[\w’'\-]")


def snap_span(text: str, start: int, end: int) -> Tuple[int, int]:
    """把偏移比對到的 span 對齊詞邊界，並去掉開頭殘句。

    DRIFTED_MINOR 的滑窗 span 可能從詞中間開始（如 `pants’ predictions.`）。
    先把起訖擴到完整的詞；若開頭前 30% 內有句末標點，從下一句開始。
    """
    while start > 0 and _WORD_CHAR.match(text[start - 1]) and _WORD_CHAR.match(text[start]):
        start -= 1
    while end < len(text) and end > 0 and _WORD_CHAR.match(text[end - 1]) and _WORD_CHAR.match(text[end]):
        end += 1
    span = text[start:end]
    limit = 0.3 * len(span)
    for m in SENTENCE_BREAK.finditer(span):
        if m.end() > limit:
            break
        if span[m.start()] == "." and is_abbreviation(span, m.start()):
            continue
        start += m.end()
        break
    return start, end


_SENTENCE_REACH = 250   # 補齊句尾時最多往後延伸的字數
_ENDS_SENTENCE = re.compile(r"[.!?。！？…][\"”’')\]）」]*$")


_START_REACH = 150      # 補回句首時最多往前延伸的字數


def snap_start(text: str, start: int) -> int:
    """引文從句子中間開始（小寫開頭）時往前補到句首；附近找不到句首時維持原樣。"""
    if not text[start:start + 1].islower():
        return start
    lo = max(0, start - _START_REACH)
    before = text[lo:start + 1]
    begin = 0 if lo == 0 else None
    # 句末規則要求後面接大寫；引文本身是小寫開頭，句首必在更前面
    for m in SENTENCE_BREAK.finditer(before):
        if before[m.start()] != "." or not is_abbreviation(before, m.start()):
            begin = m.end()
    heading = after_heading(text, lo, start)
    if heading > lo and (begin is None or heading - lo > begin):
        begin = heading - lo
    if begin is None:
        return start
    lead = before[begin:-1]
    begin += len(lead) - len(lead.lstrip())
    lead = lead.strip()
    # 句首應為大寫；越過已移除的摘要（連續空白）時不補
    if not lead or not lead[0].isupper() or re.search(r" {5}", lead):
        return start
    return lo + begin


def snap_end(text: str, start: int, end: int) -> int:
    """引文停在句子中間時對齊句尾：去掉結尾剛開頭的殘句，否則延伸到該句結束。

    延伸範圍內找不到句尾，或會越過已移除的摘要（連續空白）時維持原樣。
    """
    span = text[start:end].rstrip()
    # 「(e.」後面還接著「g.」：句點在字詞或句子中間，不算句尾
    goes_on = re.match(r"[A-Za-z0-9]|\s+[a-z]", text[start + len(span):])
    if _ENDS_SENTENCE.search(span) and not goes_on \
            and not (span.endswith(".") and is_abbreviation(span, len(span) - 1)):
        return start + len(span)

    def stops(chunk: str):
        return [m for m in SENTENCE_BREAK.finditer(chunk)
                if not (chunk[m.start()] == "." and is_abbreviation(chunk, m.start()))]

    inside = stops(span)
    if inside and len(span) - inside[-1].end() <= 0.2 * len(span):
        return start + inside[-1].start() + 1
    ahead = text[start:end + _SENTENCE_REACH]
    for m in stops(ahead):
        if m.start() >= len(span):
            stop = start + m.start() + 1
            crossed = after_heading(text, end, stop) > end   # 不跨越章節標題
            return end if crossed or re.search(r" {5}", text[end:stop]) else stop
    return end


def strip_model_note(quote: str) -> Optional[str]:
    """西文引文後面混進模型的中文說明（如「… -> 讀者畫線時…」）→ 只留引文；不屬此情形回傳 None。"""
    m = _HAN.search(quote)
    head = re.sub(r"[\s\-=–—>→:：（(「]+$", "", quote[:m.start()]) if m else ""
    return head if len(head) >= 40 else None


def _loose(text: str) -> str:
    return "".join(ch for ch in text.lower() if ch.isalnum())


def ground_candidates(
    raw: List[Dict[str, str]], full_text: str, page_starts, abstract: Optional[AbstractInfo] = None
) -> Tuple[List[HighlightCandidate], int, int, int]:
    """逐字比對候選段落：定位到者以原文 span 取代並標頁碼；定位不到者丟棄。
    參考文獻不在比對範圍內。

    abstract 有定位時，摘要不在比對範圍內：內文有相同字句的候選定位到內文，只在摘要出現的丟棄。
    回傳 (保留候選（依原文順序）, 丟棄數, 中文無法驗證數, 抄自摘要而丟棄數)。
    """
    abstract = abstract or AbstractInfo()
    refs = references_spans(full_text, page_starts)
    ref_text = _loose("".join(full_text[a:b] for a, b in refs))
    full_text = mask_spans(full_text, [*abstract.spans, *refs])
    sections = section_index(full_text)
    from_abstract = 0
    kept: List[Tuple[int, HighlightCandidate]] = []
    seen = set()
    erased = flagged = 0
    for c in raw:
        g = ground_card(c["quote"], full_text)
        if g.disposition == "quarantine" and strip_model_note(c["quote"]):
            c = {**c, "quote": strip_model_note(c["quote"])}
            g = ground_card(c["quote"], full_text)
        if (g.disposition != "keep" or not abstract.located) and abstract.contains(c["quote"]):
            from_abstract += 1
            continue
        if g.disposition != "keep" and ref_text and _loose(c["quote"])[:30] in ref_text:
            erased += 1   # 參考文獻條目（含中文書目時會被當成「無法驗證」而保留）
            continue
        if g.disposition == "erase":
            erased += 1
            continue
        if g.disposition == "quarantine":
            # CJK 抽取常失敗：保留但不標頁碼，提示人工確認
            flagged += 1
            quote, offset, page = c["quote"], 10**9, None
        else:
            span = g.matched_span or c["quote"]
            if g.char_offset:
                s0, s1 = g.char_offset
                if g.verdict not in ("EXACT", "EXACT_NOSPACE"):
                    s0, s1 = snap_span(full_text, s0, s1)
                s0 = snap_start(full_text, s0)
                span = full_text[s0:snap_end(full_text, s0, s1)]
            quote = re.sub(r"\s+", " ", span).strip()
            offset = g.char_offset[0] if g.char_offset else 10**9
            page = page_of(offset, page_starts) if g.char_offset else None
        if quote in seen:
            continue
        seen.add(quote)
        # 章節標題認得出來時以程式判定為準，否則用模型寫的段落
        section = (section_at(offset, sections) if page else ()) or parse_section(c.get("section", ""))
        kept.append((offset, HighlightCandidate(
            quote=quote, page=page, category=c.get("category", ""),
            reason=c.get("reason", ""), verdict=g.verdict,
            refs=parse_refs(c.get("refs")), section="、".join(section),
        )))
    kept.sort(key=lambda t: t[0])
    return [c for _, c in kept], erased, flagged, from_abstract


def link_abstract(
    cands: List[HighlightCandidate], abstract: AbstractInfo, labels: Dict[str, List[str]]
) -> List[str]:
    """填入摘要各句的角色，並決定每段候選所屬的角色；回傳警告。

    期刊原有的標題優先於模型的標定。候選對應的摘要句有多個角色時，取優先段落與候選
    所在段落相符的角色；都不相符時取第一個，並標示 off_section。
    """
    by_id = {s.id: s for s in abstract.sentences}
    for s in abstract.sentences:
        s.roles = s.roles or labels.get(s.id, [])
    unlinked = 0
    for c in cands:
        if c.refs:
            c.refs = [r for r in c.refs if r in by_id] or None
        if c.refs is None:
            unlinked += 1
        for r in c.refs or []:
            by_id[r].supported = True
        roles = list(dict.fromkeys(role for r in c.refs or [] for role in by_id[r].roles))
        if not roles:
            continue
        here = {x for x in c.section.split("、") if x}
        fit = [r for r in roles if r not in PREFERRED or PREFERRED[r] & here]
        c.role = (fit or roles)[0]
        c.off_section = bool(here) and not fit
    warnings = []
    unlabeled = sum(1 for s in abstract.sentences if not s.roles)
    if unlabeled:
        warnings.append(f"摘要有 {unlabeled} 句沒有標定角色（模型輸出不完整）")
    if unlinked:
        warnings.append(f"{unlinked} 段候選沒有標明對應哪一句摘要，另列於最後")
    return warnings


def cap_extras(cands: List[HighlightCandidate], limit: int) -> Tuple[List[HighlightCandidate], int]:
    """「摘要沒提到」的候選超過名額時，只留前 limit 段（依原文順序）；回傳 (候選, 捨去數)。"""
    out, n = [], 0
    for c in cands:
        if c.refs == []:
            n += 1
            if n > limit:
                continue
        out.append(c)
    return out, max(0, n - limit)


_GUIDE_DISCLAIMER = (
    "只有引文經過逐字比對 PDF；類型標記與理由是 AI 產出、未經核對，請對照原文判斷。"
    "畫不畫由你決定。"
)


_NO_ABSTRACT_NOTE = "這份文件沒有可用的摘要，候選直接由全文挑選。"
_UNSUPPORTED_NOTE = "這次沒有選到對應內文的摘要句，閱讀時請留意；不代表論文沒有支撐。"


def _guide_groups(
    cands: List[HighlightCandidate], abstract: List[AbstractSentence]
) -> List[Tuple[str, List[HighlightCandidate]]]:
    """依摘要角色分組；組內依摘要句順序，再依原文順序。"""
    order = {s.id: i for i, s in enumerate(abstract)}
    groups = []
    for role in ROLES:
        group = [c for c in cands if c.role == role]
        group.sort(key=lambda c: min(order[r] for r in c.refs))
        groups.append((role, group))
    groups.append(("角色未標定", [c for c in cands if c.refs and not c.role]))
    groups.append(("摘要沒提到的內容", [c for c in cands if c.refs == []]))
    groups.append(("未標明對應", [c for c in cands if c.refs is None]))
    return [(name, group) for name, group in groups if group]


def _role_text(s: AbstractSentence) -> str:
    roles = "、".join(s.roles) or "未標定"
    return f"{roles}；原標題 {s.label}" if s.label else roles


def _link_text(c: HighlightCandidate) -> str:
    """候選的對應與所在段落，如「支撐 A3 · 討論（非優先段落）」。"""
    parts = [f"支撐 {'、'.join(c.refs)}"] if c.refs else []
    if c.section:
        parts.append(c.section + ("（非優先段落）" if c.off_section else ""))
    return " · ".join(parts)


def highlight_guide_markdown(
    title: str, cands: List[HighlightCandidate], abstract: Optional[List[AbstractSentence]] = None
) -> str:
    if abstract:
        return _abstract_guide_markdown(title, cands, abstract)
    lines = [
        f"# 畫線候選：{title}",
        "",
        f"> claude-lit 生成 · {datetime.now():%Y-%m-%d}。{_GUIDE_DISCLAIMER}"
        f"頁碼為 PDF 檔案頁序，可能與期刊頁碼不同。{_NO_ABSTRACT_NOTE}",
    ]
    current_page = object()
    for c in cands:
        if c.page != current_page:
            current_page = c.page
            lines += ["", f"## PDF 第 {c.page} 頁" if c.page else "## 頁碼未定（中文抽取無法驗證，請人工確認）", ""]
        tag = f"**[{c.category}]** " if c.category else ""
        reason = f" — {c.reason}" if c.reason else ""
        lines.append(f"- {tag}“{c.quote}”{reason}")
    return "\n".join(lines).strip() + "\n"


def _abstract_guide_markdown(
    title: str, cands: List[HighlightCandidate], abstract: List[AbstractSentence]
) -> str:
    lines = [
        f"# 畫線候選：{title}",
        "",
        f"> claude-lit 生成 · {datetime.now():%Y-%m-%d}。{_GUIDE_DISCLAIMER}"
        "摘要的角色標定與對應關係也未經核對。頁碼為 PDF 檔案頁序，可能與期刊頁碼不同。",
        "",
        "## 摘要標定",
        "",
    ]
    lines += [f"- {s.id}［{_role_text(s)}］{s.text}" for s in abstract]
    for name, group in _guide_groups(cands, abstract):
        lines += ["", f"## {name}", ""]
        for c in group:
            page = f"PDF 第 {c.page} 頁" if c.page else "頁碼未定"
            tag = f"**[{c.category}]** " if c.category else ""
            link = f"（{_link_text(c)}）" if _link_text(c) else ""
            reason = f" — {c.reason}" if c.reason else ""
            lines.append(f"- {page} · {tag}“{c.quote}”{link}{reason}")
    missing = [s for s in abstract if not s.supported]
    if missing:
        lines += ["", "## 沒有對應內文的摘要句", "", _UNSUPPORTED_NOTE, ""]
        lines += [f"- {s.id}［{_role_text(s)}］{s.text}" for s in missing]
    return "\n".join(lines).strip() + "\n"


def highlight_guide_html(
    title: str, cands: List[HighlightCandidate], attachment_key: Optional[str],
    abstract: Optional[List[AbstractSentence]] = None,
) -> str:
    note = "摘要的角色標定與對應關係也未經核對。" if abstract else _NO_ABSTRACT_NOTE
    parts = [
        f"<h1>畫線候選：{html.escape(title)}</h1>",
        f"<p><em>claude-lit 生成 · {datetime.now():%Y-%m-%d}。{_GUIDE_DISCLAIMER}{note}</em></p>",
    ]
    if not abstract:
        return "\n".join(parts + _candidate_list_html(cands, attachment_key))

    def sentences(items: List[AbstractSentence]) -> List[str]:
        return ["<ul>"] + [
            f"<li><strong>{s.id}［{html.escape(_role_text(s))}］</strong>{html.escape(s.text)}</li>" for s in items
        ] + ["</ul>"]

    parts += ["<h2>摘要標定</h2>"] + sentences(abstract)
    for name, group in _guide_groups(cands, abstract):
        parts += [f"<h2>{name}</h2>"] + _candidate_list_html(group, attachment_key)
    missing = [s for s in abstract if not s.supported]
    if missing:
        parts += ["<h2>沒有對應內文的摘要句</h2>", f"<p>{_UNSUPPORTED_NOTE}</p>"] + sentences(missing)
    return "\n".join(parts)


def _candidate_list_html(cands: List[HighlightCandidate], attachment_key: Optional[str]) -> List[str]:
    parts = ["<ul>"]
    for c in cands:
        page = ""
        if c.page:
            page = f"PDF 第 {c.page} 頁"
            if attachment_key:
                page = f'<a href="{open_pdf_link(attachment_key, str(c.page))}">{page}</a>'
            page += " · "
        cat = f"<strong>[{html.escape(c.category)}]</strong> " if c.category else ""
        reason = f"<br/><em>{html.escape(c.reason)}</em>" if c.reason else ""
        link = f"（{html.escape(_link_text(c))}）" if _link_text(c) else ""
        parts.append(f"<li>{page}{cat}“{html.escape(c.quote)}”{link}{reason}</li>")
    parts.append("</ul>")
    return parts


def extra_limit(request: HighlightGuideRequest) -> int:
    """保留給「摘要沒提到」內容的候選段數。"""
    return round(request.max_candidates * request.extra_share)


def render_highlight_prompt(
    request: HighlightGuideRequest, content: str, title: str,
    abstract: Optional[AbstractInfo] = None,
) -> str:
    abstract = abstract or AbstractInfo()
    max_extra = extra_limit(request)
    tpl_path = resolve_resource("templates/prompts/highlight_guide_template.jinja2")
    template = Template(tpl_path.read_text(encoding="utf-8"), trim_blocks=True)
    return template.render(
        content=content[:_GUIDE_MAX_CHARS],
        title=title,
        abstract=abstract.sentences,
        need_labels=any(not s.roles for s in abstract.sentences),
        max_extra=max_extra,
        max_main=request.max_candidates - max_extra,
        max_candidates=request.max_candidates,
        language=request.language.value,
        custom_requirements=request.custom_requirements,
    )


def generate_highlight_guide(
    request: HighlightGuideRequest,
    *,
    progress: Optional[ProgressCallback] = None,
    client: Optional[ZoteroClient] = None,
    llm=None,
) -> HighlightGuideResult:
    """生成畫線候選提示。

    Args:
        llm: 可注入的 LLM 物件（需有 call_llm(prompt, model=, max_tokens=, task_type=)），測試用；
             預設為依 request.provider 建立的 SlideMaker。
    """
    emit = progress or (lambda _e: None)
    warnings: List[str] = []
    src: Optional[ZoteroSource] = None

    emit(ProgressEvent(stage="extract", message="正在抽取 PDF 全文..."))
    if request.zotero_item:
        client = client or ZoteroClient()
        src = resolve_zotero_source(request.zotero_item, client)
        pdf_path, title = src.pdf_path, src.label
    else:
        pdf_path = Path(request.pdf)
        if not pdf_path.exists():
            from .errors import SourceNotFoundError
            raise SourceNotFoundError(f"找不到 PDF 檔案：{pdf_path}", hint="請確認檔案路徑是否正確")
        title = pdf_path.stem
    extracted = extract_pdf(pdf_path)
    full_text, page_starts = extracted.text, extracted.page_map
    warnings.extend(extracted.warnings)
    if len(full_text.strip()) < 200:
        raise ExtractionError("PDF 幾乎沒有可抽取的文字", hint="可能是掃描檔；本工具只處理可直接複製文字的 PDF")
    abstract = find_abstract(
        full_text, page_starts, src.item.get("abstractNote") if src else None,
        whole_item=not (src and src.multi_pdf),
    )
    if not abstract.sentences:
        warnings.append("找不到摘要，候選直接由全文挑選")
    elif not abstract.located:
        warnings.append("無法在 PDF 中定位摘要：以 Zotero 的摘要為線索，並捨棄與它字句相同的候選")
    selectable = cut_spans(full_text, [*abstract.spans, *references_spans(full_text, page_starts)])
    if len(selectable) > _GUIDE_MAX_CHARS:
        warnings.append(f"全文超過 {_GUIDE_MAX_CHARS} 字元，只就前段挑選候選")

    emit(ProgressEvent(stage="prompt", message="正在渲染提示詞..."))
    prompt = render_highlight_prompt(request, selectable, title, abstract)

    emit(ProgressEvent(stage="llm", message="正在挑選值得畫線的段落..."))
    if llm is None:
        from claude_lit.generators import SlideMaker
        llm = SlideMaker(llm_provider=request.provider, selection_strategy=request.selection_strategy)
    try:
        llm_output, used_provider = llm.call_llm(
            prompt, model=request.model, max_tokens=8192, task_type="slides"
        )
    except RuntimeError as e:
        raise ProviderUnavailableError(
            f"LLM 呼叫失敗：{e}", hint="執行 uv run setup 檢查 LLM 供應商設定"
        ) from e

    emit(ProgressEvent(stage="parse", message="正在解析候選段落..."))
    labels: Dict[str, List[str]] = {}
    if abstract.sentences:
        labels, llm_output = split_labels(llm_output)
    raw = parse_highlight_candidates(llm_output)
    n_blocks = len(candidate_blocks(llm_output))
    if not raw:
        logger.info("LLM 原始輸出（前 800 字元）：%s", llm_output[:800])
        raise LLMGenerationError(
            f"無法解析候選段落（{n_blocks} 個 ===候選=== 區塊都沒有可辨識的原文）",
            hint="請更換模型後重試",
        )
    if len(raw) < n_blocks:
        logger.info("LLM 原始輸出（前 800 字元）：%s", llm_output[:800])
        warnings.append(f"模型輸出 {n_blocks} 個候選區塊，只解析出 {len(raw)} 段；其餘格式無法辨識，已略過")
    missing = sum(1 for c in raw if not c["category"] or not c["reason"])
    if missing:
        warnings.append(f"{missing} 段候選缺少類型或理由（模型輸出格式不完整），引文仍保留")
    if len(raw) > n_blocks:
        warnings.append(
            f"模型輸出 {n_blocks} 個候選區塊，拆出 {len(raw)} 段（有區塊漏了分隔線）；"
            "請留意這些段落的類型與理由是否對應"
        )

    emit(ProgressEvent(stage="ground", message="正在逐字比對原文..."))
    cands, erased, flagged, from_abstract = ground_candidates(raw, full_text, page_starts, abstract)
    emit(ProgressEvent(
        stage="ground",
        message=f"{len(cands)}/{len(raw)} 段定位到原文，丟棄 {erased}"
                + (f"，另捨棄 {from_abstract} 段摘要句" if from_abstract else ""),
        current=len(cands), total=len(raw),
    ))
    if flagged:
        warnings.append(f"{flagged} 段中文原文無法逐字驗證（多為 PDF 抽取問題），已標為頁碼未定")
    if from_abstract:
        warnings.append(f"捨棄 {from_abstract} 段抄自摘要的候選（摘要只當線索，候選須來自內文）")
    if not cands and from_abstract:
        raise LLMGenerationError(
            "沒有可用的候選：模型只挑了摘要的句子，或其餘段落無法在原文中定位", hint="請重試或換較強的模型"
        )
    if not cands:
        raise LLMGenerationError(
            "所有候選段落都無法在原文中定位", hint="模型可能改寫了原文；請換較強的模型重試"
        )

    if abstract.sentences:
        warnings.extend(link_abstract(cands, abstract, labels))
        cands, over = cap_extras(cands, extra_limit(request))
        if over:
            warnings.append(f"摘要沒提到的候選超過名額，捨去 {over} 段（名額可用 --extra-share 調整）")

    emit(ProgressEvent(stage="write", message="正在寫入畫線提示..."))
    if request.output_path:
        out_path = Path(request.output_path)
    else:
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        name = src.cite_key if src and src.cite_key else _safe_filename(title)
        if src and src.cite_key and src.multi_pdf and src.pdf_name:
            name = f"{name}_{Path(src.pdf_name).stem}"
        out_path = Path("output") / "highlights" / f"{_safe_filename(name)}_{stamp}.md"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(highlight_guide_markdown(title, cands, abstract.sentences), encoding="utf-8")

    note_key, note_updated = None, False
    if request.zotero_note and src is not None:
        emit(ProgressEvent(stage="zotero", message="正在存成 Zotero 筆記..."))
        note_key, note_updated = upsert_generated_note(
            client, src.item_key,
            highlight_guide_html(title, cands, src.attachment_key, abstract.sentences), HIGHLIGHT_GUIDE_TAG,
            attachment=src.attachment_key, multi_pdf=src.multi_pdf,
        )

    return HighlightGuideResult(
        output_file=str(out_path.resolve()),
        topic=title,
        candidates=cands,
        erased=erased,
        from_abstract=from_abstract,
        abstract=abstract.sentences,
        provider_used=used_provider,
        zotero_item_key=src.item_key if src else None,
        zotero_attachment_key=src.attachment_key if src else None,
        pdf_name=src.pdf_name if src else None,
        zotero_note_key=note_key,
        zotero_note_updated=note_updated,
        warnings=warnings,
    )


# ── 1c：Zotero 畫線 → Markdown 卡片 ───────────────────────────────────────────

_CJK = re.compile(r"[㐀-鿿豈-﫿]")


def _short_label(text: str, max_words: int = 12, max_cjk: int = 28) -> str:
    """取第一行作為卡片標籤：中文取前 max_cjk 字，西文取前 max_words 字。"""
    first = (text or "").strip().splitlines()[0] if (text or "").strip() else ""
    first = re.sub(r"\s+", " ", first).strip()
    if _CJK.search(first):
        return first if len(first) <= max_cjk else first[:max_cjk] + "…"
    words = first.split(" ")
    return first if len(words) <= max_words else " ".join(words[:max_words]) + "…"


def _strip_html(text: str) -> str:
    text = re.sub(r"<br\s*/?>|</p>", "\n", text or "", flags=re.IGNORECASE)
    return html.unescape(re.sub(r"<[^>]+>", "", text)).strip()


def _frontmatter(data: Dict[str, Any]) -> str:
    return yaml.safe_dump(data, allow_unicode=True, sort_keys=False, width=1000)


def _authors(item: Dict[str, Any]) -> str:
    names = []
    for c in item.get("creators") or []:
        if c.get("creatorType", "author") != "author":
            continue
        names.append(c.get("name") or " ".join(x for x in (c.get("firstName"), c.get("lastName")) if x))
    return ", ".join(n for n in names if n)


def _initials(given: str) -> str:
    """Lawrence W. → L. W.；Ummul-Kiram → U.-K."""
    parts = []
    for word in given.replace(".", " ").split():
        parts.append("-".join(f"{seg[0]}." for seg in word.split("-") if seg))
    return " ".join(parts)


def _authors_apa(item: Dict[str, Any]) -> str:
    """vault 規則格式：`Author, A., & Author, B.`（無作者時用全部 creators）。"""
    creators = [c for c in item.get("creators") or [] if c.get("creatorType", "author") == "author"]
    creators = creators or list(item.get("creators") or [])
    names = []
    for c in creators:
        if c.get("name"):
            names.append(c["name"])
        elif c.get("lastName"):
            ini = _initials(c.get("firstName") or "")
            names.append(f"{c['lastName']}, {ini}" if ini else c["lastName"])
    if len(names) <= 1:
        return names[0] if names else ""
    return ", ".join(names[:-1]) + ", & " + names[-1]


_BIBTEX_TYPES = {
    "journalArticle": "article", "magazineArticle": "article", "newspaperArticle": "article",
    "book": "book", "bookSection": "incollection", "conferencePaper": "inproceedings",
    "thesis": "phdthesis", "report": "techreport",
}


def _access(item: Dict[str, Any]) -> str:
    if item.get("url"):
        return item["url"]
    doi = (item.get("DOI") or "").strip()
    return f"https://doi.org/{doi}" if doi else ""


def _year(item: Dict[str, Any]) -> Optional[str]:
    m = re.search(r"(\d{4})", item.get("date") or "")
    return m.group(1) if m else None


def _color_selected(ann: Dict[str, Any], colors: Optional[List[str]]) -> bool:
    if not colors:
        return True
    wanted = {c.strip().lower().lstrip("#") for c in colors}
    hex_c = (ann.get("annotationColor") or "").lower()
    return hex_c.lstrip("#") in wanted or color_name(hex_c) in wanted


def _profile_color_ok(profile, ann: Dict[str, Any], comment: str) -> bool:
    """profile 的顏色規則：card_colors 成卡；comment_colors 要有 Zotero 筆記才成卡；其餘留在 Zotero。"""
    if profile.card_colors is None:
        return True
    if profile.card_colors and _color_selected(ann, profile.card_colors):
        return True
    return bool(comment) and bool(profile.comment_colors) and _color_selected(ann, profile.comment_colors)


def _load_template(relpath: str) -> Template:
    text = resolve_resource(relpath).read_text(encoding="utf-8")
    return Template(text, trim_blocks=True, lstrip_blocks=True)


def generate_zotero_cards(
    request: ZoteroCardsRequest,
    *,
    progress: Optional[ProgressCallback] = None,
    client: Optional[ZoteroClient] = None,
) -> ZoteroCardsResult:
    """把 Zotero reader 的畫線與筆記轉成 Markdown 卡片。

    - 一條標注一張卡；引文 = 使用者畫的原文（annotationText），筆記 = annotationComment
    - 檔名 `{citekey}-{annotationKey}.md`，重跑時同一標注對應同一檔案；
      已存在的卡片預設保留（人可能已編輯），`force=True` 才覆寫
    - 索引檔 `{citekey}-index.md` 每次重建
    """
    emit = progress or (lambda _e: None)
    client = client or ZoteroClient()
    warnings: List[str] = []

    emit(ProgressEvent(stage="extract", message="正在讀取 Zotero 書目與標注..."))
    src = resolve_zotero_source(request.zotero_item, client, need_pdf_path=False)
    cite_key = (request.cite_key or src.cite_key or src.item_key).strip()
    if not request.cite_key and not src.cite_key:
        warnings.append("無法取得 citekey，暫以 Zotero item key 命名")
    if not src.attachments:
        raise ZoteroError(f"「{src.title}」沒有 PDF 附件", hint="請先在 Zotero 為此書目加入 PDF")

    profile = get_profile(request.profile)
    wanted_types = {t.lower() for t in request.annotation_types}
    anns: List[Tuple[Dict[str, Any], Dict[str, Any]]] = []
    all_keys: Dict[str, Dict[str, Any]] = {}   # 此書目在 Zotero 的全部標注 → 所屬附件（不受類型、顏色篩選），判斷孤兒與分段
    empty = images = 0
    kept_in_zotero: Dict[str, int] = {}   # 依 profile 顏色規則不成卡的標注，按色名計數
    for att in src.attachments:
        for ann in _zotero_call(client.annotations, att["key"]):
            all_keys[ann["key"]] = att
            if src.attachment_selected and att["key"] != src.attachment_key:
                continue   # 選了某個 PDF（如某一章）：只轉該 PDF 的畫線；其他 PDF 的畫線仍算在孤兒判斷內
            ann_type = (ann.get("annotationType") or "").lower()
            text = (ann.get("annotationText") or "").strip()
            comment = (ann.get("annotationComment") or "").strip()
            if ann_type not in wanted_types:
                if ann_type == "image":
                    images += 1
                continue
            if not _color_selected(ann, request.colors):
                continue
            if not text and not comment:
                if ann_type == "image":
                    images += 1
                else:
                    empty += 1
                continue
            if not request.colors and not _profile_color_ok(profile, ann, comment):
                name = color_name(ann.get("annotationColor"))
                kept_in_zotero[name] = kept_in_zotero.get(name, 0) + 1
                continue
            anns.append((att, ann))
    if kept_in_zotero:
        detail = "、".join(f"{k} {v}" for k, v in sorted(kept_in_zotero.items()))
        warnings.append(f"{sum(kept_in_zotero.values())} 條標注依顏色規則留在 Zotero、不成卡（{detail}）；"
                        "要轉成卡片可用 --colors 指定顏色")
    if images:
        warnings.append(f"{images} 個圖片標注（框選的圖）未轉成卡片")
    if empty:
        warnings.append(f"{empty} 條標注沒有文字也沒有筆記，未產生卡片")
    if not anns:
        raise ZoteroError(
            f"「{src.label if src.attachment_selected else src.title}」沒有符合條件的畫線或筆記",
            hint="請先在 Zotero reader 畫線；或放寬 annotation_types / colors 條件",
        )

    if profile.is_default:
        return _write_default_cards(request, src, cite_key, anns, all_keys, warnings, emit)
    return _write_profile_cards(request, profile, src, cite_key, anns, all_keys, warnings, emit)


def _card_fields(request, src, cite_key: str, ann: Dict[str, Any], today: str) -> Dict[str, Any]:
    text = re.sub(r"\s+", " ", ann.get("annotationText") or "").strip()
    comment = _strip_html(ann.get("annotationComment") or "")
    page = (ann.get("annotationPageLabel") or "").strip() or None
    color = color_name(ann.get("annotationColor"))
    label = _short_label(comment) or _short_label(text) or ann["key"]
    tags = ["lit-card", f"zotero/{color}"]
    if color in request.color_labels:
        tags.append(request.color_labels[color])
    tags += [t.get("tag") for t in ann.get("tags") or [] if t.get("tag")]
    fm = {
        "title": label,
        "aliases": [label],
        "citekey": cite_key,
        "zotero_item": src.item_key,
        "zotero_annotation": ann["key"],
        "page": page,
        "color": color,
        "color_hex": (ann.get("annotationColor") or "").lower() or None,
        "annotation_type": ann.get("annotationType"),
        "tags": list(dict.fromkeys(tags)),
        "created": today,
    }
    # vault profile 的全人工卡：標題 = Zotero 筆記第一行；其餘行 = 「## 說明」；沒寫筆記時取畫線開頭並標 card/untitled
    lines = [ln.strip() for ln in comment.splitlines()]
    first = next((i for i, ln in enumerate(lines) if ln), None)
    if first is not None:
        title, untitled = lines[first], False
        explanation = "\n".join(lines[first + 1:]).strip()
        explanation = re.sub(r"\n{3,}", "\n\n", explanation)
    else:
        title, untitled, explanation = _short_label(text) or ann["key"], True, ""
    return {"text": text, "comment": comment, "page": page, "label": label, "fm": fm, "color": color,
            "title": title, "untitled": untitled, "explanation": explanation}


def _write_default_cards(request, src, cite_key, anns, all_keys, warnings, emit) -> ZoteroCardsResult:
    """舊格式：卡片 `{citekey}-{annotationKey}.md` 與 `{citekey}-index.md` 同層。"""
    safe_key = _safe_filename(cite_key)
    out_dir = Path(request.output_dir) if request.output_dir else Path("output") / "zotero_cards" / safe_key
    out_dir.mkdir(parents=True, exist_ok=True)
    card_tpl = _load_template("templates/markdown/zotero_annotation_card.jinja2")
    index_tpl = _load_template("templates/markdown/zotero_annotation_index.jinja2")
    index_name = f"{safe_key}-index"
    today = datetime.now().strftime("%Y-%m-%d")

    emit(ProgressEvent(stage="write", message=f"正在寫入 {len(anns)} 張卡片...", total=len(anns)))
    card_files: List[str] = []
    index_entries = []
    created = updated = skipped = 0
    for att, ann in anns:
        f = _card_fields(request, src, cite_key, ann, today)
        name = f"{safe_key}-{ann['key']}"
        path = out_dir / f"{name}.md"
        index_entries.append({"name": name, "label": f["label"], "page": f["page"]})
        if path.exists() and not request.force:
            skipped += 1
            card_files.append(str(path.resolve()))
            continue
        existed = path.exists()
        _write_keep_eol(path, card_tpl.render(
            frontmatter=_frontmatter(f["fm"]), quote=f["text"], comment=f["comment"], cite_key=cite_key,
            page=f["page"], open_link=open_pdf_link(att["key"], f["page"], ann["key"]), index_name=index_name,
        ).strip() + "\n")
        card_files.append(str(path.resolve()))
        updated, created = (updated + 1, created) if existed else (updated, created + 1)

    prefix = f"{safe_key}-"
    orphans = sorted(
        str(p.resolve()) for p in out_dir.glob(f"{prefix}*.md")
        if p.name != f"{index_name}.md" and p.stem[len(prefix):] not in all_keys
    )
    if orphans:
        warnings.append(f"{len(orphans)} 張卡片在 Zotero 已無對應標注（未刪除，請人工處理）")

    index_path = out_dir / f"{index_name}.md"
    index_fm = {
        "title": src.title,
        "citekey": cite_key,
        "zotero_item": src.item_key,
        "authors": _authors(src.item) or None,
        "year": _year(src.item),
        "tags": ["lit-index"],
        "updated": today,
    }
    _write_keep_eol(index_path, index_tpl.render(
        frontmatter=_frontmatter(index_fm), title=src.title, authors=_authors(src.item),
        year=_year(src.item), cite_key=cite_key,
        select_link=f"zotero://select/library/items/{src.item_key}", cards=index_entries,
    ).strip() + "\n")
    return ZoteroCardsResult(
        output_dir=str(out_dir.resolve()), index_file=str(index_path.resolve()), card_files=card_files,
        created=created, updated=updated, skipped=skipped, cite_key=cite_key,
        zotero_item_key=src.item_key, title=src.title, orphans=orphans, warnings=warnings,
    )


CARDS_START = "<!-- claude-lit:cards -->"
CARDS_END = "<!-- /claude-lit:cards -->"
_FM_PAT = re.compile(r"\A---\r?\n(.*?)\r?\n---\r?\n", re.DOTALL)


def _read_keep_eol(path: Path) -> Tuple[str, str]:
    """讀檔並回傳（以 \\n 正規化的內容, 原換行字元）。"""
    with path.open("r", encoding="utf-8", newline="") as fh:
        raw = fh.read()
    eol = "\r\n" if "\r\n" in raw else "\n"
    return raw.replace("\r\n", "\n"), eol


def _write_keep_eol(path: Path, text: str, eol: Optional[str] = None) -> None:
    """寫檔：沿用既有檔案的換行（新檔用 LF），不受作業系統影響。"""
    if eol is None:
        eol = _read_keep_eol(path)[1] if path.exists() else "\n"
    with path.open("w", encoding="utf-8", newline="") as fh:
        fh.write(text.replace("\r\n", "\n").replace("\n", eol))


def _read_fm(path: Path) -> Dict[str, Any]:
    try:
        m = _FM_PAT.match(_read_keep_eol(path)[0] + "\n")
        data = yaml.safe_load(m.group(1)) if m else None
    except (OSError, yaml.YAMLError, UnicodeDecodeError):
        return {}
    return data if isinstance(data, dict) else {}


def _container(item: Dict[str, Any]) -> Optional[str]:
    for field in ("publicationTitle", "bookTitle", "proceedingsTitle", "websiteTitle",
                  "repository", "university", "institution", "publisher"):
        if item.get(field):
            return item[field]
    return None


def _has_markers(path: Path) -> bool:
    text, _ = _read_keep_eol(path)
    return CARDS_START in text and CARDS_END in text


def _guard_foreign_folder(index_path: Path, card_dir: Path, safe_key: str) -> None:
    """論文資料夾已由其他流程建立時拒絕寫入（一個檔都不寫）。

    帶標記的 `{citekey}.md` 存在 → 本工具建立的，放行。否則只要資料夾內有任何主筆記（.md，
    檔名可能與資料夾不同，如 Horchak-2024a），或 cards/ 內有沒有 zotero_annotation 的卡片，就拒絕。
    """
    if index_path.exists() and _has_markers(index_path):
        return
    hint = ("這篇可能已用其他流程匯入，為避免卡片混雜，未寫入任何檔案。"
            f"要改用本工具，請讓主筆記檔名為 {index_path.name}，並在卡片清單前後加上 {CARDS_START} 與 {CARDS_END}；"
            "或用 --out 輸出到別處")
    if index_path.exists():
        raise ZoteroError(f"主筆記已存在，但不是本工具建立的（沒有卡片清單標記）：{index_path}", hint=hint)
    folder = index_path.parent
    if folder.is_dir():
        notes = sorted(p.name for p in folder.glob("*.md"))
        if notes:
            raise ZoteroError(
                f"論文資料夾已有其他主筆記（{'、'.join(notes[:3])}），不是本工具建立的：{folder}", hint=hint)
    if card_dir.is_dir():
        foreign = [p for p in card_dir.glob("*.md") if not _read_fm(p).get("zotero_annotation")]
        if foreign:
            raise ZoteroError(
                f"cards/ 內已有 {len(foreign)} 張不是由 Zotero 標注產生的卡片：{card_dir}", hint=hint)


def _comment_rest(comment: str) -> str:
    """Zotero 筆記去掉第一行（第一行已是卡片標題），主筆記清單只列其餘部分。"""
    lines = comment.strip().splitlines()
    return "\n".join(lines[1:]).strip() if lines else ""


def _profile_card_fm(profile, f: Dict[str, Any]) -> Dict[str, Any]:
    """全人工卡的 frontmatter：title（人寫）、description（逐字原文）、type（由顏色決定），其餘為機械欄位。"""
    tags = list(f["fm"]["tags"])
    if f["untitled"]:
        tags.append("card/untitled")
    fm: Dict[str, Any] = {"title": f["title"], "aliases": [f["title"]], "description": f["text"] or None}
    ctype = profile.color_types.get(f["color"])
    if ctype:
        fm["type"] = ctype
    fm.update({k: v for k, v in f["fm"].items() if k not in ("title", "aliases", "tags", "created")})
    if f.get("pdf"):
        fm["pdf"] = f["pdf"]
    fm["tags"] = list(dict.fromkeys(tags))
    fm["imported_from"] = "zotero"
    fm["created"] = f["fm"]["created"]
    return fm


def _zotero_state(f: Dict[str, Any], ann: Dict[str, Any]) -> Dict[str, Any]:
    """卡片取自 Zotero 的狀態（畫線文字、註解、顏色、頁碼）：與紀錄的 synced 比對，判斷 Zotero 是否改過。"""
    return {"text": f["text"], "comment": f["comment"],
            "color": (ann.get("annotationColor") or "").lower(), "page": f["page"]}


def _write_profile_cards(request, profile, src, cite_key, anns, all_keys, warnings, emit) -> ZoteroCardsResult:
    """vault profile：主筆記 + cards/{citekey}-NNN.md。

    編號以卡片編號紀錄（card_numbers，不隨輸出資料夾搬走）為準；輸出資料夾中帶 zotero_annotation
    的既有卡片會先併入紀錄（相容先前直接寫進 vault 的卡片）。新標注接在最大編號之後。

    已編號的標注依 Zotero 是否改過（紀錄的 synced）決定（sync-cards-pdf-sections）：
    - 沒改：卡片在輸出資料夾就保留，不在（已複製到 vault 後移走）就不重建（delivered）
    - 改了、卡片未被人改過（指紋＝card_hash）：原編號重寫（updated_cards）
    - 改了、卡片被人改過：不寫（conflicts），synced 不更新，之後仍回報
    - 改了、卡片已移出：原編號重新輸出（recopy）
    - 紀錄沒有 synced（升級前、匯入或併入的）：以目前狀態為基準，不寫卡片
    `force` 以原編號重新輸出全部。
    """
    from . import card_numbers

    safe_key = _safe_filename(cite_key)
    base = resolve_base(profile, request.output_dir)
    index_path = base / profile.main_note.format(citekey=safe_key)
    card_dir = base / profile.cards_dir.format(citekey=safe_key)

    _guard_foreign_folder(index_path, card_dir, safe_key)

    card_tpl = _load_template(profile.card_template)
    today = datetime.now().strftime("%Y-%m-%d")

    reg = card_numbers.load(src.item_key)
    reg["citekey"], reg["title"] = cite_key, src.title
    num_pat = re.compile(rf"^{re.escape(safe_key)}-(\d{{3,}})\.md$")
    found = {k: v for k, v in card_numbers.scan_files(card_dir.glob("*.md")).items()
             if num_pat.match(v["path"].name)}
    _, num_conflicts = card_numbers.merge(reg, found)
    if num_conflicts:
        warnings.append(f"{len(num_conflicts)} 張輸出資料夾中的卡片編號與編號紀錄不一致（以紀錄為準）："
                        + "；".join(num_conflicts[:3]))
    # 紀錄中所有標注的所屬附件依 Zotero 現況補齊／更正（不受本次篩選影響）
    for k, rec in reg["cards"].items():
        att = all_keys.get(k)
        if att is not None:
            rec["attachment"] = att["key"]
            if src.multi_pdf:
                rec["pdf"] = attachment_name(att)

    def render(f, att, ann) -> str:
        return card_tpl.render(
            frontmatter=_frontmatter(_profile_card_fm(profile, f)), quote=f["text"], comment=f["comment"],
            explanation=f["explanation"], title=f["title"], cite_key=cite_key, pdf=f["pdf"],
            page=f["page"], open_link=open_pdf_link(att["key"], f["page"], ann["key"]),
            index_name=index_path.stem,
        ).strip() + "\n"

    emit(ProgressEvent(stage="write", message=f"正在處理 {len(anns)} 條標注...", total=len(anns)))
    card_files: List[str] = []
    new_cards: List[str] = []
    updated_cards: List[str] = []
    recopy: List[str] = []
    conflicts: List[str] = []
    created = updated = skipped = delivered = 0
    card_dir.mkdir(parents=True, exist_ok=True)
    for att, ann in anns:
        f = _card_fields(request, src, cite_key, ann, today)
        f["label"] = f["title"]
        f["pdf"] = attachment_name(att) if src.multi_pdf else None   # 各章頁碼可能都從 1 起
        state = _zotero_state(f, ann)
        rec = reg["cards"].get(ann["key"])
        if rec is None:
            number = card_numbers.assign(reg, ann["key"], label=f["label"], quote=f["text"], page=f["page"],
                                         comment=f["comment"], pdf=f["pdf"], attachment=att["key"])
            path = card_dir / f"{safe_key}-{number:03d}.md"
            new_cards.append(path.stem)
            rec = reg["cards"][ann["key"]]
        else:
            path = card_dir / f"{safe_key}-{rec['number']:03d}.md"
            # 保留卡片原本的建立日期（重寫、重新輸出、升級基準都一樣）
            old_created = _read_fm(path).get("created") if path.exists() else None
            f["fm"]["created"] = str(old_created or rec.get("added") or today)
            if not request.force:
                if "synced" not in rec:          # 第一次升級：以目前狀態為基準，不寫卡片
                    rec["synced"] = state
                    rec["card_hash"] = card_numbers.card_hash(render(f, att, ann))
                    changed = False
                else:
                    changed = rec["synced"] != state
                if not changed:
                    if path.exists():
                        skipped += 1
                        card_files.append(str(path.resolve()))
                    else:
                        delivered += 1      # 已交付（複製到 vault 後移走），不重建
                    continue
                if path.exists():
                    current = _read_keep_eol(path)[0]
                    if card_numbers.card_hash(current) != rec.get("card_hash"):
                        conflicts.append(path.stem)      # 人改過卡片：不覆寫，synced 不更新
                        card_files.append(str(path.resolve()))
                        continue
                    updated_cards.append(path.stem)
                else:
                    recopy.append(path.stem)
            rec.update(label=f["label"], quote=f["text"], page=f["page"], comment=f["comment"])
            if f["pdf"]:
                rec["pdf"] = f["pdf"]
        existed = path.exists()
        text = render(f, att, ann)
        _write_keep_eol(path, text)
        rec["synced"], rec["card_hash"] = state, card_numbers.card_hash(text)
        card_files.append(str(path.resolve()))
        if path.stem not in recopy:
            updated, created = (updated + 1, created) if existed else (updated, created + 1)
    registry_file = card_numbers.save(reg)

    if conflicts:
        warnings.append(f"{len(conflicts)} 張卡片在 Zotero 改過、但卡片也被人改過，未覆寫（衝突）："
                        + _numbers(conflicts) + "；請手動合併，或把卡片移出輸出資料夾後重跑以重新輸出")

    orphans = []
    for k, rec in sorted(reg["cards"].items(), key=lambda kv: kv[1]["number"]):
        if k not in all_keys:
            p = card_dir / f"{safe_key}-{rec['number']:03d}.md"
            orphans.append(str(p.resolve()) if p.exists() else p.stem)
    if orphans:
        warnings.append(f"{len(orphans)} 張卡片在 Zotero 已無對應標注（未刪除，編號不會重用，請人工處理）")

    # 主筆記清單 = 編號紀錄中的全部卡片（含已交付、不在輸出資料夾的）；卡片在場時以卡片的標題為準
    entries = []
    for k, rec in sorted(reg["cards"].items(), key=lambda kv: kv[1]["number"]):
        name = f"{safe_key}-{rec['number']:03d}"
        fm = _read_fm(card_dir / f"{name}.md") if (card_dir / f"{name}.md").exists() else {}
        entries.append({
            "name": name,
            "label": fm.get("title") or rec.get("label") or name,
            "quote": fm.get("description") or rec.get("quote") or "",
            "page": fm.get("page") or rec.get("page"),
            "comment": _comment_rest(rec.get("comment") or ""),
            "pdf": fm.get("pdf") or rec.get("pdf"),
            "attachment": rec.get("attachment"),
        })
    sections = _pdf_sections(entries, src.attachments) if src.multi_pdf else []
    ordered = [c for sec in sections for c in sec["cards"]] if sections else entries
    for i, e in enumerate(ordered, 1):      # 清單序號依顯示順序連續（分段時跨段）
        e["index"] = i
    _write_main_note(profile, index_path, src, cite_key, entries, today, sections)

    vault = vault_name(profile)
    return ZoteroCardsResult(
        output_dir=str(index_path.parent.resolve()), index_file=str(index_path.resolve()),
        card_files=card_files, created=created, updated=updated, skipped=skipped, delivered=delivered,
        new_cards=new_cards, updated_cards=updated_cards, recopy=recopy, conflicts=conflicts,
        cite_key=cite_key,
        zotero_item_key=src.item_key, title=src.title, orphans=orphans, warnings=warnings,
        zotero_attachment_key=src.attachment_key if src.attachment_selected else None,
        pdf_name=src.pdf_name if src.attachment_selected else None,
        profile=profile.name, staging=profile.staging, numbering_file=str(registry_file),
        open_uri=obsidian_open_uri(vault, index_path, vault_root(profile)) if vault else None,
    )


def _numbers(names: List[str]) -> str:
    """卡片名稱 → 編號清單（{citekey}-001 → 001）。"""
    return "、".join(n.rsplit("-", 1)[-1] for n in names)


def _natural_key(name: str):
    return [int(t) if t.isdigit() else t.lower() for t in re.split(r"(\d+)", name)]


UNMATCHED_PDF = "（未對應 PDF）"


def _pdf_sections(entries: List[Dict[str, Any]], attachments: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """書目有多個 PDF：主筆記清單依附件分段。段落依附件名稱自然排序；對不回附件的放最後（不加 PDF 標記）。"""
    by_key = {a["key"]: a for a in attachments}
    by_name = {attachment_name(a): a for a in attachments}
    groups: Dict[Optional[str], List[Dict[str, Any]]] = {}
    for e in entries:
        att = by_key.get(e.get("attachment") or "") or by_name.get(e.get("pdf") or "")
        groups.setdefault(att["key"] if att else None, []).append(e)
    sections = [
        {"key": k, "name": attachment_name(by_key[k]),
         "marker_name": attachment_name(by_key[k]).replace('"', "&quot;"), "cards": cards}
        for k, cards in groups.items() if k is not None
    ]
    sections.sort(key=lambda s: _natural_key(s["name"]))
    if None in groups:
        sections.append({"key": None, "name": UNMATCHED_PDF, "marker_name": None, "cards": groups[None]})
    return sections


def _set_fm_line(fm_text: str, key: str, value: Any) -> str:
    """改 frontmatter 的單一頂層欄位，其他行（含人寫的欄位與格式）原樣保留。"""
    line = yaml.safe_dump({key: value}, allow_unicode=True, width=1000).strip()
    pat = re.compile(rf"^{re.escape(key)}:.*$", re.MULTILINE)
    if pat.search(fm_text):
        return pat.sub(lambda _m: line, fm_text, count=1)
    return fm_text.rstrip("\n") + "\n" + line


def _write_main_note(profile, path: Path, src, cite_key: str, entries, today: str,
                     sections: Optional[List[Dict[str, Any]]] = None) -> None:
    """主筆記：不存在就建立；存在（已確認有標記）則只換標記區與 card_count、updated。

    sections：書目有多個 PDF 時依附件分段（見 _pdf_sections）；單一 PDF 為空，清單不分段。
    """
    block = _load_template(profile.cards_block_template).render(cards=entries, sections=sections or []).strip()
    if not path.exists():
        fm: Dict[str, Any] = {
            "title": src.title,
            "authors": _authors_apa(src.item) or None,
            "year": _year(src.item),
            "container": _container(src.item),
            "type": _BIBTEX_TYPES.get(src.item.get("itemType"), "misc"),
            "doi": src.item.get("DOI") or None,
            "access": _access(src.item),
            "citekey": cite_key,
            "zotero_item": src.item_key,
        }
        fm.update(profile.main_frontmatter or {})
        fm.update({"imported_date": today, "updated": today, "card_count": len(entries)})
        path.parent.mkdir(parents=True, exist_ok=True)
        _write_keep_eol(path, _load_template(profile.main_template).render(
            frontmatter=_frontmatter(fm), title=src.title, cite_key=cite_key,
            select_link=f"zotero://select/library/items/{src.item_key}",
            cards_block=block, cards=entries,
        ).strip() + "\n")
        return

    text, eol = _read_keep_eol(path)
    start, end = text.find(CARDS_START), text.find(CARDS_END)
    new = text[:start] + block + text[end + len(CARDS_END):]
    m = _FM_PAT.match(new)
    if m:
        fm_text = _set_fm_line(m.group(1), "card_count", len(entries))
        fm_text = _set_fm_line(fm_text, "updated", today)
        new = new[:m.start(1)] + fm_text + new[m.end(1):]
    if new != text:
        _write_keep_eol(path, new, eol)


def obsidian_open_uri(vault: str, note: Path, vault_root: Optional[str]) -> str:
    """obsidian://open 連結；file 為主筆記相對於 vault 根目錄的路徑（無法判定時用檔名）。"""
    from urllib.parse import quote

    rel = note.name
    if vault_root:
        try:
            rel = note.resolve().relative_to(Path(vault_root).resolve()).as_posix()
        except ValueError:
            pass
    return f"obsidian://open?vault={quote(vault)}&file={quote(rel)}"
