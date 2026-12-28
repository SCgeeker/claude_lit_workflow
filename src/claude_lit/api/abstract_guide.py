# -*- coding: utf-8 -*-
"""畫線候選的摘要線索：在 PDF 中定位摘要、拆句編號、標定角色，並對應到內文段落

摘要只當線索：定位到的摘要段會從可選範圍移除，候選改從內文挑選。角色仿結構式摘要
（背景／目的／方法／結果／結論）；期刊已有標題時沿用，沒有時由 LLM 標定。
對應段落是「優先」而非限制：來自其他段落的候選保留並標示。
"""

import html
import re
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Sequence, Tuple

from claude_lit.checkers.grounding_checker import ground_card

from .models import AbstractSentence
from .slide_input import _APPENDIX_HEADING, _REF_GUARD, _REFERENCES_HEADING

Span = Tuple[int, int]

# ── 斷句（畫線候選對齊句首也用這組規則）────────────────────────────────────────

# 句末：中文句末標點，或西文 .!? 後接空白、再接大寫字母或引號／括號開頭
SENTENCE_BREAK = re.compile(r"[。！？]\s*|[.!?]\s+(?=[\"“‘'(\[A-Z])")
# 句點後不算句末的縮寫（不分大小寫）
_ABBREVIATIONS = {
    "al", "fig", "figs", "eg", "ie", "cf", "viz", "vs", "etc", "eq", "eqs", "ref", "refs",
    "no", "vol", "pp", "p", "ch", "sec", "dr", "mr", "ms", "prof", "approx", "resp", "ca",
}
_TOKEN_BEFORE = re.compile(r"([A-Za-z.]+)$")


def is_abbreviation(text: str, dot_index: int) -> bool:
    """dot_index 的句點是否屬於縮寫（et al.、Fig.、e.g.、i.e.、單一大寫字母縮名等）。"""
    m = _TOKEN_BEFORE.search(text[:dot_index])
    if not m:
        return False
    token = m.group(1).strip(".").replace(".", "").lower()
    if token in _ABBREVIATIONS:
        return True
    return len(m.group(1).strip(".")) == 1 and m.group(1)[-1].isupper()  # 人名縮寫 J. Smith


def split_sentences(text: str) -> List[str]:
    text = re.sub(r"\s+", " ", text or "").strip()
    out, start = [], 0
    for m in SENTENCE_BREAK.finditer(text):
        if text[m.start()] == "." and is_abbreviation(text, m.start()):
            continue
        out.append(text[start:m.end()].strip())
        start = m.end()
    out.append(text[start:].strip())
    return [s for s in out if s]


# ── 角色 ──────────────────────────────────────────────────────────────────────

# 前五項仿結構式摘要；後三項用於沒有方法與結果段的理論或回顧論文
ROLES = ("背景", "目的", "方法", "結果", "結論", "問題", "主張", "論據")
_ROLE_ALIASES = {
    "背景": "背景", "background": "背景", "introduction": "背景", "context": "背景", "rationale": "背景",
    "目的": "目的", "目標": "目的", "假設": "目的", "objective": "目的", "aim": "目的", "purpose": "目的",
    "goal": "目的", "hypothesis": "目的", "hypotheses": "目的",
    "方法": "方法", "method": "方法", "materials and method": "方法", "methodology": "方法",
    "design": "方法", "participant": "方法", "procedure": "方法", "measure": "方法",
    "結果": "結果", "發現": "結果", "result": "結果", "finding": "結果",
    "結論": "結論", "討論": "結論", "意義": "結論", "conclusion": "結論", "discussion": "結論",
    "implication": "結論", "significance": "結論", "interpretation": "結論",
    "問題": "問題", "problem": "問題", "主張": "主張", "claim": "主張", "論據": "論據", "argument": "論據",
}
_LABEL_WORDS = (
    r"(?:Background|Introduction|Context|Rationale|Objectives?|Aims?|Purpose|Goals?|Hypothes[ie]s"
    r"|Materials\s+and\s+Methods|Methods?|Methodology|Design|Participants|Procedures?|Measures"
    r"|(?:Main\s+)?Results?|Findings|Conclusions?|Discussion|Implications|Significance|Interpretation"
    r"|背景|目的|目標|方法|結果|發現|結論|討論|意義)"
    r"(?:\s*(?:/|&|and|與|及)\s*[A-Za-z\u4e00-\u9fff]+)?"
)
_JOURNAL_LABEL = re.compile(
    r"(?:^|(?<=[.!?。！？])\s+|\n\s*)(" + _LABEL_WORDS + r")(?:\s*[:：]\s*|[ \t]*\n)", re.IGNORECASE)


