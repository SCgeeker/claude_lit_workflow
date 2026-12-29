# -*- coding: utf-8 -*-
"""一個書目有多個 PDF（分章節的書）：spec zotero-integration — 指定 PDF 附件（chapter-pdf-attachments）"""

from pathlib import Path

import pytest
import yaml

import claude_lit.api.zotero as zmod
from claude_lit.api.errors import ZoteroError
from claude_lit.api.models import HighlightGuideRequest, SlideRequest, ZoteroCardsRequest
from claude_lit.cli.script_io import ok_detail
from claude_lit.integrations.zotero_client import ZoteroClient

from .test_zotero import (  # noqa: F401  (fixtures)
    ANNS, ATT, BASE, ITEM, LLM_OUT, FakeLLM, FakeResp, FakeSession, _no_zotero_env, _wrap, fake_pages,
    make_routes,
)

API = f"{BASE}/api/users/0"
# Zotero 回傳的第一個 PDF 是第 12 章；使用者要處理的是第 1 章
CH12 = {**ATT, "key": "PDFCH012", "filename": "Book 12.pdf", "title": "Full Text PDF"}
CH01 = {**ATT, "key": "PDFCH001", "filename": "Book 1.pdf", "title": "Full Text PDF"}
CH02 = {**ATT, "key": "PDFCH002", "filename": "Book 2.pdf", "title": "Full Text PDF"}
CHAPTERS = [CH12, CH01, CH02]


def _ann(key, parent, page="1", comment=""):
    return {
        "key": key, "itemType": "annotation", "parentItem": parent, "annotationType": "highlight",
        "annotationText": f"Quote {key}.", "annotationComment": comment, "annotationColor": "#ffd400",
        "annotationPageLabel": page, "annotationSortIndex": f"00001|000100|{key[-2:]}", "tags": [],
    }


ANN_BY_ATT = {
    "PDFCH012": [_ann("ANNCH12A", "PDFCH012")],
    "PDFCH001": [_ann("ANNCH01A", "PDFCH001", comment="第一章的主張")],
    "PDFCH002": [_ann("ANNCH02A", "PDFCH002")],
}


class NoteStore:
    """子筆記的建立、讀取、PATCH 與版本號（多附件版）。"""

    def __init__(self, session):
        self.notes, self.n, self.session = {}, 0, session
        session.routes[("POST", f"{API}/items")] = self.create
        session.routes[("GET", f"{API}/items/ABCD1234/children")] = self.children

    def create(self, kw):
        self.n += 1
        key = f"NOTE000{self.n}"
        self.notes[key] = dict(kw["json"][0], key=key, version=self.n * 10)
        self.session.routes[("GET", f"{API}/items/{key}")] = lambda _kw, k=key: FakeResp(200, _wrap(self.notes[k]))
        self.session.routes[("PATCH", f"{API}/items/{key}")] = lambda kw2, k=key: self.patch(k, kw2)
        return FakeResp(200, {"success": {"0": key}})

    def children(self, kw):
        if (kw.get("params") or {}).get("itemType") == "note":
            return FakeResp(200, [_wrap(n) for n in self.notes.values()])
        return FakeResp(200, [_wrap(a) for a in CHAPTERS])

    def patch(self, key, kw):
        self.notes[key]["note"] = kw["json"]["note"]
        self.notes[key]["version"] += 1
        return FakeResp(204, None, text="")


@pytest.fixture
def session():
    routes = make_routes()
    routes[("GET", f"{API}/items/ABCD1234/children")] = FakeResp(200, [_wrap(a) for a in CHAPTERS])
    for att in CHAPTERS:
        routes[("GET", f"{API}/items/{att['key']}")] = FakeResp(200, _wrap(att))
        routes[("GET", f"{API}/items/{att['key']}/children")] = (
            lambda kw, k=att["key"]: FakeResp(200, [_wrap(a) for a in ANN_BY_ATT[k]])
            if (kw.get("params") or {}).get("itemType") == "annotation" else FakeResp(200, [])
        )
        for a in ANN_BY_ATT[att["key"]]:
            routes[("GET", f"{API}/items/{a['key']}")] = FakeResp(200, _wrap(a))
    s = FakeSession(routes)
    NoteStore(s)
    return s


