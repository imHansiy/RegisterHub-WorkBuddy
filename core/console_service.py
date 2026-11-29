"""
Web Console 后台任务服务。
为 web_console.py 提供任务队列、账号台账、日志和一键登录能力。
"""
from __future__ import annotations

import contextlib
import json
import os
import random
import re
import secrets
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional
from urllib.parse import quote, urlsplit, urlunsplit

import requests

from core.identity import generate_compliant_password
from core.sms_client import normalize_phone
from core.workbuddy_ai_provider import WorkbuddyAIProvider
from core.workbuddy_plugin_auth import (
    PluginAuthError,
    WorkbuddyPluginAuth,
    find_account_record,
    save_account_snapshot,
)


def parse_email_entries(text: str, default_code_url: str = "") -> List[Dict[str, str]]:
    """解析邮箱列表文本：每行 `邮箱----取码地址`，也支持纯邮箱行。"""
    entries: List[Dict[str, str]] = []
    seen = set()
    for raw in (text or "").replace("\r", "").split("\n"):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if "----" in line:
            email, code_url = line.split("----", 1)
        else:
            email, code_url = line, default_code_url
        email = email.strip()
        code_url = code_url.strip()
        if "@" not in email:
            raise ValueError(f"邮箱格式无效: {line}")
        if email.lower() in seen:
            continue
        seen.add(email.lower())
        entries.append({"email": email, "code_url": code_url})
    if not entries:
        raise ValueError("请输入至少一个邮箱")
    return entries


def parse_phone_entries(text: str, default_area_code: str = "+852") -> List[Dict[str, str]]:
    """解析国内版手机号列表：每行 `手机号|取码地址`，也支持 `----` 分隔。"""
    entries: List[Dict[str, str]] = []
    seen = set()
    for raw in (text or "").replace("\r", "").split("\n"):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if "|" in line:
            phone_raw, code_url = line.split("|", 1)
        elif "----" in line:
            phone_raw, code_url = line.split("----", 1)
        else:
            phone_raw, code_url = line, ""
        phone_raw = phone_raw.strip()
        code_url = code_url.strip()
        area = default_area_code
        match = re.search(r"(?:phone|mobile)=(?:%2B|\+)?(86|852|853)", code_url, re.I)
        if match:
            area = "+" + match.group(1)
        phone = normalize_phone(phone_raw, area)
        if not phone:
            raise ValueError(f"手机号格式无效: {line}")
        if phone in seen:
            continue
        seen.add(phone)
        entries.append({"phone": phone, "code_url": code_url})
    if not entries:
        raise ValueError("请输入至少一个手机号")
    return entries


def build_email_aliases(email: str, count: int, suffix: str = "+{rand}",
                        include_original: bool = False, seed: Any = None) -> List[str]:
    """生成邮箱别名。

    suffix 规则：
      - 含 `{i}`：按序号替换；
      - 含 `{rand}` / `{random}`：替换为 5 位随机数字；
      - 两者都没有：自动在末尾补 5 位随机数字。
    include_original=True 时，原始邮箱排在第一位。
    """
    email = (email or "").strip()
    if "@" not in email:
        raise ValueError(f"邮箱格式无效: {email}")
    try:
        count = max(0, int(count))
    except Exception:
        count = 0
    local, domain = email.split("@", 1)
    pattern = (suffix or "+{rand}").strip()
    if "{i}" not in pattern and "{rand}" not in pattern and "{random}" not in pattern:
        pattern += "{rand}"
    rng = random.Random(seed if seed is not None else time.time_ns())
    aliases: List[str] = []
    if include_original:
        aliases.append(email)
    base_local = local.split("+", 1)[0]
    for index in range(1, count + 1):
        rendered = pattern.replace("{i}", str(index))
        digits = "".join(str(rng.randrange(10)) for _ in range(5))
        rendered = rendered.replace("{rand}", digits).replace("{random}", digits)
        aliases.append(f"{base_local}{rendered}@{domain}")
    return aliases


