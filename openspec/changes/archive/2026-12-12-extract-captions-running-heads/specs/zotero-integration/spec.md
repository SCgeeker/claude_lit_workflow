# zotero-integration Spec Delta

## MODIFIED Requirements

### Requirement: 旁文不切斷正文
抽取 PDF 文字時，下列「旁文」MUST 移出正文：比正文主字級小的字（圖內文字、小字圖說、註腳）、圖表標題（獨佔一行的 Figure/Fig./Table 標籤，與其後同字型、同字級、行距一致的說明行）、跨頁重複的頁首頁尾（比對時忽略數字）。全文 MUST 為各頁正文依序相接，旁文接在**全文末**，因此跨頁的正文句子 MUST 保持連續。旁文 MUST 保留以供比對，頁碼對應 MUST 讓旁文回報原頁碼。標籤與說明同行、或以「Figure N」開頭的正文句子 MUST NOT 被當成圖表標題移走。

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
