## MODIFIED Requirements

### Requirement: 畫線候選提示
`generate_highlight_guide` MUST 對 LLM 提出的每段候選以 grounding checker 逐字比對 PDF 全文；verdict 為 erase 類者 MUST 丟棄，保留者 MUST 以原文 span 取代並標 PDF 頁序，結果的 `candidates` MUST 依原文順序。全數丟棄時 MUST 拋出 `LLMGenerationError`。`zotero_note=True` 時 MUST 存成書目子筆記並加 `claude-lit/highlight-guide` 標籤。有摘要時，輸出 MUST 先列標好角色的摘要，再依角色列候選並標明對應的摘要句；沒有摘要時 MUST 依頁碼列出並註明候選直接由全文挑選。

#### Scenario: 杜撰候選被丟棄
- **WHEN** LLM 輸出三段候選，其中一段不在原文
- **THEN** 結果保留兩段、`erased == 1`，每段標有頁碼

#### Scenario: 沒有摘要的文件
- **WHEN** PDF 找不到摘要，且沒有 Zotero 摘要
- **THEN** 候選由全文挑選、依頁碼列出，`warnings` 註明找不到摘要

## ADDED Requirements

### Requirement: 摘要只當畫線候選的線索
系統 MUST 先以 Zotero 摘要欄位比對 PDF 前三頁的正文與旁文定位摘要，不成功時再於正文找連續的結構式標題（背景或目的開頭、三個以上不同角色、有冒號），最後找獨立的 Abstract／摘要標題。定位到的摘要 MUST 從送給 LLM 的可選範圍與逐字比對範圍移除，且 MUST NOT 改變其他文字的頁碼對應。只在摘要出現的候選 MUST 捨棄並計入 `from_abstract`。無法定位但 Zotero 有摘要時，MUST 以它為線索、捨棄與它字句相同的候選並警告；書目有多個 PDF 時 MUST NOT 把整本書的摘要當成章節的線索。

#### Scenario: 候選抄自摘要
- **WHEN** LLM 選了一句只在摘要出現的句子
- **THEN** 該候選被捨棄，`from_abstract == 1`

#### Scenario: 內文與摘要字句相同
- **WHEN** 候選的字句同時出現在摘要與結果段
- **THEN** 候選保留，頁碼為結果段所在頁

#### Scenario: 側欄與摘要逐行交錯
- **WHEN** 首頁側欄的編輯與收稿資訊在抽取文字中插在摘要各行之間
- **THEN** 摘要仍被定位並移除，內文句子不受影響

#### Scenario: 標題在側欄、摘要在主欄
- **WHEN** 沒有 Zotero 摘要，ABSTRACT 標題被抽成旁文，主欄依序有 `Purpose:`、`Method:`、`Results:`、`Conclusion:`
- **THEN** 主欄的摘要被定位並移除，各句沿用期刊標題的角色

### Requirement: 候選引文為完整句子
引文以小寫字母開頭、從句子中間開始時，系統 MUST 往前補到句首（不含章節標題）；附近找不到句首時 MUST 維持原樣。引文停在句子中間時，系統 MUST 去掉結尾剛開頭的殘句，或延伸到該句結束；附近找不到句尾時 MUST 維持原樣。西文引文後混有模型的中文說明時，MUST 只以說明之前的文字比對，定位不到即丟棄。

#### Scenario: 引文在句中截斷
- **WHEN** 候選停在「…than similar count」，原文該句尚未結束
- **THEN** 引文延伸到該句句點

#### Scenario: 漏抄句首
- **WHEN** 候選為「limitation of the RQ1…」，原文該句以「One limitation」開頭
- **THEN** 引文從「One limitation」開始

#### Scenario: 混入模型說明
- **WHEN** 候選為「英文原句 -> 中文說明」
- **THEN** 引文只留英文原句並標頁碼

### Requirement: 摘要角色標定與對應段落
摘要 MUST 逐句編號（A1、A2…）。摘要有兩個以上期刊標題時，各句 MUST 沿用該標題的角色；其餘由 LLM 在同一次呼叫標定，一句可有多個角色。候選 MUST 記錄對應的摘要句與所在段落；段落 MUST 優先取自 PDF 的章節標題，無法判定時才用 LLM 的判斷。候選不在該角色的優先段落時 MUST 保留並標示。沒有候選對應的摘要句 MUST 列出。

#### Scenario: 結構式摘要
- **WHEN** 摘要含 Background、Methods、Results、Conclusions 標題
- **THEN** 提示詞不要求標定，輸出標示原標題

#### Scenario: 來自其他段落的候選
- **WHEN** 支撐「結果」摘要句的候選位於 Discussion 標題之後
- **THEN** 候選保留，標示「討論（非優先段落）」

#### Scenario: 理論論文
- **WHEN** 摘要標定為問題、論據、主張
- **THEN** 候選依這些角色分組，不檢查優先段落

### Requirement: 摘要沒提到內容的名額
`extra_share`（預設 0.25）MUST 決定保留給摘要沒提到的內容的候選比例；標為「無」對應的候選超過名額時 MUST 捨去超出者並警告。沒有標明對應的候選 MUST 保留並另列，不計入此名額。

#### Scenario: 名額為 0
- **WHEN** 以 `extra_share=0` 執行，LLM 仍輸出一段對應為「無」的候選
- **THEN** 該候選被捨去，`warnings` 註明
