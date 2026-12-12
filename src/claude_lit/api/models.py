# -*- coding: utf-8 -*-
"""核心 API 的 Request / Result models（pydantic v2）

驗證規則（enum、範圍、來源互斥）集中於此；
CLI 與 MCP server 共用同一組介面定義。
"""

from enum import Enum
from pathlib import Path
from typing import Dict, List, Optional

from pydantic import BaseModel, Field, model_validator


class SlideStyle(str, Enum):
    classic_academic = "classic_academic"
    modern_academic = "modern_academic"
    clinical = "clinical"
    research_methods = "research_methods"
    literature_review = "literature_review"
    case_analysis = "case_analysis"
    teaching = "teaching"


class DetailLevel(str, Enum):
    minimal = "minimal"
    brief = "brief"
    standard = "standard"
    detailed = "detailed"
    comprehensive = "comprehensive"


class Language(str, Enum):
    chinese = "chinese"
    english = "english"
    bilingual = "bilingual"


class OutputFormat(str, Enum):
    pptx = "pptx"
    markdown = "markdown"
    both = "both"


class SlideRequest(BaseModel):
    """投影片生成請求。內容來源：topic / pdf / url / from_kb / zotero_item / content 至少一項；
    pdf、url、from_kb、zotero_item 互斥。"""

    topic: Optional[str] = None
    pdf: Optional[Path] = None
    url: Optional[str] = None
    from_kb: Optional[int] = None
    zotero_item: Optional[str] = None  # Zotero item key / zotero://select 連結 / citekey
    content: Optional[str] = None  # 直接提供的原始內容（呼叫端已抽取）
    zotero_note: bool = False  # 生成後把簡報摘要存成該書目的 Zotero 子筆記（需 zotero_item）

    style: SlideStyle = SlideStyle.modern_academic
    detail: DetailLevel = DetailLevel.standard
    language: Language = Language.chinese
    slide_count: int = Field(15, ge=3, le=60)
    output_format: OutputFormat = OutputFormat.markdown
    output_path: Optional[Path] = None

    provider: str = "auto"
    model: Optional[str] = None
    selection_strategy: str = "balanced"
    custom_requirements: Optional[str] = None  # 直接內容；檔案載入是 CLI 層的事

    @model_validator(mode="after")
    def _check_sources(self):
        exclusive = [
            s for s in (self.pdf, self.url, self.from_kb, self.zotero_item) if s is not None
        ]
        if len(exclusive) > 1:
            raise ValueError("pdf、url、from_kb、zotero_item 只能擇一使用")
        if not any((self.topic, self.pdf, self.url, self.from_kb, self.zotero_item, self.content)):
            raise ValueError("請提供內容來源：topic、pdf、url、from_kb、zotero_item 或 content")
        if self.zotero_note and not self.zotero_item:
            raise ValueError("zotero_note 需要 zotero_item（才知道筆記要掛在哪個書目下）")
        return self


class SlideResult(BaseModel):
    output_files: List[str]
    topic: str
    slide_count: int
    style: str
    detail: str
    language: str
    output_format: str
    provider_used: str
    model_used: Optional[str] = None
    preview: str = ""
    zotero_item_key: Optional[str] = None
    zotero_note_key: Optional[str] = None  # zotero_note=True 時寫入的子筆記 key
    zotero_note_updated: bool = False      # True = 覆寫了上次生成、未被編輯的筆記
    warnings: List[str] = []


class ZettelRequest(BaseModel):
    """Zettel 卡片生成請求。內容來源：pdf / url / from_kb 恰一項。"""

    pdf: Optional[Path] = None
    url: Optional[str] = None
    from_kb: Optional[int] = None

    detail: DetailLevel = DetailLevel.standard
    language: Language = Language.chinese
    domain: str = "Research"
    cite_key: Optional[str] = None  # 明確指定時優先使用
    slides_content: Optional[str] = None
    custom_requirements: Optional[str] = None

    add_to_kb: bool = True
    force: bool = False
    cross_link: bool = False
    embed: bool = True
    ground: bool = True  # 生成端 grounding gate：核心無法逐字回溯原文則抹除；CJK 定位不到則隔離

    provider: str = "auto"
    model: Optional[str] = None
    selection_strategy: str = "balanced"
    output_dir: Optional[Path] = None

    @model_validator(mode="after")
    def _check_sources_and_kb(self):
        sources = [s for s in (self.pdf, self.url, self.from_kb) if s is not None]
        if len(sources) != 1:
            raise ValueError("內容來源：pdf、url、from_kb 必須恰好提供一項")
        if self.cross_link and not self.add_to_kb:
            raise ValueError("cross_link 需要知識庫支援，不能與 add_to_kb=False 併用")
        if not self.add_to_kb:
            # 嵌入依附於入庫流程；不入庫時自動關閉
            self.embed = False
        return self


