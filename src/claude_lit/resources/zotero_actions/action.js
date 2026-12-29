// claude-lit 右鍵動作（由 `uv run zotero-lit actions` 產生，請勿手改；要改設定請重新產生再匯入）
// 五個動作共用這份腳本，差別只在下面的 CONFIG。
const CONFIG = /*__CLAUDE_LIT_CONFIG__*/ {
  title: "claude-lit", action: "cards", mode: "batch", repo: "", uv: null, profile: "staging", openObsidian: false,
};

const Zotero = require("Zotero");
const LOG = "output/logs/zotero-actions.log";
const WRAP = 56;   // 彈窗每行最多顯示寬度（中文字算 2）

function buildArgs(keys) {
  if (CONFIG.action === "slides") return ["slides", "--zotero", keys[0], "--zotero-note", "--json"];
  if (CONFIG.action === "highlights") return ["zotero-lit", "highlights", keys[0], "--note", "--json"];
  if (CONFIG.action === "notes-summary") return ["zotero-lit", "notes-summary", ...keys, "--note", "--json"];
  const args = ["zotero-lit", "cards", ...keys, "--json"];
  if (CONFIG.profile) args.push("--profile", CONFIG.profile);
  return args;
}

// ── 環境 ─────────────────────────────────────────────────────────────────────
// 腳本執行環境不一定有這些全域物件；沒有就向 Zotero 主視窗取
const SCOPE = {
  ChromeUtils: typeof ChromeUtils !== "undefined" ? ChromeUtils : undefined,
  PathUtils: typeof PathUtils !== "undefined" ? PathUtils : undefined,
  IOUtils: typeof IOUtils !== "undefined" ? IOUtils : undefined,
  Services: typeof Services !== "undefined" ? Services : undefined,
  Ci: typeof Ci !== "undefined" ? Ci : undefined,
};
function chromeGlobal(name) {
  if (SCOPE[name]) return SCOPE[name];
  if (typeof globalThis !== "undefined" && globalThis[name]) return globalThis[name];
  try { return Zotero.getMainWindow()[name]; } catch (e) { return undefined; }
}

function loadSubprocess() {
  return chromeGlobal("ChromeUtils").importESModule("resource://gre/modules/Subprocess.sys.mjs").Subprocess;
}

