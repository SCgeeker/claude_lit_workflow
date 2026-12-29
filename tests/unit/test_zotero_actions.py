# -*- coding: utf-8 -*-
"""zotero-lit actions：Actions & Tags 匯入檔產生"""

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

from claude_lit.api import zotero_actions as za
from claude_lit.cli import zotero_lit

REPO_ROOT = Path(__file__).resolve().parents[2]
HARNESS = REPO_ROOT / "scripts" / "zotero-actions" / "harness.mjs"
NODE = shutil.which("node")
needs_node = pytest.mark.skipif(NODE is None, reason="需要 node")

ODD_REPO = "D:\\我的 資料\\研究 tools\\claude_lit_workflow"
ODD_UV = "C:\\Users\\王 小明\\.local\\bin\\uv.exe"
KEYS = ["claude-lit-slides-note", "claude-lit-highlights-note", "claude-lit-cards", "claude-lit-cards-reader",
        "claude-lit-notes-slides"]


def _config(script: str) -> dict:
    m = re.search(r"const CONFIG = (\{.*?\n\});", script, re.S)
    assert m, "找不到 CONFIG"
    return json.loads(m.group(1))


def _load(text: str) -> dict:
    return yaml.safe_load(text)


def test_yaml_structure():
    data = _load(za.render_yaml(za.build_actions("/srv/claude_lit_workflow")))
    assert data["type"] == "ActionsTagsBackup"
    assert list(data["actions"]) == KEYS
    for key, a in data["actions"].items():
        assert a["event"] == 0 and a["operation"] == 4 and a["enabled"] is True
        assert a["menu"].startswith("claude-lit："), key   # 空白 menu 不會出現在選單
        assert a["shortcut"] == ""                          # 不設快捷鍵
        assert sorted(a["showInMenu"]) == sorted(za.MENUS)
        assert sum(a["showInMenu"].values()) == 1
    assert data["actions"]["claude-lit-cards-reader"]["showInMenu"]["reader"] is True
    assert data["actions"]["claude-lit-cards"]["showInMenu"]["item"] is True


def test_config_per_action():
    data = _load(za.render_yaml(za.build_actions("/srv/x", profile="act")))
    cfg = {k: _config(a["data"]) for k, a in data["actions"].items()}
    assert cfg["claude-lit-slides-note"]["action"] == "slides" and cfg["claude-lit-slides-note"]["mode"] == "each"
    assert cfg["claude-lit-highlights-note"]["action"] == "highlights"
    assert cfg["claude-lit-cards"]["mode"] == "batch" and cfg["claude-lit-cards"]["profile"] == "act"
    default = {k: _config(a["data"]) for k, a in _load(za.render_yaml(za.build_actions("/srv/x")))["actions"].items()}
    assert default["claude-lit-cards"]["profile"] == "staging"      # 第二輪實測 C：預設輸出到專案 output/
    assert cfg["claude-lit-cards-reader"]["mode"] == "reader"
    assert all(c["uv"] is None for c in cfg.values())     # 未指定 --uv：執行時自動偵測
    assert cfg["claude-lit-slides-note"]["profile"] is None
    assert cfg["claude-lit-notes-slides"]["action"] == "notes-summary"
    assert data["actions"]["claude-lit-notes-slides"]["menu"] == "claude-lit：筆記轉摘要"
    assert cfg["claude-lit-notes-slides"]["mode"] == "notes"
    assert cfg["claude-lit-notes-slides"]["profile"] is None


def test_regenerate_same_keys(tmp_path):
    a = za.write_actions_file(out=tmp_path / "a.yml", repo=REPO_ROOT)
    b = za.write_actions_file(out=tmp_path / "b.yml", repo=REPO_ROOT)
    assert a["actions"] == b["actions"] == KEYS
    assert (tmp_path / "a.yml").read_text(encoding="utf-8") == (tmp_path / "b.yml").read_text(encoding="utf-8")


def test_odd_paths_round_trip():
    data = _load(za.render_yaml(za.build_actions(ODD_REPO, uv=ODD_UV)))
    for a in data["actions"].values():
        cfg = _config(a["data"])
        assert cfg["repo"] == ODD_REPO
        assert cfg["uv"] == ODD_UV