def normalize_roles(text: str) -> List[str]:
    """「目的、方法」「Results/Conclusion」→ 角色清單；不認得的字詞略過。"""
    out: List[str] = []
    whole = " ".join((text or "").split()).lower().strip("[]【】（）() .。*")
    whole = re.sub(r"^main\s+", "", whole)
    parts = [whole] if whole.rstrip("s") in _ROLE_ALIASES else re.split(
        r"[、,，/／＋+&;；|｜]|\band\b|[與及和]", whole)
    for part in parts:
        key = part.strip("[]【】（）() .。*")
        role = _ROLE_ALIASES.get(key) or _ROLE_ALIASES.get(key.rstrip("s"))
        if role and role not in out:
            out.append(role)
    return out


def abstract_sentences(text: str) -> List[AbstractSentence]:
    """摘要 → 編號句子（A1、A2…）。有兩個以上期刊標題時，各句沿用所屬標題與角色。"""
    text = (text or "").strip()
    labels = list(_JOURNAL_LABEL.finditer(text))
    if len({m.group(1).lower() for m in labels}) < 2:
        labels = []
    parts: List[Tuple[str, str]] = []
    first = labels[0].start() if labels else len(text)
    parts += [("", s) for s in split_sentences(text[:first])]
    for i, m in enumerate(labels):
        end = labels[i + 1].start() if i + 1 < len(labels) else len(text)
        label = " ".join(m.group(1).split())
        body = text[m.end():end].lstrip(" \t\r\n.,;:。，；：")   # 標題後多餘的標點
        parts += [(label, s) for s in split_sentences(body)]
    return [
        AbstractSentence(id=f"A{i}", text=s, label=label, roles=normalize_roles(label))
        for i, (label, s) in enumerate(parts, 1)
    ]


# ── 在 PDF 全文中定位摘要 ─────────────────────────────────────────────────────

_FRONT_PAGES = 3          # 只在前幾頁找摘要（含出版平台封面）
_MIN_MATCHED = 0.5        # Zotero 摘要至少這個比例的字在 PDF 找到，才算定位成功
_GRAM = 18                # 比對片段的字數（只計字母、數字與漢字）
_WINDOW_RATIO = 2.2       # 摘要在 PDF 中佔的範圍上限（相對摘要長度；側欄交錯時會變長）
_MAX_GAP = 60             # 相鄰命中之間在此以內視為同一段（抽取雜訊、交錯的側欄文字）
_MIN_RUN = 80             # 比這短的零星命中多為引言重複的用語，不算摘要
_HEADING_MIN, _HEADING_MAX = 100, 5000

_ABSTRACT_HEADING = re.compile(
    r"^[ \t]*(?:(?:Abstract|A\s?B\s?S\s?T\s?R\s?A\s?C\s?T|摘\s*要)[ \t]*(?:[:：.．—–-][ \t]*|\n|[ \t](?=[A-Z\u4e00-\u9fff]))"
    r"|Summary[ \t]*\n)",
    re.IGNORECASE | re.MULTILINE,
)
_ABSTRACT_END = re.compile(
    r"^[ \t]*(?:(?:Key\s?-?words?|Index\s+Terms|關鍵[詞字])\b.*|(?:關鍵[詞字]).*"
    r"|[∗*†‡][ \t]?(?:Equal|Corresponding|These|Authors?)\b.*"
    r"|Contents|目錄|(?:[1I]\.?[ \t]+)?(?:Introduction|緒論|前言|引言|壹、.*))[ \t]*$",
    re.IGNORECASE | re.MULTILINE,
)


