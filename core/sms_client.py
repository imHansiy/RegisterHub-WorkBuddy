"""
SMS Verification Client & Phone Pool.
手机号池 + 通用接码平台客户端（用于手机号 + 短信验证码的站点）。

设计要点
--------
* 手机号来源支持：config 内联列表、纯文本文件（每行一个号码，支持 `|` 备注）。
* 号码一经领取立即写入台账（`phones_used.jsonl`），失败可人工重置，绝不重复消耗。
* 接码接口支持 GET / POST(form) / POST(json)，URL 内可用 `{phone}`、`{phone_digits}` 占位；
  返回体支持 JSON 路径提取，也支持纯文本正则兜底，适配绝大多数接码平台。
* 同一条验证码不会在同一号码上被重复使用；支持按平台时间戳过滤旧短信。
* 所有网络失败都会显式抛出异常，绝不返回伪造验证码（No Fake Success）。
"""
from __future__ import annotations

import html
import json
import os
import re
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

import requests


# ---------------------------------------------------------------------------
# Exceptions
# ---------------------------------------------------------------------------

class SmsClientError(RuntimeError):
    """Base class for SMS-provider failures."""


class SmsTimeoutError(SmsClientError):
    """No verification code arrived before the deadline."""


class SmsRateLimitedError(SmsClientError):
    """Provider or target site rejected the request due to rate limiting."""


# ---------------------------------------------------------------------------
# Phone normalisation / pool
# ---------------------------------------------------------------------------

_PHONE_CLEAN_RE = re.compile(r"[^\d+]")


def normalize_phone(raw: str, default_area_code: str = "+86") -> str:
    """
    Normalise a phone number to E.164-ish form.

    Accepted inputs:
      13800138000        -> +8613800138000   (mainland China 11-digit)
      +8613800138000     -> +8613800138000
      8613800138000      -> +8613800138000
      008613800138000    -> +8613800138000
      85291234567        -> +85291234567     (explicit area code prefix)
      91234567           -> +85291234567     (8-digit HK number with default_area_code=+852)
    """
    if raw is None:
        return ""
    s = _PHONE_CLEAN_RE.sub("", str(raw).strip())
    if not s:
        return ""
    if s.startswith("+"):
        return s
    if s.startswith("00"):
        return "+" + s[2:]
    if len(s) == 11 and s.startswith("1"):
        return "+86" + s
    if len(s) == 13 and s.startswith("86"):
        return "+" + s
    if len(s) == 8 and default_area_code in ("+852", "+853"):
        return default_area_code + s
    if s.startswith("852") and len(s) == 11:
        return "+" + s
    if s.startswith("853") and len(s) == 11:
        return "+" + s
    return "+" + s


