"""
WorkBuddy (workbuddy.cn) 手机号自动注册适配器.

流程（协议优先，纯 HTTP，单号约 2~4 秒）：
    1. GET  /auth/realms/copilot/protocol/openid-connect/auth   建立 Keycloak 登录会话
    2. GET  /auth/realms/copilot/sms/authentication-code       向目标手机号发送短信
    3. 轮询短信接码平台，取得 6 位验证码
    4. POST /auth/realms/copilot/login-actions/authenticate    手机号 + 验证码登录（首次即注册）
    5. GET  /console/accounts                                   二次校验登录态与账号 UID
    6. POST /console/login/account                              补全国家/地区（新号必填）
    7. 保存完整账号档案（手机号 / UID / Cookie / 账号 JSON）

设计约束：
* 任何“成功”都必须以 /console/accounts 返回真实 personal 账号为准，禁止以“短信已发送”冒充成功。
* 短信验证码只从用户配置的接码接口读取，不在本地伪造。
* 若目标站升级风控（腾讯验证码 / 设备指纹），走 browser fallback 或由用户在五段式报告中决策。
"""
from __future__ import annotations

import json
import re
import secrets
import time
from html import unescape
from pathlib import Path
from typing import Any, Dict, List, Optional

import requests

from core.adapter import BaseSiteAdapter
from core.sms_client import PhonePool, SmsCodeClient, SmsRateLimitedError


class WorkbuddyError(RuntimeError):
    """WorkBuddy 注册链路异常。"""


class CaptchaRequiredError(WorkbuddyError):
    """目标站要求人机验证（腾讯验证码 / TCaptcha）。"""


class AccountRestrictedError(WorkbuddyError):
    """目标站风控返回“账号访问受限”（安全策略限制）。"""


