## MODIFIED Requirements

### Requirement: 畫線候選提示
`generate_highlight_guide` MUST 對 LLM 提出的每段候選以 grounding checker 逐字比對 PDF 全文；verdict 為 erase 類者 MUST 丟棄，保留者 MUST 以原文 span 取代並標 PDF 頁序，結果的 `candidates` MUST 依原文順序。全數丟棄時 MUST 拋出 `LLMGenerationError`。`zotero_note=True` 時 MUST 存成書目子筆記並加 `claude-lit/highlight-guide` 標籤。有摘要時，輸出 MUST 先列標好角色的摘要，再依角色列候選並標明對應的摘要句；沒有摘要時 MUST 依頁碼列出並註明候選直接由全文挑選。

#### Scenario: 杜撰候選被丟棄
- **WHEN** LLM 輸出三段候選，其中一段不在原文
- **THEN** 結果保留兩段、`erased == 1`，每段標有頁碼

#### Scenario: 沒有摘要的文件
- **WHEN** PDF 找不到摘要，且沒有 Zotero 摘要
- **THEN** 候選由全文挑選、依頁碼列出，`warnings` 註明找不到摘要

### Requirement: 旁文不切斷正文
抽取 PDF 文字時，下列「旁文」MUST 移出正文：比正文主字級小的字（圖內文字、小字圖說、註腳）、圖表標題（獨佔一行的 Figure/Fig./Table 標籤，與其後同字型、同字級、行距一致的說明行）、腳註（短的水平分隔線以下、以對齊分隔線左端的上標標號開頭的文字，不論字級）、跨頁重複的頁首頁尾（比對時忽略數字）。全文 MUST 為各頁正文依序相接，旁文接在**全文末**，因此跨頁的正文句子 MUST 保持連續。旁文 MUST 保留以供比對，頁碼對應 MUST 讓旁文回報原頁碼。標籤與說明同行、或以「Figure N」開頭的正文句子 MUST NOT 被當成圖表標題移走。

#### Scenario: 小字圖說插在正文句子中間
- **WHEN** 頁面正文兩行之間插入一行字級較小的圖說
- **THEN** 抽取結果中正文兩行相連，圖說接在全文正文之後

#### Scenario: 全頁字級一致且無圖表標題與頁首時不改變抽取
- **WHEN** 頁面所有文字字級相同，且沒有圖表標題與跨頁重複的頁首頁尾
- **THEN** 抽取結果與直接抽取相同

#### Scenario: 跨頁句被頁首與同字級圖說隔開
- **WHEN** 一句話從第 1 頁底跨到第 2 頁，第 2 頁開頭依序是頁首、獨立一行的「Figure 2」、同字級斜體說明
- **THEN** 該句在全文中連續，以它為候選時 verdict 為 EXACT、頁碼為 1

#### Scenario: Figure N 開頭的正文不被移走
- **WHEN** 正文有一行以「Figure 3 illustrates」開頭
- **THEN** 該行留在正文中

#### Scenario: 旁文頁碼
- **WHEN** 查詢第 2 頁圖說在全文中的位置所屬頁碼
- **THEN** 回傳 2

#### Scenario: 同字級腳註插在跨頁句子中間
- **WHEN** 句子從第 1 頁底跨到第 2 頁，第 1 頁頁底有分隔線與以上標「4」開頭、字級與正文相同的腳註
- **THEN** 該句在全文中連續，腳註接在全文正文之後

#### Scenario: 表格線不當成腳註分隔線
- **WHEN** 水平線寬度超過所在區域的一半，或線下文字不以上標標號開頭
- **THEN** 線下文字留在正文

### Requirement: 候選解析容錯
解析畫線候選時，區塊中第一個欄位標籤之前的無標籤文字，在該區塊沒有「原文」欄時 MUST 視為原文。含「候選」的 `===…===` MUST 視為區塊分隔，不論是否夾在粗體、編號或同一行內容之間；其他文字的 `===任意文字===` 須獨立成行才算分隔（只有等號的行不算）；`===END===` 之後的文字 MUST NOT 視為候選；標籤前 MUST 容許 1–2 個雜字；「原文」標籤後 MUST 容許最多 4 個雜字。同一區塊再次出現已填過的欄位時 MUST 從該處拆成新的一段，不得覆寫前一段。解析出的段數與區塊數不同時，系統 MUST 在結果的 `warnings` 回報區塊數與解析數，不得靜默丟棄或拆分。「原文」漏了冒號、接在上一段理由的同一行，或中文理由後直接接一整行西文引文時，MUST 視為新的一段。以原文起頭的區塊中，沒有原文的殘段 MUST 捨棄，MUST NOT 把它的類型與理由配給下一段。

#### Scenario: 只有第一段標「原文：」
- **WHEN** 模型輸出三個區塊，只有第一個寫「原文：」，另兩個直接寫引文
- **THEN** 三段都被解析為候選

#### Scenario: 有區塊無法解析
- **WHEN** 四個區塊中有一個只有類型與理由、沒有任何引文
- **THEN** 解析出三段，`warnings` 含「4 個候選區塊，只解析出 3 段」

#### Scenario: 寫錯的分隔線
- **WHEN** 兩段之間的分隔線寫成 `===Locate===`
- **THEN** 解析為兩段，各自的類型與理由不互相覆蓋

#### Scenario: 標籤有雜字
- **WHEN** 引文標籤寫成 `原文D：`
- **THEN** 引文不含 `原文D：`，從原句開頭起算

#### Scenario: 漏了分隔線
- **WHEN** 一個區塊內出現兩次「原文：」
- **THEN** 拆成兩段，`warnings` 註明有區塊被拆分

#### Scenario: 寬鬆的候選分隔線
- **WHEN** 分隔線寫成 `**===候選===**`、`===候選=== 1`、`===候選=== 原文：…`（同一行）或以 CRLF 換行
- **THEN** 解析結果與標準格式相同

#### Scenario: 結尾說明
- **WHEN** 最後一段之後有 `===END===` 與說明文字
- **THEN** 說明文字不被當成候選

#### Scenario: 原文漏冒號
- **WHEN** 三段候選之間沒有分隔線，第二段寫成「原文This is…」
- **THEN** 解析為三段，各段的理由與自己的引文相配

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

### Requirement: 參考文獻不作候選
正文中的參考文獻 MUST 從送給 LLM 的可選範圍與逐字比對範圍移除；其後的附錄 MUST 保留。抄自參考文獻的候選（含中文書目）MUST 丟棄，MUST NOT 以「頁碼未定」保留。

#### Scenario: 中文書目條目
- **WHEN** LLM 選了含中文篇名的參考文獻條目
- **THEN** 該候選計入 `erased`，不出現在結果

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
