"""
WorkBuddy 插件凭据（plugin token）导出模块。

用途：把 WorkBuddy AI 桌面版 / magpie 插件所需的 Keycloak JWT 凭据流程产品化：

    1. POST /v2/plugin/auth/state?platform=workbuddy-ai  ->  state + authUrl
    2. 浏览器打开 authUrl（复用已登录的 WorkBuddy profile / Cookie），完成 X 授权
    3. GET  /v2/plugin/auth/token?state=<state>          ->  accessToken / refreshToken
    4. GET  /v2/plugin/login/account?state=<state>       ->  二次校验真实 UID
    5. 生成三种导出文件：桌面版 .info / magpie / {account, auth}

关键结论（实测）：桌面版只认 Keycloak JWT；网页的 session / session_2 Cookie
不是 accessToken，导入会报 12153 token format error。因此本模块会在落盘前
强制校验 JWT 结构、过期时间与 sub(uid) 一致性，空字段直接判失败。
"""
from __future__ import annotations

import base64
import json
import os
import re
import time
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional
from urllib.parse import urlparse

import requests


DEFAULT_BASE_URL = "https://www.workbuddy.ai"
PLUGIN_STATE_PATH = "/v2/plugin/auth/state"
PLUGIN_TOKEN_PATH = "/v2/plugin/auth/token"
PLUGIN_ACCOUNT_PATH = "/v2/plugin/login/account"

# 站点要求：这些接口不携带用户身份头，只凭 state 换取结果
NO_AUTH_HEADERS = {
    "Accept": "application/json",
    "Content-Type": "application/json",
    "X-No-Authorization": "true",
    "X-No-User-Id": "true",
    "X-No-Enterprise-Id": "true",
    "X-No-Department-Info": "true",
}

LogFn = Callable[[str], None]


class PluginAuthError(RuntimeError):
    """plugin token 流程的可预期失败（状态缺失、JWT 非法、UID 不一致等）。"""


def _noop_log(*_: Any) -> None:
    pass


# ----------------------------------------------------------------------
# JWT 基础工具
# ----------------------------------------------------------------------
def decode_jwt(token: str) -> Dict[str, Any]:
    """解码 JWT 的 payload 段（不验签）。

    验签需要 Keycloak 公钥；这里做的是结构性校验：三段式、base64url 可解、
    payload 为 JSON 对象且包含 iss / sub / exp。对导入客户端来说，签名由
    服务端在刷新时校验，本地只负责不把网页 Cookie 误当 JWT。
    """
    if not token or not isinstance(token, str):
        raise PluginAuthError("token 为空")
    parts = token.split(".")
    if len(parts) != 3:
        raise PluginAuthError("token 不是三段式 JWT（很可能仍是网页 session Cookie）")
    payload = parts[1]
    padded = payload + "=" * (-len(payload) % 4)
    try:
        raw = base64.urlsafe_b64decode(padded.encode("ascii"))
        data = json.loads(raw.decode("utf-8"))
    except Exception as exc:
        raise PluginAuthError(f"JWT payload 解码失败: {exc}") from exc
    if not isinstance(data, dict):
        raise PluginAuthError("JWT payload 不是 JSON 对象")
    if not data.get("iss") or not data.get("sub") or not data.get("exp"):
        raise PluginAuthError("JWT 缺少 iss / sub / exp 字段")
    return data


def validate_token(token_data: Dict[str, Any], expected_uid: str = "") -> Dict[str, Dict[str, Any]]:
    """校验 plugin token 的可用性，返回 access / refresh 两段 claims。

    - accessToken 必须为合法 JWT 且未过期；
    - refreshToken 必须存在且为可解码 JWT；
    - expected_uid 非空时，access claims.sub 必须与之一致。
    """
    if not isinstance(token_data, dict):
        raise PluginAuthError("token 响应不是对象")
    access = str(token_data.get("accessToken") or "").strip()
    refresh = str(token_data.get("refreshToken") or "").strip()
    if not access:
        raise PluginAuthError("token 响应缺少 accessToken")
    if not refresh:
        raise PluginAuthError("token 响应缺少 refreshToken")

    access_claims = decode_jwt(access)
    if int(access_claims.get("exp") or 0) <= int(time.time()) - 60:
        raise PluginAuthError("accessToken 已过期")
    try:
        refresh_claims = decode_jwt(refresh)
    except PluginAuthError:
        # refresh token 允许不是 JWT 的站点实现；只要非空即可，但这里记录为空
        refresh_claims = {}

    if expected_uid and str(access_claims.get("sub")) != str(expected_uid):
        raise PluginAuthError(
            f"token 所属 UID 与目标账号不一致: token={access_claims.get('sub')} 目标={expected_uid}"
        )
    return {"access": access_claims, "refresh": refresh_claims}


