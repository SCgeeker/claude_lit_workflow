# -*- coding: utf-8 -*-
"""畫線候選以摘要為線索：定位摘要、標定角色、對應內文段落"""

import pytest

import claude_lit.api.zotero as zmod
from claude_lit.api import abstract_guide as ag
from claude_lit.api.errors import LLMGenerationError
from claude_lit.api.models import HighlightGuideRequest

S1 = "Readers are thought to simulate the shape of objects while they comprehend sentences."
S2 = "We tested this proposal with a sentence-picture verification task (cf. Smith et al. 2001)."
S3 = "Participants responded faster when the pictured shape matched the implied shape."
S4 = "These findings support perceptual accounts of language comprehension."
ABSTRACT = " ".join([S1, S2, S3, S4])

GAP = "No study has yet examined whether shape is represented when it is only implied."
DESIGN = "Each sentence implied one of two shapes, so that every picture served as its own control."
RESULT = "Matching trials were 41 ms faster than mismatching trials, F(1, 40) = 9.20, p = .004."
ARGUMENT = "Because shape was never mentioned, the advantage must come from a simulated referent."
LIMIT = "Our materials were restricted to concrete nouns, which limits the scope of the account."
FILLER = "Filler text about language and perception goes here to make the page realistic. " * 5

P1 = f"A Great Paper\nJane Doe\nAbstract\n{ABSTRACT}\nKeywords: simulation, shape\nIntroduction\n{FILLER}{GAP}"
P2 = f"Method\n{DESIGN} {FILLER}\nResults\n{RESULT} {S3}\nGeneral Discussion\n{ARGUMENT} {LIMIT}"
TEXT = P1 + "\n\n" + P2
PAGE_MAP = [(0, 1), (len(P1) + 2, 2)]


class FakeLLM:
    def __init__(self, output):
        self.output, self.prompts = output, []

    def call_llm(self, prompt, **kw):
        self.prompts.append(prompt)
        return self.output, "fake"


def cand(quote, refs="", section="", kind="finding"):
    out = f"===候選===\n原文：{quote}\n類型：{kind}\n"
    out += f"對應：{refs}\n" if refs else ""
    out += f"段落：{section}\n" if section else ""
    return out + "理由：r\n"


LABELS = "===摘要標定===\nA1：背景\nA2：目的、方法\nA3：結果\nA4：結論\n"


def run(tmp_path, monkeypatch, output, text=TEXT, page_map=PAGE_MAP, **req):
    monkeypatch.setattr(zmod, "extract_pdf", lambda p: zmod.ExtractedPDF(text, page_map, [], []))
    pdf = tmp_path / "p.pdf"
    pdf.write_bytes(b"%PDF")
    llm = FakeLLM(output)
    res = zmod.generate_highlight_guide(
        HighlightGuideRequest(pdf=pdf, output_path=tmp_path / "hl.md", **req), llm=llm)
    return res, llm.prompts[0], (tmp_path / "hl.md").read_text(encoding="utf-8")


