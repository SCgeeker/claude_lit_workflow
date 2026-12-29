# -*- coding: utf-8 -*-
"""卡片編號紀錄：Zotero 標注 key → 卡片編號，存在不隨卡片資料夾搬走的位置。

卡片先輸出到專案 `output/`，再由人複製到 vault；複製後輸出資料夾可能被清空或搬走。
編號若只靠掃描輸出資料夾，重跑就會從 001 重新編號、與 vault 裡的卡片衝突。所以：

- 每篇書目一個紀錄檔：`~/.claude_lit/card_numbers/{item_key}.json`（CLAUDE_LIT_STATE_DIR 可改位置）
- 紀錄含編號、標題、引文、頁碼、所屬 PDF 附件 key（attachment），主筆記的卡片清單由紀錄產生（不需卡片檔在場）
- 另記上次寫卡時的 Zotero 狀態（synced）與卡片內容指紋（card_hash），供卡片隨 Zotero 自動更新
- 編號只增不減：卡片或標注刪除後，編號不重用
- `import_numbers` 從既有資料夾（如 vault 中的論文資料夾）讀取 `zotero_annotation` 與編號，唯讀
"""

import hashlib
import json
import logging
import os
import re
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import yaml

from .errors import ZoteroError

logger = logging.getLogger("claude_lit_workflow.api.card_numbers")

_NUM = re.compile(r"^(?P<prefix>.+)-(?P<num>\d{3,})\.md$")
_FM = re.compile(r"\A---\r?\n(.*?)\r?\n---\r?\n", re.DOTALL)


def state_dir() -> Path:
    base = os.getenv("CLAUDE_LIT_STATE_DIR")
    return (Path(base) if base else Path.home() / ".claude_lit") / "card_numbers"


def registry_path(item_key: str) -> Path:
    safe = re.sub(r"[^A-Za-z0-9_-]+", "_", item_key) or "item"
    return state_dir() / f"{safe}.json"


def load(item_key: str) -> Dict[str, Any]:
    path = registry_path(item_key)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        data = {}
    except (OSError, ValueError) as e:
        raise ZoteroError(
            f"卡片編號紀錄無法讀取：{path}",
            hint=f"檔案可能損毀（{e}）；請修正或改名備份後，以 zotero-lit import-numbers 從既有卡片資料夾重建",
        ) from e
    data.setdefault("item_key", item_key)
    data.setdefault("cards", {})
    data.setdefault("max_number", max((c["number"] for c in data["cards"].values()), default=0))
    return data


def save(reg: Dict[str, Any]) -> Path:
    path = registry_path(reg["item_key"])
    path.parent.mkdir(parents=True, exist_ok=True)
    reg["updated"] = datetime.now().isoformat(timespec="seconds")
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(reg, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)
    return path


def by_number(reg: Dict[str, Any]) -> Dict[int, str]:
    return {c["number"]: k for k, c in reg["cards"].items()}


def assign(reg: Dict[str, Any], ann_key: str, *, label: str, quote: str, page: Optional[str],
           comment: str = "", pdf: Optional[str] = None, attachment: Optional[str] = None) -> int:
    """新標注給下一個編號（最大編號 + 1，刪除過的編號不重用）。

    pdf：書目有多個 PDF 時的附件名稱；attachment：所屬 PDF 附件的 key。
    """
    reg["max_number"] = int(reg.get("max_number") or 0) + 1
    reg["cards"][ann_key] = {
        "number": reg["max_number"], "label": label, "quote": quote, "page": page, "comment": comment,
        "added": datetime.now().strftime("%Y-%m-%d"),
    }
    if pdf:
        reg["cards"][ann_key]["pdf"] = pdf
    if attachment:
        reg["cards"][ann_key]["attachment"] = attachment
    return reg["max_number"]


_CREATED_LINE = re.compile(r"^created:.*$", re.MULTILINE)


def card_hash(text: str) -> str:
    """卡片內容指紋：判斷卡片寫入後是否被人改過。

    不受換行字元、行尾空白與 frontmatter 的 created 影響（升級基準與重寫時的日期可能不同）。
    """
    norm = text.replace("\r\n", "\n").replace("\r", "\n")
    m = _FM.match(norm + "\n")
    if m:   # 只去 frontmatter 的 created，內文同字樣的行不動
        norm = norm[:m.start(1)] + _CREATED_LINE.sub("", m.group(1)) + norm[m.end(1):]
    norm ="\n".join(line.rstrip() for line in norm.split("\n")).strip()
    return hashlib.sha256(norm.encode("utf-8")).hexdigest()[:16]