def _expires_in(token_data: Dict[str, Any], claims: Dict[str, Any]) -> int:
    value = token_data.get("expiresIn")
    if value not in (None, "", 0):
        try:
            return int(value)
        except Exception:
            pass
    exp = int(claims.get("exp") or 0)
    iat = int(claims.get("iat") or time.time())
    return max(exp - iat, 0)


def _refresh_expires_in(token_data: Dict[str, Any], access_claims: Dict[str, Any],
                        refresh_claims: Dict[str, Any]) -> int:
    value = token_data.get("refreshExpiresIn")
    if value not in (None, "", 0):
        try:
            return int(value)
        except Exception:
            pass
    exp = int(refresh_claims.get("exp") or access_claims.get("exp") or 0)
    iat = int(refresh_claims.get("iat") or access_claims.get("iat") or time.time())
    return max(exp - iat, 0)


def _realm_from_claims(claims: Dict[str, Any]) -> str:
    iss = str(claims.get("iss") or "")
    match = re.search(r"/realms/([^/]+)", iss)
    return match.group(1) if match else "copilot"


def _domain_from_claims(claims: Dict[str, Any]) -> str:
    iss = str(claims.get("iss") or "")
    host = urlparse(iss).netloc
    return host or "www.workbuddy.ai"


# ----------------------------------------------------------------------
# 三种导出结构
# ----------------------------------------------------------------------
def build_desktop_info(account: Dict[str, Any], token_data: Dict[str, Any]) -> Dict[str, Any]:
    """WorkBuddy AI 桌面版登录文件 workbuddy-desktop-ai.info。"""
    claims = validate_token(token_data)["access"]
    refresh_claims = decode_jwt(str(token_data["refreshToken"]))
    uid = str(account.get("uid") or "")
    if not uid:
        raise PluginAuthError("账号数据缺少 uid，拒绝生成桌面版文件")
    if str(claims.get("sub")) != uid:
        raise PluginAuthError("accessToken.sub 与账号 uid 不一致")

    now_ms = int(time.time() * 1000)
    auth = {
        "accessToken": token_data["accessToken"],
        "expiresIn": _expires_in(token_data, claims),
        "refreshExpiresIn": _refresh_expires_in(token_data, claims, refresh_claims),
        "refreshToken": token_data["refreshToken"],
        "tokenType": token_data.get("tokenType") or "Bearer",
        "notBeforePolicy": int(token_data.get("notBeforePolicy") or 0),
        "sessionState": token_data.get("sessionState") or "",
        "scope": token_data.get("scope") or "openid profile offline_access email",
        "domain": token_data.get("domain") or _domain_from_claims(claims),
        "lastRefreshTime": now_ms,
        "expiresAt": int(claims["exp"]) * 1000,
        "refreshExpiresAt": int(refresh_claims["exp"]) * 1000,
    }
    account_copy = dict(account)
    return {
        "account": account_copy,
        "auth": auth,
        "accounts": [dict(account)],
        "allAccounts": [dict(account)],
    }


def build_magpie_auth(account: Dict[str, Any], token_data: Dict[str, Any]) -> Dict[str, Any]:
    """magpie / OpenCode 插件格式 magpie_workbuddy_ai_auth.json。"""
    claims = validate_token(token_data)["access"]
    refresh_claims = decode_jwt(str(token_data["refreshToken"]))
    uid = str(account.get("uid") or "")
    if not uid or str(claims.get("sub")) != uid:
        raise PluginAuthError("accessToken.sub 与账号 uid 不一致")
    return {
        "type": "oauth",
        "access": token_data["accessToken"],
        "refresh": token_data["refreshToken"],
        "expires": int(claims["exp"]) * 1000,
        "uid": uid,
        "nickname": account.get("nickname", ""),
        "domain": token_data.get("domain") or _domain_from_claims(claims),
        "tokenType": token_data.get("tokenType") or "Bearer",
        "refreshExpiresAt": int(refresh_claims["exp"]) * 1000,
    }