class TestFindAbstract:
    def test_by_zotero_field_despite_markup_and_line_breaks(self):
        text = TEXT.replace("the shape of objects", "the shape of ob-\njects").replace("\nAbstract\n", "\n")
        info = ag.find_abstract(text, PAGE_MAP, f"<jats:p>Abstract: {ABSTRACT}</jats:p>")
        assert info.located
        masked = ag.mask_spans(text, info.spans)
        assert len(masked) == len(text)
        assert "Readers are thought" not in masked and S4 not in masked
        assert "Jane Doe" in masked and "Keywords" in masked and S3 in masked   # 內文那一句還在
        assert [s.text for s in info.sentences] == [S1, S2, S3, S4]   # et al. 不斷句

    def test_small_print_abstract_in_aside(self):
        """摘要字級較小時，抽取會把它移到全文末的旁文。"""
        main1, main2 = f"A Great Paper\nIntroduction\n{FILLER}{GAP}", P2
        text = "\n\n".join([main1, main2, ABSTRACT])
        page_map = [(0, 1), (len(main1) + 2, 2), (len(main1) + len(main2) + 4, 1)]
        info = ag.find_abstract(text, page_map, ABSTRACT)
        assert [text[s:e] for s, e in info.spans] == [ABSTRACT]

    def test_one_garbled_sentence_still_covered(self):
        text = TEXT.replace(S2, "We tested thlS prop0sal wlth a s-p task.", 1)
        info = ag.find_abstract(text, PAGE_MAP, ABSTRACT)
        assert "prop0sal" not in ag.mask_spans(text, info.spans)

    def test_by_heading_without_zotero(self):
        info = ag.find_abstract(TEXT, PAGE_MAP, None)
        assert info.located and [s.text for s in info.sentences] == [S1, S2, S3, S4]

    def test_unlocated_zotero_abstract_is_still_a_clue_except_for_chapters(self):
        other = "This text is an abstract in Zotero that differs from everything in the file. " * 3
        text = TEXT.replace("\nAbstract\n", "\n")
        info = ag.find_abstract(text, PAGE_MAP, other)
        assert info.sentences and not info.located
        assert not ag.find_abstract(text, PAGE_MAP, other, whole_item=False).sentences

    def test_no_abstract(self):
        assert not ag.find_abstract(P2, [(0, 1)], None).sentences


class TestRoles:
    def test_journal_headings_kept(self):
        got = ag.abstract_sentences(
            f"Background: {S1} Methods: {S2} Results: {S3} Conclusions: {S4}")
        assert [(s.label, s.roles) for s in got] == [
            ("Background", ["背景"]), ("Methods", ["方法"]), ("Results", ["結果"]), ("Conclusions", ["結論"])]
        assert got[0].text == S1

    def test_headings_on_own_line_and_combined(self):
        got = ag.abstract_sentences(f"OBJECTIVES\n{S1}\nMethods and Results\n{S2}")
        assert [s.roles for s in got] == [["目的"], ["方法", "結果"]]

    def test_single_label_like_word_is_not_structure(self):
        got = ag.abstract_sentences(f"{S1} Results: {S3}")
        assert all(not s.label for s in got)

    def test_labels_tolerant(self):
        labels, rest = ag.split_labels("===摘要標定===\n- **A1**：背景\nA2｜目的／方法\nA3: Results\n" + cand("Q"))
        assert labels == {"A1": ["背景"], "A2": ["目的", "方法"], "A3": ["結果"]}
        assert rest.startswith("===候選===")

    def test_label_block_not_parsed_as_quote_when_separator_wrong(self):
        out = "===摘要標定===\nA1：背景\n===Locate===\n原文：Quote one.\n類型：claim\n理由：r\n"
        labels, rest = ag.split_labels(out)
        assert labels == {"A1": ["背景"]}
        assert [c["quote"] for c in zmod.parse_highlight_candidates(rest)] == ["Quote one."]

    @pytest.mark.parametrize("value,expected", [
        ("A3、A5", ["A3", "A5"]), ("[A3]", ["A3"]), ("無", []), ("無（摘要沒提到）", []), ("None", []), ("?", None), (None, None)])
    def test_refs(self, value, expected):
        assert ag.parse_refs(value) == expected


