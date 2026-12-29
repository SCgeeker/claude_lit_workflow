// 在 Node 中以假的 Zotero 物件執行「產生的匯入檔」裡的動作腳本（不需開 Zotero），Windows／macOS／Linux 皆可：
//   uv run zotero-lit actions                                       # 先產生匯入檔
//   node scripts/zotero-actions/harness.mjs claude-lit-cards         # 條目選單，真的呼叫本機 uv 與 CLI
//   node scripts/zotero-actions/harness.mjs claude-lit-cards-reader  # 閱讀器選單
//   node scripts/zotero-actions/harness.mjs claude-lit-cards --fake-ok   # 不呼叫 CLI，用假的成功結果測彈窗
// 選項：
//   --file F      匯入檔（.yml／.yaml 以 uv 的 Python 解析；.json 直接讀）。預設 output/zotero-actions/claude-lit-actions.yml
//   --home DIR    假的使用者資料夾（測 uv 自動偵測）；預設為真正的使用者資料夾
//   --no-path     假裝系統 PATH 找不到 uv
//   --fake-error  不呼叫 CLI，用假的「主筆記已存在」錯誤測彈窗
//   --select-items  筆記轉摘要：改為選取書目（測「請選取筆記」）；預設選取兩則筆記
//   --select-annotations  筆記轉摘要：選取兩則筆記加一個 PDF 畫線（測「略過」提示）；
//                         搭配 --select-items 時只選畫線
//   --select-chapters  選取同一書目的兩個章節 PDF 附件（測逐章處理）
// ITEM 預設 ABCD1234，可用環境變數 CLAUDE_LIT_ITEM 指定。
import fs from "fs";
import os from "os";
import path from "path";
import { execFileSync } from "child_process";
import { fileURLToPath } from "url";

const here = path.dirname(fileURLToPath(import.meta.url));
const repo = path.resolve(here, "..", "..");
const argv = process.argv.slice(2);
const opt = (name) => { const i = argv.indexOf(name); return i >= 0 ? argv[i + 1] : undefined; };
const flag = (name) => argv.includes(name);
const actionKey = argv.find((a, i) => !a.startsWith("--") && !["--file", "--home"].includes(argv[i - 1])) || "claude-lit-cards";
const file = path.resolve(opt("--file") || path.join(repo, "output", "zotero-actions", "claude-lit-actions.yml"));
const fakeOk = flag("--fake-ok");
const fakeError = flag("--fake-error");
const fakeStale = flag("--fake-stale-venv");   // 舊 .venv：進入點找不到模組、沒有 JSON
const home = opt("--home") || os.homedir();
const itemKey = process.env.CLAUDE_LIT_ITEM || "ABCD1234";

function which(bin) {
  try {
    const finder = process.platform === "win32" ? "where" : "which";
    return execFileSync(finder, [bin], { stdio: ["ignore", "pipe", "ignore"] }).toString().split(/\r?\n/)[0].trim() || null;
  } catch (e) { return null; }
}

function loadBackup(f) {
  if (f.endsWith(".json")) return JSON.parse(fs.readFileSync(f, "utf8"));
  const uv = which("uv");
  if (!uv) throw new Error("解析 YAML 需要 uv（或改用 --file 指定 .json）");
  const py = "import json,sys,yaml;sys.stdout.buffer.write(json.dumps(yaml.safe_load(open(sys.argv[1],encoding='utf-8'))).encode())";
  return JSON.parse(execFileSync(uv, ["--directory", repo, "run", "--no-sync", "python", "-c", py, f], { encoding: "utf8" }));
}

const backup = loadBackup(file);
if (backup.type !== "ActionsTagsBackup") throw new Error("不是 Actions & Tags 匯入檔：" + file);
const action = backup.actions[actionKey];
if (!action) throw new Error(`找不到動作 ${actionKey}；可用：${Object.keys(backup.actions).join(", ")}`);
const reader = action.showInMenu && action.showInMenu.reader;

const notesAction = actionKey === "claude-lit-notes-slides";
const selectNotes = notesAction && !flag("--select-items");
const fakeResult = notesAction
  ? { ok: true, action: "notes-summary", item: "NOTE0001,NOTE0002", topic: "Fake paper",
      points: [{ number: 1 }, { number: 2 }, { number: 3 }], dropped: 1, omitted: 1, unchecked: 0,
      output_file: "/repo/output/notes_summary/Fake paper_20261213.md",
      zotero_source_notes: ["NOTE0001", "NOTE0002"], zotero_note_key: "NOTE0009", zotero_item_key: "ABCD1234",
      warnings: ["1 個重點的引文對不上來源筆記（或缺少轉述），已捨棄"] }
  : fakeError
  ? { ok: false, action: "cards", results: [{ ok: false, item: itemKey,
      error: "主筆記已存在，但不是本工具建立的（沒有卡片清單標記）：D:\\Vaults\\範例 Vault\\Atlas\\Annotations\\Beller-2025\\Beller-2025.md",
      hint: "這篇論文由舊流程匯入；如要改用本工具，請先把該資料夾移到別處" }] }
  : { ok: true, action: "cards",
      results: [{ ok: true, item: itemKey, title: "Fake paper", created: 3, skipped: 0, delivered: 11, orphans: [],
                  output_dir: "/repo/output/zotero_cards/Guest-2025a", staging: true,
                  new_cards: ["Guest-2025a-012", "Guest-2025a-013", "Guest-2025a-014", "Guest-2025a-020"],
                  updated_cards: ["Guest-2025a-003"], recopy: ["Guest-2025a-005", "Guest-2025a-006"],
                  conflicts: ["Guest-2025a-009"],
                  warnings: ["1 個圖片標注（框選的圖）未轉成卡片"], open_uri: "obsidian://open?vault=PV&file=x.md" }] };