def build_account_auth(account: Dict[str, Any], token_data: Dict[str, Any]) -> Dict[str, Any]:
    """用户指定的 {account, auth} 结构 workbuddy_auth.json。"""
    claims = validate_token(token_data)["access"]
    uid = str(account.get("uid") or "")
    if not uid or str(claims.get("sub")) != uid:
        raise PluginAuthError("accessToken.sub 与账号 uid 不一致")
    return {
        "account": {
            "enterpriseId": account.get("enterpriseId", ""),
            "nickname": account.get("nickname", ""),
            "uid": uid,
        },
        "auth": {
            "accessToken": token_data["accessToken"],
            "domain": token_data.get("domain") or _domain_from_claims(claims),
            "expiresAt": int(claims["exp"]),
            "realm": _realm_from_claims(claims),
            "refreshToken": token_data["refreshToken"],
        },
    }


# ----------------------------------------------------------------------
# 台账读取
# ----------------------------------------------------------------------
def _iter_ledger_records(ledger_dir: Path) -> Iterable[Dict[str, Any]]:
    seen = set()
    for path in sorted(ledger_dir.glob("account_*.json")):
        try:
            row = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            continue
        key = str(row.get("uid") or row.get("email") or path.name)
        if key in seen:
            continue
        seen.add(key)
        yield row
    jsonl = ledger_dir / "accounts.jsonl"
    if jsonl.exists():
        for line in jsonl.read_text(encoding="utf-8").splitlines():
            try:
                row = json.loads(line)
            except Exception:
                continue
            key = str(row.get("uid") or row.get("email") or "")
            if not key or key in seen:
                continue
            seen.add(key)
            yield row


def find_account_record(account_ref: str, ledger_dir: str = "results/workbuddy_ai") -> Dict[str, Any]:
    """按昵称 / UID / 邮箱 / X 用户名查找账号台账记录。"""
    ref = (account_ref or "").strip()
    if not ref:
        raise PluginAuthError("请用 --account 指定账号（昵称 / UID / 邮箱）")
    base = Path(ledger_dir)
    exact = base / f"account_{ref}.json"
    if exact.exists():
        try:
            return json.loads(exact.read_text(encoding="utf-8"))
        except Exception:
            pass
    lower = ref.lower()
    for row in _iter_ledger_records(base):
        values = {
            str(row.get("nickname") or "").lower(),
            str(row.get("uid") or "").lower(),
            str(row.get("email") or "").lower(),
            str(row.get("x_username") or "").lower(),
        }
        if lower in values:
            return row
    raise PluginAuthError(f"台账中找不到账号: {ref}（目录 {base}）")


def list_account_records(ledger_dir: str = "results/workbuddy_ai") -> List[Dict[str, Any]]:
    return [row for row in _iter_ledger_records(Path(ledger_dir)) if row.get("status") in (None, "success")]


