#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Zotero 閱讀流程命令列工具（薄殼）

    uv run zotero-lit auth                       # Zotero 10+：申請 local API 寫入金鑰
    uv run zotero-lit highlights ITEM [--note]   # 畫線候選提示（可存成 Zotero 筆記）
    uv run zotero-lit cards ITEM... [--out DIR] [--profile act]   # Zotero 畫線 → Markdown 卡片
    uv run zotero-lit notes-summary NOTE... [--note]             # 筆記轉摘要（每個重點附逐字引文）
    uv run zotero-lit import-numbers DIR [--item KEY]            # 從既有卡片資料夾匯入編號（唯讀）
    uv run zotero-lit actions [--uv PATH] [--out FILE]           # 產生 Actions & Tags 右鍵動作匯入檔

加 --json 時進度寫到 stderr，stdout 只輸出一行結果 JSON（給 Zotero Actions & Tags 腳本用）。

ITEM 可為 Zotero item key（8 碼）、zotero://select 連結或 citekey；也可給 PDF 附件的 key，
只處理該 PDF（分章節的書：書目有多個 PDF 時，highlights 必須指定附件，cards 只轉該 PDF 的畫線）。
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
    NotesSummaryRequest,
    ZoteroCardsRequest,
    generate_highlight_guide,
    generate_notes_summary,
    generate_zotero_cards,
)
from claude_lit.api.progress import ProgressEvent
from claude_lit.integrations.zotero_client import ZoteroClient, ZoteroClientError
from claude_lit.api.vault_profiles import available_profiles
from claude_lit.cli import script_io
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


def _highlight_request(args, item=None) -> HighlightGuideRequest:
    return HighlightGuideRequest(
        zotero_item=item if not args.pdf else None,
        pdf=args.pdf,
        language=args.language,
        max_candidates=args.max,
        extra_share=args.extra_share,
        zotero_note=args.note,
        output_path=args.output,
        custom_requirements=args.custom,
        provider=args.llm_provider,
        model=args.model,
    )


def cmd_highlights(args) -> int:
    if args.json:
        def run(item):
            r = generate_highlight_guide(_highlight_request(args, item), progress=_print_progress)
            return {**r.model_dump(mode="json", exclude={"candidates", "abstract"}),
                    "candidate_count": len(r.candidates),
                    "unsupported_count": sum(1 for s in r.abstract if not s.supported)}
        return script_io.run_json("highlights", [args.item or str(args.pdf)], run)
    result = generate_highlight_guide(_highlight_request(args, args.item), progress=_print_progress)
    print(f"\n✅ 畫線候選 {len(result.candidates)} 段（丟棄 {result.erased} 段定位不到原文的候選）")
    if result.abstract:
        found = sum(1 for s in result.abstract if s.supported)
        print(f"🧭 摘要 {len(result.abstract)} 句，其中 {found} 句找到對應內文")
    print(f"📄 {result.output_file}")
    if result.zotero_note_key:
        action = "覆寫上次未編輯的筆記" if result.zotero_note_updated else "新建筆記"
        print(f"🗒️  Zotero 筆記 {result.zotero_note_key}（{action}），可在 reader 側欄對照")
    for w in result.warnings:
        print(f"⚠️  {w}")
    return 0


def _cards_request(args, item) -> ZoteroCardsRequest:
    return ZoteroCardsRequest(
        zotero_item=item,
        output_dir=args.out,
        cite_key=args.citekey,
        annotation_types=args.types.split(","),
        colors=args.colors.split(",") if args.colors else None,
        color_labels=_parse_color_labels(args.color_label),
        force=args.force,
        profile=args.profile,
    )


def cmd_cards(args) -> int:
    if args.json:
        def run(item):
            r = generate_zotero_cards(_cards_request(args, item), progress=_print_progress)
            return r.model_dump(mode="json", exclude={"card_files"})
        return script_io.run_json("cards", args.item, run, many=True)
    if len(args.item) > 1 and args.citekey:
        print("❌ --citekey 只能搭配單一書目")
        return script_io.EXIT_USAGE
    failed = 0
    for item in args.item:
        try:
            _print_cards(generate_zotero_cards(_cards_request(args, item), progress=_print_progress))
        except LitWorkflowError as e:
            if len(args.item) == 1:
                raise
            failed += 1
            print(f"\n❌ {item}：{e}")
            if e.hint:
                print(f"💡 提示：{e.hint}")
    return 1 if failed else 0


def _summary_request(args) -> NotesSummaryRequest:
    return NotesSummaryRequest(
        zotero_notes=args.note_keys,
        zotero_note=args.note,
        output_path=args.output,
        language=args.language,
        custom_requirements=args.custom,
        provider=args.llm_provider,
        model=args.model,
    )