def normalize_proxy(proxy: Optional[Dict[str, Any]], default_protocol: str = "socks5") -> Dict[str, str]:
    """解析并规范化代理配置。

    支持三种输入：
      1. `host:port:username:password`（默认按 SOCKS5 解析）
      2. `socks5://host:port` / `http://host:port` + 独立的 username/password
      3. `{"protocol": "socks5", "host": "...", "port": 1111, "username": "...", "password": "..."}`
         或对应的 JSON 字符串

    返回的 `server` 用于 requests，`browser_server` 用于 Playwright：
    SOCKS5 带认证时 Chromium 不支持原生认证，默认使用同端口的 HTTP 兼容入口。
    """
    if not proxy:
        return {}
    if isinstance(proxy, str):
        raw = proxy.strip()
        if not raw:
            return {}
        if raw.startswith("{"):
            try:
                proxy = json.loads(raw)
            except Exception as exc:
                raise ValueError(f"代理 JSON 格式无效: {exc}") from exc
        else:
            proxy = {"server": raw}
    if not isinstance(proxy, dict):
        raise ValueError("代理配置必须是对象或字符串")
    # 兼容把整段 JSON 粘进“代理地址”输入框的情况
    raw_server = str(proxy.get("server") or "").strip()
    if raw_server.startswith("{"):
        try:
            inner = json.loads(raw_server)
        except Exception as exc:
            raise ValueError(f"代理 JSON 格式无效: {exc}") from exc
        if isinstance(inner, dict):
            merged = dict(inner)
            for key, value in proxy.items():
                if key != "server" and value not in (None, ""):
                    merged.setdefault(key, value)
            proxy = merged

    protocol = str(proxy.get("protocol") or "").lower().strip()
    if protocol == "socks5h":
        protocol = "socks5"
    server = str(proxy.get("server") or "").strip()
    username = str(proxy.get("username") or "").strip()
    password = str(proxy.get("password") or "")
    host = str(proxy.get("host") or "").strip()
    port = proxy.get("port")

    if host and port:
        server = f"{protocol or default_protocol}://{host}:{int(port)}"

    if server and "://" in server:
        scheme, rest = server.split("://", 1)
        scheme_bits = rest.split(":")
        # 兼容 socks5://host:port:username:password 这种非标准写法
        if "@" not in rest and len(scheme_bits) >= 4 and scheme_bits[1].isdigit():
            host = scheme_bits[0].strip()
            port = int(scheme_bits[1])
            if not username:
                username = scheme_bits[2].strip()
            if not password:
                password = ":".join(scheme_bits[3:]).strip()
            server = f"{scheme}://{host}:{port}"
        parts = urlsplit(server)
        scheme = parts.scheme.lower()
        if scheme == "socks5h":
            scheme = "socks5"
        if scheme not in ("http", "https", "socks5"):
            raise ValueError("代理协议只支持 http / https / socks5")
        if parts.username and not username:
            username = parts.username
        if parts.password and not password:
            password = parts.password
        if not parts.hostname or not parts.port:
            raise ValueError("代理地址缺少 host 或 port")
        protocol = scheme
        server = f"{protocol}://{parts.hostname}:{parts.port}"
    elif server:
        # host:port:username:password 或 host:port
        bits = server.split(":")
        if len(bits) < 2 or not bits[1].strip().isdigit():
            raise ValueError("代理地址格式应为 host:port:username:password")
        if not host:
            host = bits[0].strip()
        if not port:
            port = int(bits[1])
        if len(bits) >= 4 and not username:
            username = bits[2].strip()
            password = ":".join(bits[3:]).strip()
        protocol = protocol or default_protocol
        if protocol not in ("http", "https", "socks5"):
            raise ValueError("代理协议只支持 http / https / socks5")
        server = f"{protocol}://{host}:{int(port)}"

    if not server:
        raise ValueError("请填写代理地址")
    if "://" not in server:
        protocol = protocol or default_protocol
        server = f"{protocol}://{server}"
    parts = urlsplit(server)
    if not parts.hostname or not parts.port:
        raise ValueError("代理地址缺少 host 或 port")
    protocol = parts.scheme.lower()
    if protocol == "socks5h":
        protocol = "socks5"
    if protocol not in ("http", "https", "socks5"):
        raise ValueError("代理协议只支持 http / https / socks5")
    result: Dict[str, str] = {
        "protocol": protocol,
        "server": f"{protocol}://{parts.hostname}:{parts.port}",
        # Chromium 不支持带认证的 SOCKS5；住宅代理通常同端口兼容 HTTP
        "browser_server": (f"http://{parts.hostname}:{parts.port}"
                           if protocol == "socks5" else f"{protocol}://{parts.hostname}:{parts.port}"),
        "host": parts.hostname,
        "port": str(parts.port),
    }
    if username:
        result["username"] = username
    if password:
        result["password"] = password
    return result