@pytest.fixture
def client(session, monkeypatch, tmp_path):
    c = ZoteroClient(local_url=BASE, local_api_key="LOCALKEY", web_api_key="", library_id="", session=session)
    paths = {a["key"]: tmp_path / a["filename"] for a in CHAPTERS}
    monkeypatch.setattr(c, "attachment_path", lambda att: paths.get(att["key"]))
    return c


class TestResolve:
    def test_attachment_key_uses_that_pdf(self, client, tmp_path):
        """第一個附件是第 12 章，傳第 1 章的附件 key → 用第 1 章"""
        src = zmod.resolve_zotero_source("PDFCH001", client)
        assert src.item_key == "ABCD1234" and src.attachment_key == "PDFCH001"
        assert src.pdf_path == tmp_path / "Book 1.pdf"
        assert src.label == "Perceptual symbol systems（Book 1.pdf）"

    def test_annotation_key_uses_its_pdf(self, client):
        assert zmod.resolve_zotero_source("ANNCH02A", client).attachment_key == "PDFCH002"

    def test_item_with_many_pdfs_refuses(self, client):
        with pytest.raises(ZoteroError) as e:
            zmod.resolve_zotero_source("ABCD1234", client)
        assert "3 個 PDF 附件" in str(e.value) and "Book 1.pdf" in str(e.value)
        assert "改選" in e.value.hint

    def test_missing_file_does_not_fall_back(self, client, monkeypatch):
        monkeypatch.setattr(client, "attachment_path", lambda att: None)
        with pytest.raises(ZoteroError) as e:
            zmod.resolve_zotero_source("PDFCH001", client)
        assert "Book 1.pdf" in str(e.value)

    def test_non_pdf_attachment_refused(self, client, session):
        html_att = {**ATT, "key": "HTMLSNAP", "contentType": "text/html", "filename": "snapshot.html"}
        session.routes[("GET", f"{API}/items/HTMLSNAP")] = FakeResp(200, _wrap(html_att))
        with pytest.raises(ZoteroError) as e:
            zmod.resolve_zotero_source("HTMLSNAP", client)
        assert "不是 PDF" in str(e.value)

    def test_single_pdf_unchanged(self, tmp_path):
        c = ZoteroClient(local_url=BASE, local_api_key="K", web_api_key="", library_id="",
                         session=FakeSession(make_routes()))
        c.attachment_path = lambda att: tmp_path / "x.pdf"
        src = zmod.resolve_zotero_source("ABCD1234", c)
        assert src.attachment_key == "PDF00001" and not src.multi_pdf
        assert src.label == "Perceptual symbol systems"


class TestHighlightsPerChapter:
    def test_many_pdfs_stop_before_llm(self, client, fake_pages, tmp_path):
        llm = FakeLLM(LLM_OUT)
        with pytest.raises(ZoteroError):
            zmod.generate_highlight_guide(
                HighlightGuideRequest(zotero_item="ABCD1234", zotero_note=True, output_path=tmp_path / "h.md"),
                client=client, llm=llm,
            )
        assert llm.prompts == []

    def test_links_and_title_use_chosen_pdf(self, client, session, fake_pages, tmp_path):
        res = zmod.generate_highlight_guide(
            HighlightGuideRequest(zotero_item="PDFCH001", zotero_note=True, output_path=tmp_path / "h.md"),
            client=client, llm=FakeLLM(LLM_OUT),
        )
        assert res.zotero_attachment_key == "PDFCH001" and res.pdf_name == "Book 1.pdf"
        note = next(c for c in reversed(session.calls) if c[0] == "POST")[2]["json"][0]["note"]
        assert "（Book 1.pdf）" in note
        assert "items/PDFCH001?page=" in note and "PDFCH012" not in note
        assert "pdf=Book 1.pdf(PDFCH001)" in ok_detail(res.model_dump())


