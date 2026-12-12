# -*- coding: utf-8 -*-
"""claude_lit_workflow 核心 API

CLI 與 MCP server 共用的可程式化介面。
"""

from .errors import (
    CiteKeyMissingError,
    ConfigError,
    ExtractionError,
    LitWorkflowError,
    LLMGenerationError,
    ProviderUnavailableError,
    SourceNotFoundError,
    ZoteroError,
)
from .models import (
    DetailLevel,
    HighlightCandidate,
    HighlightGuideRequest,
    HighlightGuideResult,
    Language,
    OptionCatalog,
    OutputFormat,
    ProviderReport,
    ProviderStatus,
    SlideRequest,
    SlideResult,
    SlideStyle,
    ZettelRequest,
    ZettelResult,
    ZoteroCardsRequest,
    ZoteroCardsResult,
)
from .guide import GuideResult, build_usage_guide, suggest_command
from .progress import ProgressCallback, ProgressEvent
from .prompts import render_slides_prompt, render_zettel_prompt
from .providers import check_providers, list_options
from .slides import generate_slides
from .zettel import generate_zettel
from .zotero import generate_highlight_guide, generate_zotero_cards

__all__ = [
    "generate_slides",
    "generate_zettel",
    "generate_highlight_guide",
    "generate_zotero_cards",
    "check_providers",
    "list_options",
    "build_usage_guide",
    "suggest_command",
    "GuideResult",
    "render_slides_prompt",
    "render_zettel_prompt",
    "CiteKeyMissingError",
    "ConfigError",
    "ExtractionError",
    "LitWorkflowError",
    "LLMGenerationError",
    "ProviderUnavailableError",
    "SourceNotFoundError",
    "DetailLevel",
    "Language",
    "OptionCatalog",
    "OutputFormat",
    "ProviderReport",
    "ProviderStatus",
    "SlideRequest",
    "SlideResult",
    "SlideStyle",
    "ZettelRequest",
    "ZettelResult",
    "ZoteroError",
    "HighlightCandidate",
    "HighlightGuideRequest",
    "HighlightGuideResult",
    "ZoteroCardsRequest",
    "ZoteroCardsResult",
    "ProgressCallback",
    "ProgressEvent",
]