def proxy_for_requests(proxy: Dict[str, str]) -> Dict[str, str]:
    """把带用户名密码的代理配置转成 requests 可用的 URL。

    SOCKS5 使用 `socks5h://`，让 DNS 在代理侧解析；否则本机 fake-ip DNS
    会把域名解析成 198.18.x.x，导致代理连接失败。
    """
    server = proxy["server"]
    if server.startswith("socks5://"):
        server = "socks5h://" + server[len("socks5://"):]
    parts = urlsplit(server)
    netloc = parts.netloc
    if proxy.get("username"):
        auth = quote(proxy["username"], safe="")
        if proxy.get("password"):
            auth += ":" + quote(proxy["password"], safe="")
        netloc = f"{auth}@{netloc}"
    url = urlunsplit((parts.scheme, netloc, parts.path, parts.query, parts.fragment))
    return {"http": url, "https": url}



class ConsoleService:
    def __init__(self, config: Optional[Dict[str, Any]] = None):
        self.config = config or {}
        self.ledger_dir = Path("results/workbuddy_ai")
        self.jobs_dir = Path("results/web_jobs")
        self.exports_dir = Path("results/web_exports")
        self.ledger_dir.mkdir(parents=True, exist_ok=True)
        self.jobs_dir.mkdir(parents=True, exist_ok=True)
        self.exports_dir.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._export_lock = threading.Lock()
        self._jobs: Dict[str, Dict[str, Any]] = {}
        self._exports: Dict[str, Dict[str, Any]] = {}
        self._load_jobs()
        self._load_exports()

    # ------------------------------------------------------------------
    # Jobs
    # ------------------------------------------------------------------
    def _load_jobs(self):
        for path in sorted(self.jobs_dir.glob("*.json")):
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                if data.get("id"):
                    self._jobs[data["id"]] = data
            except Exception:
                continue

    def _save_job(self, job: Dict[str, Any]):
        path = self.jobs_dir / f"{job['id']}.json"
        path.write_text(json.dumps(job, ensure_ascii=False, indent=2), encoding="utf-8")

    def start_job(self, email: str, phone: str, split_count: int, provider: str = "workbuddy_ai",
                  code_url: str = "", split_suffix: str = "+{rand}",
                  include_original: bool = False, split_seed: Any = None,
                  proxy: Optional[Dict[str, Any]] = None,
                  phone_text: str = "") -> Dict[str, Any]:
        """创建注册任务。

        海外版 `workbuddy_ai`：email 多行 `邮箱----取码地址`，支持分裂；
        国内版 `workbuddy`：phone_text 多行 `手机号|取码地址`，不分裂。
        """
        phone = (phone or "").strip()
        if provider in ("workbuddy", "workbuddy_cn"):
            phone_entries = parse_phone_entries(phone_text or email, default_area_code="+852")
            job = {
                "id": "job_" + secrets.token_hex(6),
                "email": phone_entries[0]["phone"],
                "phone": phone_entries[0]["phone"],
                "phone_entries": phone_entries,
                "email_entries": [],
                "split_count": 0,
                "provider": "workbuddy",
                "code_url": "",
                "split_suffix": "",
                "include_original": False,
                "split_seed": None,
                "proxy": normalize_proxy(proxy),
                "status": "queued",
                "created_at": time.strftime("%Y-%m-%d %H:%M:%S"),
                "started_at": "",
                "finished_at": "",
                "logs": [],
                "accounts": [],
                "error": "",
            }
            with self._lock:
                self._jobs[job["id"]] = job
                self._save_job(job)
            thread = threading.Thread(target=self._run_job, args=(job["id"],), daemon=True)
            thread.start()
            return job
        entries = parse_email_entries(email, code_url)
        try:
            split_count = int(split_count)
        except Exception:
            split_count = 1
        split_count = max(0, min(split_count, 50))
        split_suffix = (split_suffix or "+{rand}").strip() or "+{rand}"
        if split_seed is None:
            split_seed = random.randrange(1, 2 ** 31)
        total_aliases = sum(
            len(build_email_aliases(entry["email"], split_count, split_suffix,
                                    include_original, split_seed))
            for entry in entries
        )
        if total_aliases == 0:
            raise ValueError("分裂数量为 0 且未勾选原始邮箱，没有可注册的邮箱")
        job = {
            "id": "job_" + secrets.token_hex(6),
            "email": entries[0]["email"],
            "email_entries": entries,
            "phone": phone,
            "split_count": split_count,
            "provider": provider,
            "code_url": (code_url or "").strip(),
            "split_suffix": split_suffix,
            "include_original": bool(include_original),
            "split_seed": split_seed,
            "proxy": normalize_proxy(proxy),
            "status": "queued",
            "created_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            "started_at": "",
            "finished_at": "",
            "logs": [],
            "accounts": [],
            "error": "",
        }
        with self._lock:
            self._jobs[job["id"]] = job
            self._save_job(job)
        thread = threading.Thread(target=self._run_job, args=(job["id"],), daemon=True)
        thread.start()
        return job

    def _log(self, job: Dict[str, Any], text: str):
        with self._lock:
            job["logs"].append({
                "ts": time.strftime("%H:%M:%S"),
                "text": text,
            })
            # 控制日志长度
            if len(job["logs"]) > 500:
                job["logs"] = job["logs"][-500:]
            self._save_job(job)

    def _run_job(self, job_id: str):
        with self._lock:
            job = self._jobs.get(job_id)
            if not job:
                return
            job["status"] = "running"
            job["started_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
            self._save_job(job)

        if job.get("provider") in ("workbuddy", "workbuddy_cn"):
            self._run_domestic_job(job)
            return

        provider: Optional[WorkbuddyAIProvider] = None
        try:
            if job["provider"] == "workbuddy_ai":
                pcfg = dict(self.config.get("workbuddy_ai", {}))
                if job.get("proxy"):
                    pcfg["proxy"] = job["proxy"]
                provider = WorkbuddyAIProvider(pcfg)
            else:
                raise RuntimeError("当前 Web 控制台只启用了 WorkBuddy AI 邮箱分裂注册")

            entries = job.get("email_entries") or [{"email": job["email"], "code_url": job.get("code_url", "")}]
            plan = []
            for entry in entries:
                aliases = build_email_aliases(
                    entry["email"], job.get("split_count", 1),
                    job.get("split_suffix", "+{rand}"),
                    job.get("include_original", False), job.get("split_seed"),
                )
                plan.append((entry, aliases))
            total = sum(len(aliases) for _, aliases in plan)
            if job.get("proxy"):
                self._log(job, f"住宅代理已启用：{job['proxy'].get('server')}")
            for entry, aliases in plan:
                self._log(job, f"邮箱 {entry['email']} -> {len(aliases)} 个注册邮箱"
                              + (f"（取码：{entry['code_url'][:48]}…）" if entry.get("code_url") else ""))
            self._log(job, f"任务开始：共 {total} 个注册邮箱")

            index = 0
            stopped = False
            for entry, aliases in plan:
                for alias in aliases:
                    if job.get("stop_requested"):
                        job["status"] = "stopped"
                        self._log(job, "任务已手动停止")
                        stopped = True
                        break
                    index += 1
                    password = generate_compliant_password(14)
                    self._log(job, f"[{index}/{total}] 开始注册 {alias}")
                    try:
                        record = provider.register(
                            alias, password, job["phone"], index, job["id"],
                            log=lambda t: self._log(job, f"[{index}] {t}"),
                            code_url=entry.get("code_url", ""),
                        )
                        record["email"] = alias
                        record["password"] = password
                        record["account_type"] = "WorkBuddy AI"
                        record["job_id"] = job["id"]
                        with self._lock:
                            job["accounts"].append(record)
                            self._append_ledger(record)
                            self._save_job(job)
                        self._log(job, f"[{index}] 成功：UID={record.get('uid')} 昵称={record.get('nickname')}")
                    except Exception as exc:
                        shot = getattr(exc, "screenshot", "") or ""
                        with self._lock:
                            job["accounts"].append({
                                "email": alias,
                                "password": password,
                                "status": "failed",
                                "error": str(exc),
                                "screenshot": shot,
                                "created_at": time.strftime("%Y-%m-%d %H:%M:%S"),
                            })
                            self._save_job(job)
                        self._log(job, f"[{index}] 失败：{exc}" + (f"（截图：{shot}）" if shot else ""))
                if stopped:
                    break
            if job["status"] != "stopped":
                ok = sum(1 for a in job["accounts"] if a.get("status") == "success")
                fail = sum(1 for a in job["accounts"] if a.get("status") == "failed")
                job["status"] = "completed" if ok else "failed"
                job["finished_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
                self._log(job, f"任务结束：成功 {ok} / 失败 {fail}")
        except Exception as exc:
            with self._lock:
                job["status"] = "failed"
                job["error"] = str(exc)
                job["finished_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
                self._save_job(job)
            self._log(job, f"任务异常：{exc}")

    def _run_domestic_job(self, job: Dict[str, Any]):
        """执行 workbuddy.cn 手机号任务（协议优先，复用 sites/workbuddy.py）。"""
        from sites.workbuddy import WorkbuddyAdapter

        base = dict(self.config.get("workbuddy", {}) or {})
        base["phones_file"] = None
        base["ledger_dir"] = str(Path("results/workbuddy_web") / job["id"])
        base["default_area_code"] = "+852"
        if job.get("proxy"):
            base["proxy"] = proxy_for_requests(job["proxy"])["http"]
            base["use_env_proxy"] = False
            self._log(job, f"住宅代理已启用：{job['proxy'].get('server')}")

        entries = job.get("phone_entries") or []
        total = len(entries)
        ok_count = 0
        fail_count = 0
        for index, entry in enumerate(entries, start=1):
            if job.get("stop_requested"):
                job["status"] = "stopped"
                self._log(job, "任务已手动停止")
                break
            phone = entry["phone"]
            self._log(job, f"[{index}/{total}] 开始手机号注册 {phone}")
            cfg = dict(base)
            cfg["phones"] = [phone]
            sms_cfg = dict(cfg.get("sms_api") or {})
            sms_cfg["url"] = entry.get("code_url") or sms_cfg.get("url", "")
            cfg["sms_api"] = sms_cfg
            try:
                adapter = WorkbuddyAdapter(None, None, cfg)
                class _JobWriter:
                    def __init__(self, log_fn):
                        self.log_fn = log_fn
                    def write(self, text):
                        for line in str(text).splitlines():
                            if line.strip():
                                self.log_fn(line.strip())
                        return len(str(text))
                    def flush(self):
                        return None
                with contextlib.redirect_stdout(_JobWriter(lambda t: self._log(job, f"[{index}] {t}"))):
                    ok = adapter.run()
                uid = str(adapter.account_data.get("uid") or "")
                success = bool(ok and uid)
                record = {
                    "site": "workbuddy",
                    "method": "phone_sms",
                    "email": phone,
                    "phone": phone,
                    "password": "",
                    "uid": uid,
                    "nickname": adapter.account_data.get("username", ""),
                    "account_type": "WorkBuddy CN",
                    "status": "success" if success else "failed",
                    "error": "" if success else (adapter._last_error or "注册未完成"),
                    "screenshot": "",
                    "created_at": time.strftime("%Y-%m-%d %H:%M:%S"),
                }
            except Exception as exc:
                success = False
                record = {
                    "site": "workbuddy",
                    "method": "phone_sms",
                    "email": phone,
                    "phone": phone,
                    "password": "",
                    "uid": "",
                    "nickname": "",
                    "account_type": "WorkBuddy CN",
                    "status": "failed",
                    "error": str(exc),
                    "screenshot": "",
                    "created_at": time.strftime("%Y-%m-%d %H:%M:%S"),
                }
            with self._lock:
                job["accounts"].append(record)
                self._save_job(job)
            if success:
                ok_count += 1
                try:
                    with open("results/accounts.txt", "a", encoding="utf-8") as f:
                        f.write(f"{phone}----{record.get('password','')}----{record.get('nickname','')}\n")
                except Exception:
                    pass
                self._log(job, f"[{index}] 成功：UID={record['uid']} 昵称={record['nickname']}")
            else:
                fail_count += 1
                self._log(job, f"[{index}] 失败：{record['error']}")
        if job["status"] != "stopped":
            job["status"] = "completed" if ok_count else "failed"
            job["finished_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
            self._log(job, f"任务结束：成功 {ok_count} / 失败 {fail_count}")

    def stop_job(self, job_id: str):
        with self._lock:
            job = self._jobs.get(job_id)
            if not job:
                raise KeyError(job_id)
            job["stop_requested"] = True
            job["status"] = "stopping"
            self._save_job(job)

    # ------------------------------------------------------------------
    # Account ledger
    # ------------------------------------------------------------------
    @staticmethod
    def split_emails(email: str, count: int, suffix: str = "+{i}") -> List[str]:
        email = email.strip()
        if "@" not in email:
            return [email]
        local, domain = email.split("@", 1)
        # 去掉基础邮箱已有的 + 后缀，避免叠加
        local = local.split("+", 1)[0]
        if count <= 1:
            return [email]
        pattern = suffix or "+{i}"
        if "{i}" not in pattern:
            pattern += "{i}"
        return [f"{local}{pattern.replace('{i}', str(i))}@{domain}" for i in range(1, count + 1)]

    def _append_ledger(self, record: Dict[str, Any]):
        with open(self.ledger_dir / "accounts.jsonl", "a", encoding="utf-8") as f:
            f.write(json.dumps(record, ensure_ascii=False) + "\n")
        if record.get("uid"):
            with open(self.ledger_dir / f"account_{record.get('nickname') or record['uid']}.json", "w", encoding="utf-8") as f:
                json.dump(record, f, ensure_ascii=False, indent=2)
        with open("results/accounts.txt", "a", encoding="utf-8") as f:
            f.write(f"{record.get('email','')}----{record.get('password','')}----{record.get('x_username','')}\n")

    def list_accounts(self) -> List[Dict[str, Any]]:
        accounts: List[Dict[str, Any]] = []
        seen = set()
        ledger_files = [self.ledger_dir / "accounts.jsonl"]
        legacy_cn = Path("results/workbuddy") / "accounts.jsonl"
        if legacy_cn.exists():
            ledger_files.append(legacy_cn)
        web_cn_dir = Path("results/workbuddy_web")
        if web_cn_dir.exists():
            ledger_files.extend(sorted(web_cn_dir.glob("*/accounts.jsonl")))
        for ledger_file in ledger_files:
            if not ledger_file.exists():
                continue
            for line in ledger_file.read_text(encoding="utf-8").splitlines():
                try:
                    row = json.loads(line)
                except Exception:
                    continue
                key = row.get("uid") or row.get("email") or row.get("phone")
                if key in seen:
                    continue
                seen.add(key)
                accounts.append(self._normalize_account(row))
        with self._lock:
            for job in self._jobs.values():
                for row in job.get("accounts", []):
                    if row.get("status") != "success":
                        continue
                    key = row.get("uid") or row.get("email")
                    if key in seen:
                        continue
                    seen.add(key)
                    accounts.append(self._normalize_account(row))
        return sorted(accounts, key=lambda x: x.get("created_at", ""), reverse=True)

    @staticmethod
    def _normalize_account(row: Dict[str, Any]) -> Dict[str, Any]:
        return {
            "uid": row.get("uid", ""),
            "email": row.get("email") or row.get("phone", ""),
            "password": row.get("password") or row.get("x_password") or "",
            "account_type": row.get("account_type", "WorkBuddy AI"),
            "nickname": row.get("nickname", ""),
            "x_username": row.get("x_username", ""),
            "phone": row.get("phone", ""),
            "status": row.get("status", "success"),
            "created_at": row.get("created_at", ""),
        }

    def open_login(self, uid: str) -> Dict[str, Any]:
        # find in ledger
        target = None
        for account in self.list_accounts():
            if account.get("uid") == uid or account.get("email") == uid:
                target = account
                break
        if not target:
            raise KeyError(uid)
        if target.get("account_type") == "WorkBuddy CN":
            return {"ok": True, "url": "https://www.workbuddy.cn/app"}
        # provider needs full record; look up raw ledger
        raw = target
        if (self.ledger_dir / "accounts.jsonl").exists():
            for line in (self.ledger_dir / "accounts.jsonl").read_text(encoding="utf-8").splitlines():
                try:
                    row = json.loads(line)
                    if row.get("uid") == target.get("uid"):
                        raw = row
                        break
                except Exception:
                    continue
        provider = WorkbuddyAIProvider(self.config.get("workbuddy_ai", {}))
        url = provider.open_login(raw)
        return {"ok": True, "url": url}


    # ------------------------------------------------------------------
    # WorkBuddy 插件凭据导出
    # ------------------------------------------------------------------
    def _load_exports(self):
        for path in sorted(self.exports_dir.glob("exp_*.json")):
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                if data.get("id"):
                    self._exports[data["id"]] = data
            except Exception:
                continue

    def _save_export(self, task: Dict[str, Any]):
        path = self.exports_dir / f"{task['id']}.json"
        path.write_text(json.dumps(task, ensure_ascii=False, indent=2), encoding="utf-8")

    def _export_log(self, task: Dict[str, Any], text: str):
        with self._lock:
            task["logs"].append({"ts": time.strftime("%H:%M:%S"), "text": text})
            if len(task["logs"]) > 300:
                task["logs"] = task["logs"][-300:]
            self._save_export(task)

    def start_plugin_export(self, account_ref: str) -> Dict[str, Any]:
        """后台启动一个插件凭据导出任务（需要打开浏览器完成 X 授权）。"""
        try:
            record = find_account_record(account_ref, str(self.ledger_dir))
        except PluginAuthError as exc:
            raise ValueError(str(exc))
        if not self._export_lock.acquire(blocking=False):
            raise RuntimeError("已有插件导出任务进行中，请等待完成")
        task = {
            "id": "exp_" + secrets.token_hex(5),
            "account": account_ref,
            "nickname": record.get("nickname", ""),
            "uid": record.get("uid", ""),
            "status": "queued",
            "created_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            "finished_at": "",
            "logs": [],
            "files": {},
            "error": "",
        }
        with self._lock:
            self._exports[task["id"]] = task
            self._save_export(task)
        thread = threading.Thread(target=self._run_plugin_export, args=(task["id"], record), daemon=True)
        thread.start()
        return task

    def _run_plugin_export(self, task_id: str, record: Dict[str, Any]):
        task = self._exports.get(task_id)
        if not task:
            self._export_lock.release()
            return
        with self._lock:
            task["status"] = "running"
            self._save_export(task)
        try:
            pcfg = dict(self.config.get("workbuddy_ai", {}) or {})
            client = WorkbuddyPluginAuth(pcfg)
            self._export_log(task, "申请 plugin state")
            info = client.create_state()
            self._export_log(task, f"state={info['state']}，打开授权页")
            token = client.acquire(
                info["state"], info["authUrl"],
                profile_dir=str(record.get("profile") or ""),
                cookies=record.get("cookies"),
                headless=False,
                timeout=180,
                log=lambda t: self._export_log(task, t),
                x_username=str(record.get("x_username") or ""),
                x_password=str(record.get("x_password") or record.get("password") or ""),
            )
            self._export_log(task, "已获取 accessToken，校验账号")
            out_dir = self.ledger_dir / "exports" / (record.get("nickname") or record.get("uid") or "account")
            out_dir.mkdir(parents=True, exist_ok=True)
            (out_dir / "plugin_token.json").write_text(
                json.dumps(token, ensure_ascii=False, indent=2), encoding="utf-8")
            account = client.fetch_account(info["state"], token["accessToken"],
                                           token.get("domain") or "www.workbuddy.ai")
            expected = str(record.get("uid") or "")
            if expected and str(account.get("uid")) != expected:
                raise PluginAuthError(
                    f"二次校验失败：plugin UID={account.get('uid')} 台账 UID={expected}"
                )
            paths = client.export(account, token, str(out_dir), expected_uid=expected)
            save_account_snapshot(record, account, str(self.ledger_dir))
            with self._lock:
                task["files"] = paths
                task["status"] = "success"
                task["finished_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
                self._save_export(task)
            self._export_log(task, f"导出完成：{out_dir}")
        except Exception as exc:
            with self._lock:
                task["status"] = "failed"
                task["error"] = str(exc)
                task["finished_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
                self._save_export(task)
            self._export_log(task, f"导出失败：{exc}")
        finally:
            self._export_lock.release()

    def get_export_task(self, export_id: str) -> Dict[str, Any]:
        with self._lock:
            task = self._exports.get(export_id)
            if not task:
                raise KeyError(export_id)
            return dict(task)

    def list_export_tasks(self, limit: int = 20) -> List[Dict[str, Any]]:
        with self._lock:
            tasks = sorted(self._exports.values(), key=lambda t: t.get("created_at", ""), reverse=True)
            return [dict(t) for t in tasks[:limit]]

    # ------------------------------------------------------------------
    # 代理测试
    # ------------------------------------------------------------------
    def test_proxy(self, proxy: Dict[str, Any]) -> Dict[str, Any]:
        """通过代理访问 IP 查询接口，验证代理真实生效并返回出口信息。"""
        normalized = normalize_proxy(proxy)
        if not normalized:
            raise ValueError("请先填写代理地址")
        proxies = proxy_for_requests(normalized)
        started = time.time()
        session = requests.Session()
        session.trust_env = False
        data: Dict[str, Any] = {}
        try:
            resp = session.get(
                "http://ip-api.com/json/?fields=status,query,country,regionName,city,isp,org,as,proxy,hosting",
                proxies=proxies, timeout=20,
            )
            payload = resp.json()
            if payload.get("status") == "success":
                data = payload
        except Exception:
            data = {}
        if not data:
            try:
                resp = session.get("https://ipinfo.io/json", proxies=proxies, timeout=20)
                info = resp.json()
                data = {
                    "status": "success",
                    "query": info.get("ip", ""),
                    "country": info.get("country", ""),
                    "city": info.get("city", ""),
                    "org": info.get("org", ""),
                    "as": info.get("org", ""),
                    "hosting": None,
                }
            except Exception as exc:
                raise RuntimeError(f"代理测试请求失败: {exc}") from exc
        return {
            "ok": True,
            "server": normalized["server"],
            "protocol": normalized.get("protocol", ""),
            "browser_server": normalized.get("browser_server", ""),
            "ip": data.get("query") or data.get("ip") or "",
            "country": data.get("country", ""),
            "region": data.get("regionName", ""),
            "city": data.get("city", ""),
            "isp": data.get("isp", ""),
            "org": data.get("org", ""),
            "as": data.get("as", ""),
            "hosting": data.get("hosting"),
            "proxy": data.get("proxy"),
            "elapsed": round(time.time() - started, 2),
        }

    # ------------------------------------------------------------------
    # State for UI
    # ------------------------------------------------------------------
    def get_state(self) -> Dict[str, Any]:
        with self._lock:
            jobs = sorted(self._jobs.values(), key=lambda j: j.get("created_at", ""), reverse=True)
            # omit logs for list; keep last 120 lines for detail endpoint
            job_briefs = []
            for job in jobs[:30]:
                job_briefs.append({
                    "id": job.get("id"),
                    "provider": job.get("provider", "workbuddy_ai"),
                    "email": job.get("email"),
                    "phone": job.get("phone"),
                    "split_count": job.get("split_count"),
                    "code_url": job.get("code_url", ""),
                    "split_suffix": job.get("split_suffix", "+{rand}"),
                    "email_entries": job.get("email_entries", []),
                    "phone_entries": job.get("phone_entries", []),
                    "include_original": job.get("include_original", False),
                    "split_seed": job.get("split_seed"),
                    "proxy_server": (job.get("proxy") or {}).get("server", ""),
                    "status": job.get("status"),
                    "created_at": job.get("created_at"),
                    "finished_at": job.get("finished_at"),
                    "accounts": job.get("accounts", []),
                    "logs": job.get("logs", [])[-120:],
                })
        accounts = self.list_accounts()
        stats = {
            "total": len(accounts),
            "success": sum(1 for a in accounts if a.get("status") == "success"),
            "failed": sum(1 for j in jobs for a in j.get("accounts", []) if a.get("status") == "failed"),
            "running": sum(1 for j in jobs if j.get("status") in ("queued", "running", "stopping")),
        }
        return {
            "jobs": job_briefs,
            "accounts": accounts,
            "stats": stats,
            "settings": {
                "proxy": (self.config.get("workbuddy_ai", {}) or {}).get("proxy") or {},
            },
        }
