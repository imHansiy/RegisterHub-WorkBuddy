"""
WorkBuddy AI（workbuddy.ai）邮箱分裂注册提供器。

用途：Web 控制台后台任务调用。流程：
  1. 用邮箱（支持 Gmail +N 别名）注册 X（Twitter）账号；
  2. 用该 X 账号走 WorkBuddy.ai 的 `Sign up with X` OAuth；
  3. 拉取 /console/accounts 确认 personal 账号并保存。

说明：X 对同一 Gmail 的 + / 点号别名可能判定为重复邮箱；控制台会逐个记录
真实成功/失败，不会伪造成功账号。
"""
from __future__ import annotations

import json
import os
import random
import re
import shutil
import string
import tempfile
import time
from pathlib import Path
from typing import Any, Dict, Optional
from urllib.parse import parse_qs, urlparse

import requests


DEFAULT_CODE_URL = ""
X_SIGNUP_URL = "https://x.com/i/flow/signup"
WB_AUTH_URL = (
    "https://www.workbuddy.ai/auth/realms/copilot/protocol/openid-connect/auth"
    "?client_id=console&response_type=code&redirect_uri="
    "https%3A%2F%2Fwww.workbuddy.ai%2Flogin%2Fselect%3Fplatform%3Dwebsite%26state%3Dweb-console"
)


class ProviderError(RuntimeError):
    def __init__(self, message: str = "", screenshot: str = ""):
        super().__init__(message)
        self.screenshot = screenshot


