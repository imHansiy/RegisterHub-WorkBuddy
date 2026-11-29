"""X 注册风控页识别单元测试。"""
from core.workbuddy_ai_provider import WorkbuddyAIProvider


class _Page:
    def __init__(self, url=""):
        self.url = url


def test_detect_face_liveness_by_url():
    page = _Page("https://x.com/i/jf/onboarding/web?mode=signup#/s/face_liveness/r-abc")
    assert WorkbuddyAIProvider._detect_signup_gate(page, "") == "face_liveness"


def test_detect_face_liveness_by_body():
    page = _Page("https://x.com/i/jf/onboarding/web?mode=signup")
    body = "Confirm you're a human Before signing into X, we need to verify that you're a real person"
    assert WorkbuddyAIProvider._detect_signup_gate(page, body) == "face_liveness"


def test_detect_generic_block():
    page = _Page("https://x.com/i/jf/onboarding/web?mode=signup")
    body = "Sorry, something is not right. Please try using a different method to sign up."
    assert WorkbuddyAIProvider._detect_signup_gate(page, body) == "generic_block"


def test_detect_normal_page():
    page = _Page("https://x.com/i/jf/onboarding/web?mode=signup")
    body = "We sent you a security code. Enter the verification code."
    assert WorkbuddyAIProvider._detect_signup_gate(page, body) == ""


def test_provider_proxy_config():
    provider = WorkbuddyAIProvider({"proxy": {"server": "http://127.0.0.1:7890", "username": "u", "password": "p"}})
    assert provider._playwright_proxy() == {
        "server": "http://127.0.0.1:7890", "username": "u", "password": "p"
    }
    assert provider._requests_proxies()["http"] == "http://u:p@127.0.0.1:7890"


def test_provider_without_proxy():
    provider = WorkbuddyAIProvider({})
    assert provider._playwright_proxy() is None
    assert provider._requests_proxies() == {}