# ----------------------------------------------------------------------
# 主流程
# ----------------------------------------------------------------------
class WorkbuddyPluginAuth:
    """plugin state -> 浏览器授权 -> token -> 二次校验 -> 导出。"""

    def __init__(self, config: Optional[Dict[str, Any]] = None,
                 http: Optional[requests.Session] = None,
                 base_url: str = DEFAULT_BASE_URL):
        cfg = config or {}
        self.cfg = cfg
        self.base_url = (cfg.get("base_url") or base_url).rstrip("/")
        self.timeout = float(cfg.get("request_timeout", 20))
        self.headless = bool(cfg.get("headless", False))
        self.browser_channel = cfg.get("browser_channel", "chrome")
        self._http = http or requests.Session()
        self._http.trust_env = False

    # ---------------------------- HTTP ----------------------------
    def _url(self, path: str) -> str:
        return f"{self.base_url}{path}"

    def create_state(self, platform: str = "workbuddy-ai") -> Dict[str, str]:
        """申请 plugin state，返回 {state, authUrl}。"""
        url = self._url(PLUGIN_STATE_PATH)
        try:
            resp = self._http.post(url, params={"platform": platform},
                                   headers=NO_AUTH_HEADERS, timeout=self.timeout)
        except Exception as exc:
            raise PluginAuthError(f"plugin state 请求失败: {exc}") from exc
        try:
            payload = resp.json()
        except Exception:
            raise PluginAuthError(f"plugin state 返回非 JSON: HTTP {resp.status_code} {resp.text[:200]}")
        data = payload.get("data") if isinstance(payload, dict) else None
        if not isinstance(data, dict) or not data.get("state") or not data.get("authUrl"):
            raise PluginAuthError(f"plugin state 响应缺少 state/authUrl: {str(payload)[:300]}")
        return {"state": str(data["state"]), "authUrl": str(data["authUrl"])}

    def try_get_token(self, state: str) -> Optional[Dict[str, Any]]:
        """轮询一次 token 接口；未就绪返回 None，网络错误也视为未就绪。"""
        try:
            resp = self._http.get(self._url(PLUGIN_TOKEN_PATH), params={"state": state},
                                  headers={"Accept": "application/json", "X-No-Authorization": "true"},
                                  timeout=self.timeout)
            payload = resp.json()
        except Exception:
            return None
        data = payload.get("data") if isinstance(payload, dict) else None
        if isinstance(data, dict) and data.get("accessToken") and data.get("refreshToken"):
            return data
        return None

    def poll_token(self, state: str, timeout: float = 180, interval: float = 2.0,
                   log: LogFn = _noop_log) -> Dict[str, Any]:
        """同步轮询 token，直到拿到 accessToken / refreshToken 或超时。"""
        deadline = time.time() + max(1.0, float(timeout))
        next_hint = 0.0
        while time.time() < deadline:
            data = self.try_get_token(state)
            if data:
                validate_token(data)
                return data
            if time.time() >= next_hint:
                log("等待授权完成…（若浏览器停留授权页，请点击 Authorize app）")
                next_hint = time.time() + 20
            time.sleep(interval)
        raise PluginAuthError(f"等待 plugin token 超时（{int(timeout)}s），授权可能未完成")

    def fetch_account(self, state: str, access_token: str,
                      domain: str = "www.workbuddy.ai", retries: int = 3) -> Dict[str, Any]:
        """用 accessToken 拉取 plugin 侧账号信息，作为 UID 二次校验。"""
        headers = {
            "Accept": "application/json",
            "Authorization": f"Bearer {access_token}",
            "X-Domain": domain,
            "X-No-User-Id": "true",
            "X-No-Enterprise-Id": "true",
        }
        last_error: Optional[Exception] = None
        for attempt in range(max(1, retries)):
            try:
                resp = self._http.get(self._url(PLUGIN_ACCOUNT_PATH),
                                      params={"state": state}, headers=headers, timeout=self.timeout)
                payload = resp.json()
            except Exception as exc:
                last_error = exc
                time.sleep(1.5 * (attempt + 1))
                continue
            data = payload.get("data") if isinstance(payload, dict) else None
            if not isinstance(data, dict) or not data.get("uid"):
                raise PluginAuthError(
                    f"plugin 账号校验未返回真实 UID: HTTP {resp.status_code} {str(payload)[:300]}"
                )
            return data
        raise PluginAuthError(f"plugin 账号校验请求失败（已重试 {retries} 次）: {last_error}")

    # ------------------------- 浏览器授权 -------------------------
    def acquire(self, state: str, auth_url: str, profile_dir: str = "",
                cookies: Optional[List[Dict[str, Any]]] = None,
                storage_state: str = "", headless: Optional[bool] = None,
                timeout: float = 180, log: LogFn = _noop_log,
                x_username: str = "", x_password: str = "") -> Dict[str, Any]:
        """打开授权页并完成授权，返回 token。

        优先复用持久化 profile（已登录 WorkBuddy/X）；没有 profile 时用
        已保存的 Cookie 注入新上下文。授权结果只以 token 接口为准，
        页面文案不作为成功依据。
        """
        from playwright.sync_api import sync_playwright

        headless = self.headless if headless is None else bool(headless)
        self._x_username = (x_username or "").strip()
        self._x_password = (x_password or "").strip()
        launch_args = [
            "--disable-blink-features=AutomationControlled",
            "--no-first-run",
            "--no-default-browser-check",
            "--start-maximized",
        ]
        log(f"打开授权页（{'无头' if headless else '可见'}浏览器）…")
        with sync_playwright() as p:
            ctx = None
            browser = None
            try:
                if profile_dir and Path(profile_dir).exists():
                    ctx = p.chromium.launch_persistent_context(
                        user_data_dir=profile_dir,
                        channel=self.browser_channel,
                        headless=headless,
                        args=launch_args,
                        ignore_default_args=["--enable-automation"],
                        viewport={"width": 1440, "height": 900},
                        locale="en-US",
                    )
                    # profile 里的 X 会话可能已过期；用台账 Cookie 覆盖补充
                    if cookies:
                        self._add_cookies(ctx, cookies, log)
                else:
                    browser = p.chromium.launch(
                        channel=self.browser_channel,
                        headless=headless,
                        args=launch_args,
                        ignore_default_args=["--enable-automation"],
                    )
                    context_kwargs: Dict[str, Any] = {
                        "viewport": {"width": 1440, "height": 900},
                        "locale": "en-US",
                    }
                    if storage_state and Path(storage_state).exists():
                        context_kwargs["storage_state"] = storage_state
                    ctx = browser.new_context(**context_kwargs)
                    if cookies:
                        self._add_cookies(ctx, cookies, log)
                page = ctx.pages[0] if ctx.pages else ctx.new_page()
                try:
                    page.goto(auth_url, wait_until="domcontentloaded", timeout=60000)
                except Exception as exc:
                    # SPA 前端资源偶发加载慢，页面可能已提交但未触发 domcontentloaded
                    log(f"授权页加载提示：{exc}（继续等待页面渲染）")
                token = self._wait_token_with_page(page, state, timeout, log)
                return token
            finally:
                try:
                    if ctx is not None:
                        ctx.close()
                finally:
                    if browser is not None:
                        browser.close()

    @staticmethod
    def _add_cookies(ctx, cookies: List[Dict[str, Any]], log: LogFn) -> None:
        prepared = []
        for cookie in cookies:
            name, value, domain = cookie.get("name"), cookie.get("value"), cookie.get("domain")
            if not name or value is None or not domain:
                continue
            item = {
                "name": str(name),
                "value": str(value),
                "domain": str(domain),
                "path": str(cookie.get("path") or "/"),
            }
            if cookie.get("expires"):
                item["expires"] = float(cookie["expires"])
            if cookie.get("httpOnly") is not None:
                item["httpOnly"] = bool(cookie["httpOnly"])
            if cookie.get("secure") is not None:
                item["secure"] = bool(cookie["secure"])
            prepared.append(item)
        if prepared:
            ctx.add_cookies(prepared)
            log(f"已注入 {len(prepared)} 条历史 Cookie")

    def _wait_token_with_page(self, page, state: str, timeout: float, log: LogFn) -> Dict[str, Any]:
        deadline = time.time() + max(1.0, float(timeout))
        last_hint = 0.0
        while time.time() < deadline:
            data = self.try_get_token(state)
            if data:
                validate_token(data)
                return data
            self._drive_authorization(page, log)
            if time.time() - last_hint > 20:
                log(f"等待授权结果…当前页面: {self._page_brief(page)}")
                last_hint = time.time()
            page.wait_for_timeout(1500)
        raise PluginAuthError(
            "授权超时：token 接口始终未返回 accessToken。"
            f"当前页面: {self._page_brief(page)}。"
            "请确认已登录 WorkBuddy/X，并在授权页点击 Authorize app。"
        )

    @staticmethod
    def _page_brief(page) -> str:
        try:
            url = page.url[:160]
        except Exception:
            url = "<unknown>"
        try:
            body = " ".join(page.inner_text("body").split())[:120]
        except Exception:
            body = ""
        return f"{url} | {body}" if body else url

    @staticmethod
    def _visible(scope, label: str):
        try:
            locator = scope.get_by_text(label, exact=True)
            count = locator.count()
            if count and locator.nth(count - 1).is_visible():
                return locator.nth(count - 1)
        except Exception:
            return None
        return None

    def _drive_authorization(self, page, log: LogFn) -> None:
        """尽力推进授权页：Sign up with X -> Confirm -> X 登录 -> Authorize app。"""
        scopes = [page]
        try:
            scopes.extend(list(page.frames))
        except Exception:
            pass
        self._try_x_login(scopes, page, log)
        for label in ("Sign up with X", "Confirm", "Authorize app", "Authorize", "Allow"):
            for scope in scopes:
                locator = self._visible(scope, label)
                if locator is None:
                    continue
                try:
                    locator.click(timeout=1500)
                    log(f"已点击授权按钮：{label}")
                    page.wait_for_timeout(1200)
                    break
                except Exception:
                    continue

    def _try_x_login(self, scopes, page, log: LogFn) -> None:
        """X 授权页要求登录时，用台账里的 X 账密自动登录。"""
        if not (self._x_username and self._x_password):
            return
        for scope in scopes:
            try:
                inputs = scope.query_selector_all('input[name="text"], input[autocomplete="username"]')
            except Exception:
                continue
            for inp in inputs:
                try:
                    if not inp.is_visible():
                        continue
                    inp.fill(self._x_username, timeout=2000)
                    log(f"X 登录：已填写用户名 {self._x_username}")
                    self._click_scope_button(scope, page, ("Next", "下一步"))
                    page.wait_for_timeout(2000)
                    pw = scope.query_selector('input[name="password"]')
                    if pw:
                        pw.fill(self._x_password, timeout=3000)
                        log("X 登录：已填写密码")
                        self._click_scope_button(scope, page, ("Log in", "登录"))
                        page.wait_for_timeout(4000)
                    return
                except Exception:
                    continue

    def _click_scope_button(self, scope, page, labels) -> None:
        for label in labels:
            locator = self._visible(scope, label)
            if locator is not None:
                try:
                    locator.click(timeout=2000)
                    page.wait_for_timeout(1000)
                    return
                except Exception:
                    continue

    # --------------------------- 导出 ---------------------------
    def export(self, account: Dict[str, Any], token_data: Dict[str, Any],
               out_dir: str, expected_uid: str = "") -> Dict[str, str]:
        """生成三种导出文件，返回 {kind: path}。"""
        uid = expected_uid or str(account.get("uid") or "")
        validate_token(token_data, expected_uid=uid)
        if not str(account.get("uid") or "") and uid:
            account = dict(account, uid=uid)
        if not account.get("uid"):
            raise PluginAuthError("账号数据缺少 uid")

        bundle = {
            "workbuddy-desktop-ai.info": build_desktop_info(account, token_data),
            "magpie_workbuddy_ai_auth.json": build_magpie_auth(account, token_data),
            "workbuddy_auth.json": build_account_auth(account, token_data),
        }
        out = Path(out_dir)
        out.mkdir(parents=True, exist_ok=True)
        written: Dict[str, str] = {}
        for filename, payload in bundle.items():
            path = out / filename
            tmp = path.with_name(path.name + ".tmp")
            tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
            os.replace(tmp, path)
            written[filename] = str(path)
        return written


