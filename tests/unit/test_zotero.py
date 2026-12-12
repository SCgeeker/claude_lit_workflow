# -*- coding: utf-8 -*-
"""Zotero 整合測試（spec: zotero-integration）

以假 session 模擬 Zotero Local API，不需真的 Zotero。
"""

import json
from pathlib import Path

import pytest

import claude_lit.api.zotero as zmod
from claude_lit.api import pdf_layout
from claude_lit.api.errors import ExtractionError, LLMGenerationError, ZoteroError
from claude_lit.api.models import (
    HighlightGuideRequest,
    SlideRequest,
    ZoteroCardsRequest,
)
from claude_lit.integrations.zotero_client import (
    ZoteroClient,
    ZoteroClientError,
    fallback_citekey,
    parse_item_ref,
)

BASE = "http://localhost:23119"


class FakeResp:
    def __init__(self, status=200, body=None, text=None, headers=None):
        self.status_code = status
        self._body = body
        self.text = text if text is not None else json.dumps(body if body is not None else {})
        self.headers = headers or {}

    def json(self):
        return self._body


class FakeSession:
    """依 (method, url) 回應；記錄所有請求。"""

    trust_env = True

    def __init__(self, routes):
        self.routes = routes
        self.calls = []

    def request(self, method, url, **kwargs):
        self.calls.append((method, url, kwargs))
        resp = self.routes.get((method, url))
        if resp is None:
            return FakeResp(404, {})
        return resp(kwargs) if callable(resp) else resp

    def post(self, url, **kwargs):
        return self.request("POST", url, **kwargs)


ITEM = {
    "key": "ABCD1234",
    "itemType": "journalArticle",
    "title": "Perceptual symbol systems",
    "creators": [{"creatorType": "author", "firstName": "Lawrence W.", "lastName": "Barsalou"}],
    "date": "1999",
    "extra": "Citation Key: barsalou1999perceptual",
}
ATT = {
    "key": "PDF00001",
    "itemType": "attachment",
    "contentType": "application/pdf",
    "parentItem": "ABCD1234",
    "path": "storage:barsalou.pdf",
}
ANNS = [
    {
        "key": "ANN00002", "itemType": "annotation", "parentItem": "PDF00001",
        "annotationType": "highlight", "annotationText": "Perceptual symbols are modal.",
        "annotationComment": "", "annotationColor": "#ff6666", "annotationPageLabel": "582",
        "annotationSortIndex": "00002|000200|00100", "tags": [],
    },
    {
        "key": "ANN00001", "itemType": "annotation", "parentItem": "PDF00001",
        "annotationType": "highlight",
        "annotationText": "A perceptual theory of knowledge can implement a fully functional conceptual system.",
        "annotationComment": "核心主張：知覺符號可實作完整概念系統", "annotationColor": "#ffd400",
        "annotationPageLabel": "577", "annotationSortIndex": "00000|000100|00050",
        "tags": [{"tag": "embodiment"}],
    },
    {
        "key": "ANN00003", "itemType": "annotation", "parentItem": "PDF00001",
        "annotationType": "image", "annotationText": "", "annotationComment": "",
        "annotationColor": "#ffd400", "annotationPageLabel": "590",
        "annotationSortIndex": "00010|000100|00050", "tags": [],
    },
]


def _wrap(data):
    return {"key": data["key"], "data": data}


def _attachment_children(kwargs):
    """Zotero 10.0.10 實測：附件的 /children 預設不含標注，需帶 itemType=annotation。"""
    params = kwargs.get("params") or {}
    if params.get("itemType") == "annotation":
        return FakeResp(200, [_wrap(a) for a in ANNS])
    return FakeResp(200, [])


def make_routes(**overrides):
    api = f"{BASE}/api/users/0"
    routes = {
        ("GET", f"{BASE}/api/"): FakeResp(200, {}, headers={"Zotero-Server-ID": "SRV1"}),
        ("GET", f"{api}/items/ABCD1234"): FakeResp(200, _wrap(ITEM)),
        ("GET", f"{api}/items/PDF00001"): FakeResp(200, _wrap(ATT)),
        ("GET", f"{api}/items/ABCD1234/children"): FakeResp(200, [_wrap(ATT)]),
        ("GET", f"{api}/items/PDF00001/children"): _attachment_children,
        ("GET", f"{api}/items"): FakeResp(200, [_wrap(ITEM)]),
        ("POST", f"{api}/items"): FakeResp(200, {"success": {"0": "NOTE0001"}}),
    }
    routes.update(overrides)
    return routes


