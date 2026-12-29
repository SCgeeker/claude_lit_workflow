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
    """投影片生成請求。內容來源：topic / pdf / url / from_kb / zotero_item / zotero_notes / content
    至少一項；pdf、url、from_kb、zotero_item、zotero_notes 互斥。

    以 Zotero 書目或筆記以外的來源生成已停止開發（功能照常）。"""

    topic: Optional[str] = None
    pdf: Optional[Path] = None
    url: Optional[str] = None
    from_kb: Optional[int] = None
    zotero_item: Optional[str] = None  # Zotero item key / zotero://select 連結 / citekey
    content: Optional[str] = None  # 直接提供的原始內容（呼叫端已抽取）
    zotero_note: bool = False  # 生成後存成 Zotero 子筆記（zotero_item：該書目；zotero_notes：第一個有書目的來源筆記所屬書目）
    zotero_notes: Optional[List[str]] = None  # Zotero 筆記 key（依序合併）；唯一來源，不讀 PDF；不修改來源筆記
    max_chars: Optional[int] = Field(None, ge=10000)  # Zotero 書目單次送進模型的上限；None = SLIDES_MAX_CHARS 或 120000

    style: SlideStyle = SlideStyle.modern_academic
    detail: DetailLevel = DetailLevel.comprehensive   # 2026-12-13 維護者：預設最詳細
    language: Language = Language.chinese
    slide_count: int = Field(15, ge=3, le=60)
    output_format: OutputFormat = OutputFormat.markdown
    output_path: Optional[Path] = None

    provider: str = "auto"
    model: Optional[str] = None
    selection_strategy: str = "balanced"
    custom_requirements: Optional[str] = None  # 直接內容；檔案載入是 CLI 層的事

    @property
    def from_zotero(self) -> bool:
        """以 Zotero 書目或筆記為來源（其餘來源已停止開發）。"""
        return bool(self.zotero_item or self.zotero_notes)

    @model_validator(mode="after")
    def _check_sources(self):
        if self.zotero_notes is not None:
            self.zotero_notes = [k.strip() for k in self.zotero_notes if k and k.strip()]
            if not self.zotero_notes:
                raise ValueError("zotero_notes 至少要有一則筆記")
            if self.content:
                raise ValueError("zotero_notes 不可與 content 併用")
        exclusive = [
            s for s in (self.pdf, self.url, self.from_kb, self.zotero_item, self.zotero_notes)
            if s is not None
        ]
        if len(exclusive) > 1:
            raise ValueError("pdf、url、from_kb、zotero_item、zotero_notes 只能擇一使用")
        if not any((self.topic, self.pdf, self.url, self.from_kb, self.zotero_item,
                    self.zotero_notes, self.content)):
            raise ValueError("請提供內容來源：topic、pdf、url、from_kb、zotero_item、zotero_notes 或 content")
        if self.zotero_note and not (self.zotero_item or self.zotero_notes):
            raise ValueError("zotero_note 需要 zotero_item 或 zotero_notes（才知道筆記要掛在哪個書目下）")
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
    zotero_attachment_key: Optional[str] = None   # 由 Zotero 書目產生時實際處理的 PDF 附件
    pdf_name: Optional[str] = None
    zotero_note_key: Optional[str] = None  # zotero_note=True 時寫入的子筆記 key（掛在 zotero_item_key 書目下）
    zotero_note_updated: bool = False      # True = 覆寫了上次生成、未被編輯的筆記
    zotero_source_notes: List[str] = []    # 由筆記產生時使用的筆記 key
    batches: int = 1                       # 長論文分批處理的批數（1 = 未分批）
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
    # 候選以摘要為線索；保留給摘要沒提到的內容（定義、限制、理論對比）的名額比例
    extra_share: float = Field(0.25, ge=0, le=1)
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


class AbstractSentence(BaseModel):
    """摘要的一句：畫線候選的線索。"""

    id: str               # A1、A2…
    text: str
    label: str = ""       # 期刊原有的標題（Background、Results…）
    roles: List[str] = []
    supported: bool = False   # 有候選對應到這一句


class HighlightCandidate(BaseModel):
    quote: str            # 原文 raw span（grounding 後）
    page: Optional[int] = None
    category: str = ""
    reason: str = ""
    verdict: str = ""     # grounding verdict
    refs: Optional[List[str]] = None   # 對應的摘要句；[] = 摘要沒提到；None = 沒有標明
    role: str = ""                     # 所屬的摘要角色（背景／目的／方法／結果／結論…）
    section: str = ""                  # 所在的內文段落（引言／方法／結果／討論）
    off_section: bool = False          # 不在該角色的優先段落


class HighlightGuideResult(BaseModel):
    output_file: Optional[str] = None
    topic: str
    candidates: List[HighlightCandidate]
    erased: int = 0       # 原文定位不到而丟棄的候選數
    from_abstract: int = 0   # 抄自摘要而丟棄的候選數
    abstract: List[AbstractSentence] = []   # 作為線索的摘要；空 = 沒有摘要，由全文挑選
    provider_used: str
    zotero_item_key: Optional[str] = None
    zotero_attachment_key: Optional[str] = None   # 實際處理的 PDF 附件
    pdf_name: Optional[str] = None
    zotero_note_key: Optional[str] = None
    zotero_note_updated: bool = False
    warnings: List[str] = []


