# -*- coding: utf-8 -*-
"""版面感知抽取的評估腳本（openspec change layout-aware-extraction，任務 2）。

期刊 PDF 不進版控：清單（manifest CSV）與結果都留在本機。

子指令
------
manifest  從 Zotero Local API 列出本機可讀的 PDF（需開著 Zotero）
    uv run python scripts/eval_layout.py manifest --out eval/manifest.csv

sample    依「期刊 × 文章類型 × 年代」分層抽樣
    uv run python scripts/eval_layout.py sample eval/manifest.csv --out eval/sample.csv

run       逐份計算連續率與保留率，可與基準比較
    uv run python scripts/eval_layout.py run eval/sample.csv --out eval/after.json \\
        --baseline eval/before.json

產生基準：在舊版程式（例如 git worktree 檢出 zotero-obsidian-workflow）上執行 run。

指標
----
參照句：pdfium 的 PDF 內嵌文字流中的完整句子（8–60 詞、以英文字母為主），每份取前 --pages 頁。
連續率：參照句在抽取結果中連續出現的比例（忽略大小寫、空白、標點與數字）。
掃描檔（含 OCR 文字層）不在工具範圍內，新舊版都以同一規則排除，不計入統計。
舊版沒有 extract_pdf 時抽整份，再依頁碼區段表只留前 --pages 頁，比對範圍與新版一致。
保留率：參照句通過 grounding（ground_card 判定不是 erase）的比例。
"""

import argparse
import csv
import json
import random
import re
import sys
from collections import defaultdict
from pathlib import Path
from statistics import mean
from typing import Any, Dict, Iterable, List, Optional, Sequence

FIELDS = ["path", "key", "journal", "item_type", "article_type", "year", "source"]

# 首頁的文章類型標示（Zotero 沒有 article type 欄位）
_ARTICLE_TYPES = [
    ("brief report", r"\b(brief|short)\s+(report|communication)s?\b"),
    ("comment", r"\b(comment(ary)?|reply|response to|rejoinder|letter to the editor)\b"),
    ("review", r"\b(review( article)?|meta-analysis|systematic review)\b"),
    ("research article", r"\b(research|original|empirical|regular)\s+(article|paper|report)\b"),
]
_PREPRINT = [
    ("arXiv", r"arxiv"),
    ("PsyArXiv", r"psyarxiv"),
    ("bioRxiv", r"biorxiv|medrxiv"),
]

_SENT_SPLIT = re.compile(r"(?<=[.!?])\s+(?=[A-Z\"“(]|[^\x00-\x7f])|(?<=[。！？])\s*")
_NORM = re.compile(r"[\W_]+", re.UNICODE)


# ── 指標 ────────────────────────────────────────────────────────────────────


_DIGITS = re.compile(r"\d+")


def normalize(text: str) -> str:
    """忽略大小寫、空白、標點（含連字號）與數字，供連續率比對。

    數字不比：稿件行號在 PDF 文字流中會夾進參照句，比進去會讓連續率失真。
    """
    text = text.replace("\u00ad", "").replace("\ufffe", "")
    return _NORM.sub("", _DIGITS.sub("", text)).lower()


def reference_sentences(page_texts: Iterable[str], min_words: int = 8, max_words: int = 60) -> List[str]:
    """從 PDF 文字流取完整句子：詞數在範圍內、以英文字母為主、句首大寫、句末標點。"""
    out: List[str] = []
    for text in page_texts:
        # pdfium 以 U+FFFE 標示行尾斷字的連字號；軟連字號 U+00AD 同理
        flat = " ".join(re.sub("[\u00ad\ufffe]\\s*", "", text).split())
        for s in _SENT_SPLIT.split(flat):
            words = s.split()
            if not (min_words <= len(words) <= max_words):
                continue
            if not s[0].isupper() or s[-1] not in ".!?":
                continue
            letters = sum(ch.isalpha() for ch in s)
            ascii_letters = sum(ch.isascii() and ch.isalpha() for ch in s)
            if letters < 0.7 * len(s.replace(" ", "")) or ascii_letters < 0.9 * letters:
                continue
            out.append(s)
    return out