class TestNotesPerChapter:
    def _summary(self, client, att, html):
        return zmod.save_slides_note(client, "ABCD1234", "t", [{"title": "x", "content": html}],
                                     attachment=att, multi_pdf=True)

    def test_each_chapter_keeps_its_own_note(self, client, session):
        k1, up1 = self._summary(client, "PDFCH001", "ch1 v1")
        k2, up2 = self._summary(client, "PDFCH002", "ch2 v1")
        assert k1 != k2 and not up1 and not up2           # 第 2 章不覆寫第 1 章
        k1b, up = self._summary(client, "PDFCH001", "ch1 v2")
        assert (k1b, up) == (k1, True)                     # 重做第 1 章只覆寫第 1 章那則

    def test_old_record_without_attachment_not_overwritten(self, client, session):
        k0, _ = zmod.upsert_generated_note(client, "ABCD1234", "<p>old</p>", zmod.SUMMARY_TAG)
        k1, up = self._summary(client, "PDFCH001", "ch1")
        assert k1 != k0 and not up

    def test_slides_filename_and_heading_name_pdf(self, client, session, tmp_path, monkeypatch):
        import claude_lit.api.slides as smod

        body = "Introduction. " * 30
        monkeypatch.setattr(zmod, "extract_pdf",
                            lambda p: zmod.ExtractedPDF(body, [(0, 1)], [], []))

        class FakeMaker:
            def __init__(self, **kw):
                pass

            def generate_prompt(self, **kw):
                return "prompt"

            def call_llm(self, *a, **kw):
                return "x", "fake"

            def parse_slides(self, out):
                return [{"title": "投影片1", "content": "標題：重點\n內容：\n• 一", "type": "content"}]

            def create_markdown(self, slides, path, **kw):
                Path(path).parent.mkdir(parents=True, exist_ok=True)
                Path(path).write_text("md", encoding="utf-8")
                return path

        monkeypatch.setattr(smod, "SlideMaker", FakeMaker)
        monkeypatch.chdir(tmp_path)
        res = smod.generate_slides(SlideRequest(zotero_item="PDFCH001", zotero_note=True), zotero_client=client)
        assert Path(res.output_files[0]).name.startswith("Perceptual symbol systems_Book 1_")
        assert res.zotero_attachment_key == "PDFCH001"
        note = next(c for c in reversed(session.calls) if c[0] == "POST")[2]["json"][0]["note"]
        assert "<h1>簡報摘要：Perceptual symbol systems（Book 1.pdf）</h1>" in note


class TestCardsPerChapter:
    def _cards(self, client, ref, base):
        return zmod.generate_zotero_cards(
            ZoteroCardsRequest(zotero_item=ref, output_dir=base, profile="staging", colors=["yellow"]),
            client=client,
        )

    def test_chapter_only_and_no_false_orphans(self, client, tmp_path):
        res = self._cards(client, "PDFCH001", tmp_path)
        cards = sorted((tmp_path / "barsalou1999perceptual" / "cards").glob("*.md"))
        assert len(cards) == 1 and res.zotero_attachment_key == "PDFCH001"
        text = cards[0].read_text(encoding="utf-8")
        fm = yaml.safe_load(text.split("---")[1])
        assert fm["zotero_annotation"] == "ANNCH01A" and fm["pdf"] == "Book 1.pdf"
        assert "，[Book 1.pdf p. 1](zotero://open-pdf/library/items/PDFCH001" in text
        main = Path(res.index_file).read_text(encoding="utf-8")
        # sync-cards-pdf-sections：多 PDF 時清單依 PDF 分段，不再逐卡列 PDF
        assert '<!-- claude-lit:pdf key="PDFCH001" name="Book 1.pdf" -->\n## Book 1.pdf' in main
        assert "- **PDF**:" not in main
        # 再轉第 2 章：第 1 章的卡片不是孤兒、編號不變
        res2 = self._cards(client, "PDFCH002", tmp_path)
        assert res2.orphans == [] and res2.new_cards == ["barsalou1999perceptual-002"]
        # 選書目：轉全部，第 12 章接在後面
        res3 = self._cards(client, "ABCD1234", tmp_path)
        assert res3.new_cards == ["barsalou1999perceptual-003"] and res3.zotero_attachment_key is None