// Windows 上兩種啟動方式都只認反斜線的完整路徑（Zotero 10 以 PathUtils.isAbsolute 判斷）
const native = (p) => (Zotero.isWin ? p.replace(/\//g, "\\") : p);

function homeDir() {
  const PU = chromeGlobal("PathUtils");
  try { if (PU && PU.homeDir) return PU.homeDir; } catch (e) { /* 改用其他方式 */ }
  try {
    const S = chromeGlobal("Services");
    return S.dirsvc.get("Home", chromeGlobal("Ci").nsIFile).path;
  } catch (e) { return null; }
}

async function exists(p) {
  const IO = chromeGlobal("IOUtils");
  if (!IO) return null;           // 無法判斷
  try { return await IO.exists(p); } catch (e) { return false; }
}

// 回傳 { path } 或 { error, hint }。順序：--uv 指定 → 使用者資料夾 .local/bin → PATH
async function findUv() {
  const exe = Zotero.isWin ? "uv.exe" : "uv";
  if (CONFIG.uv) {
    const p = native(CONFIG.uv);
    if ((await exists(p)) === false) {
      return { error: "找不到指定的 uv", detail: p, hint: "重新產生：uv run zotero-lit actions --uv <uv 完整路徑>，再匯入" };
    }
    return { path: p };
  }
  const home = homeDir();
  const tried = [];
  if (home) {
    const PU = chromeGlobal("PathUtils");
    const p = native(PU ? PU.join(home, ".local", "bin", exe) : `${home}/.local/bin/${exe}`);
    tried.push(p);
    if (await exists(p)) return { path: p };
  }
  try {
    const p = await loadSubprocess().pathSearch(exe);
    if (p) return { path: p };
  } catch (e) { /* PATH 也沒有 */ }
  tried.push("系統 PATH");
  return {
    error: "找不到 uv",
    detail: "已找過：" + tried.join("、"),
    hint: "在終端機執行 where uv（macOS／Linux：which uv）取得路徑，再執行 uv run zotero-lit actions --uv <該路徑>，重新匯入",
  };
}

// 執行 CLI，回傳 { out, exitCode, error }。優先用 Mozilla Subprocess（取得結束碼），失敗再退回 Zotero 內建。
async function runCLI(uv, args) {
  // --no-sync：不在執行時重裝套件（常駐的 MCP server 可能鎖住 .venv 內的 exe）
  const full = ["--directory", native(CONFIG.repo), "run", "--no-sync", ...args];
  let primaryError = null;
  try {
    const proc = await loadSubprocess().call({
      command: uv,
      arguments: full,
      stderr: "stdout",            // 進度與結果同一管線，避免 stderr 塞滿卡住
      environment: { PYTHONUTF8: "1" },
      environmentAppend: true,
    });
    let out = "", chunk;
    while ((chunk = await proc.stdout.readString())) out += chunk;
    const { exitCode } = await proc.wait();
    return { out, exitCode, error: null };
  } catch (e) {
    primaryError = "Subprocess：" + e;
    Zotero.debug("[claude-lit] " + primaryError + "；改用 Zotero.Utilities.Internal.subprocess");
  }
  try {
    const out = await Zotero.Utilities.Internal.subprocess(uv, full);
    return { out: out || "", exitCode: null, error: primaryError };
  } catch (e) {
    return { out: "", exitCode: null, error: primaryError + "；備援：" + e };
  }
}

function lastJSON(out) {
  for (const l of out.trim().split(/\r?\n/).reverse()) {
    if (l.startsWith("{")) {
      try { return JSON.parse(l); } catch (e) { /* 繼續往上找 */ }
    }
  }
  return null;
}

// ── 彈窗 ─────────────────────────────────────────────────────────────────────
const cw = (ch) => (/[ᄀ-ᅟ⺀-꓏가-힣豈-﫿︰-﹏＀-｠￠-￦]/.test(ch) ? 2 : 1);

// 依顯示寬度換行；路徑優先在分隔符號後斷開。續行縮排兩格。
function wrap(line, width = WRAP) {
  const out = [];
  let rest = String(line);
  let indent = "";
  const lead = (rest.match(/^ */) || [""])[0] + "  ";
  while (rest) {
    let w = 0, cut = rest.length, soft = -1;
    for (let i = 0; i < rest.length; i++) {
      w += cw(rest[i]);
      if (w > width - indent.length) { cut = i; break; }
      if ("\\/ ，、；：".includes(rest[i])) soft = i + 1;
    }
    if (cut < rest.length && soft > cut / 2) cut = soft;
    out.push(indent + rest.slice(0, cut));
    rest = rest.slice(cut);
    indent = lead;
  }
  return out.length ? out : [""];
}

// 「原因：路徑」拆成兩段
function splitPath(msg) {
  // 只認最後一個全形冒號後、以路徑開頭的部分（避免把網址或技術訊息當成路徑）
  const m = String(msg).match(/^(.*)：\s*((?:[A-Za-z]:[\\/]|\/(?!\/)|~[\\/])[^：]*)$/s);
  return m ? { reason: m[1], path: m[2] } : { reason: String(msg), path: null };
}

function popup(headline, lines, ms = 10000) {
  const pw = new Zotero.ProgressWindow({ closeOnClick: true });
  pw.changeHeadline(headline);
  for (const l of lines) for (const w of wrap(l)) pw.addDescription(w);
  pw.show();
  if (ms) pw.startCloseTimer(ms);
  return pw;
}

// 太長的技術細節只留開頭，完整內容在 log
function clip(text, max) {
  let w = 0;
  for (let i = 0; i < text.length; i++) {
    w += cw(text[i]);
    if (w > max) return text.slice(0, i) + "…";
  }
  return text;
}

function shortTitle(t, max = 16) {
  t = String(t || "");
  return t.length > max ? t.slice(0, max - 1) + "…" : t;
}

function describe(r, titles) {
  const name = shortTitle(titles[r.item] || r.title || r.topic || r.item);
  if (!r.ok) {
    const { reason, path } = splitPath(r.error || "未知錯誤");
    // 第一行只放書目與原因的第一句，其餘另起一行
    const m = reason.match(/^(.+?)[，,；;（(]/);
    const head = m ? m[1] : reason;
    const tail = reason.slice(head.length).replace(/^[，,；;]\s*/, "");
    const lines = [`✗ ${name}：${head}`];
    if (tail) lines.push("   " + clip(tail, 120));
    if (path) lines.push("   位置：" + path);
    if (r.hint) lines.push("   💡 " + r.hint);
    return lines;
  }
  const warns = (r.warnings || []).map(w => `   ⚠ ${w}`);
  const files = CONFIG.action === "notes-summary" && r.output_file ? ["   位置：" + r.output_file] : [];
  if (CONFIG.action === "cards") files.push(...cardLines(r));
  return [(warns.length ? "⚠ " : "✓ ") + name + "：" + summary(r), ...files, ...warns];
}

// 新卡編號：連續的合併成「001–003」
function numberRanges(names) {
  const nums = names.map(n => (String(n).match(/-(\d{3,})$/) || [])[1]).filter(Boolean);
  if (!nums.length) return names.join("、");
  const out = [];
  let a = nums[0], b = nums[0];
  for (const n of nums.slice(1).concat([null])) {
    if (n !== null && Number(n) === Number(b) + 1) { b = n; continue; }
    out.push(a === b ? a : `${a}–${b}`);
    if (n !== null) { a = n; b = n; }
  }
  return out.join("、");
}

function cardLines(r) {
  const lines = [];
  if (r.output_dir) lines.push("   位置：" + r.output_dir);
  if ((r.new_cards || []).length) lines.push("   新卡編號：" + numberRanges(r.new_cards));
  if ((r.updated_cards || []).length) lines.push("   隨 Zotero 更新：" + numberRanges(r.updated_cards));
  if ((r.recopy || []).length) lines.push("   需重新複製：" + numberRanges(r.recopy));
  if ((r.conflicts || []).length) lines.push("   衝突未覆寫：" + numberRanges(r.conflicts));
  const toCopy = [r.new_cards, r.updated_cards, r.recopy].some(a => (a || []).length);
  if (r.staging && toCopy) {
    lines.push("   💡 只把新卡、更新的卡與需重新複製的卡複製到 vault；主筆記若已編修，只更新卡片清單區，勿整檔覆蓋");
  }
  return lines;
}

function summary(r) {
  if (CONFIG.action === "cards") {
    const n = a => (a || []).length;
    return `新增 ${r.created}、保留 ${r.skipped}` + (r.delivered ? `、已交付 ${r.delivered}` : "")
      + (n(r.updated_cards) ? `、更新 ${n(r.updated_cards)}` : "")
      + (n(r.recopy) ? `、需重新複製 ${n(r.recopy)}` : "")
      + (n(r.conflicts) ? `、衝突 ${n(r.conflicts)}` : "")
      + (r.orphans && r.orphans.length ? "、孤兒 " + r.orphans.length : "");
  }
  if (CONFIG.action === "highlights") return `候選 ${r.candidate_count ?? "?"} 段，已存成筆記`;
  if (CONFIG.action === "notes-summary") {
    const n = (r.points || []).length;
    const check = [r.omitted ? `略去轉述 ${r.omitted}` : "", r.unchecked ? `未核對 ${r.unchecked}` : ""]
      .filter(Boolean).join("、");
    return `摘要 ${n} 個重點` + (r.dropped ? `（捨棄 ${r.dropped} 個）` : "")
      + (check ? `；${check}` : "") + (r.zotero_note_key ? "，已存成筆記" : "");
  }
  return (r.batches > 1 ? `分 ${r.batches} 批整理，` : "") + "摘要已存成筆記";
}

// ── 主流程 ───────────────────────────────────────────────────────────────────
function topLevel(it) {
  while (it && it.parentID) it = Zotero.Items.get(it.parentID);
  if (!it || !it.isRegularItem()) return null;
  if (it.libraryID !== Zotero.Libraries.userLibraryID) return null; // Local API 只讀「我的文庫」
  return it;
}

function isPDF(it) {
  return !!(it && typeof it.isPDFAttachment === "function" && it.isPDFAttachment());
}

// 選取的項目 → 要處理的對象：PDF 附件（含閱讀器中開啟的 PDF、PDF 上的畫線）只處理該 PDF，
// 其餘往上找書目。分章節的書（一個書目多個 PDF）因此能逐章處理，不會用到書目的第一個 PDF。
function targetOf(it) {
  if (it && typeof it.isAnnotation === "function" && it.isAnnotation() && it.parentID) {
    it = Zotero.Items.get(it.parentID);
  }
  if (isPDF(it) && it.parentID) return topLevel(it) ? it : null;
  return topLevel(it);
}

function targetTitle(t) {
  if (!isPDF(t)) return t.getField("title");
  const parent = topLevel(t);
  let name = "";
  try { name = t.attachmentFilename || t.getField("title"); } catch (e) { /* 沒有檔名 */ }
  return (parent ? parent.getField("title") : "") + (name ? `（${name}）` : "");
}

// 筆記轉摘要：只取「我的文庫」中的筆記，依選取順序
function noteTargets(list) {
  const seen = new Set();
  return list.filter(it => it && typeof it.isNote === "function" && it.isNote()
    && it.libraryID === Zotero.Libraries.userLibraryID && !seen.has(it.key) && seen.add(it.key));
}

function noteTitle(t) {
  try { return t.getNoteTitle(); } catch (e) { return null; }
}

async function run(targets, notices = []) {
  const keys = targets.map(t => t.key);
  const titles = {};
  for (const t of targets) {
    try { titles[t.key] = targetTitle(t); } catch (e) { /* 沒有標題就用 key */ }
  }
  if (CONFIG.action === "notes-summary" && keys.length) {
    // 多則筆記一次處理，結果以 key 串接為識別
    const first = noteTitle(targets[0]) || keys[0];
    titles[keys.join(",")] = keys.length > 1 ? `${first} 等 ${keys.length} 則筆記` : first;
  }
  if (!keys.length) {
    popup(CONFIG.title, ["沒有可處理的書目", "只支援「我的文庫」中的一般書目"]);
    return;
  }
  const uv = await findUv();
  if (!uv.path) {
    popup(CONFIG.title, ["✗ " + uv.error, uv.detail, "💡 " + uv.hint], 0);
    return;
  }
  const waiting = popup(CONFIG.title, [`處理 ${keys.length} 筆，完成後會再通知…`], 0);
  let res = null, out = "", exitCode = null, error = null;
  try {
    ({ out, exitCode, error } = await runCLI(uv.path, buildArgs(keys)));
    res = lastJSON(out);
  } catch (e) {
    error = String(e);
  }
  waiting.close();
  if (!res) {
    const lines = ["✗ 沒有收到結果"];
    if (error) lines.push("啟動錯誤：" + error);
    if (exitCode !== null) lines.push("結束碼：" + exitCode);
    lines.push("uv：" + uv.path);
    if (out) lines.push("輸出結尾：" + out.trim().slice(-200));
    // 動作以 uv run --no-sync 執行；更新程式碼後沒重建 .venv，舊的進入點會找不到模組
    if (/ModuleNotFoundError|No module named/.test(out || "")) {
      lines.push("💡 專案的 .venv 是舊版建的：關閉使用本專案的 MCP server 後，在專案資料夾執行 uv sync，再重試");
    }
    lines.push("詳見 " + LOG + "（在專案資料夾內）");
    popup(CONFIG.title, lines, 0);
    return;
  }
  const results = res.results || [res];
  const hasWarn = notices.length || results.some(r => (r.warnings || []).length);
  const lines = [...notices.map(n => "⚠ " + n), ...results.flatMap(r => describe(r, titles))];
  if (!res.ok) lines.push("完整訊息見 " + LOG);
  popup(CONFIG.title, lines, res.ok && !hasWarn ? 10000 : 0);   // 有錯誤或警告時不自動關閉
  if (CONFIG.openObsidian && res.ok) {
    const uri = results.map(r => r.open_uri).find(Boolean);
    if (uri) Zotero.launchURL(uri);
  }
}

// 以附件或書目去重：同時選同一本書的多個章節 PDF 時逐章處理
function uniqueTargets(list) {
  const seen = new Set();
  return list.map(targetOf).filter(t => t && !seen.has(t.key) && seen.add(t.key));
}

if (CONFIG.mode === "reader") {
  // reader 選單：item 為目前開啟的 PDF 附件，只處理這個 PDF
  const target = (typeof item !== "undefined" && item) || (typeof items !== "undefined" && items && items[0]);
  await run(uniqueTargets(target ? [target] : []));
} else {
  // 多選時 Actions & Tags 會先以 items 執行一次、再逐筆以 item 執行；只處理前者
  if (typeof items === "undefined" || !items || !items.length) return;
  if (CONFIG.mode === "notes") {
    const notes = noteTargets(items);
    const isAnno = (it) => it && typeof it.isAnnotation === "function" && it.isAnnotation();
    const annos = items.filter(isAnno).length;
    const ANNO_HINT = "PDF 畫線請先用 Zotero 的「從注釋新增筆記」（Add Note from Annotations）做成筆記，再選該筆記";
    if (!notes.length) {
      popup(CONFIG.title, annos
        ? ["選取的是 PDF 畫線，不是筆記", ANNO_HINT]
        : ["請選取 Zotero 筆記再執行", "（選取的是書目或附件；要從書目產生摘要請用「claude-lit：摘要筆記」）"], 0);
      return;
    }
    const skipped = items.length - notes.length;
    const notices = skipped
      ? [`略過 ${skipped} 個不是筆記的項目` + (annos ? `（含 ${annos} 個 PDF 畫線；${ANNO_HINT}）` : "")]
      : [];
    await run(notes, notices);
    return;
  }
  const targets = uniqueTargets(items);
  if (CONFIG.mode === "each") {
    for (const t of targets) await run([t]);   // 摘要、候選一次一篇
  } else {
    await run(targets);                        // 卡片多選一次處理
  }
}