class PhonePool:
    """
    Persistent, crash-safe phone-number pool.

    Ledger format (JSONL, one event per line):
        {"phone": "+8613800138000", "status": "claimed|success|failed", "ts": 1700000000, "note": "..."}
    """

    def __init__(self, phones: Optional[Iterable[str]] = None,
                 phones_file: Optional[str] = None,
                 ledger_dir: str = "results/workbuddy",
                 default_area_code: str = "+86"):
        self.default_area_code = default_area_code
        self.ledger_dir = Path(ledger_dir)
        self.ledger_dir.mkdir(parents=True, exist_ok=True)
        self.used_file = self.ledger_dir / "phones_used.jsonl"
        self.lock_file = self.ledger_dir / ".phones.lock"
        self._explicit = [p for p in (phones or []) if str(p).strip()]
        self.phones_file = Path(phones_file) if phones_file else None
        self._memory_lock = threading.Lock()
        self.last_note: str = ""

    # -- file lock ---------------------------------------------------------
    @contextmanager
    def _file_lock(self, timeout: float = 30.0):
        """Cross-process advisory lock built on atomic O_CREAT|O_EXCL."""
        deadline = time.time() + timeout
        fd = None
        while time.time() < deadline:
            try:
                fd = os.open(str(self.lock_file), os.O_CREAT | os.O_EXCL | os.O_RDWR)
                break
            except OSError:
                time.sleep(0.05)
        try:
            yield
        finally:
            if fd is not None:
                try:
                    os.close(fd)
                except Exception:
                    pass
                try:
                    if self.lock_file.exists():
                        self.lock_file.unlink()
                except Exception:
                    pass

    # -- loading -----------------------------------------------------------
    def load_all(self) -> List[Tuple[str, str]]:
        """Return ordered unique `(phone, note)` pairs from inline list + file."""
        pairs: List[Tuple[str, str]] = []

        def push(raw: str, note: str = ""):
            area = self.default_area_code
            digits = re.sub(r"\D", "", str(raw))
            # 用户格式：91234567|http://.../getcode?phone=85291234567...
            # 8 位号码可从同行取码 URL 的 phone 参数推断 +852 / +853。
            if len(digits) == 8 and note:
                m = re.search(r"(?:phone|mobile)=(?:%2B|\+)?(852|853)", note, re.I)
                if m:
                    area = "+" + m.group(1)
            phone = normalize_phone(raw, area)
            if phone and phone not in [p for p, _ in pairs]:
                pairs.append((phone, note))

        for item in self._explicit:
            push(str(item), "")

        if self.phones_file and self.phones_file.exists():
            with open(self.phones_file, "r", encoding="utf-8-sig") as f:
                for line in f:
                    line = line.strip().replace("｜", "|")
                    if not line or line.startswith("#"):
                        continue
                    if "|" in line:
                        raw, note = line.split("|", 1)
                    elif "," in line and not line.startswith("+"):
                        raw, note = line.split(",", 1)
                    else:
                        raw, note = line, ""
                    push(raw.strip(), note.strip())
        return pairs

    def _load_claimed(self) -> set:
        claimed = set()
        if not self.used_file.exists():
            return claimed
        with open(self.used_file, "r", encoding="utf-8") as f:
            for line in f:
                try:
                    row = json.loads(line)
                except Exception:
                    continue
                phone = row.get("phone")
                status = row.get("status", "claimed")
                if phone and status in ("claimed", "success", "failed", "restricted"):
                    claimed.add(phone)
        return claimed

    def remaining(self) -> List[str]:
        claimed = self._load_claimed()
        return [p for p, _ in self.load_all() if p not in claimed]

    def next_phone(self) -> Optional[str]:
        """Atomically claim the next unused phone and persist the claim."""
        with self._memory_lock:
            with self._file_lock():
                claimed = self._load_claimed()
                for phone, note in self.load_all():
                    if phone in claimed:
                        continue
                    self._append_event_unlocked(phone, "claimed", note)
                    self.last_note = note
                    return phone
        return None

    def mark(self, phone: str, status: str, note: str = ""):
        with self._memory_lock:
            with self._file_lock():
                self._append_event_unlocked(normalize_phone(phone, self.default_area_code), status, note)

    def _append_event_unlocked(self, phone: str, status: str, note: str = ""):
        row = {"phone": phone, "status": status, "ts": int(time.time()), "note": note}
        with open(self.used_file, "a", encoding="utf-8") as f:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")


# ---------------------------------------------------------------------------
# SMS code client
# ---------------------------------------------------------------------------

_CODE_HINTS = (
    "code", "sms_code", "smscode", "verify_code", "verifycode", "vcode",
    "auth_code", "authcode", "otp", "验证码", "content", "sms", "message",
    "msg", "text", "body", "data",
)
_TIME_HINTS = ("time", "timestamp", "ts", "create_time", "created_at", "receive_time", "received_at", "date")
_PHONE_HINTS = ("phone", "mobile", "phone_number", "phonenumber", "number", "tel")


def _to_epoch(value: Any) -> Optional[float]:
    """Best-effort conversion of common timestamp formats to epoch seconds."""
    if value is None:
        return None
    if isinstance(value, (int, float)):
        v = float(value)
        if v > 1e12:  # milliseconds
            v /= 1000.0
        return v
    text = str(value).strip()
    if not text:
        return None
    if text.isdigit():
        return _to_epoch(int(text))
    # ISO-8601 / "YYYY-MM-DD HH:MM:SS"
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M", "%Y/%m/%d %H:%M:%S"):
        try:
            return time.mktime(time.strptime(text[:19], fmt))
        except Exception:
            continue
    return None


def _walk_json(obj: Any, path: str = "") -> Iterable[Tuple[str, Any]]:
    """Yield (dot-path, value) for every leaf in a JSON structure."""
    if isinstance(obj, dict):
        for k, v in obj.items():
            yield from _walk_json(v, f"{path}.{k}" if path else str(k))
    elif isinstance(obj, list):
        for idx, v in enumerate(obj):
            yield from _walk_json(v, f"{path}[{idx}]")
    else:
        yield path, obj


def _get_path(payload: Any, path: str) -> Any:
    """Resolve a simple dot/bracket path such as `data.list[0].code`."""
    cur = payload
    if not path:
        return cur
    token_re = re.compile(r"([^.\[\]]+)|\[(\d+)\]")
    for name, idx in token_re.findall(path):
        if name:
            if not isinstance(cur, dict):
                return None
            cur = cur.get(name)
        else:
            if not isinstance(cur, list):
                return None
            i = int(idx)
            cur = cur[i] if i < len(cur) else None
        if cur is None:
            return None
    return cur


