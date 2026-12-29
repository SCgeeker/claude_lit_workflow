# -*- coding: utf-8 -*-
"""卡片隨 Zotero 自動更新（spec: zotero-integration — 卡片隨 Zotero 自動更新、自動更新的升級基準；
openspec change sync-cards-pdf-sections）"""

import json
import re
import shutil
from pathlib import Path

import pytest
import yaml

import claude_lit.api.zotero as zmod
from claude_lit.api import card_numbers
from claude_lit.api.models import ZoteroCardsRequest

from .test_zotero import ANNS, _no_zotero_env, client, session  # noqa: F401  (fixtures)

KEY = "barsalou1999perceptual"
A1 = next(a for a in ANNS if a["key"] == "ANN00001")   # 黃，有註解 → 001
A2 = next(a for a in ANNS if a["key"] == "ANN00002")   # 紅，無註解 → 002


def _fm(path: Path) -> dict:
    return yaml.safe_load(path.read_text(encoding="utf-8").split("---")[1])


@pytest.fixture
def run(client, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)

    def _run(**kw):
        return zmod.generate_zotero_cards(
            ZoteroCardsRequest(zotero_item="ABCD1234", profile="staging", **kw), client=client)
    return _run


@pytest.fixture
def folder(tmp_path):
    return tmp_path / "output" / "zotero_cards" / KEY


def _card(folder, n):
    return folder / "cards" / f"{KEY}-{n:03d}.md"


def _strip_sync_state():
    """把紀錄改回升級前的樣子（沒有 synced、card_hash）。"""
    path = card_numbers.registry_path("ABCD1234")
    reg = json.loads(path.read_text(encoding="utf-8"))
    for rec in reg["cards"].values():
        rec.pop("synced", None)
        rec.pop("card_hash", None)
    path.write_text(json.dumps(reg, ensure_ascii=False), encoding="utf-8")


class TestCardHash:
    def test_ignores_eol_trailing_space_and_created(self):
        a = "---\ntitle: t\ncreated: 2026-12-01\n---\n\n> q\n"
        b = "---\r\ntitle: t  \r\ncreated: 2020-01-01\r\n---\r\n\r\n> q\r\n"
        assert card_numbers.card_hash(a) == card_numbers.card_hash(b)
        assert card_numbers.card_hash(a) != card_numbers.card_hash(a + "人補的說明\n")

    def test_created_in_body_counts(self):
        a = "---\ntitle: t\n---\ncreated: x\n"
        assert card_numbers.card_hash(a) != card_numbers.card_hash("---\ntitle: t\n---\ncreated: y\n")


