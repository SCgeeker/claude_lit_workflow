# Tasks

- [x] 1. `integrations/zotero_client.py`：Local API 讀取、子筆記寫入（local key / Web API）、citekey 解析、PDF 路徑、`authorize`
- [x] 2. 1a：`SlideRequest.zotero_item/zotero_note`、`generate_slides` 存 Zotero 筆記、`slides --zotero --zotero-note`
- [x] 3. 1b：`highlight_guide_template.jinja2`、`generate_highlight_guide`（逐頁抽取 + grounding + 頁序）、`zotero-lit highlights`
- [x] 4. 1c：卡片／索引模板、`generate_zotero_cards`（冪等、保留人編輯、orphans）、`zotero-lit cards`
- [x] 5. MCP tools `zotero_highlight_guide` / `zotero_annotation_cards`
- [x] 6. 單元測試 `tests/unit/test_zotero.py`（假 Local API）
- [x] 7. README（中英）、`.env.example`、CHANGELOG
- [ ] 8. 使用者在本機 Zotero 實測（Local API 開啟、寫入金鑰、三篇論文試跑）
- [ ] 9. 實測後 archive，deltas 併入 live specs
