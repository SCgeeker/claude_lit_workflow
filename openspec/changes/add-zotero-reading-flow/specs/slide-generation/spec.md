# slide-generation Spec Delta

## ADDED Requirements

### Requirement: 由 Zotero 書目生成並回寫簡報摘要
`SlideRequest` MUST 接受 `zotero_item`（與 pdf / url / from_kb 互斥），由 Zotero 取得本機 PDF 與書目標題作為來源。`zotero_note=True`（需 `zotero_item`）時，生成後 MUST 把簡報摘要轉成 HTML 存成該書目子筆記，加 `claude-lit/summary` 標籤，並於 `SlideResult.zotero_note_key` 回報。

#### Scenario: 存成 Zotero 筆記
- **WHEN** 以 `zotero_item="ABCD1234", zotero_note=True` 生成
- **THEN** PDF 取自 Zotero 附件、`SlideResult.zotero_note_key` 為新筆記 key

#### Scenario: zotero_note 缺書目
- **WHEN** 只給 `topic` 與 `zotero_note=True`
- **THEN** request 驗證失敗