class TestGuide:
    FULL = (LABELS + cand(GAP, "A1", "引言") + cand(DESIGN, "A2", "方法") + cand(RESULT, "A3", "結果")
            + cand(ARGUMENT, "A4", "討論") + cand(LIMIT, "無", "討論", "limitation"))

    def test_prompt_separates_abstract_from_body(self, tmp_path, monkeypatch):
        _, prompt, _ = run(tmp_path, monkeypatch, self.FULL)
        body, clue = prompt.split(">>>")
        assert S1 not in body and GAP in body
        assert f"A1 {S1}" in clue
        assert "合計最多 15 段" in clue and "另外選 5 段" in clue

    def test_grouped_by_role(self, tmp_path, monkeypatch):
        res, _, md = run(tmp_path, monkeypatch, self.FULL)
        assert [c.role for c in res.candidates] == ["背景", "方法", "結果", "結論", ""]
        assert not any(c.off_section for c in res.candidates)
        heads = [line for line in md.splitlines() if line.startswith("## ")]
        assert heads == ["## 摘要標定", "## 背景", "## 方法", "## 結果", "## 結論", "## 摘要沒提到的內容"]
        assert f"- A3［結果］{S3}" in md
        assert f"PDF 第 2 頁 · **[finding]** “{RESULT}”（支撐 A3 · 結果）" in md

    def test_abstract_only_sentence_dropped_and_shared_sentence_goes_to_body(self, tmp_path, monkeypatch):
        res, _, md = run(tmp_path, monkeypatch, LABELS + cand(S1, "A1") + cand(S3, "A3"))
        assert res.from_abstract == 1 and res.erased == 0
        assert [(c.quote, c.page) for c in res.candidates] == [(S3, 2)]
        assert [s.id for s in res.abstract if not s.supported] == ["A1", "A2", "A4"]
        assert "## 沒有對應內文的摘要句" in md

    def test_only_abstract_sentences_raises(self, tmp_path, monkeypatch):
        with pytest.raises(LLMGenerationError, match="摘要"):
            run(tmp_path, monkeypatch, LABELS + cand(S1, "A1"))

    def test_off_section_kept_and_marked_by_real_heading(self, tmp_path, monkeypatch):
        """段落以 PDF 的章節標題為準，不採模型寫錯的段落。"""
        res, _, md = run(tmp_path, monkeypatch, LABELS + cand(ARGUMENT, "A3", "結果"))
        c = res.candidates[0]
        assert c.section == "討論" and c.off_section and "討論（非優先段落）" in md

    def test_extra_share_caps_unrelated(self, tmp_path, monkeypatch):
        res, prompt, _ = run(tmp_path, monkeypatch, self.FULL, extra_share=0)
        assert LIMIT not in [c.quote for c in res.candidates]
        assert any("--extra-share" in w for w in res.warnings)
        assert "不要選與摘要無關的內容" in prompt

    def test_missing_links_kept_with_warning(self, tmp_path, monkeypatch):
        res, _, md = run(tmp_path, monkeypatch, cand(RESULT) + cand(DESIGN, "A99"), extra_share=0)
        assert len(res.candidates) == 2 and "## 未標明對應" in md
        assert any("2 段候選沒有標明" in w for w in res.warnings)
        assert any("4 句沒有標定角色" in w for w in res.warnings)

    def test_structured_abstract_needs_no_labelling(self, tmp_path, monkeypatch):
        text = TEXT.replace(ABSTRACT, f"Background: {S1} Methods: {S2} Results: {S3} Conclusions: {S4}")
        shift = len(text) - len(TEXT)
        res, prompt, md = run(tmp_path, monkeypatch, cand(RESULT, "A3"), text=text,
                              page_map=[(0, 1), (PAGE_MAP[1][0] + shift, 2)])
        assert "===摘要標定===" not in prompt and f"A3［結果］ {S3}" in prompt
        assert res.candidates[0].role == "結果" and res.candidates[0].page == 2
        assert "A3［結果；原標題 Results］" in md

    def test_theory_paper_roles_have_no_section_check(self, tmp_path, monkeypatch):
        res, _, _ = run(tmp_path, monkeypatch,
                        "===摘要標定===\nA1：問題\nA2：論據\nA3：論據\nA4：主張\n" + cand(ARGUMENT, "A4", "其他"))
        assert res.candidates[0].role == "主張" and not res.candidates[0].off_section

    def test_chinese_abstract_sentence_not_kept_as_unverified(self, tmp_path, monkeypatch):
        """中文摘要句在內文找不到時，不可當成「抽取失敗、待人工確認」而保留。"""
        a = "本研究探討讀者理解句子時是否模擬物體的形狀，並以句圖驗證作業檢驗。" * 5
        b = "配對情境的反應時間比不配對情境快四十一毫秒，差異達顯著水準。"
        text = f"題目\n摘要\n{a}\n關鍵詞：模擬\n前言\n" + "填充文字說明語言與知覺的關係。" * 20 + f"\n結果\n{b}"
        res, _, _ = run(tmp_path, monkeypatch, cand(a[:35], "A1") + cand(b, "A1"), text=text, page_map=[(0, 1)])
        assert res.from_abstract == 1 and [c.quote for c in res.candidates] == [b]

    def test_without_abstract_keeps_old_format(self, tmp_path, monkeypatch):
        text = P2 + FILLER
        res, prompt, md = run(tmp_path, monkeypatch, cand(RESULT), text=text, page_map=[(0, 1)])
        assert res.abstract == [] and "## PDF 第 1 頁" in md and "沒有可用的摘要" in md
        assert "不要集中在摘要" in prompt and "對應：" not in prompt
        assert "找不到摘要，候選直接由全文挑選" in res.warnings

    def test_html_escapes_and_links(self, tmp_path, monkeypatch):
        res, _, _ = run(tmp_path, monkeypatch, self.FULL)
        res.abstract[0].text = "a < b"
        out = zmod.highlight_guide_html("T", res.candidates, "PDF00001", res.abstract)
        assert "a &lt; b" in out and "<h2>結果</h2>" in out and "PDF00001?page=2" in out


