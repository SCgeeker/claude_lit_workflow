# -*- coding: utf-8 -*-
"""scripts/eval_layout.py 的指標與抽樣（不需期刊 PDF）。"""

import importlib.util
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
_spec = importlib.util.spec_from_file_location("eval_layout", ROOT / "scripts" / "eval_layout.py")
E = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(E)


def test_normalize_ignores_case_space_punct_and_soft_hyphen():
    assert E.normalize("Mental  simu­lation, e.g.\nTHE") == "mentalsimulationegthe"


def test_reference_sentences_filters_short_and_non_latin():
    page = ("Short one. This sentence has more than eight words so it is kept here. "
            "這是一個中文句子不應該被選進參照句因為不是英文為主的句子。 "
            "Another reasonably long sentence about mental simulation is also kept.")
    out = E.reference_sentences([page])
    assert out == [
        "This sentence has more than eight words so it is kept here.",
        "Another reasonably long sentence about mental simulation is also kept.",
    ]


def test_reference_sentences_joins_pdfium_hyphen_marker():
    out = E.reference_sentences(["Readers construct situation models that pre￾\r\nserve spatial relations."])
    assert out == ["Readers construct situation models that preserve spatial relations."]


def test_score_continuity_and_retention():
    sents = ["Readers construct situation models that preserve spatial relations.",
             "Perceptual symbols are schematic records of neural states."]
    extracted = "Readers construct situation\nmodels that preserve spatial relations. Something else."
    s = E.score(sents, extracted)
    assert s["n"] == 2 and s["continuity"] == 0.5 and s["retention"] == 0.5


def test_guess_article_type_and_source():
    assert E.guess_article_type("PSYCHOLOGICAL SCIENCE\nShort Report\nTitle") == "brief report"
    assert E.guess_article_type("Research Article\nTitle") == "research article"
    assert E.guess_article_type("Title only") == ""
    assert E.guess_source({"url": "https://arxiv.org/abs/2401.00001"}) == "arXiv"
    assert E.guess_source({"itemType": "preprint", "url": "https://osf.io/abc"}) == "preprint-other"


def _row(i, journal, atype="", year="2015", item_type="journalArticle", source=""):
    return {"path": f"/x/{i}.pdf", "key": str(i), "journal": journal, "item_type": item_type,
            "article_type": atype, "year": year, "source": source}


def test_stratified_sample_one_per_cell():
    rows = [_row(i, "Cognition", "research article" if i % 2 else "", "2015" if i < 6 else "2005")
            for i in range(12)]
    rows += [_row(100 + i, f"Small {i}") for i in range(3)]
    rows += [_row(200, "", item_type="preprint", source="arXiv"), _row(300, "", item_type="bookSection")]
    picked = E.stratified_sample(rows, n_other=2, n_preprint=1, n_misc=1, seed=1)
    cognition = [r for r in picked if r["journal"] == "Cognition"]
    cells = {(r["article_type"], r["year"][:3]) for r in cognition}
    assert len(cognition) == len(cells) == 4
    assert sum(r["journal"].startswith("Small") for r in picked) == 2
    assert any(r["source"] == "arXiv" for r in picked)
    assert any(r["item_type"] == "bookSection" for r in picked)
    assert E.stratified_sample(rows, n_other=2, n_preprint=1, n_misc=1, seed=1) == picked


def test_summarize_regressions_and_acceptance():
    before = {"results": [
        {"path": "a", "continuity": 0.9, "retention": 1.0, "n": 10, "layout": "single"},
        {"path": "b", "continuity": 0.5, "retention": 0.6, "n": 10, "layout": "unknown"},
    ]}
    after = [
        {"path": "a", "continuity": 0.7, "retention": 0.9, "n": 10, "layout": "single", "journal": "J"},
        {"path": "b", "continuity": 1.0, "retention": 1.0, "n": 10, "layout": "multi", "journal": "J"},
    ]
    s = E.summarize(after, before)
    assert [r["path"] for r in s["baseline"]["regressions_over_0.1"]] == ["a"]
    assert s["baseline"]["single_column_after"]["pdfs"] == 1
    assert s["acceptance"]["single_continuity>=0.90"] is False
    assert s["all"]["continuity"] == pytest.approx(0.85)


def test_evaluate_synthetic_pdf(tmp_path):
    pytest.importorskip("pypdfium2")
    from tests.unit.test_zotero import LEFT, RIGHT, _make_pdf, _wrap_words

    left = [(50, 740 - i * 12, t) for i, t in enumerate(_wrap_words(LEFT))]
    right = [(320, 734 - i * 13, t) for i, t in enumerate(_wrap_words(RIGHT))]
    pdf = tmp_path / "two.pdf"
    _make_pdf(pdf, [left + right])
    res = E.evaluate_pdf(pdf, 6)
    assert res["n"] > 0 and res["continuity"] == 1.0 and res["layout"] == "multi"


def test_normalize_ignores_line_numbers():
    assert E.normalize("Readers 12 construct 13 situation") == E.normalize("Readers construct situation")


def test_pages_subset_keeps_main_and_aside_of_first_pages():
    text = "p1\n\np2\n\np3\n\nhead1\n\nhead3"
    page_map = [(0, 1), (4, 2), (8, 3), (12, 1), (19, 3)]
    assert E.pages_subset(text, page_map, 2) == "p1\n\np2\n\nhead1\n\n"


def test_scanned_pdf_skipped(tmp_path):
    from tests.unit.test_zotero import _make_scan_pdf

    pdf = tmp_path / "scan.pdf"
    _make_scan_pdf(pdf, 4, invisible=True, image=True)
    res = E.evaluate_pdf(pdf, 6)
    assert res == {"n": 0, "skipped": "scanned"}
    assert E.summarize([dict(res, path="x")])["skipped_scanned"] == 1