class TestAutoUpdate:
    def test_unchanged_zotero_keeps_cards(self, run, folder):
        run()
        before = _card(folder, 1).read_bytes()
        res = run()
        assert res.skipped == 2 and res.updated_cards == [] and res.recopy == [] and res.conflicts == []
        assert _card(folder, 1).read_bytes() == before

    def test_comment_fix_updates_same_number(self, run, folder, monkeypatch):
        run()
        card = _card(folder, 1)
        # 卡片原本的建立日期改成較早的日子（只改 created 不算人改過卡片）
        text = card.read_text(encoding="utf-8")
        card.write_text(re.sub(r"^created:.*$", "created: '2020-01-01'", text, count=1, flags=re.M),
                        encoding="utf-8")
        monkeypatch.setitem(A1, "annotationComment", "知覺符號可實作完整概念系統\n第二行說明")
        res = run()
        assert res.updated_cards == [f"{KEY}-001"] and res.new_cards == [] and res.conflicts == []
        assert res.updated == 1 and res.created == 0
        fm = _fm(card)
        assert fm["title"] == "知覺符號可實作完整概念系統" and str(fm["created"]) == "2020-01-01"
        assert "第二行說明" in card.read_text(encoding="utf-8")
        main = (folder / f"{KEY}.md").read_text(encoding="utf-8")
        assert "[知覺符號可實作完整概念系統](cards/" in main
        # 再跑一次：已同步，不再更新
        assert run().updated_cards == []

    @pytest.mark.parametrize("field,value,check", [
        ("annotationText", "A perceptual theory can implement concepts.",
         lambda fm, body: fm["description"] == "A perceptual theory can implement concepts."),
        ("annotationColor", "#ff6666", lambda fm, body: fm["type"] == "finding" and fm["color"] == "red"),
        ("annotationPageLabel", "578", lambda fm, body: str(fm["page"]) == "578" and "p. 578" in body),
    ])
    def test_text_color_page_trigger_update(self, run, folder, monkeypatch, field, value, check):
        run()
        monkeypatch.setitem(A1, field, value)
        res = run()
        assert res.updated_cards == [f"{KEY}-001"]
        assert check(_fm(_card(folder, 1)), _card(folder, 1).read_text(encoding="utf-8"))

    def test_human_edited_card_is_conflict(self, run, folder, monkeypatch):
        run()
        card = _card(folder, 1)
        card.write_text(card.read_text(encoding="utf-8") + "\n人補寫的說明。\n", encoding="utf-8")
        edited = card.read_bytes()
        monkeypatch.setitem(A1, "annotationComment", "改過的主張")
        res = run()
        assert res.conflicts == [f"{KEY}-001"] and res.updated_cards == []
        assert card.read_bytes() == edited
        assert any("衝突" in w for w in res.warnings)
        assert run().conflicts == [f"{KEY}-001"]            # synced 未更新：再跑仍回報
        # 解法之一：force 覆寫，之後不再衝突
        run(force=True)
        assert _fm(card)["title"] == "改過的主張"
        assert run().conflicts == []

    def test_moved_out_card_reoutput_for_recopy(self, run, folder, tmp_path, monkeypatch):
        run()
        folder.rename(tmp_path / "copied-to-vault")
        monkeypatch.setitem(A2, "annotationComment", "紅色畫線補上註解")
        res = run()
        assert res.recopy == [f"{KEY}-002"] and res.delivered == 1
        assert res.created == 0 and res.new_cards == []
        assert sorted(p.name for p in (folder / "cards").glob("*.md")) == [f"{KEY}-002.md"]
        assert _fm(_card(folder, 2))["title"] == "紅色畫線補上註解"
        assert run().recopy == []                           # 重新輸出後已同步

    def test_conflict_resolved_by_moving_card_out(self, run, folder, tmp_path, monkeypatch):
        run()
        card = _card(folder, 1)
        card.write_text(card.read_text(encoding="utf-8") + "人改的\n", encoding="utf-8")
        monkeypatch.setitem(A1, "annotationComment", "改過的主張")
        assert run().conflicts == [f"{KEY}-001"]
        shutil.move(str(card), str(tmp_path / "moved.md"))
        res = run()
        assert res.recopy == [f"{KEY}-001"] and _fm(card)["title"] == "改過的主張"


class TestUpgradeBaseline:
    def test_first_run_after_upgrade_writes_nothing(self, run, folder, tmp_path, monkeypatch):
        run()
        _strip_sync_state()
        monkeypatch.setitem(A1, "annotationComment", "升級前就改過的註解")
        before = {p: p.read_bytes() for p in (folder / "cards").glob("*.md")}
        res = run()
        assert res.updated_cards == [] and res.recopy == [] and res.conflicts == []
        assert {p: p.read_bytes() for p in (folder / "cards").glob("*.md")} == before
        reg = json.loads(card_numbers.registry_path("ABCD1234").read_text(encoding="utf-8"))
        assert reg["cards"]["ANN00001"]["synced"]["comment"] == "升級前就改過的註解"

    def test_baseline_delivered_cards_not_reoutput(self, run, folder, tmp_path, monkeypatch):
        run()
        folder.rename(tmp_path / "copied-to-vault")
        _strip_sync_state()
        monkeypatch.setitem(A2, "annotationComment", "升級前改的")
        res = run()
        assert res.delivered == 2 and res.recopy == []
        monkeypatch.setitem(A2, "annotationComment", "升級後再改")
        assert run().recopy == [f"{KEY}-002"]

    def test_card_edited_before_upgrade_becomes_conflict(self, run, folder, monkeypatch):
        run()
        card = _card(folder, 1)
        card.write_text(card.read_text(encoding="utf-8") + "升級前人補的\n", encoding="utf-8")
        _strip_sync_state()
        assert run().conflicts == []                        # 升級當次只建基準
        monkeypatch.setitem(A1, "annotationComment", "升級後改的註解")
        res = run()
        assert res.conflicts == [f"{KEY}-001"] and "升級前人補的" in card.read_text(encoding="utf-8")

    def test_unedited_card_updates_after_baseline(self, run, folder, monkeypatch):
        run()
        _strip_sync_state()
        run()
        monkeypatch.setitem(A1, "annotationComment", "升級後改的註解")
        assert run().updated_cards == [f"{KEY}-001"]