def pdfium_pages(pdf_path: Path, max_pages: int) -> List[str]:
    import pypdfium2 as pdfium

    doc = pdfium.PdfDocument(str(pdf_path))
    try:
        texts = []
        for i in range(min(len(doc), max_pages)):
            page = doc[i]
            tp = page.get_textpage()
            texts.append(tp.get_text_range())
            tp.close()
            page.close()
        return texts
    finally:
        doc.close()


def score(sentences: Sequence[str], extracted: str) -> Dict[str, float]:
    """連續率與保留率。"""
    from claude_lit.checkers.grounding_checker import ground_card

    if not sentences:
        return {"continuity": float("nan"), "retention": float("nan"), "n": 0}
    norm = normalize(extracted)
    cont = sum(1 for s in sentences if normalize(s) in norm)
    kept = sum(1 for s in sentences if ground_card(s, extracted).disposition != "erase")
    n = len(sentences)
    return {"continuity": cont / n, "retention": kept / n, "n": n}


def pages_subset(text: str, page_map, max_pages: int) -> str:
    """依頁碼區段表只留前 max_pages 頁的文字（正文與旁文都算）。"""
    if not page_map or isinstance(page_map[0], int):
        starts = [(s, i) for i, s in enumerate(page_map or [0], 1)]
    else:
        starts = list(page_map)
    keep = []
    for k, (start, page) in enumerate(starts):
        end = starts[k + 1][0] if k + 1 < len(starts) else len(text)
        if page <= max_pages:
            keep.append(text[start:end])
    return "".join(keep)


def layout_label(layouts) -> str:
    cols = [lay.columns for lay in layouts if not lay.cover]
    if not cols:
        return "unknown"
    if all(c == 1 for c in cols):
        return "single"
    if all(c > 1 for c in cols):
        return "multi"
    return "mixed"


def evaluate_pdf(pdf_path: Path, max_pages: int = 6) -> Dict[str, Any]:
    from claude_lit.api import zotero as z

    from claude_lit.api.pdf_layout import is_scanned_pdf

    if is_scanned_pdf(pdf_path):  # 範圍外：不計入統計（新舊版同一規則）
        return {"n": 0, "skipped": "scanned"}
    sentences = reference_sentences(pdfium_pages(pdf_path, max_pages))
    if hasattr(z, "extract_pdf"):
        res = z.extract_pdf(pdf_path, max_pages=max_pages)
        text, warnings, layouts = res.text, res.warnings, res.layouts
        draft = getattr(res, "draft", None)
    else:  # 舊版只有 extract_pages：抽整份後只留前 max_pages 頁，比對範圍與新版一致
        full, page_map = z.extract_pages(pdf_path)
        text = pages_subset(full, page_map, max_pages)
        warnings, layouts, draft = [], [], None
    out = score(sentences, text)
    out.update(
        layout=layout_label(layouts) if layouts else "unknown",
        columns=[lay.columns for lay in layouts],
        covers=sum(1 for lay in layouts if lay.cover),
        draft=draft or "",
        warnings=warnings,
    )
    return out


# ── 清單與抽樣 ──────────────────────────────────────────────────────────────


def guess_article_type(first_page: str, title: str = "") -> str:
    head = f"{title}\n{first_page[:1500]}".lower()
    for name, pat in _ARTICLE_TYPES:
        if re.search(pat, head):
            return name
    return ""


def guess_source(item: Dict[str, Any], first_page: str = "") -> str:
    text = " ".join(str(item.get(k, "")) for k in ("url", "repository", "publisher", "extra", "DOI"))
    text = f"{text} {first_page[:800]}".lower()
    for name, pat in _PREPRINT:
        if re.search(pat, text):
            return name
    if item.get("itemType") == "preprint":
        return "preprint-other"
    return ""