def test_section_index_unknown_after_other_heading():
    text = "Method\nx\nExperiment 2\ny\nResults and Discussion\nz\nReferences\nw"
    index = ag.section_index(text)
    assert [ag.section_at(text.index(f"\n{c}") + 1, index) for c in "xyzw"] == [("方法",), (), ("結果", "討論"), ()]


def test_abstract_interleaved_with_sidebar_lines():
    """實測（Frontiers、PLoS Biology 首頁）：側欄的編輯與收稿資訊逐行插在摘要中間。"""
    words = ABSTRACT.split()
    lines = [" ".join(words[i:i + 9]) for i in range(0, len(words), 9)]
    side = ["Edited by:", "Masanobu Miura,", "Reviewed by:", "Received: 10 May", "Accepted: 2 June"]
    mixed = "\n".join(f"{ln}\n{side[i]}" if i < len(side) else ln for i, ln in enumerate(lines))
    text = TEXT.replace(ABSTRACT, mixed)
    info = ag.find_abstract(text, [(0, 1), (text.index("Method\n"), 2)], ABSTRACT)
    masked = ag.mask_spans(text, info.spans)
    assert info.located and "sentence-picture" not in masked and "Readers are" not in masked
    assert GAP in masked and S3 in masked   # 內文不受影響


def test_phrase_shared_with_introduction_not_masked():
    intro = "Many authors ask whether people simulate the shape of objects when they read."
    text = TEXT.replace("Introduction\n", f"Introduction\n{FILLER}{intro} ")
    info = ag.find_abstract(text, [(0, 1), (text.index("Method\n"), 2)], ABSTRACT)
    assert intro in ag.mask_spans(text, info.spans)