@dataclass
class AbstractInfo:
    sentences: List[AbstractSentence] = field(default_factory=list)
    spans: List[Span] = field(default_factory=list)   # 摘要在全文中的位置；空 = 未定位
    text: str = ""                                    # 比對「候選是否抄自摘要」用

    @property
    def located(self) -> bool:
        return bool(self.spans)

    def contains(self, quote: str) -> bool:
        """候選是否抄自摘要。"""
        return bool(self.text) and ground_card(quote, self.text).disposition == "keep"


def clean_abstract(text: Optional[str]) -> str:
    """Zotero 摘要欄位 → 純文字（去掉 <jats:p> 等標籤與開頭的 Abstract 字樣），保留換行。"""
    text = html.unescape(re.sub(r"</?[A-Za-z][^<>]*>", "\n", text or ""))
    return re.sub(r"^\s*(?:Abstract|摘要)\s*[:：.\n]\s*", "", text, flags=re.IGNORECASE).strip()


def _squash(text: str) -> Tuple[str, List[int]]:
    """只留字母數字（小寫）與各字在原文的位置；忽略空白、連字與標點差異。"""
    chars, idx = [], []
    for i, c in enumerate(text):
        if c.isalnum():
            for low in c.lower():
                chars.append(low)
                idx.append(i)
    return "".join(chars), idx


def _front_regions(text: str, page_map) -> List[Span]:
    """前幾頁的正文（相連的一段），以及前幾頁各自的旁文。

    摘要字級常比正文小，抽取時會被當成旁文移到全文末，所以旁文也要找。
    """
    if not page_map or isinstance(page_map[0], int):   # 沒有頁碼區段表：只看開頭
        return [(0, min(len(text), 15000))]
    bounds = [s for s, _ in page_map] + [len(text)]
    n_main = next((i for i, (_, p) in enumerate(page_map) if p != i + 1), len(page_map))
    regions = [(0, bounds[min(_FRONT_PAGES, n_main)])]
    regions += [
        (bounds[i], bounds[i + 1]) for i in range(n_main, len(page_map)) if page_map[i][1] <= _FRONT_PAGES
    ]
    return regions


def _match_region(known: str, text: str, region: Span) -> Tuple[float, List[Span]]:
    """在區域中找出與摘要相同的文字，回傳 (摘要被找到的比例, 位置)。

    以 _GRAM 字的片段比對而非整句：首頁的側欄資訊或另一欄常與摘要逐行交錯，整句比對會失敗。
    只採計最密集的一段範圍，避免引言重複用語被當成摘要。
    """
    needle = _squash(known)[0]
    hay, idx = _squash(text[region[0]:region[1]])
    if len(needle) < _GRAM or len(hay) < _GRAM:
        return 0.0, []
    grams = {needle[i:i + _GRAM] for i in range(len(needle) - _GRAM + 1)}
    runs: List[List[int]] = []   # 連續命中的範圍（hay 座標）
    for i in range(len(hay) - _GRAM + 1):
        if hay[i:i + _GRAM] in grams:
            if runs and i <= runs[-1][1]:
                runs[-1][1] = i + _GRAM
            else:
                runs.append([i, i + _GRAM])
    window = _WINDOW_RATIO * len(needle)
    best: Tuple[int, List[List[int]]] = (0, [])
    for i, (start, _) in enumerate(runs):
        inside = [r for r in runs[i:] if r[1] - start <= window]
        total = sum(e - s for s, e in inside)
        if total > best[0]:
            best = (total, inside)
    merged: List[List[int]] = []
    for s, e in best[1]:
        if merged and s - merged[-1][1] <= _MAX_GAP:
            merged[-1][1] = e
        else:
            merged.append([s, e])
    merged = [r for r in merged if r[1] - r[0] >= _MIN_RUN]
    longest = max(merged, key=lambda r: r[1] - r[0], default=None)
    if longest and longest[1] - longest[0] >= 0.9 * len(needle):
        merged = [longest]   # 摘要完整連續：其餘命中是引言重複的用語
    spans = [(region[0] + idx[s], region[0] + idx[e - 1] + 1) for s, e in merged]
    # 句末標點不在比對字元內，一併納入
    spans = [(s, e + len(re.match(r"[.!?。！？”\"')\]]*", text[e:]).group())) for s, e in spans]
    return min(1.0, best[0] / len(needle)), spans