class ZettelResult(BaseModel):
    output_dir: str
    index_file: str
    card_files: List[str]
    card_count: int
    cite_key: str
    provider_used: str
    kb_added: int = 0
    kb_skipped: int = 0
    embedded: int = 0
    grounded: int = 0   # 通過 grounding 而寫入的正常卡片數
    erased: int = 0     # grounding 定位不到而抹除的卡片數
    flagged: int = 0    # CJK 不可驗證、隔離待審的卡片數
    warnings: List[str] = []


class HighlightGuideRequest(BaseModel):
    """畫線候選提示請求：列出值得在 Zotero reader 畫線的原文段落。

    來源：pdf 或 zotero_item 恰一項。zotero_note=True 時把提示存成 Zotero 子筆記，
    閱讀時可在 reader 側欄對照。
    """

    pdf: Optional[Path] = None
    zotero_item: Optional[str] = None
    language: Language = Language.chinese
    max_candidates: int = Field(20, ge=3, le=60)
    zotero_note: bool = False
    output_path: Optional[Path] = None
    custom_requirements: Optional[str] = None

    provider: str = "auto"
    model: Optional[str] = None
    selection_strategy: str = "balanced"

    @model_validator(mode="after")
    def _check_sources(self):
        if (self.pdf is None) == (self.zotero_item is None):
            raise ValueError("內容來源：pdf、zotero_item 必須恰好提供一項")
        if self.zotero_note and not self.zotero_item:
            raise ValueError("zotero_note 需要 zotero_item")
        return self


class HighlightCandidate(BaseModel):
    quote: str            # 原文 raw span（grounding 後）
    page: Optional[int] = None
    category: str = ""
    reason: str = ""
    verdict: str = ""     # grounding verdict


class HighlightGuideResult(BaseModel):
    output_file: Optional[str] = None
    topic: str
    candidates: List[HighlightCandidate]
    erased: int = 0       # 原文定位不到而丟棄的候選數
    provider_used: str
    zotero_item_key: Optional[str] = None
    zotero_note_key: Optional[str] = None
    zotero_note_updated: bool = False
    warnings: List[str] = []


class ZoteroCardsRequest(BaseModel):
    """依 Zotero reader 的實際畫線與筆記生成卡片（不經 LLM 改寫原文）。"""

    zotero_item: str
    output_dir: Optional[Path] = None   # 預設 output/zotero_cards/{citekey}/；可直接指向 vault 暫存區
    cite_key: Optional[str] = None      # 覆寫自動解析的 citekey
    annotation_types: List[str] = ["highlight", "underline", "note", "text"]
    colors: Optional[List[str]] = None  # 只取這些顏色（名稱如 yellow 或 hex）；None = 全部
    color_labels: Dict[str, str] = {}   # 顏色 → 語意標籤，如 {"yellow": "claim"}
    force: bool = False                 # 覆寫已存在的卡片（預設保留人已編輯的檔案）


class ZoteroCardsResult(BaseModel):
    output_dir: str
    index_file: str
    card_files: List[str]
    created: int = 0
    updated: int = 0
    skipped: int = 0       # 已存在而保留的卡片
    cite_key: str
    zotero_item_key: str
    title: str = ""
    orphans: List[str] = []  # 目錄中有、但 Zotero 已無對應標注的卡片
    warnings: List[str] = []


class ProviderStatus(BaseModel):
    name: str  # google / openai / anthropic / ollama
    display_name: str
    available: bool
    message: str


class ProviderReport(BaseModel):
    providers: List[ProviderStatus]
    recommended: Optional[str] = None
    env_file_exists: bool = True


class OptionCatalog(BaseModel):
    """風格 / 詳細程度 / 語言目錄（鍵 → 繁中說明），來源為 academic_styles.yaml"""

    slide_styles: dict
    detail_levels: dict
    languages: dict
