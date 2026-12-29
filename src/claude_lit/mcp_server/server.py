# -*- coding: utf-8 -*-
"""claude-lit-workflow MCP server

基於官方 MCP Python SDK（FastMCP）。三類 primitive：
- Tools：generate_slides / zotero_notes_summary / generate_zettel / check_setup / list_options / read_output
- Resources：prompt 模板、風格目錄、自訂需求檔、脫敏設定
- Prompts：slides-prompt / zettel-prompt（渲染完成的提示詞；兩者皆停止開發）

生成模式為「伺服器端生成」：工具內部沿用核心 API 呼叫已設定的 LLM；
API key 只存在伺服器行程，不經協定傳輸。
"""

import logging
from pathlib import Path
from typing import Optional

import anyio
import yaml
from mcp.server.fastmcp import Context, FastMCP

from claude_lit.api import check_providers as api_check_providers
from claude_lit.api import list_options as api_list_options
from claude_lit.api import deprecation
from claude_lit.api.errors import LitWorkflowError
from claude_lit.api.models import (
    HighlightGuideRequest,
    HighlightGuideResult,
    NotesSummaryRequest,
    NotesSummaryResult,
    OptionCatalog,
    ProviderReport,
    SlideRequest,
    SlideResult,
    ZettelRequest,
    ZettelResult,
    ZoteroCardsRequest,
    ZoteroCardsResult,
)
from claude_lit.api.progress import ProgressEvent
from claude_lit.api.prompts import render_slides_prompt, render_zettel_prompt
from claude_lit.api.slides import generate_slides as api_generate_slides
from claude_lit.api.zettel import generate_zettel as api_generate_zettel
from claude_lit.api.zotero import generate_highlight_guide as api_generate_highlight_guide
from claude_lit.api.notes_summary import generate_notes_summary as api_generate_notes_summary
from claude_lit.api.zotero import generate_zotero_cards as api_generate_zotero_cards
from claude_lit.utils.config_loader import load_env_file

logger = logging.getLogger("claude_lit_workflow.mcp_server")

from claude_lit.resource_loader import resolve_resource

# 生成輸出以啟動時的工作目錄為基準（與 CLI 行為一致）
OUTPUT_DIR = Path.cwd() / "output"


def _read_resource_file(relpath: str, fallback: Optional[str] = None) -> str:
    try:
        return resolve_resource(relpath).read_text(encoding="utf-8")
    except FileNotFoundError:
        if fallback is not None:
            return fallback
        raise

# 伺服器行程啟動時載入 .env（金鑰只存在於此行程）
load_env_file()

mcp = FastMCP(
    "claude-lit-workflow",
    instructions=(
        "學術文獻工作流工具，以 Zotero 為閱讀與筆記整理的起點："
        "zotero_highlight_guide 列出值得畫線的段落；generate_slides 以 zotero_item（書目）"
        "產生簡報檔與摘要筆記；zotero_notes_summary 只根據使用者自己的 Zotero 筆記寫摘要，"
        "每個重點附逐字引文（generate_slides 的 zotero_notes 仍可產生簡報檔，但內容可能超出筆記）；"
        "zotero_annotation_cards 把 Zotero 畫線轉成 Markdown 卡片。"
        "生成由伺服器端已設定的 LLM 完成，長時工具可能需要數分鐘，會透過 progress notification 回報進度。"
        "停止開發（功能照常）：generate_zettel、zettel-prompt、slides-prompt，"
        "以及 generate_slides 的 PDF / URL / 主題來源。"
    ),
)


# ── 內部工具 ─────────────────────────────────────────────────────────────────


def _wrap_error(e: LitWorkflowError) -> Exception:
    msg = str(e)
    if e.hint:
        msg = f"{msg}（提示：{e.hint}）"
    return RuntimeError(msg)


def _add_warning(result, text: str):
    if text not in result.warnings:
        result.warnings = [text, *result.warnings]
    return result


async def _run_generation(api_fn, request, ctx: Optional[Context]):
    """在 worker thread 執行同步核心 API，橋接 ProgressEvent → MCP progress notification。"""
    counter = {"n": 0}

    def progress_cb(ev: ProgressEvent):
        counter["n"] += 1
        if ctx is None:
            return
        try:
            anyio.from_thread.run(
                ctx.report_progress, float(counter["n"]), None, f"[{ev.stage}] {ev.message}"
            )
        except Exception as exc:  # 通知失敗不中斷生成
            logger.debug("progress notification 失敗：%s", exc)

    try:
        return await anyio.to_thread.run_sync(lambda: api_fn(request, progress=progress_cb))
    except LitWorkflowError as e:
        raise _wrap_error(e) from e


# ── Tools ────────────────────────────────────────────────────────────────────