def _find_by_heading(text: str, regions: List[Span]) -> Optional[Span]:
    for lo, hi in regions:
        for m in _ABSTRACT_HEADING.finditer(text, lo, hi):
            end = _ABSTRACT_END.search(text, m.end() + _HEADING_MIN, min(hi, m.end() + _HEADING_MAX))
            if end:
                return m.end(), end.start()
    return None


# 結構式摘要的標題（需有冒號，內文的「Method」等獨立標題行不算）
_COLON_LABEL = re.compile(
    r"(?:^|(?<=[.!?。！？])\s+)[ \t]*(" + _LABEL_WORDS + r")[ \t]*[:：]", re.IGNORECASE | re.MULTILINE)
_LABEL_REACH = 2500       # 相鄰標題之間的字數上限
_LAST_PART_MAX = 1500     # 最後一個標題之後，摘要最多再延伸多長


def _find_by_labels(text: str, region: Span) -> Optional[Span]:
    """以連續的結構式標題（Purpose: … Method: … Results: …）找摘要。

    部分版面（如 Taylor & Francis）的 ABSTRACT 標題在側欄，抽取後與主欄的摘要正文分開。
    須由背景或目的開頭，且有三個以上不同角色。
    """
    marks = [(m, normalize_roles(m.group(1))) for m in _COLON_LABEL.finditer(text, *region)]
    for i, (first, roles) in enumerate(marks):
        if not {"背景", "目的"} & set(roles):
            continue
        chain, seen = [first], set(roles)
        for m, more in marks[i + 1:]:
            if m.start() - chain[-1].end() > _LABEL_REACH:
                break
            chain.append(m)
            seen.update(more)
        if len(seen) >= 3:
            return first.start(1), _last_part_end(text, first.start(1), chain[-1].end(), region[1])
    return None


def _last_part_end(text: str, start: int, last: int, limit: int) -> int:
    """最後一個標題之後，摘要在哪裡結束：關鍵詞或引言標題，否則第一個以句點結尾的短行。"""
    limit = min(limit, last + _LAST_PART_MAX)
    end = _ABSTRACT_END.search(text, last, limit)
    if end:
        limit = end.start()
    width = max((len(ln) for ln in text[start:last].split("\n")), default=0)
    pos, first_stop = last, None
    while pos < limit:
        nl = text.find("\n", pos, limit)
        stop = nl if nl >= 0 else limit
        line_start = text.rfind("\n", 0, pos) + 1
        if text[pos:stop].rstrip().endswith((".", "。", "!", "?")):
            first_stop = first_stop or stop
            if stop - line_start < 0.85 * width:
                return stop
        pos = stop + 1
    return limit if end else (first_stop or limit)