def _read_fm(path: Path) -> Dict[str, Any]:
    try:
        text = path.read_text(encoding="utf-8")
        m = _FM.match(text.replace("\r\n", "\n") + "\n")
        data = yaml.safe_load(m.group(1)) if m else None
    except (OSError, yaml.YAMLError, UnicodeDecodeError):
        return {}
    return data if isinstance(data, dict) else {}


def scan_folder(folder: Path) -> Dict[str, Dict[str, Any]]:
    """讀資料夾（與其 cards/）中帶 zotero_annotation 的編號卡片：{標注 key: 卡片資訊}。唯讀。"""
    return scan_files(list(folder.glob("*.md")) + list((folder / "cards").glob("*.md")))


def scan_files(paths) -> Dict[str, Dict[str, Any]]:
    found: Dict[str, Dict[str, Any]] = {}
    for p in sorted(paths):
        m = _NUM.match(p.name)
        if not m:
            continue
        fm = _read_fm(p)
        ann = fm.get("zotero_annotation")
        if not ann:
            continue
        page = fm.get("page")
        found[str(ann)] = {
            "number": int(m.group("num")),
            "prefix": m.group("prefix"),
            "path": p,
            "label": str(fm.get("title") or p.stem),
            "quote": str(fm.get("description") or ""),
            "page": str(page) if page not in (None, "") else None,
            "item": fm.get("zotero_item"),
            "citekey": fm.get("citekey"),
        }
    return found


def merge(reg: Dict[str, Any], found: Dict[str, Dict[str, Any]]) -> Tuple[int, List[str]]:
    """把掃描到的編號併入紀錄；紀錄已有的標注以紀錄為準。回傳 (併入數, 衝突說明)。"""
    taken = by_number(reg)
    added, conflicts = 0, []
    for ann, info in sorted(found.items(), key=lambda kv: kv[1]["number"]):
        n = info["number"]
        rec = reg["cards"].get(ann)
        if rec:
            if rec["number"] != n:
                conflicts.append(f"{info['path'].name}：紀錄中此標注為 {rec['number']:03d}，沿用紀錄")
            continue
        if n in taken:
            conflicts.append(f"{info['path'].name}：編號 {n:03d} 已屬於其他標注，未併入")
            continue
        reg["cards"][ann] = {"number": n, "label": info["label"], "quote": info["quote"],
                             "page": info["page"], "added": datetime.now().strftime("%Y-%m-%d")}
        taken[n] = ann
        reg["max_number"] = max(int(reg.get("max_number") or 0), n)
        added += 1
    return added, conflicts


def import_numbers(folder: Path, item_key: Optional[str] = None) -> Dict[str, Any]:
    """從既有資料夾匯入編號（唯讀，不改資料夾內任何檔案）。

    item_key 未指定時取卡片 frontmatter 的 zotero_item（須一致）。
    """
    folder = Path(folder)
    if not folder.is_dir():
        raise ZoteroError(f"找不到資料夾：{folder}", hint="請給論文資料夾（內含主筆記與 cards/）")
    found = scan_folder(folder)
    if not found:
        raise ZoteroError(
            f"資料夾內沒有帶 zotero_annotation 的編號卡片（{{citekey}}-NNN.md）：{folder}",
            hint="這個資料夾的卡片不是由 Zotero 標注產生，無法對應編號",
        )
    items = {str(i["item"]) for i in found.values() if i.get("item")}
    if item_key is None:
        if len(items) != 1:
            raise ZoteroError(
                "無法從卡片判斷是哪一篇書目" + (f"（出現 {len(items)} 個 zotero_item）" if items else ""),
                hint="請以 --item 指定 Zotero item key",
            )
        item_key = items.pop()
    elif items and items != {item_key}:
        raise ZoteroError(
            f"卡片的 zotero_item（{'、'.join(sorted(items))}）與指定的 {item_key} 不符",
            hint="請確認資料夾與書目是否對應",
        )
    reg = load(item_key)
    added, conflicts = merge(reg, found)
    cite = next((i["citekey"] for i in found.values() if i.get("citekey")), None)
    if cite and not reg.get("citekey"):
        reg["citekey"] = cite
    path = save(reg)
    return {
        "item_key": item_key, "registry": str(path), "found": len(found), "imported": added,
        "max_number": reg["max_number"], "conflicts": conflicts,
    }
