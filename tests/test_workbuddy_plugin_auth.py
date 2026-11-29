"""
WorkBuddy plugin token 导出模块单元测试。

覆盖：JWT 结构校验、网页 Cookie 拒绝、三种导出结构、台账查找、
state/token 协议解析与离线导出。全部使用假 HTTP 会话，不访问外网。
"""
import base64
import json
import time
from pathlib import Path

import pytest

from core.workbuddy_plugin_auth import (
    PluginAuthError,
    WorkbuddyPluginAuth,
    build_account_auth,
    build_desktop_info,
    build_magpie_auth,
    decode_jwt,
    export_from_token_file,
    find_account_record,
    validate_token,
)


def _b64(obj) -> str:
    raw = json.dumps(obj, separators=(",", ":")).encode()
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def make_jwt(uid: str = "uid-001", exp: int = None, iss: str = "https://www.workbuddy.ai/auth/realms/copilot") -> str:
    exp = exp or int(time.time()) + 3600
    claims = {"iss": iss, "sub": uid, "exp": exp, "iat": int(time.time()), "azp": "console"}
    return f"{_b64({'alg': 'RS256', 'typ': 'JWT'})}.{_b64(claims)}.signature"


def make_token(uid: str = "uid-001") -> dict:
    return {
        "accessToken": make_jwt(uid),
        "refreshToken": make_jwt(uid, exp=int(time.time()) + 7200, iss="https://www.workbuddy.ai/auth/realms/copilot"),
        "expiresIn": 3600,
        "refreshExpiresIn": 7200,
        "tokenType": "Bearer",
        "sessionState": "session-1",
        "scope": "openid profile offline_access email",
        "domain": "www.workbuddy.ai",
    }


def make_account(uid: str = "uid-001") -> dict:
    return {
        "uid": uid,
        "nickname": "tester",
        "uin": "123456",
        "type": "personal",
        "lastLogin": True,
        "isCreator": False,
        "isAdmin": False,
        "pluginEnabled": True,
        "areaInfoComplete": True,
    }


class FakeResponse:
    def __init__(self, payload, status_code=200):
        self._payload = payload
        self.status_code = status_code
        self.text = json.dumps(payload, ensure_ascii=False)

    def json(self):
        return self._payload


class FakeSession:
    """按 URL 分发的最小 requests.Session 替身。"""

    def __init__(self, state=None, tokens=None, account=None):
        self.trust_env = True
        self.state_payload = state or {"code": 0, "data": {"state": "st-1", "authUrl": "https://example.test/auth"}}
        self.token_queue = list(tokens or [])
        self.account_payload = account or {"code": 0, "data": make_account()}
        self.calls = []

    def post(self, url, params=None, headers=None, timeout=None):
        self.calls.append(("POST", url, params))
        return FakeResponse(self.state_payload)

    def get(self, url, params=None, headers=None, timeout=None):
        self.calls.append(("GET", url, params))
        if "/token" in url:
            if self.token_queue:
                return FakeResponse(self.token_queue.pop(0))
            return FakeResponse({"code": 0, "data": {}})
        return FakeResponse(self.account_payload)


def test_decode_jwt_roundtrip():
    claims = decode_jwt(make_jwt("abc"))
    assert claims["sub"] == "abc"
    assert claims["iss"].endswith("/realms/copilot")


def test_decode_rejects_web_session_cookie():
    with pytest.raises(PluginAuthError):
        decode_jwt("3cc0a5a5-6ebb-4f5c-a997-1e1f335e266f")


def test_validate_token_checks_uid_and_expiry():
    token = make_token("uid-001")
    validate_token(token, expected_uid="uid-001")
    with pytest.raises(PluginAuthError):
        validate_token(token, expected_uid="uid-999")
    expired = make_token("uid-001")
    expired["accessToken"] = make_jwt("uid-001", exp=int(time.time()) - 3600)
    with pytest.raises(PluginAuthError):
        validate_token(expired)


def test_build_desktop_info_fields():
    info = build_desktop_info(make_account(), make_token())
    assert info["account"]["uid"] == "uid-001"
    assert info["auth"]["accessToken"].count(".") == 2
    assert info["auth"]["domain"] == "www.workbuddy.ai"
    assert info["auth"]["expiresAt"] > int(time.time() * 1000)
    assert info["accounts"][0]["uid"] == "uid-001"


