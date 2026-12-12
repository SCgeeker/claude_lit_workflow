# 待辦：Zotero–Obsidian 工作流

尚未成案的項目。成案時另開 `openspec/changes/<name>/`，並從這裡移除。

- [ ] **供應商錯誤被最後備援蓋掉**：多個 LLM 供應商依序失敗時，只顯示最後一個的錯誤，看不到真正原因（例：主要供應商額度用盡，畫面卻顯示備援模型已停用）。應列出每個供應商各自的錯誤。
- [ ] **NVIDIA 預設模型已停用**：`meta/llama-3.1-8b-instruct` 自 2026-08-26 起回傳 410。需更換預設模型，並同步更新文件。
- [ ] **Zotero 筆記的 LaTeX 不會自動轉成數學式**：簡報寫回 Zotero 子筆記後，算式仍是 LaTeX 原始碼，須手動轉換。

已成案：PDF 版面抽取（欄序、斷字與黏字）→ `changes/layout-aware-extraction/`