class TestSidebarHeading:
    """實測（Tseng-2026，Taylor & Francis）：ABSTRACT 標題在側欄被抽成旁文，摘要正文在主欄。"""

    BODY = (f"Purpose: {S1}\nMethod: {S2}\nResults: {S3} The effect held\nin both groups. "
            f"Conclusion: {S4}\n")
    COVER = "Scientific Studies of Reading\nTo cite this article: A. Author (2026)"
    INTRO = f"Learning to read depends on many skills that develop together over several years of schooling.\n{FILLER}{GAP}"
    ASIDE = "ABSTRACT\nCONTACT A. Author author@example.edu Department of Psychology, Some University\n" + "x" * 200

    def _text(self, intro_heading=""):
        mains = [self.COVER, f"A Great Paper\nJane Doe\nSome University\n{self.BODY}{intro_heading}{self.INTRO}", P2]
        starts, pos = [], 0
        for i, m in enumerate(mains, 1):
            starts.append((pos, i))
            pos += len(m) + 2
        return "\n\n".join([*mains, self.ASIDE]), [*starts, (pos, 2)]

    @pytest.mark.parametrize("heading", ["", "Introduction\n"])
    def test_located_by_labels(self, heading):
        text, page_map = self._text(heading)
        info = ag.find_abstract(text, page_map, "")
        assert [text[s:e].strip() for s, e in info.spans] == [self.BODY.strip()]
        assert [s.roles for s in info.sentences] == [["目的"], ["方法"], ["結果"], ["結果"], ["結論"]]
        assert GAP in ag.mask_spans(text, info.spans)

    def test_no_abstract_candidates(self, tmp_path, monkeypatch):
        text, page_map = self._text()
        res, prompt, _ = run(tmp_path, monkeypatch, cand(S1, "A1") + cand(S4, "A5") + cand(RESULT, "A3"),
                             text=text, page_map=page_map)
        assert res.from_abstract == 2 and [c.quote for c in res.candidates] == [RESULT]
        assert "===摘要標定===" not in prompt   # 期刊標題已標好角色

    def test_body_headings_are_not_a_structured_abstract(self):
        assert not ag.find_abstract(P2, [(0, 1)], "").sentences


class TestQuoteEnds:
    BODY = ("Mass nouns were rated lower than similar count\nnouns in every list (see Wellwood 2015). "
            "One reason is frequency. Another is shape.")

    def _ground(self, quote, text=None):
        cands, erased, flagged, _ = zmod.ground_candidates([{"quote": quote}], text or self.BODY, [(0, 1)])
        return [c.quote for c in cands], erased, flagged

    def test_cut_sentence_completed(self):
        assert self._ground("Mass nouns were rated lower than similar count")[0] == [
            "Mass nouns were rated lower than similar count nouns in every list (see Wellwood 2015)."]

    def test_dangling_next_sentence_removed(self):
        got = self._ground("Mass nouns were rated lower than similar count nouns in every list (see Wellwood 2015). One")[0]
        assert got == ["Mass nouns were rated lower than similar count nouns in every list (see Wellwood 2015)."]

    def test_no_sentence_end_nearby_left_alone(self):
        text = "Mass nouns were rated lower than similar count " + "nouns and " * 60
        assert self._ground("Mass nouns were rated lower than similar count", text)[0] == [
            "Mass nouns were rated lower than similar count"]

    def test_model_note_removed(self):
        q = "Mass nouns were rated lower than similar count nouns in every list (see Wellwood 2015). -> 讀者在 Zotero 畫線時可留意"
        got, erased, flagged = self._ground(q)
        assert got == ["Mass nouns were rated lower than similar count nouns in every list (see Wellwood 2015)."]
        assert flagged == 0

    def test_fabricated_with_model_note_dropped(self):
        got, erased, flagged = self._ground("Theories of meaning are entirely amodal and symbolic everywhere. -> 這句說明主張")
        assert (got, erased, flagged) == ([], 1, 0)

    LIMITS = ("The effect was robust.\nGeneral Discussion\nOne limitation of the RQ1 and RQ2 analyses is "
              "the small number of items. Another concerns age.")

    @pytest.mark.parametrize("quote", [
        "limitation of the RQ1 and RQ2 analyses is the small number of items.",
        "One limitation of the RQ1 and RQ2 analyses is the small number of items.",
    ])
    def test_missing_first_word_restored_without_heading(self, quote):
        assert self._ground(quote, self.LIMITS)[0] == [
            "One limitation of the RQ1 and RQ2 analyses is the small number of items."]

    def test_start_restored_after_previous_sentence(self):
        assert self._ground("concerns age and also schooling.", "It held. Another concerns age and also schooling.")[0] == [
            "Another concerns age and also schooling."]

    def test_start_left_alone_when_sentence_start_is_far(self):
        text = "Start " + "of a very long clause " * 20 + "that finally ends with this particular claim."
        assert self._ground("that finally ends with this particular claim.", text)[0] == [
            "that finally ends with this particular claim."]


