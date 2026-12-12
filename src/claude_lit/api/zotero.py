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

from .errors import ExtractionError, LLMGenerationError, ProviderUnavailableError, ZoteroError
from .models import (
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

logger = logging.getLogger("claude_lit_workflow.api.zotero")

SUMMARY_TAG = "claude-lit/summary"
HIGHLIGHT_GUIDE_TAG = "claude-lit/highlight-guide"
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


def _zotero_call(fn, *args, **kwargs):
    try:
        return fn(*args, **kwargs)
    except ZoteroClientError as e:
        raise ZoteroError(str(e), hint=e.hint) from e


def resolve_zotero_source(
    ref: str, client: ZoteroClient, *, need_pdf_path: bool = True
) -> ZoteroSource:
    """item key / select 連結 / citekey → 書目、PDF 附件、本機 PDF 路徑、citekey。"""
    item = _zotero_call(client.resolve_item, ref)
    key = item["key"]
    attachments = _zotero_call(client.pdf_attachments, key)
    src = ZoteroSource(
        item=item,
        item_key=key,
        title=item.get("title") or key,
        cite_key=_zotero_call(client.citekey, item),
        attachments=attachments,
    )
    if need_pdf_path:
        if not attachments:
            raise ZoteroError(
                f"「{src.title}」沒有 PDF 附件", hint="請先在 Zotero 為此書目加入 PDF"
            )
        for att in attachments:
            path = _zotero_call(client.attachment_path, att)
            if path:
                src.pdf_path = path
                break
        if src.pdf_path is None:
            raise ZoteroError(
                f"找不到「{src.title}」的 PDF 檔案位置",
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


def slides_to_note_html(title: str, slides: List[Dict[str, str]], *, provider: str = "") -> str:
    """把 parse_slides 的結果轉成 Zotero 筆記 HTML（標題頁略過，每張投影片一節）。"""
    stamp = datetime.now().strftime("%Y-%m-%d")
    parts = [
        f"<h1>簡報摘要：{html.escape(title)}</h1>",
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


def upsert_generated_note(
    client: ZoteroClient, item_key: str, note_html: str, tag: str
) -> Tuple[str, bool]:
    """寫入工具生成的筆記；回傳 (筆記 key, 是否為覆寫)。

    本工具上次寫入的同類筆記（同書目、同標籤）若版本號仍與當時相同，表示沒被人改過，
    就直接覆寫；改過、找不到紀錄或 Zotero 拒絕（412）時一律另建新筆記，不動人改過的內容。
    寫入後的版本號記在 ~/.claude_lit/zotero_notes.json（可用 CLAUDE_LIT_STATE_DIR 改位置）。
    """
    state = _load_note_state()
    notes = _zotero_call(client.children, item_key, item_type="note")
    for note in notes:
        rec = state.get(note.get("key", ""))
        tags = {t.get("tag") for t in note.get("tags") or []}
        if not rec or tag not in tags or rec.get("tag") != tag:
            continue
        if note.get("version") != rec.get("version"):
            continue  # 人改過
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
        state[key] = {"parent": item_key, "tag": tag, "version": version}
        _save_note_state(state)
    return key, updated


def save_slides_note(
    client: ZoteroClient, item_key: str, title: str, slides: List[Dict[str, str]],
    *, provider: str = "",
) -> Tuple[str, bool]:
    note_html = slides_to_note_html(title, slides, provider=provider)
    return upsert_generated_note(client, item_key, note_html, SUMMARY_TAG)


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


def extract_pdf(pdf_path: Path, max_pages: Optional[int] = None) -> ExtractedPDF:
    """逐頁抽取 PDF 文字（版面感知），回傳全文、頁碼區段表與版面警告。

    全文 = 各頁正文依序相接，之後才是各頁旁文（頁首頁尾、圖表標題、小字、側邊文字）。
    跨頁的句子因此不會被頁首或圖說切斷。頁碼區段表記錄每段文字的起點與所屬頁碼，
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
            parts = [page_text(p, heads[i], layouts[i]) for i, p in enumerate(pages)]
            draft = detect_draft([page_signature(p.chars) for p in pages])
    except Exception as e:
        raise ExtractionError(f"PDF 抽取失敗：{e}", hint="請確認 PDF 未加密且非純掃描影像") from e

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
    if draft:
        warnings.append(draft[1])
    covers = [i for i, lay in enumerate(layouts, 1) if lay.cover]
    if covers:
        warnings.append(f"第 {_page_list(covers)} 頁判定為出版平台封面，未納入正文")
    unsure = [i for i, lay in enumerate(layouts, 1) if lay.ambiguous]
    if unsure:
        warnings.append(
            f"第 {_page_list(unsure)} 頁版面無法可靠判定，可能有欄序交錯；"
            "這些頁的候選仍保留，引文若斷句異常請對照 PDF"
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
    "reason": re.compile(_LABEL_PREFIX + r"(?:理由|Reason)\s*[：:]\s*(.*)$", re.IGNORECASE),
}


def candidate_blocks(llm_output: str) -> List[str]:
    """切出 ===候選=== 區塊（去掉空白與只有裝飾符號的區塊；===END=== 之後不算）。"""
    end = _CAND_END.search(llm_output)
    if end:
        llm_output = llm_output[:end.start()]
    return [b for b in _CAND_SPLIT.split(llm_output)[1:] if b.strip(" \t\r\n*=")]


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
            })

    for block in candidate_blocks(llm_output):
        fields: Dict[str, str] = {}
        preamble: List[str] = []
        current = None
        for line in block.splitlines():
            matched = False
            for name, pat in _FIELD_PATS.items():
                m = pat.match(line)
                if m:
                    if name in fields:  # 欄位重複 → 前一段結束
                        emit(fields, preamble)
                        fields, preamble = {}, []
                    current = name
                    fields[name] = m.group(1).strip()
                    matched = True
                    break
            if matched or not line.strip() or re.fullmatch(r"\s*[=*]+\s*", line):
                continue  # 空行、只有等號或星號的裝飾線（如粗體分隔線殘留的 **）
            if current:
                fields[current] = (fields[current] + " " + line.strip()).strip()
            else:
                preamble.append(line.strip())
        emit(fields, preamble)
    return out


_WORD_CHAR = re.compile(r"[\w’'\-]")
# 句末：中文句末標點，或西文 .!? 後接空白、再接大寫字母或引號／括號開頭
_SENTENCE_BREAK = re.compile(r"[。！？]\s*|[.!?]\s+(?=[\"“‘'(\[A-Z])")
# 句點後不算句末的縮寫（不分大小寫）
_ABBREVIATIONS = {
    "al", "fig", "figs", "eg", "ie", "cf", "viz", "vs", "etc", "eq", "eqs", "ref", "refs",
    "no", "vol", "pp", "p", "ch", "sec", "dr", "mr", "ms", "prof", "approx", "resp", "ca",
}
_TOKEN_BEFORE = re.compile(r"([A-Za-z.]+)$")


def _is_abbreviation(text: str, dot_index: int) -> bool:
    """dot_index 的句點是否屬於縮寫（et al.、Fig.、e.g.、i.e.、單一大寫字母縮名等）。"""
    m = _TOKEN_BEFORE.search(text[:dot_index])
    if not m:
        return False
    token = m.group(1).strip(".").replace(".", "").lower()
    if token in _ABBREVIATIONS:
        return True
    return len(m.group(1).strip(".")) == 1 and m.group(1)[-1].isupper()  # 人名縮寫 J. Smith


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
    for m in _SENTENCE_BREAK.finditer(span):
        if m.end() > limit:
            break
        if span[m.start()] == "." and _is_abbreviation(span, m.start()):
            continue
        start += m.end()
        break
    return start, end


def ground_candidates(
    raw: List[Dict[str, str]], full_text: str, page_starts
) -> Tuple[List[HighlightCandidate], int, int]:
    """逐字比對候選段落：定位到者以原文 span 取代並標頁碼；定位不到者丟棄。

    回傳 (保留候選（依原文順序）, 丟棄數, 中文無法驗證數)。
    """
    kept: List[Tuple[int, HighlightCandidate]] = []
    seen = set()
    erased = flagged = 0
    for c in raw:
        g = ground_card(c["quote"], full_text)
        if g.disposition == "erase":
            erased += 1
            continue
        if g.disposition == "quarantine":
            # CJK 抽取常失敗：保留但不標頁碼，提示人工確認
            flagged += 1
            quote, offset, page = c["quote"], 10**9, None
        else:
            span = g.matched_span or c["quote"]
            if g.char_offset and g.verdict not in ("EXACT", "EXACT_NOSPACE"):
                s0, s1 = snap_span(full_text, *g.char_offset)
                span = full_text[s0:s1]
            quote = re.sub(r"\s+", " ", span).strip()
            offset = g.char_offset[0] if g.char_offset else 10**9
            page = page_of(offset, page_starts) if g.char_offset else None
        if quote in seen:
            continue
        seen.add(quote)
        kept.append((offset, HighlightCandidate(
            quote=quote, page=page, category=c.get("category", ""),
            reason=c.get("reason", ""), verdict=g.verdict,
        )))
    kept.sort(key=lambda t: t[0])
    return [c for _, c in kept], erased, flagged


_GUIDE_DISCLAIMER = (
    "只有引文經過逐字比對 PDF；類型標記與理由是 AI 產出、未經核對，請對照原文判斷。"
    "畫不畫由你決定。"
)


def highlight_guide_markdown(title: str, cands: List[HighlightCandidate]) -> str:
    lines = [
        f"# 畫線候選：{title}",
        "",
        f"> claude-lit 生成 · {datetime.now():%Y-%m-%d}。{_GUIDE_DISCLAIMER}"
        "頁碼為 PDF 檔案頁序，可能與期刊頁碼不同。",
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


def highlight_guide_html(
    title: str, cands: List[HighlightCandidate], attachment_key: Optional[str]
) -> str:
    parts = [
        f"<h1>畫線候選：{html.escape(title)}</h1>",
        f"<p><em>claude-lit 生成 · {datetime.now():%Y-%m-%d}。{_GUIDE_DISCLAIMER}</em></p>",
        "<ul>",
    ]
    for c in cands:
        page = ""
        if c.page:
            page = f"PDF 第 {c.page} 頁"
            if attachment_key:
                page = f'<a href="{open_pdf_link(attachment_key, str(c.page))}">{page}</a>'
            page += " · "
        cat = f"<strong>[{html.escape(c.category)}]</strong> " if c.category else ""
        reason = f"<br/><em>{html.escape(c.reason)}</em>" if c.reason else ""
        parts.append(f"<li>{page}{cat}“{html.escape(c.quote)}”{reason}</li>")
    parts.append("</ul>")
    return "\n".join(parts)


def render_highlight_prompt(
    request: HighlightGuideRequest, content: str, title: str
) -> str:
    tpl_path = resolve_resource("templates/prompts/highlight_guide_template.jinja2")
    template = Template(tpl_path.read_text(encoding="utf-8"))
    return template.render(
        content=content[:_GUIDE_MAX_CHARS],
        title=title,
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
        pdf_path, title = src.pdf_path, src.title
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
    if len(full_text) > _GUIDE_MAX_CHARS:
        warnings.append(f"全文超過 {_GUIDE_MAX_CHARS} 字元，只就前段挑選候選")

    emit(ProgressEvent(stage="prompt", message="正在渲染提示詞..."))
    prompt = render_highlight_prompt(request, full_text, title)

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
    cands, erased, flagged = ground_candidates(raw, full_text, page_starts)
    emit(ProgressEvent(
        stage="ground",
        message=f"{len(cands)}/{len(raw)} 段定位到原文，丟棄 {erased}",
        current=len(cands), total=len(raw),
    ))
    if flagged:
        warnings.append(f"{flagged} 段中文原文無法逐字驗證（多為 PDF 抽取問題），已標為頁碼未定")
    if not cands:
        raise LLMGenerationError(
            "所有候選段落都無法在原文中定位", hint="模型可能改寫了原文；請換較強的模型重試"
        )

    emit(ProgressEvent(stage="write", message="正在寫入畫線提示..."))
    if request.output_path:
        out_path = Path(request.output_path)
    else:
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        name = src.cite_key if src and src.cite_key else _safe_filename(title)
        out_path = Path("output") / "highlights" / f"{_safe_filename(name)}_{stamp}.md"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(highlight_guide_markdown(title, cands), encoding="utf-8")

    note_key, note_updated = None, False
    if request.zotero_note and src is not None:
        emit(ProgressEvent(stage="zotero", message="正在存成 Zotero 筆記..."))
        att_key = src.attachments[0]["key"] if src.attachments else None
        note_key, note_updated = upsert_generated_note(
            client, src.item_key, highlight_guide_html(title, cands, att_key), HIGHLIGHT_GUIDE_TAG,
        )

    return HighlightGuideResult(
        output_file=str(out_path.resolve()),
        topic=title,
        candidates=cands,
        erased=erased,
        provider_used=used_provider,
        zotero_item_key=src.item_key if src else None,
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


def _year(item: Dict[str, Any]) -> Optional[str]:
    m = re.search(r"(\d{4})", item.get("date") or "")
    return m.group(1) if m else None


def _color_selected(ann: Dict[str, Any], colors: Optional[List[str]]) -> bool:
    if not colors:
        return True
    wanted = {c.strip().lower().lstrip("#") for c in colors}
    hex_c = (ann.get("annotationColor") or "").lower()
    return hex_c.lstrip("#") in wanted or color_name(hex_c) in wanted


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

    wanted_types = {t.lower() for t in request.annotation_types}
    anns: List[Tuple[Dict[str, Any], Dict[str, Any]]] = []
    empty = 0
    for att in src.attachments:
        for ann in _zotero_call(client.annotations, att["key"]):
            if (ann.get("annotationType") or "").lower() not in wanted_types:
                continue
            if not _color_selected(ann, request.colors):
                continue
            text = (ann.get("annotationText") or "").strip()
            comment = (ann.get("annotationComment") or "").strip()
            if not text and not comment:
                empty += 1
                continue
            anns.append((att, ann))
    if empty:
        warnings.append(f"{empty} 條標注沒有文字也沒有筆記（多為圖片或空白畫線），未產生卡片")
    if not anns:
        raise ZoteroError(
            f"「{src.title}」沒有符合條件的畫線或筆記",
            hint="請先在 Zotero reader 畫線；或放寬 annotation_types / colors 條件",
        )

    out_dir = Path(request.output_dir) if request.output_dir else Path("output") / "zotero_cards" / _safe_filename(cite_key)
    out_dir.mkdir(parents=True, exist_ok=True)
    card_tpl = _load_template("templates/markdown/zotero_annotation_card.jinja2")
    index_tpl = _load_template("templates/markdown/zotero_annotation_index.jinja2")
    index_name = f"{_safe_filename(cite_key)}-index"
    today = datetime.now().strftime("%Y-%m-%d")

    emit(ProgressEvent(stage="write", message=f"正在寫入 {len(anns)} 張卡片...", total=len(anns)))
    card_files: List[str] = []
    index_entries = []
    created = updated = skipped = 0
    expected = set()
    for i, (att, ann) in enumerate(anns, 1):
        ann_key = ann["key"]
        name = f"{_safe_filename(cite_key)}-{ann_key}"
        expected.add(f"{name}.md")
        path = out_dir / f"{name}.md"
        text = re.sub(r"\s+", " ", ann.get("annotationText") or "").strip()
        comment = _strip_html(ann.get("annotationComment") or "")
        page = (ann.get("annotationPageLabel") or "").strip() or None
        color = color_name(ann.get("annotationColor"))
        label = _short_label(comment) or _short_label(text) or ann_key

        tags = ["lit-card", f"zotero/{color}"]
        if color in request.color_labels:
            tags.append(request.color_labels[color])
        tags += [t.get("tag") for t in ann.get("tags") or [] if t.get("tag")]
        fm = {
            "title": label,
            "aliases": [label],
            "citekey": cite_key,
            "zotero_item": src.item_key,
            "zotero_annotation": ann_key,
            "page": page,
            "color": color,
            "color_hex": (ann.get("annotationColor") or "").lower() or None,
            "annotation_type": ann.get("annotationType"),
            "tags": list(dict.fromkeys(tags)),
            "created": today,
        }
        index_entries.append({"name": name, "label": label, "page": page})

        if path.exists() and not request.force:
            skipped += 1
            card_files.append(str(path.resolve()))
            continue
        existed = path.exists()
        path.write_text(card_tpl.render(
            frontmatter=_frontmatter(fm),
            quote=text,
            comment=comment,
            cite_key=cite_key,
            page=page,
            open_link=open_pdf_link(att["key"], page, ann_key),
            index_name=index_name,
        ).strip() + "\n", encoding="utf-8")
        card_files.append(str(path.resolve()))
        if existed:
            updated += 1
        else:
            created += 1

    prefix = f"{_safe_filename(cite_key)}-"
    orphans = sorted(
        str(p.resolve()) for p in out_dir.glob(f"{prefix}*.md")
        if p.name not in expected and p.name != f"{index_name}.md"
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
    index_path.write_text(index_tpl.render(
        frontmatter=_frontmatter(index_fm),
        title=src.title,
        authors=_authors(src.item),
        year=_year(src.item),
        cite_key=cite_key,
        select_link=f"zotero://select/library/items/{src.item_key}",
        cards=index_entries,
    ).strip() + "\n", encoding="utf-8")

    return ZoteroCardsResult(
        output_dir=str(out_dir.resolve()),
        index_file=str(index_path.resolve()),
        card_files=card_files,
        created=created,
        updated=updated,
        skipped=skipped,
        cite_key=cite_key,
        zotero_item_key=src.item_key,
        title=src.title,
        orphans=orphans,
        warnings=warnings,
    )