@pytest.fixture(autouse=True)
def _no_zotero_env(monkeypatch, tmp_path_factory):
    """隔離本機 .env 的真金鑰（其他測試可能已把 .env 載入環境）與筆記狀態檔。"""
    for name in ("ZOTERO_LOCAL_URL", "ZOTERO_LOCAL_API_KEY", "ZOTERO_API_KEY",
                 "ZOTERO_LIBRARY_ID", "ZOTERO_DATA_DIR"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("CLAUDE_LIT_STATE_DIR", str(tmp_path_factory.mktemp("state")))


@pytest.fixture
def session():
    return FakeSession(make_routes())


@pytest.fixture
def client(session):
    return ZoteroClient(local_url=BASE, local_api_key="LOCALKEY", web_api_key="", library_id="",
                        session=session)


# ── client ───────────────────────────────────────────────────────────────────


class TestClient:
    def test_parse_item_ref(self):
        assert parse_item_ref("ABCD1234") == "ABCD1234"
        assert parse_item_ref("zotero://select/library/items/ABCD1234") == "ABCD1234"
        assert parse_item_ref("barsalou1999") is None

    def test_citekey_from_extra(self, client):
        assert client.citekey(ITEM) == "barsalou1999perceptual"

    def test_citekey_native_field_wins(self, client):
        assert client.citekey({**ITEM, "citationKey": "native99"}) == "native99"

    def test_citekey_falls_back_to_bbt_then_author_year(self, session):
        item = {**ITEM, "extra": ""}
        session.routes[("POST", f"{BASE}/better-bibtex/json-rpc")] = FakeResp(
            200, {"result": {"ABCD1234": "bbtKey1999"}}
        )
        c = ZoteroClient(local_url=BASE, session=session)
        assert c.citekey(item) == "bbtKey1999"
        del session.routes[("POST", f"{BASE}/better-bibtex/json-rpc")]
        assert c.citekey(item) == "Barsalou-1999"
        assert fallback_citekey({"creators": [], "date": "1999"}) is None

    def test_resolve_by_citekey(self, client):
        assert client.resolve_item("barsalou1999perceptual")["key"] == "ABCD1234"

    def test_resolve_attachment_climbs_to_parent(self, client):
        assert client.resolve_item("PDF00001")["key"] == "ABCD1234"

    def test_resolve_unknown_citekey(self, client):
        with pytest.raises(ZoteroClientError):
            client.resolve_item("nobody2000")

    def test_annotations_sorted_by_sort_index(self, client):
        keys = [a["key"] for a in client.annotations("PDF00001")]
        assert keys == ["ANN00001", "ANN00002", "ANN00003"]

    def test_create_note_local_sends_key_and_server_id(self, client, session):
        key = client.create_child_note("ABCD1234", "<p>x</p>", ["t1"])
        assert key == "NOTE0001"
        method, url, kw = next(c for c in reversed(session.calls) if c[0] == "POST")
        assert kw["headers"]["Zotero-API-Key"] == "LOCALKEY"
        assert kw["headers"]["Zotero-Server-ID"] == "SRV1"
        assert kw["json"][0]["parentItem"] == "ABCD1234"
        assert kw["json"][0]["tags"] == [{"tag": "t1"}]

    def test_create_note_web_fallback(self, session):
        session.routes[("POST", "https://api.zotero.org/users/42/items")] = FakeResp(
            200, {"successful": {"0": {"key": "WEBNOTE1"}}}
        )
        c = ZoteroClient(local_url=BASE, local_api_key="", web_api_key="WK", library_id="42",
                         session=session)
        assert c.create_child_note("ABCD1234", "<p>x</p>") == "WEBNOTE1"

    def test_create_note_without_keys(self, session):
        c = ZoteroClient(local_url=BASE, local_api_key="", web_api_key="", library_id="",
                         session=session)
        with pytest.raises(ZoteroClientError) as e:
            c.create_child_note("ABCD1234", "<p>x</p>")
        assert "zotero-lit auth" in e.value.hint

    def test_local_api_disabled(self, session):
        session.routes[("GET", f"{BASE}/api/users/0/items/ABCD1234")] = FakeResp(403, {})
        c = ZoteroClient(local_url=BASE, session=session)
        with pytest.raises(ZoteroClientError) as e:
            c.get_item("ABCD1234")
        assert "進階" in e.value.hint

    def test_attachment_path_from_data_dir(self, client, tmp_path, monkeypatch):
        pdf = tmp_path / "storage" / "PDF00001" / "barsalou.pdf"
        pdf.parent.mkdir(parents=True)
        pdf.write_bytes(b"%PDF")
        monkeypatch.setenv("ZOTERO_DATA_DIR", str(tmp_path))
        assert client.attachment_path(ATT) == pdf


# ── 1c：Zotero 畫線 → 卡片 ────────────────────────────────────────────────────


class TestZoteroCards:
    def test_one_card_per_text_annotation(self, client, tmp_path):
        res = zmod.generate_zotero_cards(
            ZoteroCardsRequest(zotero_item="ABCD1234", output_dir=tmp_path,
                               color_labels={"yellow": "claim"}),
            client=client,
        )
        assert res.cite_key == "barsalou1999perceptual"
        assert res.created == 2  # image 標注無文字無筆記 → 略過
        names = sorted(Path(f).name for f in res.card_files)
        assert names == ["barsalou1999perceptual-ANN00001.md", "barsalou1999perceptual-ANN00002.md"]

        card = (tmp_path / "barsalou1999perceptual-ANN00001.md").read_text(encoding="utf-8")
        # 引文逐字等於 Zotero 畫線
        assert "> A perceptual theory of knowledge can implement a fully functional conceptual system." in card
        assert "核心主張：知覺符號可實作完整概念系統" in card
        assert "zotero://open-pdf/library/items/PDF00001?page=577&annotation=ANN00001" in card
        assert "[[barsalou1999perceptual-index]]" in card
        fm = card.split("---")[1]
        assert "claim" in fm and "zotero/yellow" in fm and "embodiment" in fm
        assert "title: 核心主張：知覺符號可實作完整概念系統" in fm  # 有筆記時以筆記為標題

        index = Path(res.index_file).read_text(encoding="utf-8")
        assert index.index("ANN00001") < index.index("ANN00002")  # 依閱讀順序

    def test_rerun_keeps_human_edits(self, client, tmp_path):
        req = ZoteroCardsRequest(zotero_item="ABCD1234", output_dir=tmp_path)
        zmod.generate_zotero_cards(req, client=client)
        card = tmp_path / "barsalou1999perceptual-ANN00002.md"
        card.write_text("人改過", encoding="utf-8")
        res = zmod.generate_zotero_cards(req, client=client)
        assert res.skipped == 2 and res.created == 0
        assert card.read_text(encoding="utf-8") == "人改過"
        res = zmod.generate_zotero_cards(req.model_copy(update={"force": True}), client=client)
        assert res.updated == 2
        assert card.read_text(encoding="utf-8") != "人改過"

    def test_orphans_reported_not_deleted(self, client, tmp_path):
        stale = tmp_path / "barsalou1999perceptual-GONE0001.md"
        stale.write_text("x", encoding="utf-8")
        res = zmod.generate_zotero_cards(
            ZoteroCardsRequest(zotero_item="ABCD1234", output_dir=tmp_path), client=client
        )
        assert [Path(o).name for o in res.orphans] == [stale.name]
        assert stale.exists()

    def test_color_filter(self, client, tmp_path):
        res = zmod.generate_zotero_cards(
            ZoteroCardsRequest(zotero_item="ABCD1234", output_dir=tmp_path, colors=["red"]),
            client=client,
        )
        assert [Path(f).name for f in res.card_files] == ["barsalou1999perceptual-ANN00002.md"]

    def test_no_annotations_raises(self, client, tmp_path):
        with pytest.raises(ZoteroError):
            zmod.generate_zotero_cards(
                ZoteroCardsRequest(zotero_item="ABCD1234", output_dir=tmp_path, colors=["blue"]),
                client=client,
            )


# ── 1b：畫線候選提示 ──────────────────────────────────────────────────────────

PAGES = [
    "Perceptual symbol systems. Abstract. Prior to the twentieth century, theories of knowledge were inherently perceptual.",
    "A perceptual theory of knowledge can implement a fully functional conceptual system. "
    "Perceptual symbols are modal and analogical. " * 3,
]


class FakeLLM:
    def __init__(self, output):
        self.output = output
        self.prompts = []

    def call_llm(self, prompt, **kw):
        self.prompts.append(prompt)
        return self.output, "fake"


LLM_OUT = """
===候選===
原文：A perceptual theory of knowledge can implement a fully
functional conceptual system.
類型：claim
理由：全文主張
===候選===
原文：Theories of meaning are entirely amodal and symbolic in every respect.
類型：claim
理由：杜撰，應被丟棄
===候選===
原文：Prior to the twentieth century, theories of knowledge were inherently perceptual.
類型：contrast
理由：歷史背景
"""


@pytest.fixture
def fake_pages(monkeypatch):
    text = "\n\n".join(PAGES)
    starts = [0, len(PAGES[0]) + 2]
    monkeypatch.setattr(zmod, "extract_pdf", lambda p: zmod.ExtractedPDF(text, starts, [], []))


class TestHighlightGuide:
    def test_parse_candidates_multiline(self):
        cands = zmod.parse_highlight_candidates(LLM_OUT)
        assert len(cands) == 3
        assert cands[0]["quote"].endswith("functional conceptual system.")
        assert cands[0]["category"] == "claim"

    def test_grounding_drops_fabricated_and_orders_by_page(self, fake_pages, tmp_path):
        pdf = tmp_path / "p.pdf"
        pdf.write_bytes(b"%PDF")
        res = zmod.generate_highlight_guide(
            HighlightGuideRequest(pdf=pdf, output_path=tmp_path / "hl.md"),
            llm=FakeLLM(LLM_OUT),
        )
        assert res.erased == 1
        assert [c.page for c in res.candidates] == [1, 2]
        assert res.candidates[1].quote.startswith("A perceptual theory")
        md = (tmp_path / "hl.md").read_text(encoding="utf-8")
        assert "## PDF 第 1 頁" in md and "## PDF 第 2 頁" in md
        assert "杜撰" not in md

    def test_all_fabricated_raises(self, fake_pages, tmp_path):
        pdf = tmp_path / "p.pdf"
        pdf.write_bytes(b"%PDF")
        bad = "===候選===\n原文：Nothing like this appears anywhere in the paper at all.\n類型：claim\n理由：x\n"
        with pytest.raises(LLMGenerationError):
            zmod.generate_highlight_guide(
                HighlightGuideRequest(pdf=pdf, output_path=tmp_path / "hl.md"), llm=FakeLLM(bad)
            )

    def test_zotero_note_saved(self, fake_pages, client, session, tmp_path, monkeypatch):
        monkeypatch.setattr(client, "attachment_path", lambda att: tmp_path / "x.pdf")
        res = zmod.generate_highlight_guide(
            HighlightGuideRequest(zotero_item="ABCD1234", zotero_note=True,
                                  output_path=tmp_path / "hl.md"),
            client=client, llm=FakeLLM(LLM_OUT),
        )
        assert res.zotero_note_key == "NOTE0001"
        note = next(c for c in reversed(session.calls) if c[0] == "POST")[2]["json"][0]
        assert note["tags"] == [{"tag": zmod.HIGHLIGHT_GUIDE_TAG}]
        assert "zotero://open-pdf/library/items/PDF00001?page=2" in note["note"]

    def test_request_requires_exactly_one_source(self, tmp_path):
        with pytest.raises(ValueError):
            HighlightGuideRequest()
        with pytest.raises(ValueError):
            HighlightGuideRequest(pdf=tmp_path / "x.pdf", zotero_note=True)


# ── 1a：簡報摘要 → Zotero 筆記 ────────────────────────────────────────────────


class TestSlidesNote:
    def test_note_html_from_slides(self):
        slides = [
            {"title": "標題頁", "content": "標題：X", "type": "title"},
            {"title": "投影片1", "content": "標題：研究問題\n內容：\n• 知覺符號是**模態**的\n• 第二點",
             "type": "content"},
        ]
        out = zmod.slides_to_note_html("Perceptual <symbols>", slides, provider="google")
        assert "<h1>簡報摘要：Perceptual &lt;symbols&gt;</h1>" in out
        assert "<h2>研究問題</h2>" in out
        assert "<li>知覺符號是<strong>模態</strong>的</li>" in out
        assert "標題頁" not in out

    def test_request_validation(self):
        with pytest.raises(ValueError):
            SlideRequest(topic="x", zotero_note=True)
        with pytest.raises(ValueError):
            SlideRequest(pdf="a.pdf", zotero_item="ABCD1234")

    def test_generate_slides_saves_note(self, client, session, tmp_path, monkeypatch):
        import claude_lit.api.slides as smod
        from claude_lit.api.sources import SourceContent

        monkeypatch.setattr(client, "attachment_path", lambda att: tmp_path / "x.pdf")
        captured = {}

        def fake_resolve_source(**kw):
            captured.update(kw)
            return SourceContent(content="全文", topic=kw["topic"])

        class FakeMaker:
            def __init__(self, **kw):
                pass

            def generate_prompt(self, **kw):
                return "prompt"

            def call_llm(self, *a, **kw):
                return "===投影片1===\n標題：重點\n內容：\n• 一\n", "fake"

            def parse_slides(self, out):
                return [{"title": "投影片1", "content": "標題：重點\n內容：\n• 一", "type": "content"}]

            def create_markdown(self, slides, path, **kw):
                Path(path).parent.mkdir(parents=True, exist_ok=True)
                Path(path).write_text("md", encoding="utf-8")
                return path

        monkeypatch.setattr(smod, "resolve_source", fake_resolve_source)
        monkeypatch.setattr(smod, "SlideMaker", FakeMaker)
        res = smod.generate_slides(
            SlideRequest(zotero_item="ABCD1234", zotero_note=True,
                         output_path=tmp_path / "s.md"),
            zotero_client=client,
        )
        assert captured["pdf"] == tmp_path / "x.pdf"
        assert captured["topic"] == "Perceptual symbol systems"
        assert res.zotero_note_key == "NOTE0001"
        assert res.zotero_item_key == "ABCD1234"
        note = next(c for c in reversed(session.calls) if c[0] == "POST")[2]["json"][0]
        assert note["tags"] == [{"tag": zmod.SUMMARY_TAG}]
        assert "<li>一</li>" in note["note"]


# ── 雙欄 PDF 抽取（實測回報 #2 的回歸測試）────────────────────────────────────


def _make_pdf(path: Path, lines_per_page):
    """寫一份最小 PDF；lines_per_page 每頁為 [(x, y, text[, size[, font[, rotate]]]), ...]。

    font：F1 Helvetica（預設）、F2 Helvetica-Bold、F3 Helvetica-Oblique；size 預設 9pt。
    rotate=90：文字逆時針轉 90 度（側邊直排文字）。
    """
    objs = ["<< /Type /Catalog /Pages 2 0 R >>", None,
            "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
            "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica-Bold >>",
            "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica-Oblique >>"]
    kids = []
    for lines in lines_per_page:
        ops = " ".join(
            f"BT /{ln[4] if len(ln) > 4 else 'F1'} {ln[3] if len(ln) > 3 else 9} Tf "
            + (f"0 1 -1 0 {ln[0]} {ln[1]} Tm" if len(ln) > 5 and ln[5] == 90 else f"{ln[0]} {ln[1]} Td")
            + f" ({ln[2]}) Tj ET" for ln in lines
        )
        objs.append(f"<< /Length {len(ops)} >>\nstream\n{ops}\nendstream")
        content = len(objs)
        objs.append(f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents {content} 0 R "
                    "/Resources << /Font << /F1 3 0 R /F2 4 0 R /F3 5 0 R >> >> >>")
        kids.append(f"{len(objs)} 0 R")
    objs[1] = f"<< /Type /Pages /Kids [{' '.join(kids)}] /Count {len(kids)} >>"
    out, offsets = b"%PDF-1.4\n", []
    for i, o in enumerate(objs, 1):
        offsets.append(len(out))
        out += f"{i} 0 obj\n{o}\nendobj\n".encode()
    xref = len(out)
    out += f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n".encode()
    out += b"".join(f"{o:010d} 00000 n \n".encode() for o in offsets)
    out += f"trailer << /Size {len(objs) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF".encode()
    path.write_bytes(out)


def _wrap_words(text, width=48):
    lines, cur = [], ""
    for w in text.split():
        if len(cur) + len(w) + 1 > width:
            lines.append(cur)
            cur = w
        else:
            cur = f"{cur} {w}".strip()
    return lines + [cur]


LEFT = ("Prior to the twentieth century, theories of knowledge were inherently perceptual. "
        "Philosophers assumed that cognition operates on images derived from experience. ") * 3
RIGHT = ("A perceptual theory of knowledge can implement a fully functional conceptual system. "
         "Perceptual symbols are schematic records of neural states during perception. ") * 3


class TestTwoColumnExtraction:
    def _two_col_pdf(self, tmp_path):
        left, right = _wrap_words(LEFT), _wrap_words(RIGHT)
        lines = []
        for i in range(max(len(left), len(right))):
            y = 740 - i * 12
            if i < len(left):
                lines.append((50, y, left[i]))
            if i < len(right):
                lines.append((320, y, right[i]))
        pdf = tmp_path / "two_col.pdf"
        _make_pdf(pdf, [lines])
        return pdf

    def test_columns_not_interleaved(self, tmp_path):
        text, starts = zmod.extract_pages(self._two_col_pdf(tmp_path))
        flat = " ".join(text.split())
        # 跨行的句子要能完整讀出（逐行交錯時會被另一欄切斷）
        assert "theories of knowledge were inherently perceptual. Philosophers assumed" in flat
        assert "can implement a fully functional conceptual system. Perceptual symbols" in flat
        assert flat.index("Prior to") < flat.index("A perceptual theory")

    def test_two_column_candidates_grounded(self, tmp_path):
        out = ("===候選===\n原文：Philosophers assumed that cognition operates on images derived from experience.\n"
               "類型：claim\n理由：x\n===候選===\n原文：Perceptual symbols are schematic records of neural "
               "states during perception.\n類型：definition\n理由：y\n")
        res = zmod.generate_highlight_guide(
            HighlightGuideRequest(pdf=self._two_col_pdf(tmp_path), output_path=tmp_path / "hl.md"),
            llm=FakeLLM(out),
        )
        assert res.erased == 0 and len(res.candidates) == 2

    def test_single_column_untouched(self, tmp_path):
        lines = [(50, 740 - i * 12, t) for i, t in enumerate(_wrap_words(LEFT + RIGHT, 100))]
        pdf = tmp_path / "one_col.pdf"
        _make_pdf(pdf, [lines])
        text, _ = zmod.extract_pages(pdf)
        assert "inherently perceptual. Philosophers assumed" in " ".join(text.split())


# ── 實測回報 #3、#4 的回歸測試 ────────────────────────────────────────────────


def _client_with_anns(anns):
    def children(kwargs):
        if (kwargs.get("params") or {}).get("itemType") == "annotation":
            return FakeResp(200, [_wrap(a) for a in anns])
        return FakeResp(200, [])

    routes = make_routes()
    routes[("GET", f"{BASE}/api/users/0/items/PDF00001/children")] = children
    s = FakeSession(routes)
    return ZoteroClient(local_url=BASE, local_api_key="K", session=s)


def _ann(key, color, text="Some highlighted words.", comment=""):
    return {"key": key, "itemType": "annotation", "parentItem": "PDF00001",
            "annotationType": "highlight", "annotationText": text, "annotationComment": comment,
            "annotationColor": color, "annotationPageLabel": "1",
            "annotationSortIndex": key, "tags": []}


class TestCustomColorsAndCleanup:
    def test_nearest_color_name(self):
        assert zmod.color_name("#ff0000") == "red"
        assert zmod.color_name("#ffd100") == "yellow"
        assert zmod.color_name("#FFD400") == "yellow"
        assert zmod.color_name("") == "none"

    def test_custom_colors_filter_and_label(self, tmp_path):
        client = _client_with_anns([_ann("A0000001", "#ff0000"), _ann("A0000002", "#ffd100")])
        res = zmod.generate_zotero_cards(
            ZoteroCardsRequest(zotero_item="ABCD1234", output_dir=tmp_path, colors=["red"],
                               color_labels={"red": "question"}),
            client=client,
        )
        assert [Path(f).name for f in res.card_files] == ["barsalou1999perceptual-A0000001.md"]
        fm = Path(res.card_files[0]).read_text(encoding="utf-8").split("---")[1]
        assert "zotero/red" in fm and "question" in fm and "color_hex: '#ff0000'" in fm

    def test_empty_annotations_warned_and_quote_whitespace(self, tmp_path):
        client = _client_with_anns([
            _ann("A0000001", "#ffd400", text="size  discrimination\nacross  trials"),
            _ann("A0000002", "#ffd400", text="   "),
        ])
        res = zmod.generate_zotero_cards(
            ZoteroCardsRequest(zotero_item="ABCD1234", output_dir=tmp_path), client=client
        )
        assert res.created == 1
        assert any("1 條標注沒有文字也沒有筆記" in w for w in res.warnings)
        assert "> size discrimination across trials" in Path(res.card_files[0]).read_text(encoding="utf-8")

    def test_snap_span_to_word_and_sentence(self):
        text = ("We tested participants’ predictions. The model matches the fine-grained "
                "account of reference resolution in every condition we ran.")
        start = text.index("pants’")
        s0, s1 = zmod.snap_span(text, start, len(text) - 2)
        assert text[s0:s1] == ("The model matches the fine-grained account of reference "
                               "resolution in every condition we ran")
        # 只差在詞中間起訖時，擴到完整的詞
        s0, s1 = zmod.snap_span(text, text.index("ticipants"), text.index("ictions") + 3)
        assert text[s0:s1] == "participants’ predictions"


class TestSnapSpanAbbreviations:
    """實測回報：縮寫的句點不可當成句末切掉引文開頭。"""

    TAIL = " argued that perceptual symbols underlie conceptual processing in every task we examined here."

    @pytest.mark.parametrize("head", [
        "Smith et al. (2004)",
        "See Fig. 2 for the model; it",
        "Some tasks, e.g. naming,",
        "Other tasks, i.e. Verification,",
        "Prior work (cf. Barsalou)",
        "As J. Smith",
    ])
    def test_abbreviation_not_sentence_break(self, head):
        text = head + self.TAIL
        s0, s1 = zmod.snap_span(text, 0, len(text))
        assert text[s0:s1] == text

    def test_real_sentence_break_still_trimmed(self):
        text = "ipants’ predictions. The" + self.TAIL
        s0, s1 = zmod.snap_span(text, 0, len(text))
        assert text[s0:s1].startswith("The argued")

    def test_lowercase_after_period_not_break(self):
        text = "values were 2.5 s. and" + self.TAIL
        s0, s1 = zmod.snap_span(text, 0, len(text))
        assert text[s0:s1] == text


class TestEnvIsolation:
    def test_explicit_empty_key_ignores_env(self, monkeypatch, session):
        monkeypatch.setenv("ZOTERO_LOCAL_API_KEY", "REALKEY")
        c = ZoteroClient(local_url=BASE, local_api_key="", session=session)
        assert c.local_api_key == ""
        assert ZoteroClient(local_url=BASE, session=session).local_api_key == "REALKEY"


class TestNoteMathAndDisclaimer:
    def test_latex_becomes_zotero_math_nodes(self):
        out = zmod._inline(r"效果量 $\sigma^2$ 與 $x$ 有關；售價 $5 和 $10；$$\frac{a}{b}$$")
        assert r'<span class="math">$\sigma^2$</span>' in out
        assert '<span class="math">$x$</span>' in out
        assert r'<pre class="math">$$\frac{a}{b}$$</pre>' in out
        assert "售價 $5 和 $10" in out  # 金額不轉

    def test_guide_disclaimer_says_only_quotes_verified(self):
        cands = [zmod.HighlightCandidate(quote="q", page=1, category="claim", reason="r")]
        for out in (zmod.highlight_guide_markdown("T", cands), zmod.highlight_guide_html("T", cands, "PDF00001")):
            assert "只有引文經過逐字比對" in out and "AI 產出" in out
            assert "每段都已逐字比對" not in out


class TestNoteOrderAndMath:
    def test_order_preserved_and_display_math_not_in_p(self):
        slides = [{"title": "投影片1", "type": "content", "content": (
            "標題：模型\n內容：\n• 第一點\n其核心數學邏輯如下：\n$$P(h|d) =\n\\frac{a}{b}$$\n• 第二點 $r = 0.99$"
        )}]
        out = zmod.slides_to_note_html("T", slides)
        body = out.split("<h2>模型</h2>")[1]
        assert body.index("第一點") < body.index("其核心數學邏輯如下") < body.index('<pre class="math">') < body.index("第二點")
        assert "<p><pre" not in out
        assert r'<pre class="math">$$P(h|d) = \frac{a}{b}$$</pre>' in out
        assert '<span class="math">$r = 0.99$</span>' in out


class FakeNoteStore:
    """在 FakeSession 上模擬子筆記的建立、讀取、PATCH 與版本號。"""

    def __init__(self, session):
        self.notes = {}
        self.n = 0
        api = f"{BASE}/api/users/0"
        self.api = api
        session.routes[("POST", f"{api}/items")] = self.create
        session.routes[("GET", f"{api}/items/ABCD1234/children")] = self.children
        self.session = session

    def _register(self, key):
        api = self.api
        self.session.routes[("GET", f"{api}/items/{key}")] = lambda kw, k=key: FakeResp(200, _wrap(self.notes[k]))
        self.session.routes[("PATCH", f"{api}/items/{key}")] = lambda kw, k=key: self.patch(k, kw)

    def create(self, kw):
        self.n += 1
        key = f"NOTE000{self.n}"
        item = dict(kw["json"][0], key=key, version=self.n * 10)
        self.notes[key] = item
        self._register(key)
        return FakeResp(200, {"success": {"0": key}})

    def children(self, kw):
        if (kw.get("params") or {}).get("itemType") == "note":
            return FakeResp(200, [_wrap(n) for n in self.notes.values()])
        return FakeResp(200, [_wrap(ATT)])

    def patch(self, key, kw):
        if int(kw["headers"]["If-Unmodified-Since-Version"]) != self.notes[key]["version"]:
            return FakeResp(412, {})
        self.notes[key]["note"] = kw["json"]["note"]
        self.notes[key]["version"] += 1
        return FakeResp(204, None, text="")

    def human_edit(self, key):
        self.notes[key]["note"] += "<p>我的補充</p>"
        self.notes[key]["version"] += 1


class TestRegeneratedNotes:
    def test_unedited_note_is_overwritten(self, client, session):
        store = FakeNoteStore(session)
        k1, up1 = zmod.upsert_generated_note(client, "ABCD1234", "<p>v1</p>", zmod.SUMMARY_TAG)
        k2, up2 = zmod.upsert_generated_note(client, "ABCD1234", "<p>v2</p>", zmod.SUMMARY_TAG)
        assert (up1, up2) == (False, True) and k1 == k2
        assert len(store.notes) == 1 and store.notes[k1]["note"] == "<p>v2</p>"
        # 連續第三次仍可覆寫（版本號已重新記錄）
        assert zmod.upsert_generated_note(client, "ABCD1234", "<p>v3</p>", zmod.SUMMARY_TAG) == (k1, True)

    def test_edited_note_is_kept_and_new_one_created(self, client, session):
        store = FakeNoteStore(session)
        k1, _ = zmod.upsert_generated_note(client, "ABCD1234", "<p>v1</p>", zmod.SUMMARY_TAG)
        store.human_edit(k1)
        k2, updated = zmod.upsert_generated_note(client, "ABCD1234", "<p>v2</p>", zmod.SUMMARY_TAG)
        assert not updated and k2 != k1
        assert "我的補充" in store.notes[k1]["note"]

    def test_other_tag_or_unknown_note_untouched(self, client, session):
        store = FakeNoteStore(session)
        k1, _ = zmod.upsert_generated_note(client, "ABCD1234", "<p>guide</p>", zmod.HIGHLIGHT_GUIDE_TAG)
        k2, updated = zmod.upsert_generated_note(client, "ABCD1234", "<p>sum</p>", zmod.SUMMARY_TAG)
        assert not updated and k1 != k2 and store.notes[k1]["note"] == "<p>guide</p>"

    def test_concurrent_edit_412_creates_new(self, client, session):
        store = FakeNoteStore(session)
        k1, _ = zmod.upsert_generated_note(client, "ABCD1234", "<p>v1</p>", zmod.SUMMARY_TAG)
        # 讀到清單後、PATCH 前被人改：PATCH 回 412
        session.routes[("PATCH", f"{store.api}/items/{k1}")] = lambda kw: FakeResp(412, {})
        k2, updated = zmod.upsert_generated_note(client, "ABCD1234", "<p>v2</p>", zmod.SUMMARY_TAG)
        assert not updated and k2 != k1


class TestCaptionsMovedAside:
    """實測回報：插在句子中間的圖說（小字）會切斷正文句子。"""

    def _pdf(self, tmp_path):
        body = _wrap_words(LEFT + RIGHT, 90)
        lines, y = [], 740
        for i, t in enumerate(body):
            lines.append((50, y, t, 10))
            y -= 14
            if i == 1:  # 在第 2、3 行之間插入小字圖說
                lines.append((50, y, "Figure 2. Mean reaction times by condition and group.", 7))
                y -= 12
        pdf = tmp_path / "caption.pdf"
        _make_pdf(pdf, [lines])
        return pdf, body

    def test_body_sentence_continuous_and_caption_kept(self, tmp_path):
        pdf, body = self._pdf(tmp_path)
        text, _ = zmod.extract_pages(pdf)
        flat = " ".join(text.split())
        # 第 2、3 行原本被圖說隔開，現在正文連續
        assert f"{body[1]} {body[2]}" in flat
        # 圖說保留在頁尾，仍可比對
        assert flat.rstrip().endswith("Mean reaction times by condition and group.")

    def test_uniform_font_unchanged(self, tmp_path):
        lines = [(50, 740 - i * 12, t) for i, t in enumerate(_wrap_words(LEFT, 90))]
        pdf = tmp_path / "plain.pdf"
        _make_pdf(pdf, [lines])
        text, _ = zmod.extract_pages(pdf)
        assert " ".join(text.split()) == " ".join(LEFT.split())


class TestUnlabeledCandidates:
    """實測回報：模型只在第一段寫「原文：」，其餘區塊直接寫引文，舊解析器靜默丟段。"""

    OUT = """===候選===
原文：Prior to the twentieth century, theories of knowledge were inherently perceptual.
類型：contrast
理由：歷史背景
===候選===
A perceptual theory of knowledge can implement a fully
functional conceptual system.
類型：claim
理由：全文主張
===候選===
"Perceptual symbols are modal and analogical."
===候選===
類型：claim
理由：只有標籤沒有原文
"""

    def test_unlabeled_text_before_first_field_is_quote(self):
        cands = zmod.parse_highlight_candidates(self.OUT)
        assert [c["quote"] for c in cands] == [
            "Prior to the twentieth century, theories of knowledge were inherently perceptual.",
            "A perceptual theory of knowledge can implement a fully functional conceptual system.",
            "Perceptual symbols are modal and analogical.",
        ]
        assert cands[1]["category"] == "claim" and cands[1]["reason"] == "全文主張"
        assert len(zmod.candidate_blocks(self.OUT)) == 4

    def test_labeled_quote_wins_over_preamble(self):
        out = "===候選===\n以下是第一段：\n原文：Perceptual symbols are modal.\n類型：claim\n"
        assert zmod.parse_highlight_candidates(out)[0]["quote"] == "Perceptual symbols are modal."

    def test_warns_when_blocks_dropped(self, fake_pages, tmp_path):
        pdf = tmp_path / "p.pdf"
        pdf.write_bytes(b"%PDF")
        res = zmod.generate_highlight_guide(
            HighlightGuideRequest(pdf=pdf, output_path=tmp_path / "hl.md"), llm=FakeLLM(self.OUT)
        )
        assert any("4 個候選區塊，只解析出 3 段" in w for w in res.warnings)


class TestCrossPageCaptionAndRunningHead:
    """實測回報（Beller-2025）：跨頁句被頁首與同字級斜體圖說切斷。"""

    BODY1 = [
        "Intuitive physics engines simulate how objects move and collide in scenes.",
        "Figure 3 illustrates the design of the two experiments reported here.",
        "Across both experiments the simulation model was compared with people.",
        "In every condition we tested, the model consistently",
    ]
    BODY2 = [
        "matches the fine-grained structure of human judgments about stability.",
        "This agreement holds even when scenes contain many interacting objects.",
        "We therefore treat simulation as a plausible account of physical reasoning.",
    ]
    CAPTION = [
        "Model predictions plotted against participant judgments for all",
        "towers. The IPE correlates strongly with participants' predictions.",
    ]

    def _pdf(self, tmp_path):
        size = 11
        p1 = [(50, 770, "Running Head: Physical Reasoning 1", size)]
        p1 += [(50, 700 - i * 24, f"Filler sentence number {i} keeps the page realistic.", size)
               for i in range(6)]
        p1 += [(50, 400 - i * 24, t, size) for i, t in enumerate(self.BODY1)]  # 頁底接到下一頁
        p2 = [(50, 770, "Running Head: Physical Reasoning 2", size)]
        p2 += [(50, 730, "Figure 2", size, "F2")]
        p2 += [(50, 716 - i * 14, t, size, "F3") for i, t in enumerate(self.CAPTION)]
        p2 += [(50, 640 - i * 24, t, size) for i, t in enumerate(self.BODY2)]
        p2 += [(50, 300 - i * 24, f"Closing sentence number {i} keeps the page realistic.", size)
               for i in range(6)]
        pdf = tmp_path / "cross_page.pdf"
        _make_pdf(pdf, [p1, p2])
        return pdf

    def test_cross_page_sentence_exact_on_page_1(self, tmp_path):
        out = ("===候選===\n原文：In every condition we tested, the model consistently matches the "
               "fine-grained structure of human judgments about stability.\n類型：finding\n理由：x\n")
        res = zmod.generate_highlight_guide(
            HighlightGuideRequest(pdf=self._pdf(tmp_path), output_path=tmp_path / "hl.md"),
            llm=FakeLLM(out),
        )
        assert res.erased == 0
        c = res.candidates[0]
        assert c.verdict == "EXACT" and c.page == 1
        assert c.quote.startswith("In every condition")

    def test_caption_and_head_moved_aside_but_kept(self, tmp_path):
        text, page_map = zmod.extract_pages(self._pdf(tmp_path))
        flat = " ".join(text.split())
        assert "the model consistently matches the fine-grained" in flat
        # 正文以「Figure 3 illustrates」開頭的行不被當成圖說
        assert "Figure 3 illustrates the design" in flat.split("Closing sentence number 5")[0]
        # 圖說與頁首仍在（全文末），頁碼對應回第 2 頁
        idx = text.index("The IPE correlates strongly")
        assert idx > text.index("Closing sentence number 5")
        assert zmod.page_of(idx, page_map) == 2
        assert zmod.page_of(text.index("Running Head: Physical Reasoning 2"), page_map) == 2

    def test_caption_label_must_be_alone(self):
        assert zmod._CAPTION_LABEL.match("Figure 2")
        assert zmod._CAPTION_LABEL.match("Fig. 3a:")
        assert zmod._CAPTION_LABEL.match("Table S1.")
        assert not zmod._CAPTION_LABEL.match("Figure 3 illustrates the design")


class TestMalformedCandidateOutput:
    """PR #5 實測：真實 Gemini 輸出的錯誤分隔線、標籤雜字、漏分隔線。"""

    def test_misspelled_separator_splits(self):
        out = ("===候選===\n原文：Across trials, the IPE shows a low error, RMSE = 15.86.\n類型：finding\n"
               "理由：呈現實驗一的關鍵數據結果\n===Locate===\n原文：Physical inference is modeled as "
               "Bayesian inference.\n類型：method\n理由：指出核心方法\n")
        cands = zmod.parse_highlight_candidates(out)
        assert len(cands) == 2
        assert cands[0]["category"] == "finding" and "關鍵數據" in cands[0]["reason"]
        assert cands[1]["category"] == "method"

    def test_equals_only_line_not_separator(self):
        out = "===候選===\n原文：Alpha beta gamma.\n======\n類型：claim\n"
        assert zmod.parse_highlight_candidates(out) == [
            {"quote": "Alpha beta gamma.", "category": "claim", "reason": ""}
        ]

    @pytest.mark.parametrize("label", ["原文D：", "原文N:", "原文Tht：", "Quote :"])
    def test_label_with_stray_chars(self, label):
        out = f"===候選===\n{label}Across all metrics the IPE is the top performing model.\n類型：finding\n"
        assert zmod.parse_highlight_candidates(out)[0]["quote"] == (
            "Across all metrics the IPE is the top performing model."
        )

    def test_repeated_field_starts_new_candidate(self):
        out = ("===候選===\n原文：In stark contrast to openness of all kinds, products are closed.\n"
               "類型：contrast\n理由：對比\n原文：Second quote that lost its separator.\n"
               "類型：claim\n理由：主張\n")
        cands = zmod.parse_highlight_candidates(out)
        assert [c["quote"] for c in cands] == [
            "In stark contrast to openness of all kinds, products are closed.",
            "Second quote that lost its separator.",
        ]
        assert [c["category"] for c in cands] == ["contrast", "claim"]

    def test_warns_when_block_split(self, fake_pages, tmp_path):
        out = ("===候選===\n原文：Prior to the twentieth century, theories of knowledge were inherently "
               "perceptual.\n類型：contrast\n原文：Perceptual symbols are modal and analogical.\n類型：claim\n")
        pdf = tmp_path / "p.pdf"
        pdf.write_bytes(b"%PDF")
        res = zmod.generate_highlight_guide(
            HighlightGuideRequest(pdf=pdf, output_path=tmp_path / "hl.md"), llm=FakeLLM(out)
        )
        assert len(res.candidates) == 2
        assert any("拆出 2 段" in w for w in res.warnings)


class TestSeparatorVariants:
    """PR #5 第二輪：分隔線規則不可比 main 嚴格。"""

    TWO = ("Prior to the twentieth century, theories of knowledge were inherently perceptual.",
           "Perceptual symbols are modal and analogical.")

    @pytest.mark.parametrize("fmt", [
        "**===候選===**\n原文：{q}\n類型：claim\n理由：r\n",
        "===候選=== {i}\n原文：{q}\n類型：claim\n理由：r\n",
        "===候選=== 原文：{q}\n類型：claim\n理由：r\n",
        "===候選 {i}===\n原文：{q}\n類型：claim\n理由：r\n",
    ])
    def test_loose_candidate_separators(self, fmt):
        out = "".join(fmt.format(q=q, i=i) for i, q in enumerate(self.TWO, 1))
        cands = zmod.parse_highlight_candidates(out)
        assert [c["quote"] for c in cands] == list(self.TWO)
        assert all(c["reason"] == "r" for c in cands)

    def test_crlf(self):
        out = "".join(f"===候選===\r\n原文：{q}\r\n類型：claim\r\n" for q in self.TWO)
        out += "===Locate===\r\n原文：Third quote.\r\n"
        assert [c["quote"] for c in zmod.parse_highlight_candidates(out)] == [*self.TWO, "Third quote."]

    def test_prefix_noise_before_label(self):
        out = f"===候選===\n原文：{self.TWO[0]}\nI類型：claim\n理由：r\n"
        c = zmod.parse_highlight_candidates(out)[0]
        assert c["quote"] == self.TWO[0] and c["category"] == "claim"

    def test_end_marker_trailing_text_ignored(self):
        out = f"===候選===\n原文：{self.TWO[0]}\n類型：claim\n理由：r\n===END===\n以上共 1 段，供參考。\n"
        assert len(zmod.candidate_blocks(out)) == 1
        assert len(zmod.parse_highlight_candidates(out)) == 1

    def test_warns_missing_category(self, fake_pages, tmp_path):
        out = f"===候選===\n原文：{self.TWO[0]}\n"
        pdf = tmp_path / "p.pdf"
        pdf.write_bytes(b"%PDF")
        res = zmod.generate_highlight_guide(
            HighlightGuideRequest(pdf=pdf, output_path=tmp_path / "hl.md"), llm=FakeLLM(out)
        )
        assert any("缺少類型或理由" in w for w in res.warnings)


# ── 版面感知抽取（openspec change layout-aware-extraction）────────────────────

THIRD = ("Mental simulation supports the comprehension of sentences about physical events. "
         "Readers construct situation models that preserve spatial relations among objects. ") * 3
ABSTRACT = ("We report a series of experiments on how readers represent object orientation. "
            "Across four studies the match advantage was reliable but smaller than expected. ") * 2


def _flat(pdf):
    text, page_map = zmod.extract_pages(pdf)
    return " ".join(text.split()), text, page_map


def _columns(texts, xs, top=740, step=12, width=48, offsets=None, size=9):
    lines = []
    for c, (t, x) in enumerate(zip(texts, xs)):
        off = (offsets or [0] * len(xs))[c]
        for i, ln in enumerate(_wrap_words(t, width)):
            lines.append((x, top - off - i * step, ln, size))
    return lines


class TestLayoutAwareExtraction:
    def test_misaligned_baselines_still_two_columns(self, tmp_path):
        """左右欄各行高度錯開（舊規則因基線不對齊判成單欄，逐行交錯）。"""
        left = [(50, 740 - i * 12, t) for i, t in enumerate(_wrap_words(LEFT))]
        right = [(320, 734 - i * 13, t) for i, t in enumerate(_wrap_words(RIGHT))]
        pdf = tmp_path / "misaligned.pdf"
        _make_pdf(pdf, [left + right])
        flat, _, _ = _flat(pdf)
        assert "theories of knowledge were inherently perceptual. Philosophers assumed" in flat
        assert "can implement a fully functional conceptual system. Perceptual symbols" in flat
        assert flat.index("Prior to") < flat.index("A perceptual theory")

    def test_full_width_abstract_above_two_columns(self, tmp_path):
        lines = [(50, 760, "Orientation in Mental Simulation", 14, "F2")]
        abstract = _wrap_words(ABSTRACT, 100)
        lines += [(50, 730 - i * 12, t) for i, t in enumerate(abstract)]
        lines += _columns([LEFT, RIGHT], [50, 320], top=730 - len(abstract) * 12 - 30)
        pdf = tmp_path / "abstract.pdf"
        _make_pdf(pdf, [lines])
        flat, _, _ = _flat(pdf)
        assert " ".join(ABSTRACT.split()) in flat
        assert "theories of knowledge were inherently perceptual. Philosophers assumed" in flat
        assert "can implement a fully functional conceptual system. Perceptual symbols" in flat
        assert flat.index("We report") < flat.index("Prior to") < flat.index("A perceptual theory")

    def test_three_columns(self, tmp_path):
        lines = _columns([LEFT, RIGHT, THIRD], [40, 230, 420], width=30)
        pdf = tmp_path / "three.pdf"
        _make_pdf(pdf, [lines])
        flat, _, _ = _flat(pdf)
        for t in (LEFT, RIGHT, THIRD):
            assert " ".join(t.split()) in flat
        assert flat.index("Prior to") < flat.index("A perceptual theory") < flat.index("Mental simulation")

    def test_mid_page_full_width_figure_columns_flow_around(self, tmp_path):
        """頁中全寬圖說：兩欄正文繞過圖說，上下半欄的句子仍連續。"""
        left, right = _wrap_words(LEFT), _wrap_words(RIGHT)
        h = len(left) // 2
        lines = []
        for i, t in enumerate(left[:h]):
            lines.append((50, 740 - i * 12, t))
        for i, t in enumerate(right[:h]):
            lines.append((320, 740 - i * 12, t))
        cap = _wrap_words("Figure 1 shows the mean response times for each condition across all participants "
                          "in the experiment with standard errors.", 100)
        lines += [(50, 600 - i * 12, t) for i, t in enumerate(cap)]
        for i, t in enumerate(left[h:]):
            lines.append((50, 560 - i * 12, t))
        for i, t in enumerate(right[h:]):
            lines.append((320, 560 - i * 12, t))
        pdf = tmp_path / "float.pdf"
        _make_pdf(pdf, [lines])
        flat, _, _ = _flat(pdf)
        assert " ".join(LEFT.split()) in flat
        assert " ".join(RIGHT.split()) in flat
        assert "mean response times for each condition" in flat

    def test_single_column_with_indented_list_and_side_by_side_figure(self, tmp_path):
        body = _wrap_words(LEFT + RIGHT, 100)
        lines, y = [], 740
        for i, t in enumerate(body):
            lines.append((50, y, t, 9))
            y -= 12
            if i == 2:  # 縮排清單
                for k in range(3):
                    lines.append((80, y, f"- item {k} of the indented list keeps a hanging indent here", 9))
                    y -= 12
            if i == 4:  # 並排兩張圖的小字標籤
                for k in range(8):
                    lines.append((60, y, f"panel A label {k} reaction time ms", 6))
                    lines.append((330, y, f"panel B label {k} accuracy percent", 6))
                    y -= 8
        pdf = tmp_path / "single.pdf"
        _make_pdf(pdf, [lines])
        flat, _, _ = _flat(pdf)
        # 清單與圖內標籤各自完整；拿掉它們後，正文依原順序連續
        items = [f"- item {k} of the indented list keeps a hanging indent here" for k in range(3)]
        labels = [f"panel {p} label {k} {t}" for k in range(8)
                  for p, t in (("A", "reaction time ms"), ("B", "accuracy percent"))]
        rest = flat
        for frag in items + labels:
            assert frag in rest
            rest = rest.replace(frag, " ")
        assert " ".join(rest.split()) == " ".join(body)

    def test_platform_cover_page_excluded_page_numbers_kept(self, tmp_path):
        cover = [(50, 740 - i * 14, t) for i, t in enumerate([
            "This article was downloaded by: [National Taiwan Normal University]",
            "On: 12 May 2020, At: 03:12",
            "Publisher: Routledge",
            "To cite this article: A. Author (2019) A study of things, Journal of Stuff, 12:3, 1-20",
            "Submit your article to this journal",
            "View related articles",
            "Full Terms & Conditions of access and use can be found at the publisher site",
        ])]
        body = [(50, 740 - i * 12, t) for i, t in enumerate(_wrap_words(LEFT, 90))]
        pdf = tmp_path / "cover.pdf"
        _make_pdf(pdf, [cover, body])
        flat, text, page_map = _flat(pdf)
        assert "downloaded by" not in flat.lower()
        assert "Submit your article" not in flat
        assert zmod.page_of(text.index("Prior to"), page_map) == 2

    def test_manuscript_line_numbers_excluded(self, tmp_path):
        body = _wrap_words(LEFT + RIGHT, 90)
        lines = []
        for i, t in enumerate(body):
            lines.append((20, 740 - i * 14, str(i + 1)))
            lines.append((60, 740 - i * 14, t))
        pdf = tmp_path / "manuscript.pdf"
        _make_pdf(pdf, [lines])
        flat, _, _ = _flat(pdf)
        assert flat == " ".join((LEFT + RIGHT).split())

    def test_download_watermark_dropped_and_side_text_aside(self, tmp_path):
        body = [(60, 740 - i * 12, t) for i, t in enumerate(_wrap_words(LEFT, 90))]
        body.append((60, 30, "Downloaded from https://journals.sagepub.com at UNIV on May 1, 2020", 7))
        body.append((585, 300, "Psychological Science 31(4)", 7, "F1", 90))
        pdf = tmp_path / "watermark.pdf"
        _make_pdf(pdf, [body])
        flat, text, _ = _flat(pdf)
        assert "Downloaded from" not in flat
        assert flat.startswith(" ".join(LEFT.split()))

    def test_ambiguous_layout_warns_with_page(self, tmp_path):
        """欄間有不少跨越的詞：仍輸出文字，並在 warnings 列出頁碼。"""
        left, right = _wrap_words(LEFT * 2), _wrap_words(RIGHT * 2)
        lines = []
        for i in range(len(left)):
            lines.append((50, 740 - i * 12, left[i]))
            lines.append((320, 740 - i * 12, right[i]))
        # 幾個橫跨欄間的窄片段（如誤排的表格列）
        for k in range(3):
            lines.append((180, 740 - (len(left) + 2 + k) * 12,
                          "this row spans across the gutter between both columns"))
        p1 = [(50, 740 - i * 12, t) for i, t in enumerate(_wrap_words(LEFT, 90))]
        pdf = tmp_path / "ambiguous.pdf"
        _make_pdf(pdf, [p1, lines])
        res = zmod.extract_pdf(pdf)
        assert "Prior to" in res.text
        assert res.layouts[1].ambiguous and not res.layouts[0].ambiguous
        assert any("第 2 頁" in w for w in res.warnings)

    def test_guide_result_carries_layout_warning(self, tmp_path, monkeypatch):
        text = "\n\n".join(PAGES)
        monkeypatch.setattr(zmod, "extract_pdf", lambda p: zmod.ExtractedPDF(
            text, [0, len(PAGES[0]) + 2], ["第 2 頁版面無法可靠判定"], []))
        res = zmod.generate_highlight_guide(
            HighlightGuideRequest(pdf=tmp_path / "x.pdf", output_path=tmp_path / "hl.md"),
            llm=FakeLLM(LLM_OUT),
        ) if (tmp_path / "x.pdf").write_bytes(b"%PDF") or True else None
        assert "第 2 頁版面無法可靠判定" in res.warnings


class TestLayoutRegressionsFromLocalCheck:
    """PR #6 本機檢查回報：單欄頁的圖被當成分欄、論文首頁被誤判為封面。"""

    BODY1 = ["Filler sentence number {} keeps the page realistic and long enough for wrapping.".format(i)
             for i in range(8)] + ["The IPE consistently matches the fine-grained structure of human"]
    BODY2 = ["judgments about tower stability across all of the conditions we tested.",
             "We therefore treat simulation as a plausible account of physical reasoning."]
    CAPTION = ["Model predictions plotted against participant judgments for all",
               "towers. The IPE correlates strongly with participants' predictions."]

    def _pdf(self, tmp_path):
        size = 11
        p1 = [(60, 740 - i * 24, t, size) for i, t in enumerate(self.BODY1)]
        p2 = [(60, 740 - i * 24, t, size) for i, t in enumerate(self.BODY2)]
        y = 680
        for k in range(8):  # 並排小字圖（座標軸刻度）
            p2.append((70, y, "0 200 400 600px", 6))
            p2.append((250, y, f"c{k} a b d", 6))
            p2.append((420, y, "0 200 400 600px", 6))
            y -= 9
        p2.append((60, y - 10, "Figure 2", size, "F2"))
        p2 += [(60, y - 26 - i * 14, t, size) for i, t in enumerate(self.CAPTION)]
        p2 += [(60, y - 80 - i * 20, f"Closing sentence number {i} keeps the page realistic.", size)
               for i in range(12)]
        pdf = tmp_path / "figure_single.pdf"
        _make_pdf(pdf, [p1, p2])
        return pdf

    def test_small_figure_text_not_columns_and_cross_page_sentence_exact(self, tmp_path):
        pdf = self._pdf(tmp_path)
        res = zmod.extract_pdf(pdf)
        assert [lay.columns for lay in res.layouts] == [1, 1]
        flat = " ".join(res.text.split())
        main = flat.split("Closing sentence number 11 keeps the page realistic.")[0]
        assert "600px" not in main and "Model predictions plotted" not in main
        out = ("===候選===\n原文：The IPE consistently matches the fine-grained structure of human judgments "
               "about tower stability across all of the conditions we tested.\n類型：finding\n理由：x\n")
        g = zmod.generate_highlight_guide(
            HighlightGuideRequest(pdf=pdf, output_path=tmp_path / "hl.md"), llm=FakeLLM(out))
        assert g.candidates[0].verdict == "EXACT" and g.candidates[0].page == 1

    @pytest.mark.parametrize("first_page", [
        "Permissions: journals.permissions@oup.com Downloaded from https://academic.oup.com",
        "Terms and Conditions apply. Downloaded from journals.sagepub.com Permissions: sagepub.com",
    ])
    def test_weak_cover_phrases_alone_not_cover(self, first_page):
        assert not pdf_layout.is_cover_page(first_page, 300)
        assert pdf_layout.is_cover_page(first_page + " To cite this article: X", 300)

    def test_cover_warned_and_tf_terms_page_excluded(self, tmp_path):
        cover = [(50, 740, "To cite this article: A. Author (2019) A study, Journal of Stuff"),
                 (50, 720, "Submit your article to this journal"),
                 (50, 700, "View related articles")]
        terms = [(50, 740 - i * 14, t) for i, t in enumerate([
            "Full terms and conditions of use: http://www.tandfonline.com/page/terms",
            "This article may be used for research, teaching, and private study purposes.",
            "Any substantial or systematic reproduction, redistribution, reselling, loan",
            "The publisher does not give any warranty express or implied.",
        ])]
        body = [(50, 740 - i * 12, t) for i, t in enumerate(_wrap_words(LEFT, 90))]
        pdf = tmp_path / "tf.pdf"
        _make_pdf(pdf, [cover, terms, body, body])
        res = zmod.extract_pdf(pdf)
        assert "private study purposes" not in res.text
        assert zmod.page_of(res.text.index("Prior to"), res.page_map) == 3
        assert any("第 1、2 頁判定為出版平台封面" in w for w in res.warnings)


def _make_scan_pdf(path: Path, n_pages: int, *, invisible: bool, image: bool, lines=None):
    """模擬掃描檔：整頁圖片（1×1 灰階放大）＋文字（invisible=True 為 OCR 隱形文字層，3 Tr）。"""
    lines = lines if lines is not None else [(50, 740 - i * 12, t) for i, t in enumerate(_wrap_words(LEFT, 90))]
    objs = ["<< /Type /Catalog /Pages 2 0 R >>", None,
            "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
            "<< /Type /XObject /Subtype /Image /Width 1 /Height 1 /ColorSpace /DeviceGray "
            "/BitsPerComponent 8 /Length 1 >>\nstream\n\x80\nendstream"]
    kids = []
    for _ in range(n_pages):
        ops = "q 612 0 0 792 0 0 cm /Im1 Do Q " if image else ""
        ops += " ".join(f"BT /F1 9 Tf {'3 Tr ' if invisible else ''}{x} {y} Td ({t}) Tj ET" for x, y, t in lines)
        objs.append(f"<< /Length {len(ops)} >>\nstream\n{ops}\nendstream")
        content = len(objs)
        objs.append(f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents {content} 0 R "
                    "/Resources << /Font << /F1 3 0 R >> /XObject << /Im1 4 0 R >> >> >>")
        kids.append(f"{len(objs)} 0 R")
    objs[1] = f"<< /Type /Pages /Kids [{' '.join(kids)}] /Count {len(kids)} >>"
    out, offsets = b"%PDF-1.4\n", []
    for i, o in enumerate(objs, 1):
        offsets.append(len(out))
        out += f"{i} 0 obj\n{o}\nendobj\n".encode("latin-1")
    xref = len(out)
    out += f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n".encode()
    out += b"".join(f"{o:010d} 00000 n \n".encode() for o in offsets)
    out += f"trailer << /Size {len(objs) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF".encode()
    path.write_bytes(out)


class TestScannedPdfRejected:
    """維護者決定（2026-12-12）：只處理可直接複製文字的 PDF，掃描檔停止處理並報錯。"""

    def test_ocr_invisible_text_layer_rejected(self, tmp_path):
        pdf = tmp_path / "ocr.pdf"
        _make_scan_pdf(pdf, 5, invisible=True, image=True)
        assert pdf_layout.is_scanned_pdf(pdf)
        with pytest.raises(ExtractionError, match="掃描檔"):
            zmod.extract_pdf(pdf)

    def test_full_page_image_with_only_watermark_rejected(self, tmp_path):
        pdf = tmp_path / "image_only.pdf"
        _make_scan_pdf(pdf, 4, invisible=False, image=True,
                       lines=[(50, 20, "This content downloaded from 140.112.1.1 on Tue, 12 May 2020")])
        assert pdf_layout.is_scanned_pdf(pdf)

    def test_native_pdf_with_background_image_kept(self, tmp_path):
        pdf = tmp_path / "poster.pdf"
        _make_scan_pdf(pdf, 4, invisible=False, image=True)
        assert not pdf_layout.is_scanned_pdf(pdf)
        assert "Prior to" in zmod.extract_pdf(pdf).text

    def test_native_pdf_kept(self, tmp_path):
        pdf = tmp_path / "native.pdf"
        _make_scan_pdf(pdf, 3, invisible=False, image=False)
        assert not pdf_layout.is_scanned_pdf(pdf)

    def test_sample_pages(self):
        assert pdf_layout.scan_sample_pages(1) == [0]
        assert pdf_layout.scan_sample_pages(10) == [1, 5, 8]


def test_small_full_width_caption_below_two_columns_not_split(tmp_path):
    """小字的全寬圖說不參與欄間判定，但仍要判為全寬列，不被欄間切開。"""
    lines = _columns([LEFT, RIGHT], [50, 320])
    cap = ("Figure 1. Bilingual participants verified pictures faster when the orientation matched "
           "the sentence, and the advantage was reliable across all conditions tested here.")
    lines += [(50, 520 - i * 9, t, 7) for i, t in enumerate(_wrap_words(cap, 120))]
    pdf = tmp_path / "small_caption.pdf"
    _make_pdf(pdf, [lines])
    flat, _, _ = _flat(pdf)
    assert " ".join(cap.split()) in flat
    assert " ".join(LEFT.split()) in flat and " ".join(RIGHT.split()) in flat


@pytest.mark.parametrize("mark", ["Accepted Article", "Downloaded from https://example.org on May 1"])
def test_large_rotated_watermark_overlapping_line_starts_keeps_body(tmp_path, mark):
    """旋轉大字浮水印的範圍與正文行首重疊：只移走旋轉的字，正文首字母不能被吃掉。"""
    body = _wrap_words(LEFT + RIGHT, 90)
    lines = [(60, 740 - i * 12, t) for i, t in enumerate(body)]
    lines.append((75, 250, mark, 40, "F1", 90))
    pdf = tmp_path / "rotated_mark.pdf"
    _make_pdf(pdf, [lines])
    res = zmod.extract_pdf(pdf)
    main = res.text.split("\n\n")[0]
    assert " ".join(main.split()) == " ".join(body)


class TestDraftWarnings:
    """維護者決定（2026-12-12）：帶浮水印的未定稿只警告、不阻擋，建議改用正式出版的 PDF。"""

    @pytest.mark.parametrize("sigs, kind", [
        (["x", "acceptedarticlexx", "yyacceptedarticle"], "Accepted Article"),
        (["x", "elcitradetpecca", "elcitradetpecca"], "Accepted Article"),  # 旋轉文字逐字反序
        (["articleinpress", "uncorrectedproof"], "Article in Press／校樣"),
        (["biorxivpreprintdoi", "notcertifiedbypeerreview"], "bioRxiv／medRxiv preprint"),
        (["authormanuscript", "body"], "Author Manuscript"),
        (["arxiv:2401.01234v2[cs.cl]12jan2024", "body"], "arXiv preprint"),
        (["thisisanacceptedmanuscriptof", "body"], "Accepted Manuscript"),
    ])
    def test_detect(self, sigs, kind):
        assert pdf_layout.detect_draft(sigs)[0] == kind

    @pytest.mark.parametrize("sigs", [
        ["acceptedarticleonce", "body"],  # 只出現一頁
        ["appliestoanyauthoracceptedmanuscript(aam)versionarisingfromthissubmission", "body"],
        ["arxiv:2401.01234v2", "body", "body"][1:],  # 非首頁
    ])
    def test_not_draft(self, sigs):
        assert pdf_layout.detect_draft(sigs) is None

    def test_extract_warns_but_keeps_text(self, tmp_path):
        pages = []
        for text in (LEFT, RIGHT):
            page = [(60, 700 - i * 12, t) for i, t in enumerate(_wrap_words(text, 90))]
            page.append((40, 300, "Accepted Article", 30, "F1", 90))
            pages.append(page)
        pdf = tmp_path / "aa.pdf"
        _make_pdf(pdf, pages)
        res = zmod.extract_pdf(pdf)
        assert res.draft == "Accepted Article"
        assert any("請改用正式出版的 PDF" in w for w in res.warnings)
        assert " ".join(LEFT.split()) in " ".join(res.text.split())

    def test_tf_short_terms_page_after_cover(self, tmp_path):
        cover = [(50, 740, "To cite this article: A. Author (2019) A study, Journal of Stuff"),
                 (50, 720, "Submit your article to this journal")]
        terms = [(50, 740, "expressly forbidden. Terms & Conditions of access and use can be found at"),
                 (50, 728, "http://www.tandfonline.com/page/terms-and-conditions")]
        body = [(50, 740 - i * 12, t) for i, t in enumerate(_wrap_words(LEFT, 90))]
        pdf = tmp_path / "tf_short.pdf"
        _make_pdf(pdf, [cover, terms, body])
        res = zmod.extract_pdf(pdf)
        assert "expressly forbidden" not in res.text
        assert [lay.cover for lay in res.layouts] == [True, True, False]
