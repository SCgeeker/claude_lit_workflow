# zotero-integration Spec Delta

## ADDED Requirements

### Requirement: 候選解析容錯
解析畫線候選時，區塊中第一個欄位標籤之前的無標籤文字，在該區塊沒有「原文」欄時 MUST 視為原文。解析出的段數少於 `===候選===` 區塊數時，系統 MUST 在結果的 `warnings` 回報區塊數與解析數，不得靜默丟棄。

#### Scenario: 只有第一段標「原文：」
- **WHEN** 模型輸出三個區塊，只有第一個寫「原文：」，另兩個直接寫引文
- **THEN** 三段都被解析為候選

#### Scenario: 有區塊無法解析
- **WHEN** 四個區塊中有一個只有類型與理由、沒有任何引文
- **THEN** 解析出三段，`warnings` 含「4 個候選區塊，只解析出 3 段」
