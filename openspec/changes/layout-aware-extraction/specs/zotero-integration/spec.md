# zotero-integration Spec Delta

## ADDED Requirements

### Requirement: 依頁面版面決定閱讀順序
抽取 PDF 文字時，系統 MUST 依每頁文字的幾何位置判定版面，MUST NOT 要求提供期刊名稱或文章類型。橫跨全頁的區塊（標題、摘要、全寬圖表與圖說）MUST 與分欄區域分開抽取，不得被欄間切斷。分欄區域 MUST 支援單欄、雙欄與三欄，並依由左至右、欄內由上至下的順序輸出。左右欄基線未對齊 MUST NOT 使雙欄頁被判為單欄。

#### Scenario: 左右欄基線不對齊
- **WHEN** 雙欄頁的左右欄各行高度互相錯開
- **THEN** 先輸出完整左欄再輸出右欄，兩欄文字不逐行交錯

#### Scenario: 全寬摘要在雙欄正文之上
- **WHEN** 頁面上半為橫跨全頁的摘要，下半為雙欄正文
- **THEN** 摘要的句子保持連續，之後依序為左欄與右欄

#### Scenario: 三欄頁面
- **WHEN** 頁面正文排成三欄
- **THEN** 依左、中、右的順序輸出，各欄句子保持連續

#### Scenario: 單欄頁面
- **WHEN** 頁面為單欄，且含縮排清單或並排圖
- **THEN** 正文不被當成多欄切開

#### Scenario: 單欄頁上的圖內小字
- **WHEN** 單欄頁的圖內小字（座標軸刻度、圖例）排成並排的直行
- **THEN** 該頁仍判為單欄；欄數只依正文字級的文字判定

### Requirement: 排除非內文文字
系統 MUST 將出版平台附加的封面頁、下載浮水印、頁面側邊文字與稿件行號排除在正文之外，且 MUST NOT 改變其他頁的頁碼對應。

#### Scenario: 平台封面頁
- **WHEN** PDF 第 1 頁是出版平台封面，論文從第 2 頁開始
- **THEN** 正文不含封面文字，論文首頁的頁碼仍為 2，且 `warnings` 註明被排除的封面頁碼

#### Scenario: 論文首頁只含常見版權字樣
- **WHEN** 論文首頁只出現 `Permissions:`、`Downloaded from`、`Terms and Conditions` 這類論文首頁也常見的字樣
- **THEN** 該頁不判為封面，首頁正文照常輸出

#### Scenario: 兩頁式封面
- **WHEN** 封面之後的第 2 頁是平台的使用條款頁
- **THEN** 該頁同樣排除，論文頁碼不變

#### Scenario: 旋轉大字浮水印與正文行首重疊
- **WHEN** 頁緣的旋轉大字浮水印範圍與正文行首重疊
- **THEN** 只移走旋轉的字，正文的首字母完整保留

#### Scenario: 稿件行號
- **WHEN** 稿件每行左側有連續行號
- **THEN** 正文句子不夾入行號

### Requirement: 欄序異常警告
抽取結果疑似有欄序交錯時，系統 MUST 在結果的 `warnings` 列出受影響的頁碼。

#### Scenario: 無法可靠判定版面
- **WHEN** 某頁的版面無法可靠判定
- **THEN** 仍輸出該頁文字，且 `warnings` 含該頁頁碼

### Requirement: 未定稿警告
PDF 帶有未定稿標示（Accepted Article、Article in Press／校樣、bioRxiv／medRxiv preprint、Author Manuscript、arXiv 側邊章、Accepted Manuscript）時，系統 MUST 在 `warnings` 說明種類，並建議改用正式出版的 PDF。系統 MUST NOT 因此停止處理，因為有些 preprint 沒有正式版。比對時 MUST 容許旋轉文字逐字反序，且 MUST NOT 把授權聲明中的「Author Accepted Manuscript (AAM)」當成稿件標示。

#### Scenario: Accepted Article 稿件
- **WHEN** 兩頁以上帶有旋轉的「Accepted Article」浮水印
- **THEN** 照常輸出正文，`warnings` 建議改用正式出版的 PDF

#### Scenario: 授權聲明提到 AAM
- **WHEN** 首頁只在授權聲明中提到「any Author Accepted Manuscript (AAM) version」
- **THEN** 不發未定稿警告

### Requirement: 排除掃描檔
系統只處理可直接複製文字與插圖的 PDF。抽取前 MUST 檢查是否為掃描檔（含加了 OCR 文字層者）；是掃描檔時 MUST 停止處理並回報明確錯誤，MUST NOT 輸出品質不明的結果。判定取第 2 頁、中間頁、倒數第 2 頁，過半符合任一條件即為掃描檔：隱形文字（text render mode 3）占文字物件 ≥80%；或單一圖片覆蓋頁面 ≥80% 且該頁文字少於 200 字元。MUST NOT 只以「整頁大圖」判定。

#### Scenario: 加了 OCR 文字層的掃描檔
- **WHEN** PDF 每頁是整頁影像，文字全為隱形的 OCR 文字層
- **THEN** 抽取停止，錯誤訊息說明本工具只處理可直接複製文字的 PDF

#### Scenario: 有底圖的原生 PDF
- **WHEN** 原生 PDF 每頁有整頁底圖，但正文是可見文字
- **THEN** 照常抽取