def find_abstract(
    text: str, page_map, zotero_abstract: Optional[str] = None, *, whole_item: bool = True
) -> AbstractInfo:
    """定位摘要：先以 Zotero 摘要欄位比對 PDF 前幾頁，不行再找結構式標題或 Abstract 標題。

    都找不到但 Zotero 有摘要時，仍以它為線索（spans 為空）；whole_item=False（書目有多個
    PDF，摘要屬於整本書而非該章）時不這麼做。完全沒有摘要時回傳空的 AbstractInfo。
    """
    regions = _front_regions(text, page_map)
    known = clean_abstract(zotero_abstract)
    if len(known) >= 100:
        ratio, spans = max(
            (_match_region(known, text, r) for r in regions), key=lambda t: t[0], default=(0.0, []))
        if spans and ratio >= _MIN_MATCHED:
            in_pdf = "\n".join(text[s:e] for s, e in spans)
            return AbstractInfo(abstract_sentences(known), spans, in_pdf + "\n" + known)
    span = _find_by_labels(text, regions[0]) or _find_by_heading(text, regions)
    if span:
        body = text[span[0]:span[1]]
        return AbstractInfo(abstract_sentences(body), [span], body)
    if len(known) >= 100 and whole_item:
        return AbstractInfo(abstract_sentences(known), [], known)
    return AbstractInfo()


def mask_spans(text: str, spans: Sequence[Span]) -> str:
    """以等長空白蓋掉摘要；其他文字的位置（與頁碼對應）不變。"""
    for s, e in spans:
        text = text[:s] + " " * (e - s) + text[e:]
    return text


def cut_spans(text: str, spans: Sequence[Span]) -> str:
    """移除摘要後的全文（送給 LLM 用）。"""
    for s, e in sorted(spans, reverse=True):
        text = text[:s].rstrip() + "\n\n" + text[e:].lstrip()
    return text


def references_spans(text: str, page_map) -> List[Span]:
    """正文中參考文獻的範圍（規則同 slide_input.strip_references；其後的附錄與旁文不算）。"""
    main_end = len(text)
    if page_map and not isinstance(page_map[0], int):
        main_end = next((s for i, (s, p) in enumerate(page_map) if p != i + 1), len(text))
    heads = [m for m in _REFERENCES_HEADING.finditer(text, 0, main_end) if m.start() >= main_end * _REF_GUARD]
    if not heads:
        return []
    start = heads[-1].start()
    appendix = _APPENDIX_HEADING.search(text, heads[-1].end(), main_end)
    return [(start, appendix.start() if appendix else main_end)]


# ── 內文段落 ──────────────────────────────────────────────────────────────────

SECTIONS = ("引言", "方法", "結果", "討論", "其他")
# 角色 → 優先段落；理論論文的角色（問題、主張、論據）沒有固定段落，不檢查
PREFERRED = {"背景": {"引言"}, "目的": {"引言"}, "方法": {"方法"}, "結果": {"結果"}, "結論": {"討論"}}
_SECTION_WORDS = [
    (re.compile(r"results?\s*(?:and|&)\s*discussions?|結果與討論", re.I), ("結果", "討論")),
    (re.compile(r"method|materials|方法", re.I), ("方法",)),
    (re.compile(r"result|finding|結果", re.I), ("結果",)),
    (re.compile(r"discussion|conclusion|concluding|討論|結論", re.I), ("討論",)),
    (re.compile(r"introduction|background|literature\s+review|引言|前言|緒論|文獻", re.I), ("引言",)),
]
_NUM = r"(?:\d+(?:\.\d+)*\.?[ \t]+|[IVX]+\.[ \t]+|[壹貳參肆伍陸一二三四五六]、[ \t]*)?"
_SECTION_HEADING = re.compile(
    rf"^[ \t]*{_NUM}((?:General\s+|Overall\s+)?(?:Introduction|Background|Literature\s+Review"
    r"|Materials?\s+and\s+Methods?|Methods?(?:\s+and\s+Materials?)?|Methodology"
    r"|Results?(?:\s+(?:and|&)\s+Discussions?)?|Findings"
    r"|Discussions?(?:\s+and\s+Conclusions?)?|Conclusions?|Concluding\s+Remarks"
    r"|引言|前言|緒論|文獻回顧|文獻探討|研究方法|方法|研究結果|結果與討論|結果|綜合討論|討論|結論)"
    r"(?:\s+of\s+(?:Experiment|Study)\s+\d+\w?)?)[ \t]*:?[ \t]*$",
    re.IGNORECASE | re.MULTILINE,
)
# 其他大標題：之後屬於哪一段不明，改採 LLM 的判斷
_OTHER_HEADING = re.compile(
    r"^[ \t]*(?:(?:Experiment|Study)[ \t]+\d+\w?\b[^\n.]{0,80}|\d+\.?[ \t]+[A-Z][^\n.]{2,70}"
    r"|References|Bibliography|參考文獻|Appendix\b[^\n]{0,60})[ \t]*$",
    re.MULTILINE,
)


