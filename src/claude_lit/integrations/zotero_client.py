# -*- coding: utf-8 -*-
"""Zotero 連線（本機 Local API 為主，Web API 為寫入備援）

讀取一律走 Zotero 桌面版的 Local API（http://localhost:23119/api/），不需金鑰，
資料就是使用者正在用的那個文獻庫，不必匯出 .bib。

寫入（建立子筆記）兩條路，依序嘗試：
1. Local API 寫入（Zotero 10+）：需 local API key（`ZOTERO_LOCAL_API_KEY`，
   以 `uv run zotero-lit auth` 取得）與 `Zotero-Server-ID` header。
2. Web API：`ZOTERO_API_KEY` + `ZOTERO_LIBRARY_ID`（zotero.org 個人金鑰，需寫入權限）。

citekey 解析順序：item.citationKey（原生欄位）> Extra 的 `Citation Key:` 行
> Better BibTeX JSON-RPC > 由作者與年份產生 `Author-Year`。
"""

import os
import re
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple
from urllib.parse import unquote, urlparse
from urllib.request import url2pathname

import requests

DEFAULT_LOCAL_URL = "http://localhost:23119"
WEB_API_URL = "https://api.zotero.org"

_ITEM_KEY_PAT = re.compile(r"^[A-Z0-9]{8}$")
_SELECT_LINK_PAT = re.compile(r"zotero://select/(?:library|groups/\d+)/items/([A-Z0-9]{8})")
_EXTRA_CITEKEY_PAT = re.compile(r"^\s*Citation Key:\s*(\S+)\s*$", re.IGNORECASE | re.MULTILINE)
_NON_TOP_LEVEL = {"attachment", "note", "annotation"}


class ZoteroClientError(Exception):
    """Zotero 連線或請求失敗。hint 為修復建議。"""

    def __init__(self, message: str, *, hint: Optional[str] = None):
        super().__init__(message)
        self.hint = hint


def parse_item_ref(ref: str) -> Optional[str]:
    """把使用者輸入轉成 item key：8 碼 key 或 zotero://select 連結；否則回 None（視為 citekey）。"""
    ref = (ref or "").strip()
    m = _SELECT_LINK_PAT.search(ref)
    if m:
        return m.group(1)
    if _ITEM_KEY_PAT.match(ref):
        return ref
    return None


def fallback_citekey(item: Dict[str, Any]) -> Optional[str]:
    """由第一作者姓氏與年份產生 `Author-Year`（本 repo 既有 citekey 格式）。"""
    creators = item.get("creators") or []
    last = None
    for c in creators:
        last = c.get("lastName") or c.get("name")
        if last:
            break
    year_m = re.search(r"(\d{4})", item.get("date") or "")
    if not last or not year_m:
        return None
    last = re.sub(r"[^\w\-]", "", last.split()[-1])
    return f"{last}-{year_m.group(1)}" if last else None