def test_windows_slash_paths_become_backslashes():
    cfg = _config(za.render_script(za.ACTIONS[0], "D:/a b/repo", "C:/Users/x/.local/bin/uv.exe", "act", False))
    assert cfg["repo"] == "D:\\a b\\repo"
    assert cfg["uv"] == "C:\\Users\\x\\.local\\bin\\uv.exe"


def test_no_placeholder_paths(tmp_path):
    out = tmp_path / "x.yml"
    za.write_actions_file(out=out, repo=REPO_ROOT)
    text = out.read_text(encoding="utf-8")
    for bad in ("YOU", "path/to", za.PLACEHOLDER):
        assert bad not in text


def test_template_has_no_personal_paths():
    tmpl = za.script_template()
    assert tmpl.count(za.PLACEHOLDER) == 1
    assert not re.search(r"[A-Za-z]:[\\/](Users|core|path)|/home/|/Users/", tmpl)
    default = re.search(r"\*/ (\{.*?\n\});", tmpl, re.S).group(1)
    assert 'repo: ""' in default and "uv: null" in default   # 待填參數


def test_old_js_removed():
    assert not list((REPO_ROOT / "scripts" / "zotero-actions").glob("*.js"))


def test_default_output_ignored():
    assert za.DEFAULT_OUT.parts[0] == "output"
    assert "output/" in (REPO_ROOT / ".gitignore").read_text(encoding="utf-8").splitlines()


def test_cli_actions(tmp_path, capsys, monkeypatch):
    monkeypatch.chdir(REPO_ROOT)
    out = tmp_path / "sub" / "actions.yml"
    assert zotero_lit.main(["actions", "--out", str(out), "--uv", ODD_UV]) == 0
    text = capsys.readouterr().out
    assert str(out) in text and "Import" in text and "先刪除" in text
    data = _load(out.read_text(encoding="utf-8"))
    assert _config(data["actions"]["claude-lit-cards"]["data"])["uv"] == ODD_UV


@needs_node
@pytest.mark.parametrize("key", KEYS)
def test_scripts_syntax(tmp_path, key):
    data = _load(za.render_yaml(za.build_actions(ODD_REPO, uv=ODD_UV)))
    f = tmp_path / f"{key}.js"
    f.write_text("(async () => {\n" + data["actions"][key]["data"] + "\n})();\n", encoding="utf-8")
    subprocess.run([NODE, "--check", str(f)], check=True, capture_output=True)