class WorkbuddyAdapter(BaseSiteAdapter):
    """WorkBuddy 手机号注册机（协议优先）。"""

    BASE_URL = "https://www.workbuddy.cn"
    LOGIN_PAGE = "https://www.workbuddy.cn/login/"
    AUTHORIZE_PATH = "/auth/realms/copilot/protocol/openid-connect/auth"
    SMS_PATH = "/auth/realms/copilot/sms/authentication-code"
    REDIRECT_URI = "https://www.workbuddy.cn/console/accounts/.apisix/redirect"

    def __init__(self, page, context, config=None):
        super().__init__(page, context, config)
        self.cfg = self._site_config(config or {})
        self.base_url = str(self.cfg.get("base_url") or self.BASE_URL).rstrip("/")
        self.domain = self.cfg.get("domain") or self.base_url.split("//", 1)[-1].split("/", 1)[0]
        self.ledger_dir = Path(self.cfg.get("ledger_dir", "results/workbuddy"))
        self.ledger_dir.mkdir(parents=True, exist_ok=True)
        self.accounts_file = self.ledger_dir / "accounts.jsonl"
        self.phone_pool = PhonePool(
            phones=self.cfg.get("phones") or [],
            phones_file=self.cfg.get("phones_file"),
            ledger_dir=str(self.ledger_dir),
            default_area_code=self.cfg.get("default_area_code", "+86"),
        )
        self.sms_client = SmsCodeClient(
            self.cfg.get("sms_api") or {},
            ledger_dir=str(self.ledger_dir),
            proxies=self._proxies(),
        )
        self.session = requests.Session()
        # 默认不走 macOS/环境代理，避免接码短链被代理池绕断；需要时显式配置 proxy
        self.session.trust_env = bool(self.cfg.get("use_env_proxy", False))
        self.form_action: Optional[str] = None
        self.form_hidden: Dict[str, str] = {}
        self.sms_code: Optional[str] = None
        self._account_confirmed = False
        self._region_pending = False
        self._trial_activated = False
        self._last_error: Optional[str] = None
        self._request_timeout = float(self.cfg.get("request_timeout", 30))

        user_agent = ""
        try:
            if self.page is not None:
                user_agent = self.page.evaluate("navigator.userAgent") or ""
        except Exception:
            user_agent = ""
        self.user_agent = user_agent or self.cfg.get(
            "user_agent",
            "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
            "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
        )
        self.session.headers.update({
            "User-Agent": self.user_agent,
            "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
            "Origin": self.base_url,
            "Referer": self.LOGIN_PAGE,
        })
        if self.cfg.get("proxy"):
            self.session.proxies.update({"http": self.cfg["proxy"], "https": self.cfg["proxy"]})

    # ------------------------------------------------------------------
    # Config helpers
    # ------------------------------------------------------------------
    @staticmethod
    def _site_config(config: Dict[str, Any]) -> Dict[str, Any]:
        """Accept either `{"workbuddy": {...}}` or a flat site config."""
        if isinstance(config.get("workbuddy"), dict):
            return dict(config["workbuddy"])
        return dict(config)

    def _proxies(self) -> Optional[Dict[str, str]]:
        proxy = self.cfg.get("proxy")
        if not proxy:
            return None
        return {"http": proxy, "https": proxy}

    def target_url(self=None) -> str:
        return WorkbuddyAdapter.LOGIN_PAGE

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------
    def prepare_identity(self) -> Dict[str, Any]:
        phone = self.phone_pool.next_phone()
        if not phone:
            raise WorkbuddyError(
                "手机号池为空：请在 phones.txt（或 config.json -> workbuddy.phones）中填入待注册手机号"
            )
        # 支持“手机号|http://...getcode?phone=...”逐号自带取码地址
        note = getattr(self.phone_pool, "last_note", "") or ""
        if note.startswith("http://") or note.startswith("https://"):
            sms_cfg = dict(self.cfg.get("sms_api") or {})
            sms_cfg["url"] = note
            self.sms_client = SmsCodeClient(
                sms_cfg, ledger_dir=str(self.ledger_dir), proxies=self._proxies()
            )
            print(f"[*] [workbuddy] 使用号码自带取码地址: {note[:80]}…")
        self.account_data = {
            "email": phone,
            "phone": phone,
            "password": "",
            "username": "",
            "status": "pending",
        }
        print(f"[*] [workbuddy] 领取手机号: {phone}")
        return self.account_data

    def run(self) -> bool:
        """Override base lifecycle: protocol-first, no page navigation needed."""
        phone = ""
        try:
            identity = self.prepare_identity()
            phone = identity["phone"]
            if not self.fill_form(identity):
                self._finish_phone(phone, success=False)
                return False
            ok = self.submit_and_confirm()
            if ok:
                self._finish_phone(phone, success=True)
            else:
                self._finish_phone(phone, success=self._account_confirmed, note=self._last_error or "")
            return ok
        except CaptchaRequiredError as exc:
            self._last_error = str(exc)
            print(f"[!] [workbuddy] {exc}")
            if phone:
                self.phone_pool.mark(phone, "failed", "captcha_required")
            return False
        except AccountRestrictedError as exc:
            self._last_error = str(exc)
            print(f"[!] [workbuddy] 账号访问受限: {exc}")
            if phone:
                self.phone_pool.mark(phone, "restricted", "account_access_restricted")
            return False
        except Exception as exc:
            self._last_error = str(exc)
            print(f"[-] [workbuddy] 注册异常: {exc}")
            if phone:
                self.phone_pool.mark(phone, "failed", str(exc)[:180])
            return False

    def _finish_phone(self, phone: str, success: bool, note: str = ""):
        if success and self._account_confirmed:
            self.phone_pool.mark(phone, "success", note or "account_confirmed")
        elif not self._account_confirmed:
            self.phone_pool.mark(phone, "failed", note or "registration_failed")

    # ------------------------------------------------------------------
    # Step 1~2: Keycloak session + SMS
    # ------------------------------------------------------------------
    def _open_login_session(self) -> None:
        params = {
            "redirect_uri": self.REDIRECT_URI,
            "scope": "openid offline_access",
            "response_type": "code",
            "client_id": "console",
            "state": secrets.token_hex(16),
        }
        resp = self.session.get(self.base_url + self.AUTHORIZE_PATH, params=params,
                                timeout=self._request_timeout)
        if resp.status_code != 200:
            raise WorkbuddyError(f"建立登录会话失败: HTTP {resp.status_code}")
        action_match = re.search(
            r'<form[^>]+id="kc-form-login"[^>]*action="([^"]+)"', resp.text, re.S
        )
        if not action_match:
            if "captcha" in resp.text.lower():
                raise CaptchaRequiredError("登录会话页触发人机验证")
            raise WorkbuddyError("未找到 Keycloak 登录表单，站点结构可能已更新")
        self.form_action = unescape(action_match.group(1))
        self.form_hidden = {}
        for tag in re.findall(r"<input\b[^>]*>", resp.text, re.I):
            attrs = {k.lower(): unescape(v) for k, v in re.findall(
                r'([A-Za-z_:][-A-Za-z0-9_:.]*)\s*=\s*"([^"]*)"', tag
            )}
            name = attrs.get("name", "")
            if attrs.get("type", "").lower() != "hidden" or not name:
                continue
            if name in ("phoneNumber", "code", "phoneActivated", "credentialId", "login"):
                continue
            self.form_hidden[name] = attrs.get("value", "")
        print("[*] [workbuddy] Keycloak 登录会话已建立")

    def _request_sms(self, phone: str) -> float:
        sent_at = time.time()
        headers = {"Accept": "application/json, text/plain, */*", "X-Requested-With": "XMLHttpRequest"}
        resp = self.session.get(
            self.base_url + self.SMS_PATH,
            params={"phoneNumber": phone},
            headers=headers,
            timeout=self._request_timeout,
        )
        body = resp.text or ""
        low = body.lower()
        if resp.status_code == 429 or "rate" in low and "limit" in low:
            raise SmsRateLimitedError(f"短信发送被限流: HTTP {resp.status_code} {body[:160]}")
        if "captcha" in low or "verify" in low and "tencent" in low:
            raise CaptchaRequiredError("短信发送触发腾讯人机验证（captcha_required）")
        if resp.status_code >= 400:
            raise WorkbuddyError(f"短信发送失败: HTTP {resp.status_code} {body[:200]}")
        try:
            payload = resp.json()
        except Exception:
            payload = {}
        if isinstance(payload, dict) and payload.get("error"):
            raise WorkbuddyError(f"短信发送失败: {payload.get('error')} {payload.get('error_description', '')}".strip())
        expires = payload.get("expires_in") if isinstance(payload, dict) else None
        print(f"[*] [workbuddy] 短信已发送至 {phone}（有效期: {expires or '未知'}s）")
        return sent_at

    def _browser_send_sms(self, phone: str) -> float:
        """浏览器兜底：在真机 Chrome 中填手机号并点击获取验证码（可人工过验证码）。"""
        if self.page is None:
            raise CaptchaRequiredError("需要浏览器兜底但当前没有可用 page")
        self.page.goto(self.LOGIN_PAGE + "?platform=admin", wait_until="domcontentloaded", timeout=45000)
        frame = self.page
        # 登录页既可能直接渲染 Keycloak，也可能嵌在 iframe 中。
        if self.page.locator("#phoneNumber").count() == 0:
            try:
                frame = self.page.frame_locator("iframe[src*='/auth/realms/']")
            except Exception:
                frame = self.page
        frame.locator("#phoneNumber").wait_for(state="visible", timeout=20000)
        digits = re.sub(r"\D", "", phone)
        if phone.startswith("+86"):
            digits = digits[2:]
        frame.locator("#phoneNumber").fill(digits)
        frame.locator(".code-btn").click()
        # 等待按钮进入倒计时（说明短信已发出）；期间用户可手动完成验证码。
        deadline = time.time() + float(self.cfg.get("captcha_wait", 180))
        while time.time() < deadline:
            try:
                text = frame.locator(".code-btn").input_value(timeout=2000)
            except Exception:
                text = ""
            if text and text != "获取验证码":
                print("[*] [workbuddy] 浏览器兜底：短信已发送")
                # 将浏览器 Cookie 同步到协议会话
                try:
                    for c in self.context.cookies():
                        self.session.cookies.set(c.get("name"), c.get("value"),
                                                 domain=c.get("domain") or "www.workbuddy.cn",
                                                 path=c.get("path") or "/")
                except Exception:
                    pass
                return time.time()
            time.sleep(1.0)
        raise CaptchaRequiredError("浏览器兜底等待验证码超时（可能仍卡在人机验证）")

    # ------------------------------------------------------------------
    # Step 3: fill / submit
    # ------------------------------------------------------------------
    def fill_form(self, identity: Dict[str, Any]) -> bool:
        phone = identity["phone"]
        try:
            self._open_login_session()
            sent_at = self._request_sms(phone)
        except CaptchaRequiredError:
            if self.cfg.get("captcha_mode", "browser") == "browser":
                sent_at = self._browser_send_sms(phone)
            else:
                raise
        except SmsRateLimitedError as exc:
            raise WorkbuddyError(str(exc)) from exc

        code = self.sms_client.wait_for_code(
            phone,
            timeout=float(self.cfg.get("sms_timeout", 150)),
            since_ts=sent_at,
        )
        self.sms_code = code
        identity["sms_code"] = code
        return True

    def _submit_verification(self, phone: str, code: str) -> None:
        if not self.form_action:
            raise WorkbuddyError("登录表单 action 缺失，无法提交验证码")
        data = dict(self.form_hidden)
        data.update({
            "phoneActivated": "true",
            "phoneNumber": phone,
            "code": code,
            "credentialId": "",
            "login": "登录",
        })
        resp = self.session.post(self.form_action, data=data, allow_redirects=False,
                                 timeout=self._request_timeout)
        if resp.status_code in (301, 302, 303, 307, 308):
            location = resp.headers.get("Location", "")
            if not location:
                raise WorkbuddyError("登录成功响应缺少跳转地址")
            if location.startswith("/"):
                location = self.base_url + location
            follow = self.session.get(location, allow_redirects=True, timeout=self._request_timeout)
            if follow.status_code >= 400:
                raise WorkbuddyError(f"登录跳转失败: HTTP {follow.status_code}")
            print("[*] [workbuddy] 验证码校验通过，已建立控制台会话")
            return

        # 200 表示仍停留在登录页，通常是验证码错误/过期
        page_text = resp.text or ""
        if "账号访问受限" in page_text or "安全策略限制" in page_text:
            raise AccountRestrictedError("WorkBuddy 账号访问受限（安全策略限制），该手机号被目标站风控拦截")
        error = self._extract_form_error(page_text)
        if "captcha" in page_text.lower():
            raise CaptchaRequiredError("提交验证码时触发人机验证")
        raise WorkbuddyError(f"验证码校验失败: {error or '未知错误'}")

    @staticmethod
    def _extract_form_error(page_text: str) -> str:
        if "账号访问受限" in page_text:
            return "账号访问受限（安全策略限制）"
        if "安全策略限制" in page_text:
            return "安全策略限制"
        patterns = [
            r'class="[^"]*kc-feedback-text[^"]*"[^>]*>(.*?)</(?:span|div)>',
            r'id="input-error"[^>]*>(.*?)</(?:span|div)>',
        ]
        for pattern in patterns:
            for match in re.findall(pattern, page_text, re.S):
                text = re.sub(r"<[^>]+>", "", unescape(match)).strip()
                if text and "{{" not in text:
                    return text
        return ""

    # ------------------------------------------------------------------
    # Step 4~6: account verification + region completion
    # ------------------------------------------------------------------
    def _get_accounts(self) -> List[Dict[str, Any]]:
        resp = self.session.get(
            self.base_url + "/console/accounts",
            headers={
                "Accept": "application/json, text/plain, */*",
                "X-Requested-With": "XMLHttpRequest",
                "X-Domain": self.domain,
            },
            allow_redirects=False,
            timeout=self._request_timeout,
        )
        if resp.status_code in (301, 302, 303, 307, 308):
            raise WorkbuddyError(f"控制台未登录（HTTP {resp.status_code} 跳转）")
        if resp.status_code != 200:
            raise WorkbuddyError(f"读取账号信息失败: HTTP {resp.status_code} {resp.text[:160]}")
        try:
            payload = resp.json()
        except Exception:
            raise WorkbuddyError("账号接口返回非 JSON（可能被登录页拦截）")
        return self._unwrap_accounts(payload)

    @staticmethod
    def _unwrap_accounts(payload: Any) -> List[Dict[str, Any]]:
        if isinstance(payload, list):
            return [x for x in payload if isinstance(x, dict)]
        if not isinstance(payload, dict):
            return []
        direct = payload.get("accounts")
        if isinstance(direct, list):
            return [x for x in direct if isinstance(x, dict)]
        data = payload.get("data")
        if isinstance(data, dict):
            if isinstance(data.get("accounts"), list):
                return [x for x in data["accounts"] if isinstance(x, dict)]
            nested = data.get("data")
            if isinstance(nested, dict) and isinstance(nested.get("accounts"), list):
                return [x for x in nested["accounts"] if isinstance(x, dict)]
        if isinstance(data, list):
            return [x for x in data if isinstance(x, dict)]
        return []

    @staticmethod
    def _pick_personal(accounts: List[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
        for account in accounts:
            if str(account.get("type", "")).lower() == "personal":
                return account
        return accounts[0] if accounts else None

    def _complete_region(self, account: Dict[str, Any]) -> bool:
        if not self.cfg.get("complete_region", True):
            return True
        if self._is_region_complete(account):
            return True
        print("[*] [workbuddy] 新账号需补全国家/地区，正在提交…")
        for region in self._region_candidates():
            try:
                resp = self.session.post(
                    self.base_url + "/console/login/account",
                    json={"attributes": region},
                    headers={
                        "Accept": "application/json, text/plain, */*",
                        "Content-Type": "application/json; charset=utf-8",
                        "X-Requested-With": "XMLHttpRequest",
                        "X-Domain": self.domain,
                    },
                    timeout=self._request_timeout,
                )
                if resp.status_code >= 400:
                    print(f"[!] [workbuddy] 地区补全返回 HTTP {resp.status_code}: {resp.text[:120]}")
                    continue
            except requests.RequestException as exc:
                print(f"[!] [workbuddy] 地区补全请求异常: {exc}")
                continue

            for _ in range(2):
                time.sleep(1.0)
                try:
                    accounts = self._get_accounts()
                except WorkbuddyError:
                    continue
                current = self._pick_personal(accounts)
                if current and self._is_region_complete(current):
                    print("[+] [workbuddy] 国家/地区补全完成")
                    self._trial_activated = self._activate_account(current)
                    return True
        self._region_pending = True
        print("[!] [workbuddy] 地区补全未确认（账号已创建，可按需人工补填）")
        return False

    def _region_candidates(self) -> List[Dict[str, List[str]]]:
        configured = self.cfg.get("region_candidates")
        if configured:
            return configured
        configured = self.cfg.get("region")
        if configured:
            return [configured]
        # 与网页端默认逻辑一致：大陆手机号在计费侧通常映射为香港地区；失败再回退大陆。
        return [
            {"countryCode": ["852"], "countryFullName": ["Hong Kong, China"], "countryName": ["HK"]},
            {"countryCode": ["86"], "countryFullName": ["China"], "countryName": ["CN"]},
            {"countryCode": ["65"], "countryFullName": ["Singapore"], "countryName": ["SG"]},
        ]

    def _activate_account(self, account: Dict[str, Any]) -> bool:
        """与网页端一致：注册云账号并领取 IDE 试用额度（best-effort，不阻断建号）。"""
        if not self.cfg.get("activate_trial", True):
            return True
        uid = account.get("uid") or account.get("user_id") or ""
        if not uid:
            return False
        headers = {
            "Accept": "application/json, text/plain, */*",
            "X-Requested-With": "XMLHttpRequest",
            "X-Domain": self.domain,
        }
        try:
            resp = self.session.get(
                self.base_url + "/auth/realms/copilot/overseas/user/register",
                params={"userId": uid}, headers=headers, timeout=self._request_timeout,
            )
            if resp.status_code >= 400:
                print(f"[!] [workbuddy] 云账号注册返回 HTTP {resp.status_code}")
                return False
            time.sleep(1.5)
            trial = self.session.post(
                self.base_url + "/billing/ide/trial", headers=headers,
                timeout=self._request_timeout,
            )
            if trial.status_code >= 400:
                print(f"[!] [workbuddy] 试用额度领取返回 HTTP {trial.status_code}")
                return False
            print("[+] [workbuddy] 云账号注册 + 试用额度领取完成")
            return True
        except requests.RequestException as exc:
            print(f"[!] [workbuddy] 额度激活异常: {exc}")
            return False

    @staticmethod
    def _is_region_complete(account: Dict[str, Any]) -> bool:
        for key in ("areaInfoComplete", "area_info_complete", "areaComplete", "region_completed"):
            if key in account:
                return bool(account.get(key))
        return False

    # ------------------------------------------------------------------
    # Step 7: persistence
    # ------------------------------------------------------------------
    def _persist_account(self, account: Dict[str, Any], final: bool = True):
        cookies = []
        for cookie in self.session.cookies:
            cookies.append({
                "name": cookie.name,
                "value": cookie.value,
                "domain": cookie.domain,
                "path": cookie.path,
                "secure": bool(cookie.secure),
            })
        record = {
            "site": "workbuddy",
            "phone": self.account_data.get("phone"),
            "email": self.account_data.get("phone"),
            "account_type": "WorkBuddy CN",
            "uid": account.get("uid") or account.get("user_id") or "",
            "uin": account.get("uin") or "",
            "nickname": account.get("display_name") or account.get("nickname") or "",
            "enterprise_id": account.get("enterprise_id") or account.get("enterpriseId") or "",
            "area_info_complete": self._is_region_complete(account),
            "trial_activated": bool(account.get("trial_activated") or account.get("trialActivated")),
            "cookies": cookies,
            "raw_account": account,
            "created_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        }
        if final:
            with open(self.accounts_file, "a", encoding="utf-8") as f:
                f.write(json.dumps(record, ensure_ascii=False) + "\n")
        # 便于人工直接使用的单账号快照
        snapshot = self.ledger_dir / f"account_{re.sub(r'[^0-9]', '', self.account_data.get('phone', ''))}.json"
        with open(snapshot, "w", encoding="utf-8") as f:
            json.dump(record, f, ensure_ascii=False, indent=2)
        self.account_data["username"] = record["nickname"] or record["uid"]
        self.account_data["uid"] = record["uid"]
        print(f"[+] [workbuddy] 账号档案已保存: {snapshot}")

        # 同步会话 Cookie 到 Playwright 上下文，便于后续浏览器复核
        try:
            if self.context is not None:
                pw_cookies = []
                for c in cookies:
                    item = {
                        "name": c["name"], "value": c["value"],
                        "domain": c["domain"] or "www.workbuddy.cn",
                        "path": c["path"] or "/",
                    }
                    if c["secure"]:
                        item["secure"] = True
                    pw_cookies.append(item)
                if pw_cookies:
                    self.context.add_cookies(pw_cookies)
        except Exception:
            pass

    def submit_and_confirm(self) -> bool:
        phone = self.account_data["phone"]
        code = self.sms_code or ""
        if not code:
            self._last_error = "缺少短信验证码"
            return False

        self._submit_verification(phone, code)
        accounts = self._get_accounts()
        personal = self._pick_personal(accounts)
        if not personal:
            self._last_error = "登录后未读取到个人账号（可能仍在注册等待页）"
            raise WorkbuddyError(self._last_error)

        self._account_confirmed = True
        self.account_data["status"] = "registered"
        self.account_data["uid"] = personal.get("uid") or personal.get("user_id") or ""
        self.account_data["username"] = personal.get("display_name") or personal.get("nickname") or ""
        print(f"[+] [workbuddy] 注册成功: {phone}  UID={self.account_data['uid']}")

        # 先落盘原始账号（快照），再做地区补全，防止最后一步异常导致丢号
        self._persist_account(personal, final=False)
        region_ok = self._complete_region(personal)
        personal["trial_activated"] = self._trial_activated
        if region_ok:
            personal["areaInfoComplete"] = True
            personal["area_info_complete"] = True
        else:
            self._last_error = "账号已创建，但国家/地区补全未确认"
        self._persist_account(personal, final=True)
        if not region_ok and self.cfg.get("require_region_complete", False):
            return False
        # 账号本身已通过 /console/accounts 二次校验，视为注册成功；地区待补全会在备注中保留
        return True