class NotesSummaryRequest(BaseModel):
    """筆記轉摘要：只根據使用者的 Zotero 筆記（畫線引文與自己的註解）寫摘要，不讀 PDF。

    每個重點附逐字引文；引文對不上來源筆記的重點會被捨棄。zotero_note=True 時存成
    第一個有書目的來源筆記所屬書目的子筆記（標籤 claude-lit/notes-slides）。
    """

    zotero_notes: List[str] = Field(..., min_length=1)
    zotero_note: bool = False
    output_path: Optional[Path] = None
    language: Language = Language.chinese
    custom_requirements: Optional[str] = None

    provider: str = "auto"
    model: Optional[str] = None
    selection_strategy: str = "balanced"


class SummaryQuote(BaseModel):
    text: str                       # 來源筆記的原文 span（逐字比對後）
    source: str = ""                # 出處（作者 (年份). 題名；獨立筆記為筆記標題）
    page: Optional[str] = None      # 頁碼標籤；讀者自己寫的筆記沒有頁碼時為 None
    kind: str = "highlight"         # highlight（畫線）／note（讀者自己寫的筆記）／ai（本工具產生的筆記）
    note_key: str = ""
    comment: str = ""               # 讀者在這條畫線旁寫的註解（程式逐字附上，不經模型）
    short: str = ""                 # 短出處：作者 (年份)
    paper: str = ""                 # 所屬書目 key（獨立筆記為筆記 key）


class SummaryPoint(BaseModel):
    number: int
    paraphrase: str
    quotes: List[SummaryQuote]
    paper: str = ""                 # 所屬論文（第一段引文的出處）
    # 轉述核對：passed（通過）／rewritten（不符、重寫後通過）／omitted（仍不符，轉述已略去）／
    # unchecked（核對失敗，未經核對）
    check: str = "unchecked"
    check_reason: str = ""          # 不符或未核對的原因


class SummaryComparison(BaseModel):
    text: str
    basis: List[int]                # 依據的重點編號
    check: str = "unchecked"        # passed／unchecked（不符的比較直接捨棄）


class NotesSummaryResult(BaseModel):
    output_file: str
    topic: str
    points: List[SummaryPoint]
    comparisons: List[SummaryComparison] = []
    uncovered: List[str] = []
    unused: List[SummaryQuote] = [] # 模型沒採用的畫線與筆記（程式列在最後，註解不遺失）
    no_comparison: bool = False     # 多篇論文但沒有涵蓋兩篇以上的比較
    dropped: int = 0                # 引文對不上來源筆記而捨棄的重點數
    checked: int = 0                # 轉述核對通過的重點數（含重寫後通過）
    rewritten: int = 0              # 核對不符、重寫後通過的重點數
    omitted: int = 0                # 重寫後仍不符、略去轉述的重點數
    unchecked: int = 0              # 核對失敗、未經核對的重點數
    comparisons_dropped: int = 0    # 核對不符或依據已略去而捨棄的比較數
    excerpts: int = 0               # 來源筆記中的摘錄數（畫線＋讀者筆記段落）
    provider_used: str
    zotero_item_key: Optional[str] = None
    zotero_note_key: Optional[str] = None
    zotero_note_updated: bool = False
    zotero_source_notes: List[str] = []
    warnings: List[str] = []


class ZoteroCardsRequest(BaseModel):
    """依 Zotero reader 的實際畫線與筆記生成卡片（不經 LLM 改寫原文）。"""

    zotero_item: str
    output_dir: Optional[Path] = None   # 預設 output/zotero_cards/{citekey}/；可直接指向 vault 暫存區
    cite_key: Optional[str] = None      # 覆寫自動解析的 citekey
    annotation_types: List[str] = ["highlight", "underline", "note", "text"]
    colors: Optional[List[str]] = None  # 只取這些顏色（名稱如 yellow 或 hex）；None = 全部
    color_labels: Dict[str, str] = {}   # 顏色 → 語意標籤，如 {"yellow": "claim"}
    force: bool = False                 # 覆寫已存在的卡片；vault profile 下也以原編號重新輸出已交付的卡片
    profile: Optional[str] = None       # vault 輸出 profile（config/vault_profiles.yaml）；None = default


class ZoteroCardsResult(BaseModel):
    output_dir: str
    index_file: str
    card_files: List[str]
    created: int = 0
    updated: int = 0
    skipped: int = 0       # 已存在而保留的卡片
    delivered: int = 0     # 已編號、但卡片不在輸出資料夾（已複製到 vault 後移走），未重建
    new_cards: List[str] = []   # 本次新編號的卡片名稱（{citekey}-NNN）
    updated_cards: List[str] = []   # Zotero 改過、卡片未被人改過 → 以原編號重寫
    recopy: List[str] = []          # Zotero 改過、卡片已移出輸出資料夾 → 重新輸出，需重新複製到 vault
    conflicts: List[str] = []       # Zotero 改過、但卡片被人改過 → 未覆寫
    staging: bool = False       # 輸出在暫存區（專案 output/），需由人複製到 vault
    numbering_file: Optional[str] = None  # 卡片編號紀錄檔
    cite_key: str
    zotero_item_key: str
    zotero_attachment_key: Optional[str] = None   # 只轉該 PDF 的畫線時
    pdf_name: Optional[str] = None
    title: str = ""
    orphans: List[str] = []  # 目錄中有、但 Zotero 已無對應標注的卡片
    warnings: List[str] = []
    profile: str = "default"
    open_uri: Optional[str] = None  # obsidian:// 連結（profile 設有 vault 名稱時）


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