def _harness(tmp_path, *args):
    f = tmp_path / "actions.json"
    f.write_text(json.dumps(za.build_actions(str(REPO_ROOT)), ensure_ascii=False), encoding="utf-8")
    r = subprocess.run([NODE, str(HARNESS), "--file", str(f), *args],
                       capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert r.returncode == 0, r.stderr
    return r.stdout


@needs_node
def test_harness_fake_ok(tmp_path):
    out = _harness(tmp_path, "claude-lit-cards", "--fake-ok")
    assert "新增 3" in out and "已交付 11" in out and "⚠ 1 個圖片標注" in out
    flat = out.replace("\n", "").replace(" ", "")
    assert "位置：/repo/output/zotero_cards/Guest-2025a" in flat
    assert "新卡編號：012–014、020" in flat
    assert "只把新卡、更新的卡與需重新複製的卡複製到vault" in flat and "只更新卡片清單區" in flat
    # sync-cards-pdf-sections：隨 Zotero 更新、需重新複製、衝突
    assert "更新1、需重新複製2、衝突1" in flat
    assert "隨Zotero更新：003" in flat and "需重新複製：005–006" in flat and "衝突未覆寫：009" in flat


def test_open_obsidian_ignored_for_staging(tmp_path):
    info = za.write_actions_file(out=tmp_path / "a.yml", repo=REPO_ROOT, open_obsidian=True)
    assert any("--open-obsidian" in w for w in info["warnings"])
    cfg = _config(_load((tmp_path / "a.yml").read_text(encoding="utf-8"))["actions"]["claude-lit-cards"]["data"])
    assert cfg["openObsidian"] is False and cfg["profile"] == "staging"
    info = za.write_actions_file(out=tmp_path / "b.yml", repo=REPO_ROOT, profile="act", open_obsidian=True)
    assert not info["warnings"]


@needs_node
def test_harness_reader_sends_open_pdf(tmp_path):
    """閱讀器中執行：傳開啟中的 PDF 附件 key，不是書目（分章節的書）"""
    out = _harness(tmp_path, "claude-lit-cards-reader", "--fake-ok")
    call = next(l for l in out.splitlines() if l.startswith("$ "))
    assert '"PDF00001"' in call and '"ABCD1234"' not in call


@needs_node
def test_harness_chapters_each_run(tmp_path):
    """同時選同一本書的兩個章節 PDF：摘要逐章各跑一次，以附件去重"""
    out = _harness(tmp_path, "claude-lit-slides-note", "--fake-ok", "--select-chapters")
    calls = [l for l in out.splitlines() if l.startswith("$ ")]
    assert len(calls) == 2
    assert '"--zotero" "PDF00001"' in calls[0] and '"--zotero" "PDF00002"' in calls[1]
    out = _harness(tmp_path, "claude-lit-cards", "--fake-ok", "--select-chapters")
    calls = [l for l in out.splitlines() if l.startswith("$ ")]
    assert len(calls) == 1 and '"cards" "PDF00001" "PDF00002"' in calls[0]


@needs_node
def test_harness_stale_venv_hint(tmp_path):
    """舊 .venv（套件化前的進入點）：提示 uv sync"""
    out = _harness(tmp_path, "claude-lit-slides-note", "--fake-stale-venv")
    flat = out.replace("\n", "").replace(" ", "")
    assert "沒有收到結果" in flat and "結束碼：1" in flat and "執行uvsync" in flat


@needs_node
def test_harness_error_first_line(tmp_path):
    out = _harness(tmp_path, "claude-lit-cards", "--fake-error")
    lines = [l for l in out.splitlines() if l.startswith("  ")]
    assert lines[0].strip().startswith("✗") and "主筆記已存在" in lines[0]
    assert "Beller-2025.md" not in lines[0]
    assert any("位置：" in l for l in lines[1:])


@needs_node
def test_harness_uv_not_found(tmp_path):
    out = _harness(tmp_path, "claude-lit-cards-reader", "--fake-ok", "--home", str(tmp_path), "--no-path")
    assert "找不到 uv" in out and "--uv" in out
    assert "$ " not in out          # 沒有嘗試執行


@needs_node
def test_harness_uv_in_home(tmp_path):
    exe = tmp_path / ".local" / "bin" / ("uv.exe" if __import__("os").name == "nt" else "uv")
    exe.parent.mkdir(parents=True)
    exe.write_text("")
    out = _harness(tmp_path, "claude-lit-highlights-note", "--fake-ok", "--home", str(tmp_path), "--no-path")
    assert f'$ "{json.dumps(str(exe))[1:-1]}"' in out


@needs_node
def test_harness_notes_to_summary(tmp_path):
    """PR #9 第二輪實測 B：右鍵動作改走筆記轉摘要"""
    out = _harness(tmp_path, "claude-lit-notes-slides", "--fake-ok")
    assert '"zotero-lit" "notes-summary" "NOTE0001" "NOTE0002" "--note" "--json"' in out
    assert "我的閱讀筆記 等 2 則筆記" in out and "摘要 3 個重點" in out and "捨棄 1 個" in out
    assert "略去轉述1" in out.replace("\n", "").replace(" ", "") and "未核對" not in out
    assert "已存成筆記" in out and "位置：/repo/output/notes_summary/" in out


@needs_node
def test_harness_notes_requires_notes(tmp_path):
    out = _harness(tmp_path, "claude-lit-notes-slides", "--fake-ok", "--select-items")
    assert "請選取 Zotero 筆記" in out
    assert "$ " not in out          # 沒有執行 CLI


@needs_node
def test_harness_notes_with_annotation_skipped(tmp_path):
    """PR #9 Zotero 實測 A2：選取含 PDF 畫線時說明略過，不靜默"""
    out = _harness(tmp_path, "claude-lit-notes-slides", "--fake-ok", "--select-annotations")
    assert "略過 1 個不是筆記的項目" in out and "從注釋新增筆記" in out
    assert '"notes-summary" "NOTE0001" "NOTE0002"' in out


@needs_node
def test_harness_only_annotations(tmp_path):
    out = _harness(tmp_path, "claude-lit-notes-slides", "--fake-ok", "--select-annotations", "--select-items")
    assert "選取的是 PDF 畫線" in out and "$ " not in out
