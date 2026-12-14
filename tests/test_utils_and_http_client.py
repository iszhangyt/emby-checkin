"""core/utils 通用纯函数与 RetryAsyncClient.clear_domain_cookies 单元测试。"""
import httpx

from autosignin.core.http_client import RetryAsyncClient
from autosignin.core.utils import extract_origin, is_valid_http_url, parse_bool, safe_int


def test_parse_bool_variants() -> None:
    assert parse_bool(True, default=False) is True
    assert parse_bool(False, default=True) is False
    for truthy in ("true", "TRUE", " 1 ", "yes", "On"):
        assert parse_bool(truthy, default=False) is True
    for falsy in ("false", "FALSE", " 0 ", "no", "Off"):
        assert parse_bool(falsy, default=True) is False
    assert parse_bool("unknown", default=True) is True
    assert parse_bool(None, default=False) is False
    assert parse_bool(123, default=True) is True


def test_safe_int_excludes_bool_and_invalid_values() -> None:
    assert safe_int(42) == 42
    assert safe_int("123") == 123
    assert safe_int("-5") == -5
    assert safe_int(True) is None
    assert safe_int(False) is None
    assert safe_int(None) is None
    assert safe_int("abc") is None


def test_url_validation_and_origin_extraction() -> None:
    assert is_valid_http_url("https://example.com/api/v1") is True
    assert is_valid_http_url("http://localhost:8080/test") is True
    assert is_valid_http_url("ftp://example.com") is False
    assert is_valid_http_url("not-a-url") is False
    assert is_valid_http_url("") is False

    assert extract_origin("https://sub.example.com:8443/path?a=1") == "https://sub.example.com:8443"
    assert extract_origin("http://example.com/") == "http://example.com"
    assert extract_origin("ftp://example.com") == ""
    assert extract_origin("invalid") == ""


async def test_retry_async_client_clear_domain_cookies_targets_only_matching_domain() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "a.example.com":
            return httpx.Response(200, headers={"Set-Cookie": "sid=acc_a; Path=/"})
        return httpx.Response(200, headers={"Set-Cookie": "sid=acc_b; Path=/"})

    http = RetryAsyncClient(timeout=5, max_retries=0)
    http._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))

    await http.get("https://a.example.com/login")
    await http.get("https://b.other.org/login")
    assert http._client.cookies.get("sid", domain="a.example.com") == "acc_a"
    assert http._client.cookies.get("sid", domain="b.other.org") == "acc_b"

    # 按完整 URL 仅清理 a.example.com，不影响 b.other.org
    http.clear_domain_cookies("https://a.example.com/api/v1")
    assert http._client.cookies.get("sid", domain="a.example.com") is None
    assert http._client.cookies.get("sid", domain="b.other.org") == "acc_b"

    # 也支持按裸域名清理
    http.clear_domain_cookies("b.other.org")
    assert http._client.cookies.get("sid", domain="b.other.org") is None

    await http.aclose()
