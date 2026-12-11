# -*- coding: utf-8 -*-
"""Zotero 整合測試（spec: zotero-integration）

以假 session 模擬 Zotero Local API，不需真的 Zotero。
"""

import json
from pathlib import Path

import pytest

import claude_lit.api.zotero as zmod
from claude_lit.api.errors import LLMGenerationError, ZoteroError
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


def make_routes(**overrides):
    api = f"{BASE}/api/users/0"
    routes = {
        ("GET", f"{BASE}/api/"): FakeResp(200, {}, headers={"Zotero-Server-ID": "SRV1"}),
        ("GET", f"{api}/items/ABCD1234"): FakeResp(200, _wrap(ITEM)),
        ("GET", f"{api}/items/PDF00001"): FakeResp(200, _wrap(ATT)),
        ("GET", f"{api}/items/ABCD1234/children"): FakeResp(200, [_wrap(ATT)]),
        ("GET", f"{api}/items/PDF00001/children"): FakeResp(200, [_wrap(a) for a in ANNS]),
        ("GET", f"{api}/items"): FakeResp(200, [_wrap(ITEM)]),
        ("POST", f"{api}/items"): FakeResp(200, {"success": {"0": "NOTE0001"}}),
    }
    routes.update(overrides)
    return routes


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
        method, url, kw = session.calls[-1]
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
    monkeypatch.setattr(zmod, "extract_pages", lambda p: (text, starts))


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
        note = session.calls[-1][2]["json"][0]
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
        note = session.calls[-1][2]["json"][0]
        assert note["tags"] == [{"tag": zmod.SUMMARY_TAG}]
        assert "<li>一</li>" in note["note"]