def cmd_notes_summary(args) -> int:
    if args.json:
        def run(_item):
            r = generate_notes_summary(_summary_request(args), progress=_print_progress)
            return r.model_dump(mode="json")
        return script_io.run_json("notes-summary", [",".join(args.note_keys)], run)
    r = generate_notes_summary(_summary_request(args), progress=_print_progress)
    print(f"\n✅ 摘要 {len(r.points)} 個重點（來源摘錄 {r.excerpts} 則；"
          f"捨棄 {r.dropped} 個引文對不上來源筆記的重點）")
    print(f"🔎 轉述核對：通過 {r.checked}（含重寫後通過 {r.rewritten}）、略去轉述 {r.omitted}、未經核對 {r.unchecked}")
    print(f"📄 {r.output_file}")
    if r.zotero_note_key:
        action = "覆寫上次未編輯的筆記" if r.zotero_note_updated else "新建筆記"
        print(f"🗒️  Zotero 筆記 {r.zotero_note_key}（{action}，書目 {r.zotero_item_key}）")
    if r.uncovered:
        print("📌 尚未畫線：" + "、".join(r.uncovered))
    for w in r.warnings:
        print(f"⚠️  {w}")
    return 0


def cmd_import_numbers(args) -> int:
    from claude_lit.api.card_numbers import import_numbers

    info = import_numbers(args.folder, args.item)
    print(f"✅ 已匯入 {info['imported']} 張卡片的編號（資料夾中找到 {info['found']} 張；只讀取，未修改任何檔案）")
    print(f"   書目 {info['item_key']}，目前最大編號 {info['max_number']:03d}；新畫線會從 "
          f"{info['max_number'] + 1:03d} 開始")
    print(f"📒 編號紀錄：{info['registry']}")
    for c in info["conflicts"]:
        print(f"⚠️  {c}")
    return 0


def cmd_actions(args) -> int:
    from claude_lit.api.zotero_actions import write_actions_file

    info = write_actions_file(out=args.out, uv=args.uv, profile=args.profile,
                              open_obsidian=args.open_obsidian)
    print(f"✅ 已產生右鍵動作匯入檔：{info['output_file']}")
    print(f"   專案位置：{info['repo']}")
    print(f"   uv：{info['uv'] or '執行時自動尋找（使用者資料夾的 .local/bin → 系統 PATH）'}")
    print(f"   轉成卡片：profile {info['profile']}"
          + ("（輸出到專案 output/zotero_cards/，再把新卡複製到 vault）" if info["profile"] == "staging" else ""))
    for w in info["warnings"]:
        print(f"⚠️  {w}")
    print("\n匯入步驟：")
    print("  1. Zotero → 編輯（macOS：Zotero）→ 設定 → Actions & Tags")
    print("  2. 先刪除先前手動建立的 claude-lit 動作（否則選單會重複）")
    print("  3. 按動作清單下方的 Import，選上面的檔案，確認新增／覆蓋數量後匯入")
    print("  4. 在書目或 PDF 閱讀器按右鍵 → claude-lit：…")
    print("專案搬家、換電腦或更新本工具後，請重新執行本指令再匯入（會覆蓋舊版，不會重複）。")
    return 0


