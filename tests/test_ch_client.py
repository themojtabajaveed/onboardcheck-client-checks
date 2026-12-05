import httpx
import pytest

from app.ch_client import (
    CompaniesHouseClient,
    CompaniesHouseError,
    RateLimiter,
    normalise_company_number,
)


class FakeClock:
    def __init__(self):
        self.now = 0.0
        self.sleeps = []

    def __call__(self):
        return self.now

    def sleep(self, s):
        self.sleeps.append(s)
        self.now += s


def test_limiter_allows_up_to_limit_then_waits_for_window():
    clock = FakeClock()
    limiter = RateLimiter(max_requests=3, window_seconds=300, clock=clock, sleep=clock.sleep)
    for _ in range(3):
        limiter.acquire()
    assert clock.sleeps == []
    clock.now = 10
    limiter.acquire()  # 4th request must wait until the first leaves the window
    assert clock.sleeps == [290]


def test_limiter_default_is_600_per_5_minutes():
    limiter = RateLimiter()
    assert (limiter.max_requests, limiter.window_seconds) == (600, 300.0)


def test_web_requests_share_one_limiter(monkeypatch):
    # The published limit is per key, so two checks at once must draw on one window.
    from app import ch_client, main

    monkeypatch.setenv("COMPANIES_HOUSE_API_KEY", "test-key-not-real")
    clients = []
    for _ in range(2):
        dependency = main.get_ch_client()
        clients.append(next(dependency))
        dependency.close()
    assert clients[0] is not clients[1]
    assert clients[0]._limiter is clients[1]._limiter is ch_client.process_limiter


def test_basic_auth_uses_key_as_username_and_empty_password():
    seen = {}

    def handler(request):
        seen["auth"] = request.headers["Authorization"]
        return httpx.Response(200, json={"company_name": "X"})

    client = CompaniesHouseClient("abc", transport=httpx.MockTransport(handler))
    client.company_profile("00000001")
    import base64

    assert base64.b64decode(seen["auth"].split()[1]) == b"abc:"


def test_backs_off_on_429_using_retry_after():
    calls, sleeps = [], []

    def handler(request):
        calls.append(1)
        if len(calls) < 3:
            return httpx.Response(429, headers={"Retry-After": "7"})
        return httpx.Response(200, json={"ok": True})

    client = CompaniesHouseClient(
        "k",
        transport=httpx.MockTransport(handler),
        limiter=RateLimiter(sleep=lambda s: None),
        sleep=sleeps.append,
    )
    assert client.get("/company/1").data == {"ok": True}
    assert sleeps == [7.0, 7.0]


def test_429_without_header_backs_off_exponentially_then_gives_up():
    sleeps = []
    client = CompaniesHouseClient(
        "k",
        transport=httpx.MockTransport(lambda r: httpx.Response(429)),
        limiter=RateLimiter(sleep=lambda s: None),
        sleep=sleeps.append,
        max_retries=3,
    )
    with pytest.raises(CompaniesHouseError):
        client.get("/company/1")
    assert sleeps == [5.0, 10.0, 20.0]


def test_404_returns_no_data_and_401_raises():
    client = CompaniesHouseClient("k", transport=httpx.MockTransport(lambda r: httpx.Response(404)))
    assert client.psc_statements("1").data is None
    client = CompaniesHouseClient("k", transport=httpx.MockTransport(lambda r: httpx.Response(401)))
    with pytest.raises(CompaniesHouseError, match="401"):
        client.company_profile("1")


def test_missing_key_refused():
    with pytest.raises(CompaniesHouseError):
        CompaniesHouseClient("")


def test_records_provenance(ch_client):
    f = ch_client.company_profile("09999901")
    assert f.http_status == 200
    assert f.api_url == "https://api.company-information.service.gov.uk/company/09999901"
    assert f.fetched_at.tzinfo is not None
    assert f.data["company_name"] == "ORVANE HOLDINGS LTD"


def test_search_fixture(ch_client):
    items = ch_client.search_companies("orvane").data["items"]
    assert [i["company_number"] for i in items] == ["09999901", "09999903"]


@pytest.mark.parametrize(
    "raw,expected", [("445790", "00445790"), (" sc123456 ", "SC123456"), ("00445790", "00445790")]
)
def test_normalise_company_number(raw, expected):
    assert normalise_company_number(raw) == expected


def test_key_not_in_settings_repr(monkeypatch):
    from app.config import get_settings

    monkeypatch.setenv("COMPANIES_HOUSE_API_KEY", "super-secret-value")
    assert "super-secret-value" not in repr(get_settings())


def test_transient_network_error_is_retried():
    calls, sleeps = [], []

    def handler(request):
        calls.append(1)
        if len(calls) < 3:
            raise httpx.ConnectTimeout("timed out", request=request)
        return httpx.Response(200, json={"ok": True})

    client = CompaniesHouseClient(
        "k",
        transport=httpx.MockTransport(handler),
        limiter=RateLimiter(sleep=lambda s: None),
        sleep=sleeps.append,
    )
    assert client.get("/company/1").data == {"ok": True}
    assert sleeps == [1.0, 2.0]


def test_persistent_network_error_becomes_companies_house_error():
    def handler(request):
        raise httpx.ConnectError("connection refused", request=request)

    client = CompaniesHouseClient(
        "secret-key-value",
        transport=httpx.MockTransport(handler),
        limiter=RateLimiter(sleep=lambda s: None),
        sleep=lambda s: None,
        max_retries=2,
    )
    with pytest.raises(CompaniesHouseError, match="Could not reach Companies House") as exc:
        client.company_profile("00000001")
    assert "secret-key-value" not in str(exc.value)