@mcp.tool()
async def generate_slides(
    topic: Optional[str] = None,
    pdf: Optional[str] = None,
    url: Optional[str] = None,
    zotero_item: Optional[str] = None,
    zotero_note: bool = False,
    zotero_notes: Optional[list[str]] = None,
    max_chars: Optional[int] = None,
    style: str = "modern_academic",
    detail: str = "comprehensive",
    language: str = "chinese",
    slide_count: int = 15,
    output_format: str = "markdown",
    output_path: Optional[str] = None,
    provider: str = "auto",
    model: Optional[str] = None,
    custom_requirements: Optional[str] = None,
    ctx: Context = None,
) -> SlideResult:
    """從 Zotero 書目或 Zotero 筆記生成學術簡報檔（Markdown/PPTX）。

    zotero_item：item key、zotero://select 連結、citekey 或 PDF 附件 key（書目有多個 PDF 時須指定附件）；PDF 直接從本機 Zotero 取得，
    以版面感知抽取、剝除參考文獻；超過 max_chars（預設 SLIDES_MAX_CHARS 或 120000 字元）
    時自動分批整理後合併（超過 6 批會停止並建議改用筆記）。zotero_note=True 時把簡報摘要
    存成該書目的 Zotero 子筆記。
    zotero_notes：一則或多則 Zotero 筆記 key（依序合併），只根據筆記內容產生簡報檔，不讀 PDF；
    來自多篇論文時每篇都會涵蓋並比較。zotero_note=True 時存成第一個有書目的來源筆記所屬書目的
    子筆記（獨立標籤，不覆寫摘要筆記與來源筆記）。
    detail 預設 comprehensive。
    停止開發（功能照常）：topic、pdf、url 來源；結果的 warnings 會註明。
    來源互斥；style 七選一（見 list_options）；output_format：markdown / pptx / both。
    回傳輸出檔案的絕對路徑清單與 metadata；檔案內容可用 read_output 讀取。
    """
    request = SlideRequest(
        topic=topic,
        pdf=pdf,
        url=url,
        zotero_item=zotero_item,
        zotero_note=zotero_note,
        zotero_notes=zotero_notes,
        max_chars=max_chars,
        style=style,
        detail=detail,
        language=language,
        slide_count=slide_count,
        output_format=output_format,
        output_path=output_path,
        provider=provider,
        model=model,
        custom_requirements=custom_requirements,
    )
    result = await _run_generation(api_generate_slides, request, ctx)
    if not request.from_zotero:
        _add_warning(result, deprecation.MCP_SLIDES)
    return result


@mcp.tool()
async def generate_zettel(
    pdf: Optional[str] = None,
    url: Optional[str] = None,
    detail: str = "standard",
    language: str = "chinese",
    domain: str = "Research",
    cite_key: Optional[str] = None,
    custom_requirements: Optional[str] = None,
    add_to_kb: bool = False,
    cross_link: bool = False,
    ground: bool = True,
    output_dir: Optional[str] = None,
    provider: str = "auto",
    model: Optional[str] = None,
    ctx: Context = None,
) -> ZettelResult:
    """停止開發：功能照常但不再改善；卡片請改用 zotero_annotation_cards（由 Zotero 畫線產生）。

    從 PDF 或 URL 生成 Zettelkasten 原子卡片（pdf 與 url 擇一）。

    detail 決定卡片數（standard=12、comprehensive=30+，見 list_options）。
    add_to_kb 預設 False（不寫入伺服器本機知識庫）。
    ground 預設 True：驗證每張卡片的核心可逐字回溯原文，定位不到則抹除、
    中文定位不到則隔離待審；設 False 可關閉。
    回傳卡片檔案路徑清單與 metadata；卡片內容可用 read_output 讀取。
    """
    request = ZettelRequest(
        pdf=pdf,
        url=url,
        detail=detail,
        language=language,
        domain=domain,
        cite_key=cite_key,
        custom_requirements=custom_requirements,
        add_to_kb=add_to_kb,
        cross_link=cross_link,
        ground=ground,
        output_dir=output_dir,
        provider=provider,
        model=model,
    )
    result = await _run_generation(api_generate_zettel, request, ctx)
    return _add_warning(result, deprecation.MCP_ZETTEL)


