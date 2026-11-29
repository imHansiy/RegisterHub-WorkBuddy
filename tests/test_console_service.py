"""Web 控制台邮箱分裂规则单元测试。"""
from core.console_service import ConsoleService


def test_split_emails_default_suffix():
    aliases = ConsoleService.split_emails("user@gmail.com", 3, "+{i}")
    assert aliases == ["user+1@gmail.com", "user+2@gmail.com", "user+3@gmail.com"]


def test_split_emails_custom_suffix_and_existing_plus():
    aliases = ConsoleService.split_emails("user+old@gmail.com", 2, ".test{i}")
    assert aliases == ["user.test1@gmail.com", "user.test2@gmail.com"]


def test_split_emails_count_one_keeps_original():
    assert ConsoleService.split_emails("user@gmail.com", 1) == ["user@gmail.com"]


def test_split_emails_suffix_without_placeholder():
    aliases = ConsoleService.split_emails("user@gmail.com", 2, "-x")
    assert aliases == ["user-x1@gmail.com", "user-x2@gmail.com"]


def test_build_email_aliases_random_suffix_is_deterministic():
    from core.console_service import build_email_aliases
    first = build_email_aliases("user@example.com", 3, "+wb", False, 12345)
    second = build_email_aliases("user@example.com", 3, "+wb", False, 12345)
    assert first == second
    assert len(first) == 3
    assert all(alias.startswith("user+wb") for alias in first)
    assert all(len(alias.split("+wb", 1)[1].split("@")[0]) == 5 for alias in first)


def test_build_email_aliases_include_original():
    from core.console_service import build_email_aliases
    aliases = build_email_aliases("user@gmail.com", 2, ".test{i}", True, 1)
    assert aliases == ["user@gmail.com", "user.test1@gmail.com", "user.test2@gmail.com"]


def test_parse_email_entries_multiline():
    from core.console_service import parse_email_entries
    entries = parse_email_entries(
        "a@gmail.com----https://code/1\nb@gmail.com----https://code/2\n\n",
        default_code_url="https://default",
    )
    assert entries == [
        {"email": "a@gmail.com", "code_url": "https://code/1"},
        {"email": "b@gmail.com", "code_url": "https://code/2"},
    ]


def test_normalize_proxy():
    from core.console_service import normalize_proxy
    assert normalize_proxy(None) == {}
    parsed = normalize_proxy({"server": "http://127.0.0.1:7890", "username": "u", "password": "p"})
    assert parsed["server"] == "http://127.0.0.1:7890"
    assert parsed["username"] == "u" and parsed["password"] == "p"
    assert normalize_proxy("127.0.0.1:7890")["protocol"] == "socks5"
    assert normalize_proxy("127.0.0.1:7890")["browser_server"] == "http://127.0.0.1:7890"
    colon = normalize_proxy("proxy.example.com:1111:user:pass")
    assert colon["server"] == "socks5://proxy.example.com:1111"
    assert colon["browser_server"] == "http://proxy.example.com:1111"
    assert colon["username"] == "user" and colon["password"] == "pass"
    try:
        normalize_proxy({"server": "bad-address"})
    except ValueError:
        pass
    else:
        raise AssertionError("invalid proxy should raise")


def test_normalize_proxy_structured_and_json():
    import json
    from core.console_service import normalize_proxy
    structured = {"protocol": "socks5", "host": "proxy.example.com", "port": 1111,
                  "username": "u", "password": "p"}
    parsed = normalize_proxy(structured)
    assert parsed["server"] == "socks5://proxy.example.com:1111"
    assert parsed["browser_server"] == "http://proxy.example.com:1111"
    from_string = normalize_proxy(json.dumps(structured))
    assert from_string["username"] == "u" and from_string["password"] == "p"
    from_server = normalize_proxy({"server": json.dumps(structured)})
    assert from_server["server"] == "socks5://proxy.example.com:1111"


def test_parse_phone_entries_hk():
    from core.console_service import parse_phone_entries
    entries = parse_phone_entries(
        "91234567|http://sms99.xyz:9900/api/sms/getcode?phone=85291234567&token=x",
    )
    assert entries == [{
        "phone": "+85291234567",
        "code_url": "http://sms99.xyz:9900/api/sms/getcode?phone=85291234567&token=x",
    }]
