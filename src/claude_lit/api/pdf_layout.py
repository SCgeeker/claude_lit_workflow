# -*- coding: utf-8 -*-
"""PDF 頁面版面分析：依文字幾何判定欄數、全寬區塊與非內文文字。

只看頁面上詞的位置，不需要期刊名稱或文章類型（openspec change layout-aware-extraction）。

流程：
1. 排除非內文：浮水印（drop）、稿件行號（drop）、旋轉的側邊文字（aside）
2. 把詞分成列（row），列內依大空白切成片段（fragment）
3. 只用「窄片段」找欄間空白帶：橫跨全頁的列（標題、摘要、全寬圖說）不參與，
   所以不會擋住其餘區域的分欄判定；支援二欄與三欄
4. 有片段明顯橫跨欄間的列為全寬列；其餘為分欄列。依列切出區域並排出閱讀順序

本模組只回傳區域與排除範圍；實際抽字在 api.zotero.page_text。
"""

import re
from dataclasses import dataclass, field
from statistics import median
from typing import Any, Dict, List, Sequence, Tuple

BBox = Tuple[float, float, float, float]  # (x0, top, x1, bottom)

# ── 欄間判定 ────────────────────────────────────────────────────────────────
# 跨越欄間空白的詞占比低於此值，視為分欄
_GUTTER_CROSS_MAX = 0.03
# 跨越占比在此之下、但仍高於 _GUTTER_CROSS_MAX：版面無法可靠判定，發警告
_GUTTER_CROSS_AMBIGUOUS = 0.10
# 每欄至少要有的字數占比（二欄、三欄）
_COLUMN_MIN_SHARE = 0.2
_COLUMN_MIN_SHARE_3 = 0.15
# 相鄰兩欄的垂直範圍重疊比例（取代舊的「左右基線對齊 ≥30%」條件）
_COLUMN_MIN_OVERLAP = 0.5
# 片段寬度達文字區寬度的這個比例，視為全寬片段，不參與欄間判定
_WIDE_FRAGMENT = 0.6
# 列內詞距大於字級的這個倍數，切成不同片段
_FRAGMENT_GAP = 1.0
# 判定分欄所需的最少字數（窄片段內）
_MIN_WORDS = 40
# 全寬列：片段跨過欄間，且欄間兩側各伸出文字區寬度的這個比例
_STRADDLE = 0.08
# 分欄區少於這麼多列時併入全寬（避免摘要中偶一行的大詞距把摘要切開）
_MIN_COLUMN_ROWS = 3

# ── 非內文 ──────────────────────────────────────────────────────────────────
# 頁緣（上下）比例：下載浮水印只在頁緣或旋轉文字中比對
_MARGIN_SHARE = 0.1
_WATERMARK = re.compile(
    r"^\s*(?:this\s+content\s+)?downloaded\s+(?:from|by)\b"
    r"|^\s*all\s+use\s+subject\s+to\b"
    r"|\bfor\s+personal\s+use\s+only\b",
    re.IGNORECASE,
)
# 出版平台封面頁的字樣；第 1 頁命中其中 2 種以上即視為封面
_COVER_PATTERNS = [
    re.compile(p, re.IGNORECASE) for p in (
        r"this article was downloaded by",
        r"full terms\s*&\s*conditions of access",
        r"to cite this article",
        r"submit your article to this journal",
        r"view related articles",
        r"view crossmark data",
        r"citing articles\s*:",
        r"article views\s*:",
        r"jstor is a not-for-profit",
        r"your use of the jstor archive",
        r"stable url\s*:",
        r"see discussions, stats, and author profiles",
        r"all content following this page was uploaded by",
        r"researchgate",
        r"additional services and information for",
        r"email alerts\s*:",
        r"subscriptions\s*:",
        r"reprints\s*:",
        r"permissions\s*:",
        r"downloaded from",
        r"terms and conditions",
    )
]
_COVER_MIN_HITS = 2
_COVER_MAX_WORDS = 450
# 稿件行號：同一 x 位置至少這麼多個純數字詞（或 3 個以上連續整數），且全在文字區左側或右側
_LINE_NUMBER_MIN = 5
_LINE_NUMBER_X_TOL = 3.0
_NUMBER = re.compile(r"^\d{1,4}$")


@dataclass
class Region:
    """一個要抽字的區域；kind 為 'full'（全寬）或 'column'。"""

    kind: str
    bbox: BBox