@mcp.tool()
async def zotero_highlight_guide(
    zotero_item: Optional[str] = None,
    pdf: Optional[str] = None,
    zotero_note: bool = False,
    max_candidates: int = 20,
    extra_share: float = 0.25,
    language: str = "chinese",
    output_path: Optional[str] = None,
    custom_requirements: Optional[str] = None,
    provider: str = "auto",
    model: Optional[str] = None,
    ctx: Context = None,
) -> HighlightGuideResult:
    """列出值得在 Zotero reader 畫線的原文段落（畫線候選提示）。

    zotero_item 與 pdf 擇一。每段候選都會逐字比對 PDF，定位不到即丟棄，並標上頁碼。
    候選以摘要為線索：摘要各句標定角色後，從對應的內文段落挑選支撐它的句子，不選摘要本身。
    extra_share 是保留給摘要沒提到的內容（定義、限制、理論對比）的名額比例。
    zotero_note=True 時存成該書目的 Zotero 子筆記，閱讀時可在 reader 側欄對照。
    """
    request = HighlightGuideRequest(
        zotero_item=zotero_item,
        pdf=pdf,
        zotero_note=zotero_note,
        max_candidates=max_candidates,
        extra_share=extra_share,
        language=language,
        output_path=output_path,
        custom_requirements=custom_requirements,
        provider=provider,
        model=model,
    )
    return await _run_generation(api_generate_highlight_guide, request, ctx)


@mcp.tool()
async def zotero_notes_summary(
    zotero_notes: list[str],
    zotero_note: bool = False,
    language: str = "chinese",
    output_path: Optional[str] = None,
    custom_requirements: Optional[str] = None,
    provider: str = "auto",
    model: Optional[str] = None,
    ctx: Context = None,
) -> NotesSummaryResult:
    """筆記轉摘要：只根據使用者的 Zotero 筆記（畫線引文與自己的註解）寫摘要，不讀 PDF。

    每個重點附逐字引文與頁碼（跨篇時附出處）；引文逐字比對來源筆記，對不上的重點捨棄
    （dropped 與 warnings 註明數量），全數捨棄時報錯。重點數量隨摘錄多寡；摘錄沒涵蓋的部分
    只列在 uncovered（尚未畫線）。zotero_note=True 時存成第一個有書目的來源筆記所屬書目的子筆記。
    """
    request = NotesSummaryRequest(
        zotero_notes=zotero_notes, zotero_note=zotero_note, language=language,
        output_path=output_path, custom_requirements=custom_requirements,
        provider=provider, model=model,
    )
    return await _run_generation(api_generate_notes_summary, request, ctx)


@mcp.tool()
async def zotero_annotation_cards(
    zotero_item: str,
    output_dir: Optional[str] = None,
    cite_key: Optional[str] = None,
    annotation_types: Optional[list[str]] = None,
    colors: Optional[list[str]] = None,
    color_labels: Optional[dict[str, str]] = None,
    force: bool = False,
    profile: Optional[str] = None,
    ctx: Context = None,
) -> ZoteroCardsResult:
    """把 Zotero reader 的畫線與筆記轉成 Markdown 卡片（每條標注一張，不經 LLM 改寫原文）。

    卡片含逐字引文、頁碼、回跳 Zotero reader 的連結與使用者筆記；citekey 自動取自
    Zotero / Better BibTeX。已存在的卡片預設保留（force=True 才覆寫）。
    profile 指定 vault 輸出結構（見 config/vault_profiles.yaml）：staging 輸出到專案 output/zotero_cards/
    （ACT 格式，由人把 new_cards 複製到 vault）；act 直接寫進 vault；未指定時沿用舊格式。
    vault profile 的卡片編號記在不隨資料夾搬走的編號紀錄：新畫線接續最大編號、刪除過的編號不重用；
    已交付（不在輸出資料夾）的卡片不重建（delivered），force=True 以原編號重新輸出。
    Zotero 的註解、畫線文字、顏色或頁碼改過時自動處理：卡片未被人改過 → 原編號更新（updated_cards）；
    被人改過 → 不覆寫（conflicts）；已移出輸出資料夾 → 重新輸出（recopy，需重新複製到 vault）。
    書目有多個 PDF 時，主筆記卡片清單依 PDF 分段（<!-- claude-lit:pdf key="…" name="…" --> 標記）。
    """
    kwargs = dict(
        zotero_item=zotero_item, output_dir=output_dir, cite_key=cite_key,
        colors=colors, color_labels=color_labels or {}, force=force, profile=profile,
    )
    if annotation_types:
        kwargs["annotation_types"] = annotation_types
    request = ZoteroCardsRequest(**kwargs)
    return await _run_generation(api_generate_zotero_cards, request, ctx)


@mcp.tool()
def check_setup() -> ProviderReport:
    """檢查伺服器端各 LLM 供應商（Google/OpenAI/Anthropic/Ollama）的連線狀態與建議供應商。"""
    return api_check_providers()


@mcp.tool()
def list_options() -> OptionCatalog:
    """列出投影片風格（7 種）、詳細程度（5 種）、語言模式（3 種）的完整目錄與說明。"""
    return api_list_options()