def section_index(text: str) -> List[Tuple[int, Tuple[str, ...]]]:
    """獨立成行的章節標題 → [(位置, 段落)]；段落為空代表不明。"""
    marks = {m.start(): () for m in _OTHER_HEADING.finditer(text)}
    for m in _SECTION_HEADING.finditer(text):
        marks[m.start()] = parse_section(m.group(1))
    return sorted(marks.items())


def parse_section(text: str) -> Tuple[str, ...]:
    for pat, names in _SECTION_WORDS:
        if pat.search(text or ""):
            return names
    return ("其他",) if "其他" in (text or "") else ()


def after_heading(text: str, start: int, end: int) -> int:
    """[start, end) 中最後一個章節標題之後的位置；沒有標題時回傳 start。"""
    for pat in (_SECTION_HEADING, _OTHER_HEADING):
        for m in pat.finditer(text, start, end):
            start = max(start, m.end())
    return start


def section_at(offset: int, index: List[Tuple[int, Tuple[str, ...]]]) -> Tuple[str, ...]:
    names: Tuple[str, ...] = ()
    for start, value in index:
        if start > offset:
            break
        names = value
    return names


# ── LLM 輸出 ──────────────────────────────────────────────────────────────────

_CAND_LINE = re.compile(r"===[ \t]*(?:候選|CANDIDATE)", re.IGNORECASE)
_LABEL_BLOCK = re.compile(
    r"^[^\n=]{0,4}===[ \t]*摘要[^=\n]*===[^\n]*\n(?:(?![ \t]*[^\n=]{0,4}===)[^\n]*(?:\n|\Z))*", re.MULTILINE)
_LABEL_LINE = re.compile(r"^\W*A(\d+)\W+(.+?)\s*$", re.IGNORECASE | re.MULTILINE)


def split_labels(llm_output: str) -> Tuple[Dict[str, List[str]], str]:
    """切開摘要標定與候選區塊，回傳 ({A1: 角色}, 只含候選的輸出)。"""
    m = _CAND_LINE.search(llm_output)
    head, rest = (llm_output[:m.start()], llm_output[m.start():]) if m else (llm_output, None)
    if rest is None:   # 分隔線寫錯：只拿掉標定區塊，其餘交給容錯解析
        block = _LABEL_BLOCK.search(llm_output)
        head = block.group() if block else ""
        rest = _LABEL_BLOCK.sub("", llm_output)
    labels: Dict[str, List[str]] = {}
    for n, value in _LABEL_LINE.findall(head):
        roles = normalize_roles(value)
        if roles:
            labels.setdefault(f"A{int(n)}", roles)
    return labels, rest


def parse_refs(value: Optional[str]) -> Optional[List[str]]:
    """「A3、A5」→ [A3, A5]；「無」→ []；沒寫或看不懂 → None。"""
    if value is None:
        return None
    ids = list(dict.fromkeys(f"A{int(n)}" for n in re.findall(r"A\s?(\d+)", value, re.IGNORECASE)))
    if ids:
        return ids
    return [] if re.match(r"\W*(?:無|没有|沒有|none|n/?a)\b", value.strip(), re.IGNORECASE) else None