class WorkbuddyAIProvider:
    """WorkBuddy.ai 邮箱账号注册实现（Playwright）。"""

    def __init__(self, config: Optional[Dict[str, Any]] = None):
        cfg = config or {}
        self.cfg = cfg
        self.code_url = cfg.get("x_code_api_url") or DEFAULT_CODE_URL
        self.headless = bool(cfg.get("headless", False))
        self.browser_channel = cfg.get("browser_channel", "chrome")
        proxy_cfg = cfg.get("proxy") or {}
        if isinstance(proxy_cfg, dict) and not proxy_cfg.get("server") and proxy_cfg.get("host"):
            protocol = str(proxy_cfg.get("protocol") or "socks5").lower()
            if protocol == "socks5h":
                protocol = "socks5"
            host, port = proxy_cfg.get("host"), proxy_cfg.get("port")
            proxy_cfg = {
                **proxy_cfg,
                "protocol": protocol,
                "server": f"{protocol}://{host}:{port}",
                "browser_server": f"http://{host}:{port}" if protocol == "socks5" else f"{protocol}://{host}:{port}",
            }
        self.proxy = proxy_cfg
        self._http = requests.Session()
        self._http.trust_env = False
        if self.proxy:
            self._http.proxies.update(self._requests_proxies())
        self._current_code_url = ""
        self._last_signup_error = ""

    def _playwright_proxy(self) -> Optional[Dict[str, str]]:
        if not self.proxy:
            return None
        result = {"server": str(self.proxy.get("browser_server") or self.proxy.get("server") or "")}
        if self.proxy.get("username"):
            result["username"] = str(self.proxy["username"])
        if self.proxy.get("password"):
            result["password"] = str(self.proxy["password"])
        return result if result["server"] else None

    def _requests_proxies(self) -> Dict[str, str]:
        server = str(self.proxy.get("server") or "")
        if not server:
            return {}
        if server.startswith("socks5://"):
            server = "socks5h://" + server[len("socks5://"):]
        if self.proxy.get("username"):
            from urllib.parse import quote, urlsplit, urlunsplit
            parts = urlsplit(server)
            auth = quote(str(self.proxy["username"]), safe="")
            if self.proxy.get("password"):
                auth += ":" + quote(str(self.proxy["password"]), safe="")
            server = urlunsplit((parts.scheme, f"{auth}@{parts.netloc}", parts.path, parts.query, parts.fragment))
        return {"http": server, "https": server}

    # ------------------------------------------------------------------
    # Public entry point
    # ------------------------------------------------------------------
    def register(self, email: str, password: str, phone: str = "", index: int = 1,
                 job_id: str = "", log=None, code_url: str = "") -> Dict[str, Any]:
        log = log or (lambda *_: None)
        self._last_signup_error = ""
        base_code_url = code_url or self.code_url
        if not base_code_url:
            raise ProviderError("未配置取码地址：请在任务中按 邮箱----取码地址 提供")
        self._current_code_url = (base_code_url
                                  .replace("{email}", email)
                                  .replace("{phone}", phone)
                                  .replace("{index}", str(index)))
        username = self._make_username(index)
        profile = tempfile.mkdtemp(prefix=f"wbai_{job_id}_{index}_")
        record: Dict[str, Any] = {
            "site": "workbuddy.ai",
            "method": "x_oauth",
            "email": email,
            "password": password,
            "x_username": username,
            "x_password": password,
            "phone": phone,
            "profile": profile,
            "status": "pending",
        }
        from playwright.sync_api import sync_playwright

        with sync_playwright() as p:
            ctx = p.chromium.launch_persistent_context(
                user_data_dir=profile,
                channel=self.browser_channel,
                headless=self.headless,
                args=[
                    "--disable-blink-features=AutomationControlled",
                    "--no-first-run",
                    "--no-default-browser-check",
                    "--start-maximized",
                ],
                ignore_default_args=["--enable-automation"],
                viewport={"width": 1440, "height": 900},
                locale="en-US",
                timezone_id="America/New_York",
                proxy=self._playwright_proxy(),
            )
            page = None
            try:
                page = ctx.pages[0] if ctx.pages else ctx.new_page()
                page.on("response", self._capture_signup_response)
                log(f"X 注册页加载中: {email}")
                page.goto(X_SIGNUP_URL, wait_until="domcontentloaded", timeout=90000)
                page.wait_for_timeout(10000)
                page.fill("input[name='username_or_email']", email)
                self._click_text(page, "Continue")
                page.wait_for_timeout(2500)
                body = page.inner_text("body")
                gate = self._detect_signup_gate(page, body)
                # 风控页（尤其 face liveness）可能延迟渲染，最多再等 12 秒
                deadline = time.time() + 12
                while not gate and time.time() < deadline:
                    if "Verification code" in body or "We sent you a security code" in body:
                        break
                    page.wait_for_timeout(1500)
                    body = page.inner_text("body")
                    gate = self._detect_signup_gate(page, body)
                if not gate and self._last_signup_error:
                    if "face_liveness" in self._last_signup_error:
                        gate = "face_liveness"
                    elif "Sorry, something is not right" in self._last_signup_error:
                        gate = "generic_block"
                if gate == "face_liveness":
                    raise ProviderError(
                        "X 触发活体人脸验证（face liveness）：当前出口 IP/设备被判定为高风险，"
                        "注册链路会停在活体人脸验证；请换住宅/移动 IP 或改用已有 X 账号"
                    )
                if gate == "generic_block":
                    raise ProviderError(
                        "X 拒绝新注册（Sorry, something is not right）：邮箱别名、临时邮箱域名或 IP 被风控"
                    )
                if "Verification code" not in body and "We sent you a security code" not in body:
                    raise ProviderError("X 未进入邮箱验证码页（可能邮箱别名被判定重复或设备/IP 被拦截）")

                code = self._wait_email_code()
                if not code:
                    raise ProviderError("未从取码接口获取到 X 邮箱验证码")
                page.locator("input").first.fill(code)
                self._click_text(page, "Continue")
                page.wait_for_timeout(2500)

                # Birthday
                if page.locator("select[name='date_of_birth-month']").count():
                    page.select_option("select[name='date_of_birth-month']", "1")
                    page.select_option("select[name='date_of_birth-day']", "15")
                    page.select_option("select[name='date_of_birth-year']", "1995")
                    self._click_text(page, "Continue")
                    page.wait_for_timeout(2500)

                # Name / username / password
                if page.locator("input[name='name']").count():
                    page.fill("input[name='name']", "Sosanna Binkley")
                    page.fill("input[name='username']", username)
                    page.fill("input[name='password']", password)
                    self._click_text(page, "Continue")
                    page.wait_for_timeout(3000)

                # Privacy preference
                if "Privacy preferences" in page.inner_text("body"):
                    try:
                        page.locator("button:has-text('Continue')").last.click(timeout=5000)
                    except Exception:
                        pass
                    page.wait_for_timeout(4000)

                # Verify X session
                page.goto("https://x.com/home", wait_until="domcontentloaded", timeout=60000)
                page.wait_for_timeout(4000)
                if not any(c.get("name") == "auth_token" for c in ctx.cookies()):
                    raise ProviderError("X 账号注册后未获得 auth_token")

                log(f"X 账号已创建: @{username}")
                account = self._workbuddy_oauth(page, log)
                record.update(account)
                record["status"] = "success"
                record["cookies"] = [
                    {"name": c["name"], "value": c["value"], "domain": c["domain"], "path": c["path"]}
                    for c in ctx.cookies()
                ]
                record["created_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
                return record
            except Exception as exc:
                shot = self._capture_failure(page, job_id, index)
                if isinstance(exc, ProviderError):
                    if not exc.screenshot:
                        exc.screenshot = shot
                else:
                    wrapped = ProviderError(str(exc), screenshot=shot)
                    raise wrapped from exc
                raise
            finally:
                ctx.close()

    # ------------------------------------------------------------------
    # X helpers
    # ------------------------------------------------------------------
    def _capture_signup_response(self, response) -> None:
        """记录 X begin_login 的原始响应，UI 不渲染错误时用于归因。"""
        try:
            if "begin_login" not in response.url and "/onboarding/web/actions" not in response.url:
                return
            text = response.text()
            if text:
                self._last_signup_error = text
        except Exception:
            return

    @staticmethod
    def _capture_failure(page, job_id: str, index: int) -> str:
        """保存失败瞬间截图，Web 控制台用于展示最后卡点。"""
        if page is None:
            return ""
        try:
            out_dir = Path("results/workbuddy_ai/screenshots")
            out_dir.mkdir(parents=True, exist_ok=True)
            name = f"{job_id or 'manual'}_{index}_{time.strftime('%Y%m%d_%H%M%S')}.png"
            path = out_dir / name
            page.screenshot(path=str(path), full_page=True)
            return str(path)
        except Exception:
            return ""

    @staticmethod
    def _detect_signup_gate(page, body: str) -> str:
        """识别 X 注册页的硬性风控页；返回 face_liveness / generic_block / 空字符串。"""
        url = str(getattr(page, "url", "") or "")
        if "face_liveness" in url:
            return "face_liveness"
        if any(text in body for text in (
            "Confirm you're a human", "Confirm you’re a human",
            "Confirm with Face", "face liveness", "活体",
        )):
            return "face_liveness"
        if "Sorry, something is not right" in body:
            return "generic_block"
        return ""

    def _wait_email_code(self) -> str:
        deadline = time.time() + 120
        last = None
        while time.time() < deadline:
            try:
                data = self._http.get(self._current_code_url or self.code_url, timeout=10).json()
                value = data.get("data") if isinstance(data, dict) else None
                code = value.get("code") if isinstance(value, dict) else None
                if code and code != last:
                    return str(code)
                last = code
            except Exception:
                pass
            time.sleep(2)
        return ""

    @staticmethod
    def _click_text(page, text: str):
        try:
            page.get_by_text(text, exact=True).last.click(timeout=5000)
            return True
        except Exception:
            return False

    @staticmethod
    def _make_username(index: int) -> str:
        suffix = "".join(random.choices(string.ascii_letters + string.digits, k=4))
        return f"User{index}{suffix}"

    # ------------------------------------------------------------------
    # WorkBuddy OAuth
    # ------------------------------------------------------------------
    def _workbuddy_oauth(self, page, log) -> Dict[str, Any]:
        page.goto(WB_AUTH_URL, wait_until="domcontentloaded", timeout=90000)
        page.wait_for_timeout(2500)
        try:
            page.get_by_role("link", name="Sign up with X").first.click(timeout=8000)
        except Exception:
            raise ProviderError("WorkBuddy 页面未找到 Sign up with X")
        page.wait_for_timeout(1200)
        self._click_text(page, "Confirm")
        page.wait_for_timeout(3500)
        for label in ("Authorize app", "Authorize", "Allow", "Continue"):
            try:
                page.get_by_text(label, exact=True).last.click(timeout=4000)
                break
            except Exception:
                continue
        page.wait_for_timeout(5000)
        callback = page.url
        log(f"WorkBuddy 回调: {callback[:120]}")
        code = ""
        try:
            code = parse_qs(urlparse(callback).query).get("code", [""])[0]
        except Exception:
            pass
        if code:
            try:
                page.evaluate(
                    """async (a) => {
                      const r = await fetch('/console/auth/login?platform=website&state=' +
                        encodeURIComponent(a) + '&domain=www.workbuddy.ai',
                        {credentials:'include', headers:{'X-Domain':'www.workbuddy.ai','Accept':'application/json'}});
                      return r.status;
                    }""",
                    code,
                )
            except Exception:
                pass
        page.wait_for_timeout(1500)
        page.goto("https://www.workbuddy.ai/console/accounts", wait_until="domcontentloaded", timeout=60000)
        page.wait_for_timeout(1500)
        payload = page.evaluate(
            """async () => {
              const r = await fetch('/console/accounts', {credentials:'include',
                headers:{'Accept':'application/json','X-Requested-With':'XMLHttpRequest','X-Domain':'www.workbuddy.ai'}});
              return await r.text();
            }"""
        )
        try:
            data = json.loads(payload)
            accounts = (data.get("data") or {}).get("accounts") or []
        except Exception:
            accounts = []
        if not accounts:
            raise ProviderError("WorkBuddy 未返回 personal 账号（可能被风控或未完成登录）")
        account = next((a for a in accounts if str(a.get("type", "")).lower() == "personal"), accounts[0])
        # complete region if needed
        if not account.get("areaInfoComplete"):
            try:
                page.evaluate(
                    """async () => { await fetch('/console/login/account', {method:'POST', credentials:'include',
                      headers:{'Content-Type':'application/json','Accept':'application/json','X-Domain':'www.workbuddy.ai'},
                      body: JSON.stringify({attributes:{countryCode:['852'],countryFullName:['Hong Kong, China'],countryName:['HK']}})}); }"""
                )
                page.wait_for_timeout(1500)
            except Exception:
                pass
        return {
            "uid": account.get("uid", ""),
            "nickname": account.get("nickname", ""),
            "uin": account.get("uin", ""),
            "type": account.get("type", "personal"),
            "area_info_complete": bool(account.get("areaInfoComplete", False)),
            "raw_account": account,
        }

    # ------------------------------------------------------------------
    # One-click login
    # ------------------------------------------------------------------
    def open_login(self, record: Dict[str, Any]) -> str:
        """用账号保存的 profile 启动本机 Chrome 打开工作区。"""
        profile = record.get("profile")
        if profile and Path(profile).exists():
            chrome = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
            import subprocess
            subprocess.Popen(
                [chrome, f"--user-data-dir={profile}", "--no-first-run",
                 "--no-default-browser-check", "https://www.workbuddy.ai/app"],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
            return "https://www.workbuddy.ai/app"
        return "https://www.workbuddy.ai/app"