def build_manifest(out: Path, limit: Optional[int] = None) -> int:
    """從 Zotero Local API 列出 PDF 附件與其書目欄位。"""
    from claude_lit.integrations.zotero_client import ZoteroClient

    client = ZoteroClient()
    attachments: List[Dict[str, Any]] = []
    start = 0
    while True:
        page = client._get_json("items", params={"itemType": "attachment", "limit": 100, "start": start})
        if not page:
            break
        attachments += [
            a.get("data", a) for a in page
            if (a.get("data", a)).get("contentType") == "application/pdf"
        ]
        start += 100
        if limit and len(attachments) >= limit:
            break

    parents: Dict[str, Dict[str, Any]] = {}
    keys = sorted({a["parentItem"] for a in attachments if a.get("parentItem")})
    for i in range(0, len(keys), 50):
        raw = client._get_json("items", params={"itemKey": ",".join(keys[i:i + 50])})
        for r in raw:
            d = r.get("data", r)
            parents[d["key"]] = d

    rows = []
    for a in attachments:
        path = client.attachment_path(a)
        if not path:
            continue
        item = parents.get(a.get("parentItem"), {})
        first = ""
        try:
            first = pdfium_pages(path, 1)[0]
        except Exception:
            continue  # 無法開啟
        year = re.search(r"\d{4}", item.get("date", "") or "")
        rows.append({
            "path": str(path),
            "key": a.get("key", ""),
            "journal": item.get("publicationTitle", ""),
            "item_type": item.get("itemType", ""),
            "article_type": guess_article_type(first, item.get("title", "")),
            "year": year.group(0) if year else "",
            "source": guess_source(item, first),
        })
    write_csv(out, rows)
    return len(rows)