@dataclass
class PageLayout:
    columns: int = 1
    gutters: List[float] = field(default_factory=list)
    regions: List[Region] = field(default_factory=list)  # 依閱讀順序
    drop: List[BBox] = field(default_factory=list)  # 不輸出的文字範圍
    aside: List[BBox] = field(default_factory=list)  # 移到旁文的文字範圍
    cover: bool = False
    ambiguous: bool = False

    @property
    def simple(self) -> bool:
        """單欄且無任何排除：沿用整頁抽取。"""
        return len(self.regions) <= 1 and not self.drop and not self.aside and not self.cover


# ── 基本幾何 ────────────────────────────────────────────────────────────────


def _h(w: Dict[str, Any]) -> float:
    return max(float(w["bottom"]) - float(w["top"]), 1.0)


def group_rows(words: Sequence[Dict[str, Any]]) -> List[List[Dict[str, Any]]]:
    """依垂直位置把詞分成列；同一列的詞垂直中心相差不到半個字高。"""
    rows: List[List[Dict[str, Any]]] = []
    for w in sorted(words, key=lambda w: (float(w["top"]), float(w["x0"]))):
        c = (float(w["top"]) + float(w["bottom"])) / 2
        if rows:
            last = rows[-1]
            lc = sum((float(x["top"]) + float(x["bottom"])) / 2 for x in last) / len(last)
            if abs(c - lc) <= 0.5 * min(_h(w), median(_h(x) for x in last)):
                last.append(w)
                continue
        rows.append([w])
    for r in rows:
        r.sort(key=lambda w: float(w["x0"]))
    return rows


@dataclass
class Fragment:
    words: List[Dict[str, Any]]

    @property
    def x0(self) -> float:
        return min(float(w["x0"]) for w in self.words)

    @property
    def x1(self) -> float:
        return max(float(w["x1"]) for w in self.words)

    @property
    def top(self) -> float:
        return min(float(w["top"]) for w in self.words)

    @property
    def bottom(self) -> float:
        return max(float(w["bottom"]) for w in self.words)

    @property
    def width(self) -> float:
        return self.x1 - self.x0


def split_fragments(row: Sequence[Dict[str, Any]]) -> List[Fragment]:
    """列內依大詞距切成片段：雙欄同高度的兩行會切成左右兩段。"""
    frags: List[Fragment] = []
    cur: List[Dict[str, Any]] = []
    for w in row:
        if cur:
            gap = float(w["x0"]) - float(cur[-1]["x1"])
            if gap > _FRAGMENT_GAP * min(_h(w), _h(cur[-1])):
                frags.append(Fragment(cur))
                cur = []
        cur.append(w)
    if cur:
        frags.append(Fragment(cur))
    return frags


def _span_overlap(a: Tuple[float, float], b: Tuple[float, float]) -> float:
    inter = min(a[1], b[1]) - max(a[0], b[0])
    shortest = min(a[1] - a[0], b[1] - b[0])
    if shortest <= 0:
        return 0.0
    return max(inter, 0.0) / shortest


# ── 欄間判定 ────────────────────────────────────────────────────────────────


@dataclass
class _Narrow:
    """窄片段的詞（參與欄間判定者）。"""

    frags: List[Fragment]

    @property
    def n(self) -> int:
        return sum(len(f.words) for f in self.frags)

    def cross(self, x: float) -> int:
        return sum(len(f.words) for f in self.frags if f.x0 < x < f.x1)

    def between(self, a: float, b: float) -> List[Dict[str, Any]]:
        return [w for f in self.frags for w in f.words if float(w["x0"]) >= a and float(w["x1"]) <= b]