def test_build_magpie_and_account_auth():
    magpie = build_magpie_auth(make_account(), make_token())
    assert magpie["type"] == "oauth"
    assert magpie["uid"] == "uid-001"
    assert magpie["access"].count(".") == 2

    auth = build_account_auth(make_account(), make_token())
    assert auth["account"]["uid"] == "uid-001"
    assert auth["auth"]["realm"] == "copilot"
    assert isinstance(auth["auth"]["expiresAt"], int)


def test_export_writes_three_files(tmp_path):
    client = WorkbuddyPluginAuth({})
    paths = client.export(make_account(), make_token(), str(tmp_path), expected_uid="uid-001")
    assert set(paths) == {
        "workbuddy-desktop-ai.info",
        "magpie_workbuddy_ai_auth.json",
        "workbuddy_auth.json",
    }
    for path in paths.values():
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        assert data


def test_export_rejects_uid_mismatch(tmp_path):
    client = WorkbuddyPluginAuth({})
    with pytest.raises(PluginAuthError):
        client.export(make_account("uid-001"), make_token("uid-002"), str(tmp_path), expected_uid="uid-001")


def test_find_account_record(tmp_path):
    ledger = tmp_path / "ledger"
    ledger.mkdir()
    record = make_account()
    record.update({"email": "a@b.com", "x_username": "TesterX"})
    (ledger / "account_tester.json").write_text(json.dumps(record), encoding="utf-8")
    assert find_account_record("tester", str(ledger))["uid"] == "uid-001"
    assert find_account_record("a@b.com", str(ledger))["uid"] == "uid-001"
    with pytest.raises(PluginAuthError):
        find_account_record("missing", str(ledger))


def test_create_state_and_poll_token():
    session = FakeSession(tokens=[
        {"code": 0, "data": {}},
        {"code": 0, "data": make_token()},
    ])
    client = WorkbuddyPluginAuth({}, http=session)
    info = client.create_state()
    assert info["state"] == "st-1"
    token = client.poll_token("st-1", timeout=5, interval=0)
    assert token["accessToken"]
    assert session.trust_env is False


def test_poll_token_timeout():
    client = WorkbuddyPluginAuth({}, http=FakeSession(tokens=[]))
    with pytest.raises(PluginAuthError):
        client.poll_token("st-1", timeout=0.1, interval=0)


def test_export_from_token_file(tmp_path):
    ledger = tmp_path / "ledger"
    ledger.mkdir()
    record = make_account()
    record["nickname"] = "tester"
    (ledger / "account_tester.json").write_text(json.dumps(record), encoding="utf-8")
    token_file = tmp_path / "plugin_token.json"
    token_file.write_text(json.dumps(make_token()), encoding="utf-8")
    out_dir = tmp_path / "out"
    paths = export_from_token_file("tester", str(token_file), str(out_dir), str(ledger))
    assert (out_dir / "workbuddy-desktop-ai.info").exists()
    assert set(paths) == {
        "workbuddy-desktop-ai.info",
        "magpie_workbuddy_ai_auth.json",
        "workbuddy_auth.json",
    }


def test_export_from_token_file_with_account_snapshot(tmp_path):
    ledger = tmp_path / "ledger"
    ledger.mkdir()
    record = make_account()
    record["raw_account"] = dict(record, uin="")
    (ledger / "account_tester.json").write_text(json.dumps(record), encoding="utf-8")
    token_file = tmp_path / "plugin_token.json"
    token_file.write_text(json.dumps(make_token()), encoding="utf-8")
    account_file = tmp_path / "plugin_account.json"
    account_file.write_text(json.dumps({"code": 0, "data": dict(make_account(), uin="999")}), encoding="utf-8")
    out_dir = tmp_path / "out"
    export_from_token_file("tester", str(token_file), str(out_dir), str(ledger), str(account_file))
    info = json.loads((out_dir / "workbuddy-desktop-ai.info").read_text(encoding="utf-8"))
    assert info["account"]["uin"] == "999"


def test_save_account_snapshot(tmp_path):
    from core.workbuddy_plugin_auth import save_account_snapshot
    ledger = tmp_path / "ledger"
    ledger.mkdir()
    record = make_account()
    record["nickname"] = "tester"
    path = ledger / "account_tester.json"
    path.write_text(json.dumps(record), encoding="utf-8")
    save_account_snapshot(record, dict(make_account(), uin="888"), str(ledger))
    updated = json.loads(path.read_text(encoding="utf-8"))
    assert updated["raw_account"]["uin"] == "888"