def test_stray_punctuation_after_journal_heading_removed():
    got = ag.abstract_sentences(f"Purpose: {S1} Results: {S3} Conclusion: .{S4}")
    assert got[-1].text == S4


class TestMissingSeparators:
    """實測（Le-2026）：只有一個分隔線、部分「原文」漏冒號，理由整串錯配到下一段。"""

    Q = [f"This is sentence number {w} and it is long enough to be a quotation." for w in ("one", "two", "three")]

    def _pairs(self, out):
        return [(c["quote"], c["reason"], c["refs"]) for c in zmod.parse_highlight_candidates(out)]

    def _expected(self):
        return [(q, f"理由{i}", f"A{i}") for i, q in enumerate(self.Q, 1)]

    def test_bare_quote_label(self):
        out = "===候選===\n" + "".join(
            f"{'原文：' if i != 2 else '原文'}{q}\n類型：claim\n對應：A{i}\n理由：理由{i}\n" for i, q in enumerate(self.Q, 1))
        assert self._pairs(out) == self._expected()

    def test_quote_on_same_line_as_previous_reason(self):
        out = "===候選===\n" + "".join(
            f"原文{q}\n類型：claim\n對應：A{i}\n理由：理由{i}" + ("" if i == 1 else "\n") for i, q in enumerate(self.Q, 1))
        assert self._pairs(out) == self._expected()

    def test_unlabelled_quote_after_reason(self):
        out = "===候選===\n原文：" + "".join(
            f"{q}\n類型：claim\n對應：A{i}\n理由：理由{i}\n" for i, q in enumerate(self.Q, 1))
        assert self._pairs(out) == self._expected()

    def test_segment_without_quote_does_not_shift_reasons(self):
        out = (f"===候選===\n原文：{self.Q[0]}\n理由：理由1\n類型：claim\n理由：沒有原文的理由\n"
               f"原文：{self.Q[2]}\n理由：理由3\n")
        assert [(c["quote"], c["reason"]) for c in zmod.parse_highlight_candidates(out)] == [
            (self.Q[0], "理由1"), (self.Q[2], "理由3")]

    def test_type_first_order_still_works(self):
        out = "===候選===\n" + "".join(f"類型：claim\n原文：{q}\n理由：理由{i}\n" for i, q in enumerate(self.Q, 1))
        assert [(c["quote"], c["reason"]) for c in zmod.parse_highlight_candidates(out)] == [
            (q, f"理由{i}") for i, q in enumerate(self.Q, 1)]


def test_references_not_selectable(tmp_path, monkeypatch):
    ref = "Tse, C. S., Chan, Y. L., & Yap, M. J. (2023). The Chinese Lexicon Project 中文詞彙資料庫. Behavior Research."
    ref2 = "Smith, J. (2001). Shape simulation during sentence reading. Journal of Memory, 12, 1-20."
    text = TEXT + f"\nReferences\n{ref}\n{ref2}\nAppendix A\nEach picture was drawn by hand for this study."
    res, prompt, _ = run(tmp_path, monkeypatch, "===候選===\n原文" + cand(ref)[len("===候選===\n原文："):]
                         + cand(ref2, "A2") + cand(RESULT, "A3")
                         + cand("Each picture was drawn by hand for this study.", "A2"), text=text)
    assert [c.quote for c in res.candidates] == [RESULT, "Each picture was drawn by hand for this study."]
    assert res.erased == 2 and "Tse, C. S." not in prompt and "drawn by hand" in prompt