def _text_extent(words: Sequence[Dict[str, Any]]) -> Tuple[float, float]:
    xs0 = sorted(float(w["x0"]) for w in words)
    xs1 = sorted(float(w["x1"]) for w in words)
    k = max(len(words) // 50, 0)  # 去掉頭尾 2% 的離群詞（頁碼、側邊殘字）
    return xs0[k], xs1[len(xs1) - 1 - k]


def _bands(narrow: _Narrow, lo: float, hi: float, steps: int, limit: float) -> List[float]:
    """lo–hi 間跨越詞數 ≤ limit 的連續空白帶；每帶取跨越最少的位置（同數取中間）。"""
    out: List[float] = []
    band: List[Tuple[float, int]] = []
    for i in range(steps + 1):
        x = lo + (hi - lo) * i / steps
        c = narrow.cross(x)
        if c <= limit:
            band.append((x, c))
            continue
        if band:
            out.append(_band_center(band))
            band = []
    if band:
        out.append(_band_center(band))
    return out


def _band_center(band: List[Tuple[float, int]]) -> float:
    best = min(c for _, c in band)
    xs = [x for x, c in band if c == best]
    return xs[len(xs) // 2]


def _columns_ok(narrow: _Narrow, edges: List[float], min_share: float) -> bool:
    n = narrow.n
    spans = []
    for a, b in zip(edges, edges[1:]):
        ws = narrow.between(a, b)
        if len(ws) / n < min_share:
            return False
        spans.append((min(float(w["top"]) for w in ws), max(float(w["bottom"]) for w in ws)))
    return all(_span_overlap(s, t) >= _COLUMN_MIN_OVERLAP for s, t in zip(spans, spans[1:]))


def find_gutters(
    words: Sequence[Dict[str, Any]], width: float, x0: float = 0.0
) -> Tuple[List[float], bool]:
    """找欄間位置（0、1 或 2 個），回傳 (欄間 x 列表, 是否無法可靠判定)。

    只用窄片段：橫跨全頁的標題、摘要、全寬圖說不會擋住分欄判定。
    條件：跨越欄間的詞 ≤ 3%；每欄字數 ≥ 20%（三欄 15%）；相鄰欄的垂直範圍重疊 ≥ 50%。
    左右欄基線是否對齊不列入條件。x0 為頁面左緣（回傳的欄間為同一座標系）。
    """
    if len(words) < _MIN_WORDS or width <= 0:
        return [], False
    left, right = _text_extent(words)
    text_w = right - left
    if text_w <= 0:
        return [], False
    frags = [f for row in group_rows(words) for f in split_fragments(row)]
    narrow = _Narrow([f for f in frags if f.width < _WIDE_FRAGMENT * text_w])
    n = narrow.n
    if n < _MIN_WORDS:
        return [], False
    edges_lo, edges_hi = -1e9, 1e9

    # 三欄：欄間分別落在頁寬 20–45%、55–80%
    limit = _GUTTER_CROSS_MAX * n
    g1s = _bands(narrow, x0 + width * 0.20, x0 + width * 0.45, 50, limit)
    g2s = _bands(narrow, x0 + width * 0.55, x0 + width * 0.80, 50, limit)
    for g1 in g1s:
        for g2 in g2s:
            if _columns_ok(narrow, [edges_lo, g1, g2, edges_hi], _COLUMN_MIN_SHARE_3):
                return [g1, g2], False

    # 二欄：欄間落在頁寬 35–65%，取跨越最少者
    steps = 60
    best_x, best_cross = None, None
    for i in range(steps + 1):
        x = x0 + width * (0.35 + 0.30 * i / steps)
        c = narrow.cross(x)
        if best_cross is None or c < best_cross:
            best_x, best_cross = x, c
    if best_x is None or not _columns_ok(narrow, [edges_lo, best_x, edges_hi], _COLUMN_MIN_SHARE):
        return [], False
    ratio = best_cross / n
    if ratio <= _GUTTER_CROSS_MAX:
        return [best_x], False
    return [], ratio <= _GUTTER_CROSS_AMBIGUOUS


# ── 非內文 ──────────────────────────────────────────────────────────────────


def _bbox(ws: Sequence[Dict[str, Any]]) -> BBox:
    return (
        min(float(w["x0"]) for w in ws), min(float(w["top"]) for w in ws),
        max(float(w["x1"]) for w in ws), max(float(w["bottom"]) for w in ws),
    )


def _row_text(ws: Sequence[Dict[str, Any]]) -> str:
    return " ".join(w.get("text", "") for w in ws)


def is_cover_page(text: str, n_words: int) -> bool:
    """出版平台附加的封面頁（Taylor & Francis、JSTOR、ResearchGate、SAGE 等）。"""
    if n_words > _COVER_MAX_WORDS:
        return False
    hits = sum(1 for p in _COVER_PATTERNS if p.search(text))
    return hits >= _COVER_MIN_HITS


def line_number_words(words: Sequence[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """稿件行號：同一 x 位置排成直行的純數字詞，整行位於其他文字的左側或右側。"""
    nums = [w for w in words if _NUMBER.match(w.get("text", ""))]
    if len(nums) < 3:
        return []
    others = [w for w in words if not _NUMBER.match(w.get("text", ""))]
    if not others:
        return []
    text_left = min(float(w["x0"]) for w in others)
    text_right = max(float(w["x1"]) for w in others)
    out: Dict[int, Dict[str, Any]] = {}
    for edge in ("x1", "x0"):  # 行號可能靠右或靠左對齊
        groups: List[List[Dict[str, Any]]] = []
        for w in sorted(nums, key=lambda w: float(w[edge])):
            if groups and float(w[edge]) - float(groups[-1][-1][edge]) <= _LINE_NUMBER_X_TOL:
                groups[-1].append(w)
            else:
                groups.append([w])
        for g in groups:
            if len(g) < _LINE_NUMBER_MIN and not (len(g) >= 3 and _consecutive(g)):
                continue
            if max(float(w["x1"]) for w in g) <= text_left or min(float(w["x0"]) for w in g) >= text_right:
                out.update((id(w), w) for w in g)
    return list(out.values())


def _consecutive(ws: Sequence[Dict[str, Any]]) -> bool:
    """由上而下是連續整數（頁末只剩幾行的稿件頁）。"""
    vals = [int(w["text"]) for w in sorted(ws, key=lambda w: float(w["top"]))]
    return all(b == a + 1 for a, b in zip(vals, vals[1:]))


def _vertical_runs(words: Sequence[Dict[str, Any]]) -> List[List[Dict[str, Any]]]:
    """旋轉文字依 x 分成直行。"""
    runs: List[List[Dict[str, Any]]] = []
    for w in sorted(words, key=lambda w: (round(float(w["x0"])), float(w["top"]))):
        if runs and abs(float(w["x0"]) - float(runs[-1][-1]["x0"])) <= 2:
            runs[-1].append(w)
        else:
            runs.append([w])
    return runs


# ── 主函式 ──────────────────────────────────────────────────────────────────


def analyze_page(
    words: Sequence[Dict[str, Any]], page_bbox: BBox, *, page_index: int = 0, n_pages: int = 1
) -> PageLayout:
    """依詞的位置判定一頁的版面。

    words：pdfplumber extract_words 的結果（需含 upright）。
    page_bbox：頁面的 (x0, top, x1, bottom)。
    """
    px0, ptop, px1, pbottom = page_bbox
    width, height = px1 - px0, pbottom - ptop
    layout = PageLayout()

    # 1. 封面頁（只看第 1 頁，且之後還有頁）
    if page_index == 0 and n_pages > 1 and words:
        if is_cover_page(_row_text(words), len(words)):
            layout.cover = True
            return layout

    # 2. 旋轉的側邊文字：浮水印丟掉，其餘移到旁文
    upright = [w for w in words if w.get("upright", True)]
    rotated = [w for w in words if not w.get("upright", True)]
    for run in _vertical_runs(rotated):
        text = "".join(w.get("text", "") for w in run)
        spaced = _row_text(run)
        target = layout.drop if (_WATERMARK.search(spaced) or _WATERMARK.search(text)) else layout.aside
        target.append(_bbox(run))

    # 3. 頁緣的下載浮水印、稿件行號
    rows = group_rows(upright)
    body: List[Dict[str, Any]] = []
    for row in rows:
        top, bottom = float(row[0]["top"]), max(float(w["bottom"]) for w in row)
        in_margin = (top - ptop) < height * _MARGIN_SHARE or (pbottom - bottom) < height * _MARGIN_SHARE
        if in_margin and _WATERMARK.search(_row_text(row)):
            layout.drop.append(_bbox(row))
        else:
            body.extend(row)
    numbers = line_number_words(body)
    if numbers:
        ids = {id(w) for w in numbers}
        layout.drop.extend(_bbox([w]) for w in numbers)
        body = [w for w in body if id(w) not in ids]

    # 4. 欄間
    gutters, ambiguous = find_gutters(body, width, px0)
    layout.ambiguous = ambiguous
    if not gutters:
        layout.regions = [Region("full", page_bbox)]
        return layout
    layout.columns = len(gutters) + 1
    layout.gutters = list(gutters)
    layout.regions = _order_regions(body, layout.gutters, page_bbox)
    return layout


def _order_regions(body: Sequence[Dict[str, Any]], gutters: List[float], page_bbox: BBox) -> List[Region]:
    """依列切出全寬區與分欄區，排出閱讀順序。

    順序：頁首的全寬區（標題、摘要）→ 各欄（同一欄在各分欄區的部分依序相接，
    即正文繞過頁中的全寬圖表）→ 其餘全寬區（頁中圖表、頁底註腳），由上而下。
    """
    px0, ptop, px1, pbottom = page_bbox
    left, right = _text_extent(body)
    text_w = right - left
    rows = group_rows(body)

    def is_full(row) -> bool:
        for f in split_fragments(row):
            for g in gutters:
                if f.x0 < g - _STRADDLE * text_w and f.x1 > g + _STRADDLE * text_w:
                    return True
        return False

    kinds = ["full" if is_full(r) else "column" for r in rows]
    # 全寬段落的末行（短、不跨欄）：緊接在全寬列之後、行距相同、左緣對齊者仍屬全寬
    for i in range(1, len(rows)):
        if kinds[i] != "column" or kinds[i - 1] != "full":
            continue
        prev, row = rows[i - 1], rows[i]
        pitch = float(row[0]["top"]) - float(prev[0]["top"])
        if i >= 2 and kinds[i - 2] == "full":
            normal = float(prev[0]["top"]) - float(rows[i - 2][0]["top"])
        else:
            normal = 1.5 * _h(prev[0])
        aligned = abs(float(row[0]["x0"]) - float(prev[0]["x0"])) <= 2
        if aligned and len(split_fragments(row)) == 1 and 0 < pitch <= 1.2 * normal:
            kinds[i] = "full"
    # 太短的分欄區併入全寬
    i = 0
    while i < len(rows):
        j = i
        while j < len(rows) and kinds[j] == kinds[i]:
            j += 1
        if kinds[i] == "column" and j - i < _MIN_COLUMN_ROWS:
            for k in range(i, j):
                kinds[k] = "full"
        i = j

    # 連續同類的列合成一段；段與段的分界取兩段之間空白的中點
    runs: List[Tuple[str, float, float]] = []
    for row, kind in zip(rows, kinds):
        top, bottom = min(float(w["top"]) for w in row), max(float(w["bottom"]) for w in row)
        if runs and runs[-1][0] == kind:
            runs[-1] = (kind, runs[-1][1], max(runs[-1][2], bottom))
        else:
            runs.append((kind, top, bottom))
    if not any(k == "column" for k, _, _ in runs):
        return [Region("full", page_bbox)]

    bounds = [ptop]
    for (_, _, b), (_, t, _) in zip(runs, runs[1:]):
        bounds.append((b + t) / 2)
    bounds.append(pbottom)

    xs = [px0] + list(gutters) + [px1]
    lead: List[Region] = []
    cols: List[List[Region]] = [[] for _ in range(len(xs) - 1)]
    rest: List[Region] = []
    seen_column = False
    for (kind, _, _), y0, y1 in zip(runs, bounds, bounds[1:]):
        if kind == "full":
            (rest if seen_column else lead).append(Region("full", (px0, y0, px1, y1)))
            continue
        seen_column = True
        for c, (a, b) in enumerate(zip(xs, xs[1:])):
            cols[c].append(Region("column", (a, y0, b, y1)))
    return lead + [r for col in cols for r in col] + rest


def contains_center(obj: Dict[str, Any], box: BBox) -> bool:
    """物件中心落在 box 內（左上含、右下不含，避免同一字落在兩個相鄰區域）。"""
    try:
        cx = (float(obj["x0"]) + float(obj["x1"])) / 2
        cy = (float(obj["top"]) + float(obj["bottom"])) / 2
    except (KeyError, TypeError, ValueError):
        return False
    return box[0] <= cx < box[2] and box[1] <= cy < box[3]


def in_any(obj: Dict[str, Any], boxes: Sequence[BBox]) -> bool:
    """物件中心落在任一範圍內（範圍邊界都含）。"""
    try:
        cx = (float(obj["x0"]) + float(obj["x1"])) / 2
        cy = (float(obj["top"]) + float(obj["bottom"])) / 2
    except (KeyError, TypeError, ValueError):
        return False
    return any(b[0] - 0.5 <= cx <= b[2] + 0.5 and b[1] - 0.5 <= cy <= b[3] + 0.5 for b in boxes)


__all__ = [
    "BBox", "Region", "PageLayout", "analyze_page", "find_gutters", "group_rows",
    "split_fragments", "is_cover_page", "line_number_words", "contains_center", "in_any",
]