class TestPdfSections:
    """sync-cards-pdf-sections：多 PDF 時主筆記清單依 PDF 分段"""

    def _cards(self, client, ref, base):
        return zmod.generate_zotero_cards(
            ZoteroCardsRequest(zotero_item=ref, output_dir=base, profile="staging", colors=["yellow"]),
            client=client,
        )

    def test_sections_in_natural_order_with_markers(self, client, tmp_path):
        for ref in ("PDFCH012", "PDFCH001", "PDFCH002"):      # 001=第 12 章、002=第 1 章、003=第 2 章
            res = self._cards(client, ref, tmp_path)
        main = Path(res.index_file).read_text(encoding="utf-8")
        block = main[main.index("<!-- claude-lit:cards -->"):main.index("<!-- /claude-lit:cards -->")]
        opens = [block.index(f'<!-- claude-lit:pdf key="{k}" name="{n}" -->')
                 for k, n in (("PDFCH001", "Book 1.pdf"), ("PDFCH002", "Book 2.pdf"), ("PDFCH012", "Book 12.pdf"))]
        assert opens == sorted(opens)
        assert block.count("<!-- /claude-lit:pdf -->") == 3
        # 段內：第 1 章段只有 002 卡；序號跨段連續
        ch1 = block[opens[0]:opens[1]]
        assert "barsalou1999perceptual-002" in ch1 and "barsalou1999perceptual-001" not in ch1
        assert "### 1. " in ch1 and "### 2. " in block[opens[1]:opens[2]] and "### 3. " in block[opens[2]:]
        assert "（未對應 PDF）" not in block
        # 輸出結構不變
        assert Path(res.index_file).name == "barsalou1999perceptual.md"

    def test_legacy_registry_gets_attachment_keys(self, client, tmp_path):
        import json

        from claude_lit.api import card_numbers

        self._cards(client, "ABCD1234", tmp_path)
        reg_path = card_numbers.registry_path("ABCD1234")
        reg = json.loads(reg_path.read_text(encoding="utf-8"))
        for rec in reg["cards"].values():                     # 升級前的紀錄：沒有 attachment
            for k in ("attachment", "synced", "card_hash"):
                rec.pop(k, None)
        reg_path.write_text(json.dumps(reg), encoding="utf-8")
        res = self._cards(client, "PDFCH001", tmp_path)        # 只轉第 1 章
        reg = json.loads(reg_path.read_text(encoding="utf-8"))
        assert {k: r["attachment"] for k, r in reg["cards"].items()} == {
            "ANNCH12A": "PDFCH012", "ANNCH01A": "PDFCH001", "ANNCH02A": "PDFCH002"}
        main = Path(res.index_file).read_text(encoding="utf-8")
        assert main.count("<!-- claude-lit:pdf ") == 3

    def test_unmatched_records_last_without_marker(self, client, tmp_path):
        import json

        from claude_lit.api import card_numbers

        self._cards(client, "PDFCH001", tmp_path)
        reg_path = card_numbers.registry_path("ABCD1234")
        reg = json.loads(reg_path.read_text(encoding="utf-8"))
        reg["cards"]["GONEANN1"] = {"number": 9, "label": "舊卡", "quote": "q", "page": "1", "pdf": "Removed.pdf"}
        reg["max_number"] = 9
        reg_path.write_text(json.dumps(reg), encoding="utf-8")
        res = self._cards(client, "PDFCH001", tmp_path)
        main = Path(res.index_file).read_text(encoding="utf-8")
        assert main.index("## （未對應 PDF）") > main.rindex("<!-- /claude-lit:pdf -->")
        assert main.count("<!-- claude-lit:pdf ") == 1