class TestFootnotes:
    """實測（Le-2026）：腳註與正文同字級，插在跨頁句子中間。"""

    def _page(self, tmp_path, mark_size=7.2, rule_width=144):
        from tests.unit.test_zotero import _make_pdf
        body = [(72, 760 - i * 24, f"Filler sentence number {i} keeps the page realistic.", 12) for i in range(18)]
        body.append((72, 300, "We compared the model against one with main effects only \\(BF", 12))
        note = [(72, 148, "4", mark_size), (78, 144, "We selected weakly informative priors to remain agnostic.", 12),
                (72, 124, "They were the same in both experiments.", 12)]
        p2 = [(72, 760, "= 0.05\\). The interaction was therefore not supported here.", 12)]
        p2 += [(72, 730 - i * 24, f"Closing sentence number {i} keeps the page realistic.", 12) for i in range(12)]
        pdf = tmp_path / "fn.pdf"
        _make_pdf(pdf, [body + note, p2])
        data = pdf.read_bytes()
        rule = f"72 160 m {72 + rule_width} 160 l S".encode()
        # 在第 1 頁內容尾端畫線（同時改 Length；xref 位移由 pdfminer 自行重建）
        head, rest = data.split(b"endstream", 1)
        n = int(__import__("re").search(rb"/Length (\d+)", head).group(1))
        head = head.replace(b"/Length %d" % n, b"/Length %d" % (n + len(rule) + 1), 1).rstrip(b"\n")
        pdf.write_bytes(head + b" " + rule + b"\nendstream" + rest)
        return " ".join(zmod.extract_pages(pdf)[0].split())

    def test_same_size_footnote_moved_aside(self, tmp_path):
        text = self._page(tmp_path)
        assert "main effects only (BF = 0.05). The interaction" in text
        assert "We selected weakly" in text.split("Closing sentence number 11")[1]

    @pytest.mark.parametrize("kw", [{"mark_size": 12}, {"rule_width": 460}])
    def test_not_footnote_without_superscript_or_with_table_rule(self, tmp_path, kw):
        text = self._page(tmp_path, **kw)
        assert "We selected weakly" in text.split("Closing sentence number 0")[0]


class _Page:
    """只有 footnote_char_keys 需要的欄位。"""

    width, height, bbox = 612, 792, (0, 0, 612, 792)

    def __init__(self, texts, rule):
        self.rects, self.chars = [], []
        self.lines = [{"x0": rule[0], "x1": rule[1], "top": rule[2], "bottom": rule[2]}]
        for x, top, text, size in texts:
            for i, ch in enumerate(text):
                self.chars.append({"x0": x + i * 5, "x1": x + i * 5 + 5, "top": top, "bottom": top + size,
                                   "size": size, "text": ch})


@pytest.mark.parametrize("note_col", ["left", "right"])
def test_other_column_body_not_taken_as_footnote(note_col):
    """實測（Rey-Mermet-2025 首頁等）：雙欄頁被判成單欄整頁一區，另一欄正文被收進腳註。"""
    note_x, body_x = (50, 320) if note_col == "left" else (320, 50)
    texts = [(note_x, 600, "1", 6), (note_x + 5, 602, "Corresponding author at some university.", 10),
             (note_x, 614, "Email address is given on the page.", 10)]
    texts += [(body_x, 596 + i * 12, "Body text continues in this other column here.", 10) for i in range(12)]
    texts.append((300, 760, "123", 10))   # 頁碼置中，落在欄間
    page = _Page(texts, (note_x, note_x + 60, 594))
    keys = zmod.footnote_char_keys(page)
    taken = [c for c in page.chars if zmod._char_key(c) in keys]
    text = "".join(c["text"] for c in taken)
    assert "Corresponding" in text and "Email" in text and "Body" not in text


