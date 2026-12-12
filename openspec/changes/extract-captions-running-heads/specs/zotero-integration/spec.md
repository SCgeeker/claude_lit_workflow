# zotero-integration Spec Delta

## ADDED Requirements

### Requirement: 圖表標題與頁首頁尾移出正文
抽取 PDF 文字時，系統 MUST 把圖表標題（獨佔一行的 Figure/Fig./Table 標籤，與其後同字型、同字級、行距一致的說明行）及跨頁重複的頁首頁尾（忽略數字）移出正文。全文 MUST 為各頁正文依序相接，旁文接在全文末。頁碼對應 MUST 讓旁文仍回報原頁碼。標籤與說明同行、或以「Figure N」開頭的正文句子 MUST NOT 被移走。

#### Scenario: 跨頁句被頁首與同字級圖說隔開
- **WHEN** 一句話從第 1 頁底跨到第 2 頁，第 2 頁開頭依序是頁首、獨立一行的「Figure 2」、同字級斜體說明
- **THEN** 該句在全文中連續，以它為候選時 verdict 為 EXACT、頁碼為 1

#### Scenario: Figure N 開頭的正文不被移走
- **WHEN** 正文有一行以「Figure 3 illustrates」開頭
- **THEN** 該行留在正文中

#### Scenario: 旁文頁碼
- **WHEN** 查詢第 2 頁圖說在全文中的位置所屬頁碼
- **THEN** 回傳 2