class SmsCodeClient:
    """
    Generic verification-code retriever for 接码平台 / 自建短信网关.

    Config example (inside config.json -> workbuddy.sms_api):
        {
          "url": "http://sms.example.com/api/getcode?phone={phone}",
          "method": "GET",
          "headers": {"Authorization": "Bearer TOKEN"},
          "json_path": "data.code",
          "code_regex": "(?<!\\d)(\\d{6})(?!\\d)",
          "interval": 3,
          "timeout": 120
        }
    """

    def __init__(self, config: Dict[str, Any], ledger_dir: str = "results/workbuddy",
                 proxies: Optional[Dict[str, str]] = None):
        cfg = dict(config or {})
        self.url = str(cfg.get("url") or "").strip()
        self.method = str(cfg.get("method", "GET")).upper()
        self.headers = dict(cfg.get("headers") or {})
        self.params = dict(cfg.get("params") or {})
        self.json_template = cfg.get("json")
        self.form_template = cfg.get("form")
        self.timeout = float(cfg.get("request_timeout", 15))
        self.interval = float(cfg.get("interval", 3))
        self.default_wait = float(cfg.get("timeout", 120))
        self.code_regex = re.compile(cfg.get("code_regex") or r"(?<!\d)(\d{6})(?!\d)")
        self.json_path = cfg.get("json_path") or ""
        self.phone_param = cfg.get("phone_param", "phone")
        self.proxies = proxies
        self._http = requests.Session()
        self._http.trust_env = False
        if proxies:
            self._http.proxies.update(proxies)
        self.ledger_dir = Path(ledger_dir)
        self.ledger_dir.mkdir(parents=True, exist_ok=True)
        self.code_ledger = self.ledger_dir / "sms_codes.jsonl"
        self.debug_log = self.ledger_dir / "sms_provider.log"
        self._used_codes = self._load_used_codes()

    # -- dedup ledger ------------------------------------------------------
    def _load_used_codes(self) -> Dict[str, set]:
        used: Dict[str, set] = {}
        if not self.code_ledger.exists():
            return used
        for line in self.code_ledger.read_text(encoding="utf-8").splitlines():
            try:
                row = json.loads(line)
            except Exception:
                continue
            phone, code = row.get("phone"), str(row.get("code", ""))
            if phone and code:
                used.setdefault(phone, set()).add(code)
        return used

    def _record_code(self, phone: str, code: str):
        self._used_codes.setdefault(phone, set()).add(code)
        row = {"phone": phone, "code": code, "ts": int(time.time())}
        with open(self.code_ledger, "a", encoding="utf-8") as f:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")

    # -- request helpers ---------------------------------------------------
    def _render(self, template: Any, phone: str) -> Any:
        """Recursively substitute phone placeholders inside dict/list/str templates."""
        digits = re.sub(r"\D", "", phone)
        local = digits
        for cc in ("86", "852", "853"):
            if phone.startswith("+" + cc):
                local = digits[len(cc):]
                break
        mapping = {
            "phone": phone,
            "phone_digits": digits,
            "phone_e164": phone,
            "phone_local": local,
        }
        if isinstance(template, str):
            out = template
            for key, value in mapping.items():
                out = out.replace("{" + key + "}", value)
            return out
        if isinstance(template, dict):
            return {k: self._render(v, phone) for k, v in template.items()}
        if isinstance(template, list):
            return [self._render(v, phone) for v in template]
        return template

    def _fetch(self, phone: str) -> Tuple[str, Any]:
        if not self.url:
            raise SmsClientError("workbuddy.sms_api.url 未配置，无法取验证码")
        url = self._render(self.url, phone)
        headers = dict(self.headers)
        headers.setdefault("Accept", "application/json, text/plain, */*")
        try:
            if self.method == "POST":
                if self.json_template is not None:
                    body = self._render(self.json_template, phone)
                    resp = self._http.post(url, json=body, headers=headers,
                                         params=self.params, timeout=self.timeout)
                else:
                    body = self._render(self.form_template or {}, phone)
                    if self.phone_param not in body:
                        body[self.phone_param] = phone
                    resp = self._http.post(url, data=body, headers=headers,
                                         params=self.params, timeout=self.timeout)
            else:
                params = self._render(self.params, phone)
                if ("{" not in self.url and self.phone_param not in params
                        and not re.search(r"(?:phone|mobile)=", self.url, re.I)):
                    params.setdefault(self.phone_param, phone)
                resp = self._http.get(url, params=params, headers=headers,
                                    timeout=self.timeout)
        except requests.RequestException as exc:
            raise SmsClientError(f"接码接口请求失败: {exc}") from exc

        self._log_raw(phone, resp.status_code, resp.text)
        if resp.status_code == 429:
            raise SmsRateLimitedError("接码接口返回 429（请求过频）")
        if resp.status_code >= 400:
            raise SmsClientError(f"接码接口 HTTP {resp.status_code}: {resp.text[:200]}")
        try:
            payload = resp.json()
        except Exception:
            payload = None
        return resp.text, payload

    def _log_raw(self, phone: str, status: int, text: str):
        try:
            with open(self.debug_log, "a", encoding="utf-8") as f:
                f.write(json.dumps({
                    "ts": time.strftime("%Y-%m-%d %H:%M:%S"),
                    "phone": phone, "status": status, "body": (text or "")[:2000],
                }, ensure_ascii=False) + "\n")
        except Exception:
            pass

    # -- extraction --------------------------------------------------------
    def _extract_code(self, phone: str, payload: Any, text: str,
                      since_ts: Optional[float]) -> Optional[str]:
        candidates: List[str] = []
        records: Optional[List[Any]] = None

        if isinstance(payload, list):
            records = payload
        elif payload is not None and self.json_path:
            value = _get_path(payload, self.json_path)
            if isinstance(value, list):
                records = value

        if records is not None:
            fresh, stale = [], []
            for record in records:
                if not isinstance(record, dict):
                    continue
                record_phone = ""
                record_time = None
                for key, value in record.items():
                    lk = str(key).lower()
                    if any(hint in lk for hint in _PHONE_HINTS) and isinstance(value, (str, int)):
                        record_phone = normalize_phone(str(value), "+86")
                    if any(hint in lk for hint in _TIME_HINTS):
                        record_time = _to_epoch(value)
                if record_phone and record_phone != phone:
                    continue
                if record_time is not None and since_ts and record_time < (since_ts - 5):
                    stale.append(record)
                else:
                    fresh.append(record)
            for record in fresh + stale:
                candidates.extend(self._candidate_strings(record))
        else:
            if payload is not None:
                if self.json_path:
                    value = _get_path(payload, self.json_path)
                    if value is not None:
                        candidates.extend(self._candidate_strings(value))
                candidates.extend(self._candidate_strings(payload))
            else:
                candidates.append(text or "")

        used = self._used_codes.get(phone, set())
        for value in candidates:
            value = html.unescape(str(value))
            for match in self.code_regex.finditer(value):
                code = (match.group(1) if match.groups() else match.group(0)).strip()
                if code and code not in used:
                    return code
        return None

    @staticmethod
    def _candidate_strings(value: Any) -> List[str]:
        """Collect leaf strings, prioritising keys that look like code / SMS content."""
        priority: List[str] = []
        fallback: List[str] = []
        for path, leaf in _walk_json(value):
            if not isinstance(leaf, (str, int)):
                continue
            key = path.split(".")[-1].split("[")[0].lower()
            (priority if any(hint in key for hint in _CODE_HINTS) else fallback).append(str(leaf))
        return priority + fallback

    # -- public API --------------------------------------------------------
    def wait_for_code(self, phone: str, timeout: Optional[float] = None,
                      since_ts: Optional[float] = None,
                      stop_event: Optional[threading.Event] = None) -> str:
        """Poll the provider until a fresh 6-digit code is found or timeout."""
        phone = normalize_phone(phone)
        deadline = time.time() + (self.default_wait if timeout is None else timeout)
        attempt = 0
        last_error: Optional[str] = None
        while time.time() < deadline:
            if stop_event is not None and stop_event.is_set():
                raise SmsTimeoutError("接码轮询被外部取消")
            attempt += 1
            try:
                text, payload = self._fetch(phone)
                code = self._extract_code(phone, payload, text, since_ts)
                if code:
                    self._record_code(phone, code)
                    print(f"[SMS] [+] {phone} 收到验证码: {code}（第 {attempt} 次查询）")
                    return code
                last_error = None
                print(f"[SMS] [*] {phone} 暂未收到验证码（第 {attempt} 次查询，{self.interval:.0f}s 后重试）")
            except SmsRateLimitedError:
                raise
            except SmsClientError as exc:
                last_error = str(exc)
                print(f"[SMS] [!] 查询异常: {exc}")
            time.sleep(max(0.5, self.interval))
        detail = f"，最后错误: {last_error}" if last_error else ""
        raise SmsTimeoutError(f"{phone} 在 {timeout or self.default_wait:.0f}s 内未收到验证码{detail}")


# ---------------------------------------------------------------------------
# Self-test
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    pool = PhonePool(phones=["13800138000", "+8613900139000"], ledger_dir="/tmp/wb_pool_test")
    print("next:", pool.next_phone())
    print("next:", pool.next_phone())
    print("remaining:", pool.remaining())