def test_spanning_lines_under_two_columns_not_footnote():
    """實測（Upadhye-2025 第 2 頁）：兩欄之下還有置中頁碼與兩行跨欄文字，右欄只有幾行。"""
    texts = [(54, 712, "5", 6), (59, 714, "The norms are available from our repository.", 9),
             (54, 725, "They were collected online last year.", 9)]
    texts += [(315, 711 + i * 12, "Body text of the right column goes on here.", 10) for i in range(2)]
    texts += [(300, 738, "123", 9)]
    texts += [(72, y, "Proceedings of the annual meeting held in a city, pages one to ten, with a licence note.", 9)
              for y in (751, 762)]
    page = _Page(texts, (54, 114, 709))
    keys = zmod.footnote_char_keys(page)
    text = "".join(c["text"] for c in page.chars if zmod._char_key(c) in keys)
    assert text == "".join(t for _, _, t, _ in texts[:3]).replace(" ", "")


def test_single_column_footnote_with_wide_text_fully_taken():
    texts = [(72, 640, "1", 6), (77, 642, "A long footnote that runs across the whole width of a single column page here.", 10),
             (72, 654, "It continues on a second line that is also wide enough to cross the middle.", 10),
             (72, 666, "Short end.", 10)]
    page = _Page(texts, (72, 216, 632))
    assert len(zmod.footnote_char_keys(page)) == len({zmod._char_key(c) for c in page.chars if c["text"] != " "})


_BODY = "The model with 2 predictors was compared with a simpler one across all 40 lists."


@pytest.mark.parametrize("case", ["table", "figure", "fraction"])
def test_rules_inside_text_are_not_footnote_rules(case):
    """實測（Chambers-2016、Zheng-2023a、Lakens-2017）：線下正文的右半段被移到旁文。"""
    x = 72 + 5 * _BODY.index("2")   # 線的左端剛好在行中的數字
    texts = [(72, 612 + i * 12, _BODY, 10) for i in range(6)]
    if case == "table":      # 線上方是表格列
        texts += [(72, 560 + i * 12, "Condition A and B   12.5   13.1   14.2   15.3", 10) for i in range(3)]
    elif case == "fraction":   # 分母在線下，前後是同一行正文
        texts += [(72, 590, "The ratio is computed as follows in", 10), (x, 602, "2n", 6)]
    # figure：線上方沒有文字
    page = _Page(texts, (x, x + 60, 600))
    for i in range(6):     # 行中的數字縮小，模擬上標
        next(c for c in page.chars if c["x0"] == x and c["top"] == 612 + i * 12)["size"] = 6
    keys = zmod.footnote_char_keys(page)
    assert not [c for c in page.chars if zmod._char_key(c) in keys and c["top"] >= 612]


def test_quote_not_ended_inside_eg():
    text = "Speakers prefer mass nouns for substances (e.g., water and sand) in most contexts. Another point."
    q = "Speakers prefer mass nouns for substances (e."
    assert zmod.ground_candidates([{"quote": q}], text, [(0, 1)])[0][0].quote == text[:text.index(" Another")]


def test_quote_not_extended_across_heading():
    text = "Mass nouns were rated lower than count nouns\nGeneral Discussion\nWe found an effect. It held."
    q = "Mass nouns were rated lower than count nouns"
    assert zmod.ground_candidates([{"quote": q}], text, [(0, 1)])[0][0].quote == q


def test_long_overlap_in_introduction_kept_when_abstract_is_whole():
    intro = "Participants responded faster when the pictured shape matched the implied shape in earlier work."
    text = TEXT.replace("Introduction\n", f"Introduction\n{FILLER}{intro} {S4[:-1]} as well. ")
    info = ag.find_abstract(text, [(0, 1), (text.index("Method\n"), 2)], ABSTRACT)
    assert len(info.spans) == 1 and intro in ag.mask_spans(text, info.spans)