def read_csv(path: Path) -> List[Dict[str, str]]:
    with open(path, newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def write_csv(path: Path, rows: List[Dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=FIELDS, extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)


def _decade(year: str) -> str:
    return f"{year[:3]}0s" if year and year[:3].isdigit() else ""


def stratified_sample(
    rows: List[Dict[str, str]], *, min_per_journal: int = 5, n_other: int = 80,
    n_preprint: int = 36, n_misc: int = 25, seed: int = 20261212,
) -> List[Dict[str, str]]:
    """可讀 PDF 至少 min_per_journal 份的期刊：每「期刊 × 類型 × 年代」一格抽 1 份；
    其他期刊、preprint、專書章節／報告／學位論文各抽固定份數。"""
    rng = random.Random(seed)
    journal_rows = [r for r in rows if r.get("item_type") == "journalArticle" and not r.get("source")]
    preprints = [r for r in rows if r.get("source") or r.get("item_type") == "preprint"]
    misc = [r for r in rows if r not in journal_rows and r not in preprints]

    by_journal: Dict[str, List[Dict[str, str]]] = defaultdict(list)
    for r in journal_rows:
        by_journal[(r.get("journal") or "").strip().lower()].append(r)
    big = {j for j, rs in by_journal.items() if j and len(rs) >= min_per_journal}

    cells: Dict[tuple, List[Dict[str, str]]] = defaultdict(list)
    for j in sorted(big):
        for r in by_journal[j]:
            cells[(j, r.get("article_type", ""), _decade(r.get("year", "")))].append(r)
    picked = [rng.choice(rs) for _, rs in sorted(cells.items())]
    others = [r for j, rs in sorted(by_journal.items()) if j not in big for r in rs]
    picked += rng.sample(others, min(n_other, len(others)))
    picked += rng.sample(preprints, min(n_preprint, len(preprints)))
    picked += rng.sample(misc, min(n_misc, len(misc)))
    return picked


# ── 彙總與比較 ──────────────────────────────────────────────────────────────


def _group_stats(results: List[Dict[str, Any]]) -> Dict[str, Any]:
    ok = [r for r in results if r.get("n")]
    if not ok:
        return {"pdfs": 0}
    return {
        "pdfs": len(ok),
        "continuity": round(mean(r["continuity"] for r in ok), 3),
        "retention": round(mean(r["retention"] for r in ok), 3),
        "continuity_sentences": round(
            sum(r["continuity"] * r["n"] for r in ok) / sum(r["n"] for r in ok), 3),
        "below_0.7": sum(1 for r in ok if r["continuity"] < 0.7),
    }


def summarize(results: List[Dict[str, Any]], baseline: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    summary: Dict[str, Any] = {
        "all": _group_stats(results),
        "skipped_scanned": sum(1 for r in results if r.get("skipped") == "scanned"),
    }
    for field in ("item_type", "source", "article_type", "layout", "draft"):
        groups: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
        for r in results:
            groups[r.get(field) or "-"].append(r)
        summary[f"by_{field}"] = {k: _group_stats(v) for k, v in sorted(groups.items())}
    journals: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    for r in results:
        if r.get("journal"):
            journals[r["journal"]].append(r)
    summary["by_journal"] = {k: _group_stats(v) for k, v in sorted(journals.items()) if len(v) >= 3}

    if baseline:
        base = {r["path"]: r for r in baseline.get("results", []) if r.get("n")}
        pairs = [(r, base[r["path"]]) for r in results if r.get("n") and r["path"] in base]
        regress = [
            {"path": r["path"], "journal": r.get("journal", ""),
             "before": round(b["continuity"], 3), "after": round(r["continuity"], 3)}
            for r, b in pairs if b["continuity"] - r["continuity"] > 0.1
        ]
        single_before = [r for r, b in pairs if b.get("layout") == "single"
                         or (b.get("layout") == "unknown" and r.get("layout") == "single")]
        summary["baseline"] = {
            "before": _group_stats([b for _, b in pairs]),
            "after": _group_stats([r for r, _ in pairs]),
            "single_column_after": _group_stats(single_before),
            "regressions_over_0.1": regress,
        }
    a = summary["all"]
    single = summary.get("baseline", {}).get("single_column_after") or summary["by_layout"].get("single", {})
    summary["acceptance"] = {
        "overall_continuity>=0.90": a.get("continuity", 0) >= 0.90,
        "overall_retention>=0.92": a.get("retention", 0) >= 0.92,
        "single_continuity>=0.90": single.get("continuity", 0) >= 0.90,
        "single_retention>=0.96": single.get("retention", 0) >= 0.96,
    }
    return summary


def run(manifest: Path, out: Path, *, pages: int, baseline: Optional[Path]) -> Dict[str, Any]:
    rows = read_csv(manifest)
    results = []
    for i, row in enumerate(rows, 1):
        path = Path(row["path"])
        rec: Dict[str, Any] = dict(row)
        try:
            rec.update(evaluate_pdf(path, pages))
        except Exception as e:  # 單份失敗不中斷
            rec.update(error=str(e)[:200], n=0)
        results.append(rec)
        print(f"[{i}/{len(rows)}] {rec.get('continuity', float('nan')):.2f} "
              f"{rec.get('retention', float('nan')):.2f} {path.name}", file=sys.stderr)
    base = json.loads(baseline.read_text(encoding="utf-8")) if baseline else None
    report = {"pages": pages, "summary": summarize(results, base), "results": results}
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
    return report


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="版面感知抽取評估")
    sub = ap.add_subparsers(dest="cmd", required=True)
    m = sub.add_parser("manifest", help="從 Zotero 列出本機 PDF")
    m.add_argument("--out", type=Path, required=True)
    m.add_argument("--limit", type=int)
    s = sub.add_parser("sample", help="分層抽樣")
    s.add_argument("manifest", type=Path)
    s.add_argument("--out", type=Path, required=True)
    s.add_argument("--seed", type=int, default=20261212)
    r = sub.add_parser("run", help="計算連續率與保留率")
    r.add_argument("manifest", type=Path)
    r.add_argument("--out", type=Path, required=True)
    r.add_argument("--pages", type=int, default=6)
    r.add_argument("--baseline", type=Path)
    args = ap.parse_args(argv)

    if args.cmd == "manifest":
        print(f"{build_manifest(args.out, args.limit)} 份 PDF → {args.out}")
    elif args.cmd == "sample":
        picked = stratified_sample(read_csv(args.manifest), seed=args.seed)
        write_csv(args.out, picked)
        print(f"抽樣 {len(picked)} 份 → {args.out}")
    else:
        report = run(args.manifest, args.out, pages=args.pages, baseline=args.baseline)
        print(json.dumps({k: report["summary"][k] for k in ("all", "acceptance")}, ensure_ascii=False, indent=1))
        if "baseline" in report["summary"]:
            b = report["summary"]["baseline"]
            print(json.dumps({k: b[k] for k in ("before", "after", "single_column_after")},
                             ensure_ascii=False, indent=1))
            print(f"退步超過 0.1：{len(b['regressions_over_0.1'])} 份（見 {args.out}）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
