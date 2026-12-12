# mcp-server Spec Delta

## ADDED Requirements

### Requirement: Zotero tools
MCP server MUST 提供 `zotero_highlight_guide` 與 `zotero_annotation_cards` tools，`generate_slides` MUST 接受選填 `zotero_item`、`zotero_note`。tools 僅透傳至核心 API。

#### Scenario: tool 列表
- **WHEN** client 列出 tools
- **THEN** 含 `zotero_highlight_guide` 與 `zotero_annotation_cards`