def _print_cards(result) -> None:
    print(f"\n✅ {result.title}（{result.cite_key}）")
    print(f"   新增 {result.created}、覆寫 {result.updated}、保留既有 {result.skipped}"
          + (f"、已交付未重建 {result.delivered}" if result.delivered else ""))
    if result.new_cards:
        print("   新卡：" + "、".join(result.new_cards))
    if result.updated_cards:
        print("   隨 Zotero 更新：" + "、".join(result.updated_cards))
    if result.recopy:
        print("   需重新複製（已複製走、Zotero 改過，已重新輸出）：" + "、".join(result.recopy))
    if result.conflicts:
        print("   衝突（Zotero 改過、卡片也被人改過，未覆寫）：" + "、".join(result.conflicts))
    if result.staging and (result.new_cards or result.updated_cards or result.recopy):
        print("💡 只把新卡、更新的卡與需重新複製的卡複製到 vault；主筆記若已編修，只更新卡片清單區（勿整檔覆蓋）")
    print(f"📁 {result.output_dir}")
    print(f"📑 索引：{result.index_file}")
    for w in result.warnings:
        print(f"⚠️  {w}")
    for o in result.orphans:
        print(f"   · {o}")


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
    p_hl.add_argument("item", nargs="?", help="Zotero item key / zotero://select 連結 / citekey / PDF 附件 key")
    p_hl.add_argument("--pdf", type=Path, help="改用本機 PDF（不經 Zotero）")
    p_hl.add_argument("--note", action="store_true", help="存成該書目的 Zotero 子筆記")
    p_hl.add_argument("--max", type=int, default=20, help="最多候選段數（預設 20）")
    p_hl.add_argument("--extra-share", type=float, default=0.25, metavar="0-1",
                      help="保留給摘要沒提到的內容（定義、限制、理論對比）的名額比例（預設 0.25）")
    p_hl.add_argument("--language", default="chinese", choices=["chinese", "english", "bilingual"])
    p_hl.add_argument("--output", type=Path, help="Markdown 輸出路徑")
    p_hl.add_argument("--custom", help="額外挑選要求")
    p_hl.add_argument("--llm-provider", default="auto")
    p_hl.add_argument("--model", default=None)
    p_hl.add_argument("--json", action="store_true", help="stdout 只輸出一行結果 JSON（給腳本用）")
    p_hl.set_defaults(func=cmd_highlights)

    p_cards = sub.add_parser("cards", help="由 Zotero 畫線與筆記生成 Markdown 卡片")
    p_cards.add_argument("item", nargs="+", help="Zotero item key / zotero://select 連結 / citekey / PDF 附件 key（可多個）")
    p_cards.add_argument("--out", type=Path, help="輸出目錄（可直接指向 vault 暫存區）")
    p_cards.add_argument("--citekey", help="覆寫自動解析的 citekey")
    p_cards.add_argument("--types", default="highlight,underline,note,text",
                         help="標注類型（逗號分隔，預設 highlight,underline,note,text）")
    p_cards.add_argument("--colors", help="只取這些顏色（逗號分隔，如 yellow,red）；指定時取代 profile 的顏色規則")
    p_cards.add_argument("--color-label", action="append", metavar="COLOR=LABEL",
                         help="顏色語意標籤，可重複，如 --color-label yellow=claim")
    p_cards.add_argument("--force", action="store_true", help="覆寫已存在的卡片")
    p_cards.add_argument("--profile", default=None,
                         help="vault 輸出 profile（config/vault_profiles.yaml）：" + "、".join(available_profiles()))
    p_cards.add_argument("--json", action="store_true", help="stdout 只輸出一行結果 JSON（給腳本用）")
    p_cards.set_defaults(func=cmd_cards)

    p_ns = sub.add_parser(
        "notes-summary", help="筆記轉摘要：只根據 Zotero 筆記，每個重點附逐字引文與頁碼")
    p_ns.add_argument("note_keys", nargs="+", metavar="NOTE",
                      help="Zotero 筆記 key 或 zotero://select 連結（可多個，依指定順序）")
    p_ns.add_argument("--note", action="store_true",
                      help="存成第一個有書目的來源筆記所屬書目的子筆記（標籤 claude-lit/notes-slides）")
    p_ns.add_argument("--output", type=Path, help="Markdown 輸出路徑（預設 output/notes_summary/）")
    p_ns.add_argument("--language", default="chinese", choices=["chinese", "english", "bilingual"])
    p_ns.add_argument("--custom", help="額外要求")
    p_ns.add_argument("--llm-provider", default="auto")
    p_ns.add_argument("--model", default=None)
    p_ns.add_argument("--json", action="store_true", help="stdout 只輸出一行結果 JSON（給腳本用）")
    p_ns.set_defaults(func=cmd_notes_summary)

    p_imp = sub.add_parser(
        "import-numbers", help="從既有卡片資料夾匯入卡片編號（唯讀），之後新畫線接續編號")
    p_imp.add_argument("folder", type=Path, help="論文資料夾（含 {citekey}-NNN.md 或 cards/），如 vault 中的 Guest-2025a")
    p_imp.add_argument("--item", help="Zotero item key（預設取卡片的 zotero_item）")
    p_imp.set_defaults(func=cmd_import_numbers)

    p_act = sub.add_parser("actions", help="產生 Zotero Actions & Tags 右鍵動作匯入檔")
    p_act.add_argument("--uv", help="uv 完整路徑（預設：執行時自動尋找）")
    p_act.add_argument("--out", type=Path,
                       help="輸出檔（預設 output/zotero-actions/claude-lit-actions.yml）")
    p_act.add_argument("--profile", default="staging",
                       help="「轉成卡片」用的 vault profile（預設 staging：輸出到專案 output/，"
                            "不需設定 vault 路徑）：" + "、".join(available_profiles()))
    p_act.add_argument("--open-obsidian", action="store_true",
                       help="轉成卡片完成後開啟 Obsidian 主筆記（只對直接寫進 vault 的 profile 有效，"
                            "如 --profile act，需設 PROGRAMVERSE_VAULT；staging 會忽略）")
    p_act.set_defaults(func=cmd_actions)
    return parser


def main(argv=None) -> int:
    load_env_file()
    parser = build_parser()
    args, code = script_io.parse_or_json(parser, argv, "zotero-lit")
    if code is not None:
        return code
    if args.command == "highlights" and not (args.item or args.pdf):
        return _usage(parser, args, "highlights 需要 ITEM 或 --pdf")
    if args.command == "highlights" and args.note and args.pdf:
        return _usage(parser, args, "--note 需要 Zotero 書目（不能與 --pdf 併用）")
    if args.command == "cards" and len(args.item) > 1 and args.citekey:
        return _usage(parser, args, "--citekey 只能搭配單一書目")
    try:
        return args.func(args)
    except LitWorkflowError as e:
        print(f"\n❌ {e}")
        if e.hint:
            print(f"💡 提示：{e.hint}")
        return 1


def _usage(parser, args, message: str) -> int:
    if getattr(args, "json", False):
        return script_io.usage_error(args.command, message)
    parser.error(message)


if __name__ == "__main__":
    sys.exit(main())