class ZoteroClient:
    """Zotero Local API / Web API 的最小客戶端。

    Args:
        local_url: Zotero 桌面版位址（預設 env `ZOTERO_LOCAL_URL` 或 localhost:23119）
        local_api_key: Local API 寫入金鑰（預設 env `ZOTERO_LOCAL_API_KEY`）
        web_api_key / library_id: Web API 寫入備援（預設 env `ZOTERO_API_KEY` / `ZOTERO_LIBRARY_ID`）
        session: 可注入的 requests.Session（測試用）
    """

    def __init__(
        self,
        local_url: Optional[str] = None,
        local_api_key: Optional[str] = None,
        web_api_key: Optional[str] = None,
        library_id: Optional[str] = None,
        session: Optional[requests.Session] = None,
        timeout: float = 15.0,
    ):
        # 只有參數為 None 才讀環境變數；明確傳入空字串代表「不用這把金鑰」
        def _arg_or_env(value, env):
            return os.getenv(env) if value is None else value

        self.local_url = (_arg_or_env(local_url, "ZOTERO_LOCAL_URL") or DEFAULT_LOCAL_URL).rstrip("/")
        self.local_api_key = _arg_or_env(local_api_key, "ZOTERO_LOCAL_API_KEY")
        self.web_api_key = _arg_or_env(web_api_key, "ZOTERO_API_KEY")
        self.library_id = _arg_or_env(library_id, "ZOTERO_LIBRARY_ID")
        if session is None:
            self.session = requests.Session()
            self.session.trust_env = False  # 本機連線不走系統 proxy
            self._web_session = requests.Session()  # Web API 尊重系統 proxy
        else:  # 注入（測試）時兩者共用
            self.session = self._web_session = session
        self.timeout = timeout
        self._server_id: Optional[str] = None

    # ── 低階請求 ──────────────────────────────────────────────────────────────

    @property
    def api_root(self) -> str:
        return f"{self.local_url}/api"

    def _request(self, method: str, url: str, **kwargs) -> requests.Response:
        # 本機走不經 proxy 的 session；Web API 走預設（尊重系統 proxy）
        sender = self.session if url.startswith(self.local_url) else self._web_session
        try:
            resp = sender.request(method, url, timeout=self.timeout, **kwargs)
        except requests.RequestException as e:
            raise ZoteroClientError(
                f"無法連線 Zotero（{url}）：{e}",
                hint="請確認 Zotero 桌面版已開啟，並在 設定 → 進階 勾選「允許此電腦上的其他應用程式與 Zotero 通訊」",
            ) from e
        if resp.status_code == 403 and url.startswith(self.local_url):
            raise ZoteroClientError(
                "Zotero Local API 未啟用（403）",
                hint="Zotero 設定 → 進階 → 勾選「允許此電腦上的其他應用程式與 Zotero 通訊」",
            )
        return resp

    def _get_json(self, path: str, params: Optional[Dict[str, Any]] = None) -> Any:
        url = f"{self.api_root}/users/0/{path.lstrip('/')}"
        resp = self._request("GET", url, params=params)
        if resp.status_code == 404:
            raise ZoteroClientError(f"Zotero 找不到資源：{path}", hint="請確認 item key 正確")
        if resp.status_code >= 400:
            raise ZoteroClientError(f"Zotero 回應 {resp.status_code}：{resp.text[:200]}")
        return resp.json()

    def server_id(self) -> Optional[str]:
        """讀取並快取 Zotero-Server-ID（寫入時必備）。"""
        if self._server_id is None:
            resp = self._request("GET", f"{self.api_root}/")
            self._server_id = resp.headers.get("Zotero-Server-ID")
        return self._server_id

    # ── 讀取 ──────────────────────────────────────────────────────────────────

    def get_item(self, key: str) -> Dict[str, Any]:
        """回傳 item 的 data dict。"""
        raw = self._get_json(f"items/{key}")
        return raw.get("data", raw)

    def children(self, key: str, item_type: Optional[str] = None) -> List[Dict[str, Any]]:
        """子項目。標注必須以 item_type="annotation" 索取：Local API 預設不回傳標注。"""
        params = {"itemType": item_type} if item_type else None
        raw = self._get_json(f"items/{key}/children", params=params)
        return [r.get("data", r) for r in raw]

    def search(self, query: str) -> List[Dict[str, Any]]:
        raw = self._get_json("items", params={"q": query, "qmode": "everything"})
        return [r.get("data", r) for r in raw]

    def bbt_citekey(self, item_key: str) -> Optional[str]:
        """向 Better BibTeX JSON-RPC 查 citekey；BBT 未安裝或失敗回 None。"""
        try:
            resp = self.session.post(
                f"{self.local_url}/better-bibtex/json-rpc",
                json={"jsonrpc": "2.0", "method": "item.citationkey", "params": [[item_key]], "id": 1},
                timeout=self.timeout,
            )
            if resp.status_code != 200:
                return None
            result = resp.json().get("result")
        except (requests.RequestException, ValueError):
            return None
        if isinstance(result, dict):
            for k, v in result.items():
                if k.split(":")[-1] == item_key and v:
                    return str(v)
        return None

    def citekey(self, item: Dict[str, Any]) -> Optional[str]:
        """依序解析 citekey：原生欄位 > Extra > Better BibTeX > Author-Year。"""
        native = (item.get("citationKey") or "").strip()
        if native:
            return native
        m = _EXTRA_CITEKEY_PAT.search(item.get("extra") or "")
        if m:
            return m.group(1)
        key = item.get("key")
        if key:
            bbt = self.bbt_citekey(key)
            if bbt:
                return bbt
        return fallback_citekey(item)

    def resolve_item(self, ref: str) -> Dict[str, Any]:
        """item key / zotero://select 連結 / citekey → 頂層 item data。

        若給的是附件或標注 key，往上找到頂層書目。
        """
        key = parse_item_ref(ref)
        if key:
            item = self.get_item(key)
        else:
            candidates = [
                it for it in self.search(ref) if it.get("itemType") not in _NON_TOP_LEVEL
            ]
            matched = [it for it in candidates if self.citekey(it) == ref.strip()]
            if not matched:
                raise ZoteroClientError(
                    f"Zotero 中找不到 citekey「{ref}」",
                    hint="改用 item key（8 碼）或 Better BibTeX 的 zotero://select 連結",
                )
            item = matched[0]
        # 附件 / 標注 → 往上爬
        hops = 0
        while item.get("itemType") in _NON_TOP_LEVEL and item.get("parentItem") and hops < 3:
            item = self.get_item(item["parentItem"])
            hops += 1
        return item

    def pdf_attachments(self, item_key: str) -> List[Dict[str, Any]]:
        return [
            c for c in self.children(item_key)
            if c.get("itemType") == "attachment" and c.get("contentType") == "application/pdf"
        ]

    def annotations(self, attachment_key: str) -> List[Dict[str, Any]]:
        anns = self.children(attachment_key, item_type="annotation")
        return sorted(anns, key=lambda a: a.get("annotationSortIndex") or "")

    def attachment_path(self, attachment: Dict[str, Any]) -> Optional[Path]:
        """取得 PDF 附件在本機的路徑。

        先問 Local API 的 file/view/url（回 file:// URL），失敗再用 env `ZOTERO_DATA_DIR`
        拼 storage 路徑，連結檔（linked file）則直接用其絕對路徑。
        """
        key = attachment.get("key")
        if key:
            try:
                resp = self._request(
                    "GET", f"{self.api_root}/users/0/items/{key}/file/view/url"
                )
                if resp.status_code == 200 and resp.text.strip().startswith("file:"):
                    parsed = urlparse(resp.text.strip())
                    p = Path(url2pathname(unquote(parsed.path)))
                    if p.exists():
                        return p
            except ZoteroClientError:
                pass
        raw_path = attachment.get("path") or ""
        if raw_path.startswith("storage:"):
            data_dir = os.getenv("ZOTERO_DATA_DIR")
            if data_dir and key:
                p = Path(data_dir) / "storage" / key / raw_path[len("storage:"):]
                if p.exists():
                    return p
        elif raw_path:
            p = Path(raw_path)
            if p.exists():
                return p
        return None

    # ── 寫入 ──────────────────────────────────────────────────────────────────

    def can_write(self) -> bool:
        return bool(self.local_api_key or (self.web_api_key and self.library_id))

    def _write_target(self) -> Tuple[Dict[str, str], str]:
        """回傳寫入用的 (headers, items 端點)：local key 優先，其次 Web API。"""
        if self.local_api_key:
            headers = {"Zotero-API-Key": self.local_api_key, "Content-Type": "application/json"}
            sid = self.server_id()
            if sid:
                headers["Zotero-Server-ID"] = sid
            return headers, f"{self.api_root}/users/0/items"
        if self.web_api_key and self.library_id:
            headers = {"Zotero-API-Key": self.web_api_key, "Content-Type": "application/json"}
            return headers, f"{WEB_API_URL}/users/{self.library_id}/items"
        raise ZoteroClientError(
            "沒有可寫入 Zotero 的金鑰",
            hint="Zotero 10+：執行 `uv run zotero-lit auth` 取得 ZOTERO_LOCAL_API_KEY；"
                 "或在 .env 設定 ZOTERO_API_KEY 與 ZOTERO_LIBRARY_ID（Web API）",
        )

    @staticmethod
    def _check_write(resp: requests.Response, action: str) -> None:
        if resp.status_code == 401:
            raise ZoteroClientError(
                "Zotero 拒絕寫入金鑰（401）",
                hint="local key 若非「永遠允許」只能用一次；重跑 `uv run zotero-lit auth` 並選「永遠允許」",
            )
        if resp.status_code >= 400:
            raise ZoteroClientError(f"{action}失敗（{resp.status_code}）：{resp.text[:200]}")

    def create_child_note(
        self, parent_key: str, html: str, tags: Optional[List[str]] = None
    ) -> str:
        """在書目底下建立子筆記，回傳新筆記的 key。"""
        payload = [{
            "itemType": "note",
            "parentItem": parent_key,
            "note": html,
            "tags": [{"tag": t} for t in (tags or [])],
        }]
        headers, url = self._write_target()
        resp = self._request("POST", url, json=payload, headers=headers)
        self._check_write(resp, "建立 Zotero 筆記")
        body = resp.json()
        success = body.get("success") or {}
        if "0" in success:
            return success["0"]
        successful = body.get("successful") or {}
        if "0" in successful:
            return successful["0"].get("key") or successful["0"].get("data", {}).get("key")
        raise ZoteroClientError(f"Zotero 未回報新筆記 key：{str(body.get('failed'))[:200]}")

    def update_note(self, note_key: str, html: str, version: int) -> bool:
        """以 PATCH 更新筆記內容；版本已變（有人改過）時回 False，不覆寫。"""
        headers, url = self._write_target()
        headers = {**headers, "If-Unmodified-Since-Version": str(version)}
        resp = self._request("PATCH", f"{url}/{note_key}", json={"note": html}, headers=headers)
        if resp.status_code == 412:
            return False
        self._check_write(resp, "更新 Zotero 筆記")
        return True

    def authorize(self, app_name: str = "claude-lit-workflow") -> Dict[str, Any]:
        """向 Zotero 10+ 申請 local API 寫入金鑰（Zotero 會跳出確認視窗）。"""
        headers = {"Content-Type": "application/json"}
        sid = self.server_id()
        if sid:
            headers["Zotero-Server-ID"] = sid
        # 等使用者在 Zotero 視窗按下允許，逾時放寬
        try:
            resp = self.session.post(
                f"{self.api_root}/local/authorize", json={"appName": app_name},
                headers=headers, timeout=300,
            )
        except requests.RequestException as e:
            raise ZoteroClientError(f"無法連線 Zotero：{e}") from e
        if resp.status_code >= 400:
            raise ZoteroClientError(
                f"申請 local API key 失敗（{resp.status_code}）：{resp.text[:200]}",
                hint="需要 Zotero 10 以上；舊版請改用 Web API 金鑰",
            )
        return resp.json()


def open_pdf_link(attachment_key: str, page: Optional[str] = None,
                  annotation_key: Optional[str] = None) -> str:
    """Zotero reader 回跳連結。"""
    link = f"zotero://open-pdf/library/items/{attachment_key}"
    params = []
    if page:
        params.append(f"page={page}")
    if annotation_key:
        params.append(f"annotation={annotation_key}")
    return link + ("?" + "&".join(params) if params else "")


def default_client_factory() -> ZoteroClient:
    return ZoteroClient()


ClientFactory = Callable[[], ZoteroClient]