@mcp.tool()
def read_output(path: str, max_chars: int = 20000) -> str:
    """讀取 output/ 目錄下的生成結果檔案（供無檔案系統存取權的遠端 client 使用）。

    path 可為相對於 output/ 的路徑或其下的絕對路徑；超出 output/ 的路徑一律拒絕。
    """
    candidate = Path(path)
    if not candidate.is_absolute():
        candidate = OUTPUT_DIR / candidate
    resolved = candidate.resolve()
    if not resolved.is_relative_to(OUTPUT_DIR.resolve()):
        raise PermissionError(f"僅允許讀取 output/ 目錄下的檔案：{path}")
    if not resolved.is_file():
        raise FileNotFoundError(f"找不到檔案：{path}")
    text = resolved.read_text(encoding="utf-8", errors="replace")
    if len(text) > max_chars:
        return text[:max_chars] + f"\n\n…（已截斷，全文 {len(text)} 字元）"
    return text


# ── Resources ────────────────────────────────────────────────────────────────


@mcp.resource("template://prompts/journal-club", mime_type="text/plain")
def journal_club_template() -> str:
    """投影片生成的原始 jinja2 prompt 模板"""
    return _read_resource_file("templates/prompts/journal_club_template.jinja2")


@mcp.resource("template://prompts/zettelkasten", mime_type="text/plain")
def zettelkasten_template() -> str:
    """Zettel 卡片生成的原始 jinja2 prompt 模板"""
    return _read_resource_file("templates/prompts/zettelkasten_template.jinja2")


@mcp.resource("styles://academic-styles", mime_type="application/yaml")
def academic_styles() -> str:
    """8 種學術風格、5 種詳細程度、3 種語言的完整定義"""
    return _read_resource_file("templates/styles/academic_styles.yaml")


@mcp.resource("config://custom-slides", mime_type="text/markdown")
def custom_slides() -> str:
    """投影片生成的使用者自訂需求"""
    return _read_resource_file("config/custom_slides.md", fallback="（未設定自訂需求）")


@mcp.resource("config://custom-zettel", mime_type="text/markdown")
def custom_zettel() -> str:
    """Zettel 卡片生成的使用者自訂需求"""
    return _read_resource_file("config/custom_zettel.md", fallback="（未設定自訂需求）")


@mcp.resource("config://settings", mime_type="application/yaml")
def sanitized_settings() -> str:
    """伺服器目前設定（脫敏：只含白名單欄位，不含任何金鑰）"""
    raw = yaml.safe_load(_read_resource_file("config/settings.yaml", fallback="{}")) or {}
    llm = raw.get("llm", {}) or {}
    sanitized = {
        "pdf": raw.get("pdf", {}),
        "llm": {
            "default_provider": llm.get("default_provider"),
            "google_model": (llm.get("google") or {}).get("model"),
            "ollama_model": (llm.get("ollama") or {}).get("model"),
        },
    }
    return yaml.safe_dump(sanitized, allow_unicode=True, sort_keys=False)


# ── Prompts ──────────────────────────────────────────────────────────────────


@mcp.prompt(name="slides-prompt")
def slides_prompt(
    topic: Optional[str] = None,
    pdf_path: Optional[str] = None,
    url: Optional[str] = None,
    zotero_item: Optional[str] = None,
    zotero_note: bool = False,
    style: str = "modern_academic",
    detail: str = "standard",
    language: str = "chinese",
    slide_count: int = 15,
) -> str:
    """停止開發：不支援 Zotero 來源（指定 zotero_item 會報錯），簡報請改用 generate_slides 的 zotero_item 或 zotero_notes。

    取得投影片生成的完整提示詞（伺服器端抽取來源並渲染模板），供呼叫端 LLM 自行生成。
    """
    request = SlideRequest(
        topic=topic,
        pdf=pdf_path,
        url=url,
        zotero_item=zotero_item,
        zotero_note=zotero_note,
        style=style,
        detail=detail,
        language=language,
        slide_count=int(slide_count),
    )
    try:
        return render_slides_prompt(request)
    except LitWorkflowError as e:
        raise _wrap_error(e) from e


@mcp.prompt(name="zettel-prompt")
def zettel_prompt(
    pdf_path: Optional[str] = None,
    url: Optional[str] = None,
    detail: str = "standard",
    language: str = "chinese",
    domain: str = "Research",
    cite_key: Optional[str] = None,
) -> str:
    """停止開發：功能照常但不再改善；卡片請改用 zotero_annotation_cards（由 Zotero 畫線產生）。

    取得 Zettel 卡片生成的完整提示詞（伺服器端抽取來源並渲染模板），供呼叫端 LLM 自行生成。
    """
    request = ZettelRequest(
        pdf=pdf_path,
        url=url,
        detail=detail,
        language=language,
        domain=domain,
        cite_key=cite_key,
        add_to_kb=False,
    )
    return render_zettel_prompt(request)
