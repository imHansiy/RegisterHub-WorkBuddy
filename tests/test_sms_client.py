"""手机号归一化、号码池与验证码提取单元测试（不访问外网）。"""
import json

from core.sms_client import PhonePool, SmsCodeClient, normalize_phone


def test_normalize_phone_variants():
    assert normalize_phone("13800138000") == "+8613800138000"
    assert normalize_phone("+8613800138000") == "+8613800138000"
    assert normalize_phone("008613800138000") == "+8613800138000"
    assert normalize_phone("91234567", "+852") == "+85291234567"
    assert normalize_phone("85291234567") == "+85291234567"


def test_phone_pool_claim_and_remaining(tmp_path):
    phones = tmp_path / "phones.txt"
    phones.write_text("13800138000|note-a\n85291234567|http://x/getcode?phone=85291234567\n", encoding="utf-8")
    pool = PhonePool(phones_file=str(phones), ledger_dir=str(tmp_path / "ledger"))
    assert len(pool.remaining()) == 2
    first = pool.next_phone()
    assert first == "+8613800138000"
    assert pool.remaining() == ["+85291234567"]
    pool.mark(first, "success")
    assert pool.next_phone() == "+85291234567"
    assert pool.next_phone() is None


def test_sms_render_placeholders(tmp_path):
    client = SmsCodeClient({"url": "http://x/{phone_digits}?e164={phone_e164}&local={phone_local}"},
                           ledger_dir=str(tmp_path))
    url = client._render(client.url, "+8613800138000")
    assert url == "http://x/8613800138000?e164=+8613800138000&local=13800138000"


def test_extract_code_json_path_and_dedup(tmp_path):
    client = SmsCodeClient({"url": "http://x", "json_path": "data.code"}, ledger_dir=str(tmp_path))
    payload = {"data": {"code": "123456"}}
    assert client._extract_code("+8613800138000", payload, "", None) == "123456"
    client._record_code("+8613800138000", "123456")
    assert client._extract_code("+8613800138000", payload, "", None) is None


def test_extract_code_text_fallback(tmp_path):
    client = SmsCodeClient({"url": "http://x"}, ledger_dir=str(tmp_path))
    assert client._extract_code("+8613800138000", None, "验证码 654321，5 分钟内有效", None) == "654321"