# ----------------------------------------------------------------------
# 高层便捷函数
# ----------------------------------------------------------------------
def export_from_token_file(account_ref: str, token_file: str,
                           out_dir: str = "", ledger_dir: str = "results/workbuddy_ai",
                           account_file: str = "") -> Dict[str, str]:
    """离线导出：已有 token JSON 时直接生成三种文件，不再打开浏览器。

    account_file 可指向 plugin 账号接口的原始响应（{"code":0,"data":{...}}），
    用于补齐台账里注册时刻的旧账号快照（uin / lastLogin 等字段可能已变化）。
    """
    record = find_account_record(account_ref, ledger_dir)
    token_path = Path(token_file)
    if not token_path.exists():
        raise PluginAuthError(f"token 文件不存在: {token_path}")
    token_data = json.loads(token_path.read_text(encoding="utf-8"))
    if isinstance(token_data, dict) and isinstance(token_data.get("data"), dict):
        token_data = token_data["data"]

    account: Dict[str, Any] = {}
    if account_file:
        snapshot_path = Path(account_file)
        if not snapshot_path.exists():
            raise PluginAuthError(f"账号快照文件不存在: {snapshot_path}")
        snapshot = json.loads(snapshot_path.read_text(encoding="utf-8"))
        if isinstance(snapshot, dict) and isinstance(snapshot.get("data"), dict):
            snapshot = snapshot["data"]
        if isinstance(snapshot, dict):
            account = dict(snapshot)
    if not account:
        account = record.get("raw_account") if isinstance(record.get("raw_account"), dict) else record
        account = dict(account)
    if not account.get("uid"):
        account["uid"] = record.get("uid", "")
    if not account.get("nickname"):
        account["nickname"] = record.get("nickname", "")
    target_dir = out_dir or str(Path(ledger_dir) / "exports" / (record.get("nickname") or record.get("uid") or "account"))
    auth = WorkbuddyPluginAuth({})
    return auth.export(account, token_data, target_dir, expected_uid=str(record.get("uid") or ""))



def save_account_snapshot(record: Dict[str, Any], account: Dict[str, Any],
                          ledger_dir: str = "results/workbuddy_ai") -> str:
    """把 plugin 账号接口返回的最新快照写回台账记录，便于后续离线导出。"""
    nickname = record.get("nickname") or account.get("nickname")
    if not nickname:
        return ""
    path = Path(ledger_dir) / f"account_{nickname}.json"
    if not path.exists():
        return ""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return ""
    data["raw_account"] = dict(account)
    if account.get("uid"):
        data["uid"] = account["uid"]
    if account.get("nickname"):
        data["nickname"] = account["nickname"]
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)
    return str(path)
