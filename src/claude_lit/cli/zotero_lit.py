#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Zotero 閱讀流程命令列工具（薄殼）

    uv run zotero-lit auth                       # Zotero 10+：申請 local API 寫入金鑰
    uv run zotero-lit highlights ITEM [--note]   # 畫線候選提示（可存成 Zotero 筆記）
    uv run zotero-lit cards ITEM [--out DIR]     # Zotero 畫線 → Markdown 卡片

ITEM 可為 Zotero item key（8 碼）、zotero://select 連結或 citekey。
簡報摘要回寫 Zotero 筆記用：uv run slides --zotero ITEM --zotero-note
"""

import argparse
import sys
from pathlib import Path

try:
    if (sys.stdout.encoding or "").lower().replace("-", "") != "utf8":
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

from claude_lit.api import (
    HighlightGuideRequest,
    LitWorkflowError,
    ZoteroCardsRequest,
    generate_highlight_guide,
    generate_zotero_cards,
)
from claude_lit.api.progress import ProgressEvent
from claude_lit.integrations.zotero_client import ZoteroClient, ZoteroClientError
from claude_lit.utils.config_loader import load_env_file


def _print_progress(event: ProgressEvent):
    print(f"⏳ {event.message}")


def _parse_color_labels(pairs):
    labels = {}
    for pair in pairs or []:
        if "=" not in pair:
            raise SystemExit(f"--color-label 格式應為 顏色=標籤，例如 yellow=claim（收到：{pair}）")
        k, v = pair.split("=", 1)
        labels[k.strip().lower()] = v.strip()
    return labels


def cmd_auth(args) -> int:
    client = ZoteroClient()
    print("🔑 正在向 Zotero 申請寫入金鑰，請到 Zotero 視窗按「允許」（建議勾選永遠允許）...")
    try:
        result = client.authorize(args.app_name)
    except ZoteroClientError as e:
        print(f"❌ {e}")
        if e.hint:
            print(f"💡 提示：{e.hint}")
        return 1
    key = result.get("key")
    if not key:
        print(f"❌ Zotero 未回傳金鑰：{result}")
        return 1
    print("✅ 已取得金鑰。請加入 .env：")
    print(f"   ZOTERO_LOCAL_API_KEY={key}")
    if not result.get("remember"):
        print("⚠️  未勾選「永遠允許」：此金鑰只能用一次")
    return 0


def cmd_highlights(args) -> int:
    request = HighlightGuideRequest(
        zotero_item=args.item if not args.pdf else None,
        pdf=args.pdf,
        language=args.language,
        max_candidates=args.max,
        zotero_note=args.note,
        output_path=args.output,
        custom_requirements=args.custom,
        provider=args.llm_provider,
        model=args.model,
    )
    result = generate_highlight_guide(request, progress=_print_progress)
    print(f"\n✅ 畫線候選 {len(result.candidates)} 段（丟棄 {result.erased} 段定位不到原文的候選）")
    print(f"📄 {result.output_file}")
    if result.zotero_note_key:
        action = "覆寫上次未編輯的筆記" if result.zotero_note_updated else "新建筆記"
        print(f"🗒️  Zotero 筆記 {result.zotero_note_key}（{action}），可在 reader 側欄對照")
    for w in result.warnings:
        print(f"⚠️  {w}")
    return 0


def cmd_cards(args) -> int:
    request = ZoteroCardsRequest(
        zotero_item=args.item,
        output_dir=args.out,
        cite_key=args.citekey,
        annotation_types=args.types.split(","),
        colors=args.colors.split(",") if args.colors else None,
        color_labels=_parse_color_labels(args.color_label),
        force=args.force,
    )
    result = generate_zotero_cards(request, progress=_print_progress)
    print(f"\n✅ {result.title}（{result.cite_key}）")
    print(f"   新增 {result.created}、覆寫 {result.updated}、保留既有 {result.skipped}")
    print(f"📁 {result.output_dir}")
    print(f"📑 索引：{result.index_file}")
    for w in result.warnings:
        print(f"⚠️  {w}")
    for o in result.orphans:
        print(f"   · {o}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="zotero-lit",
        description="Zotero 閱讀流程：畫線候選提示、由 Zotero 畫線生成卡片",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__,
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_auth = sub.add_parser("auth", help="Zotero 10+：申請 local API 寫入金鑰")
    p_auth.add_argument("--app-name", default="claude-lit-workflow")
    p_auth.set_defaults(func=cmd_auth)

    p_hl = sub.add_parser("highlights", help="生成畫線候選提示")
    p_hl.add_argument("item", nargs="?", help="Zotero item key / zotero://select 連結 / citekey")
    p_hl.add_argument("--pdf", type=Path, help="改用本機 PDF（不經 Zotero）")
    p_hl.add_argument("--note", action="store_true", help="存成該書目的 Zotero 子筆記")
    p_hl.add_argument("--max", type=int, default=20, help="最多候選段數（預設 20）")
    p_hl.add_argument("--language", default="chinese", choices=["chinese", "english", "bilingual"])
    p_hl.add_argument("--output", type=Path, help="Markdown 輸出路徑")
    p_hl.add_argument("--custom", help="額外挑選要求")
    p_hl.add_argument("--llm-provider", default="auto")
    p_hl.add_argument("--model", default=None)
    p_hl.set_defaults(func=cmd_highlights)

    p_cards = sub.add_parser("cards", help="由 Zotero 畫線與筆記生成 Markdown 卡片")
    p_cards.add_argument("item", help="Zotero item key / zotero://select 連結 / citekey")
    p_cards.add_argument("--out", type=Path, help="輸出目錄（可直接指向 vault 暫存區）")
    p_cards.add_argument("--citekey", help="覆寫自動解析的 citekey")
    p_cards.add_argument("--types", default="highlight,underline,note,text",
                         help="標注類型（逗號分隔，預設 highlight,underline,note,text）")
    p_cards.add_argument("--colors", help="只取這些顏色（逗號分隔，如 yellow,red）")
    p_cards.add_argument("--color-label", action="append", metavar="COLOR=LABEL",
                         help="顏色語意標籤，可重複，如 --color-label yellow=claim")
    p_cards.add_argument("--force", action="store_true", help="覆寫已存在的卡片")
    p_cards.set_defaults(func=cmd_cards)
    return parser


def main(argv=None) -> int:
    load_env_file()
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command == "highlights" and not (args.item or args.pdf):
        parser.error("highlights 需要 ITEM 或 --pdf")
    if args.command == "highlights" and args.note and args.pdf:
        parser.error("--note 需要 Zotero 書目（不能與 --pdf 併用）")
    try:
        return args.func(args)
    except LitWorkflowError as e:
        print(f"\n❌ {e}")
        if e.hint:
            print(f"💡 提示：{e.hint}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
