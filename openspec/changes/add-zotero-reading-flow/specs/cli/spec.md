# cli Spec Delta

## ADDED Requirements

### Requirement: Zotero 指令
`uv run slides` MUST 提供 `--zotero ITEM` 與 `--zotero-note`。系統 MUST 提供 `uv run zotero-lit`，子指令 `auth`（申請 Zotero 10+ local API 寫入金鑰）、`highlights`（畫線候選提示，`--note` 存成 Zotero 筆記）、`cards`（由標注生成卡片，`--out`、`--colors`、`--color-label`、`--force`）。CLI 僅組 request 並呈現結果。

#### Scenario: --zotero-note 缺 --zotero
- **WHEN** 執行 `uv run slides --zotero-note`
- **THEN** 參數錯誤結束