const fake = fakeOk || fakeError || fakeStale;

function execCLI(cmd, args) {
  if (fakeStale) return { out: 'File "D:\\repo\\.venv\\Scripts\\slides.exe\\__main__.py", line 4, in <module>\n'
    + "from make_slides import main\nModuleNotFoundError: No module named 'make_slides'\n", exitCode: 1 };
  if (fake) return { out: "⏳ 進度\n" + JSON.stringify(fakeResult) + "\n", exitCode: fakeError ? 1 : 0 };
  try {
    return { out: execFileSync(cmd, args, { encoding: "utf8", stdio: ["ignore", "pipe", "ignore"] }), exitCode: 0 };
  } catch (e) {
    return { out: e.stdout || "", exitCode: e.status };   // 結束碼非 0 時仍取 stdout 的 JSON
  }
}

const calls = [];
const Subprocess = {
  pathSearch: async (bin) => {
    const p = flag("--no-path") ? null : which(bin.replace(/\.exe$/, ""));
    if (!p) throw new Error("not found: " + bin);
    return p;
  },
  call: async ({ command, arguments: args }) => {
    if (!fake && !fs.existsSync(command)) throw new Error("harness：不存在的執行檔 " + command);
    calls.push([command, ...args]);
    const { out, exitCode } = execCLI(command, args);
    let sent = false;
    return {
      stdout: { readString: async () => (sent ? "" : (sent = true, out)) },
      wait: async () => ({ exitCode }),
    };
  },
};

const popups = [];
const Zotero = {
  isWin: process.platform === "win32",
  debug: () => {},
  Libraries: { userLibraryID: 1 },
  Items: { get: (id) => (id === 7 ? regular : id === 8 ? attachment : regular) },
  getMainWindow: () => ({}),
  Utilities: { Internal: { subprocess: async () => { throw new Error("harness：不應走到備援"); } } },
  ProgressWindow: class {
    constructor() { this.lines = []; }
    changeHeadline(h) { this.h = h; }
    addDescription(d) { this.lines.push(d); }
    show() { popups.push(this); }
    startCloseTimer(ms) { this.autoClose = ms; }
    close() { this.closed = true; }
  },
  launchURL: (u) => popups.push({ h: "（開啟）", lines: [u] }),
};
const ChromeUtils = { importESModule: () => ({ Subprocess }) };
const PathUtils = { homeDir: home, join: (...p) => path.join(...p) };
const IOUtils = { exists: async (p) => fs.existsSync(p) };

const regular = { key: itemKey, parentID: null, libraryID: 1, isRegularItem: () => true,
                  getField: () => "一篇標題很長很長的測試論文：用來確認彈窗第一行不會超出螢幕寬度" };
const pdf = (key, filename) => ({ key, parentID: 7, libraryID: 1, isRegularItem: () => false,
                                  isPDFAttachment: () => true, attachmentFilename: filename,
                                  getField: () => "Full Text PDF" });
const attachment = pdf("PDF00001", "Book 1.pdf");
const note = (key, title) => ({ key, parentID: 7, libraryID: 1, isRegularItem: () => false, isNote: () => true,
                                getNoteTitle: () => title, getField: () => title });
const annotation = { key: "ANNO0001", parentID: 8, libraryID: 1, isRegularItem: () => false,
                     isNote: () => false, isAnnotation: () => true };
const withAnnos = flag("--select-annotations");
const items = reader ? undefined
  : notesAction && withAnnos && flag("--select-items") ? [annotation]
  : selectNotes ? [note("NOTE0001", "我的閱讀筆記"), note("NOTE0002", "簡報摘要"), ...(withAnnos ? [annotation] : [])]
  : flag("--select-chapters") ? [attachment, pdf("PDF00002", "Book 2.pdf"), attachment]
  : [regular];
const item = reader ? attachment : undefined;

const fn = new Function("items", "item", "require", "ChromeUtils", "PathUtils", "IOUtils",
  `return (async () => {\n${action.data}\n})();`);
await fn(items, item, () => Zotero, ChromeUtils, PathUtils, IOUtils);
for (const c of calls) console.log("$ " + c.map(a => JSON.stringify(a)).join(" "));
for (const p of popups.filter(p => !p.closed)) {
  console.log(`[${p.h}]${p.autoClose ? "" : "（不自動關閉）"}`);
  for (const l of p.lines) console.log("  " + l);
}
