"""Companies House public data API client.

Auth is HTTP basic with the API key as username and an empty password.
Published limit: 600 requests per 5 minutes per key. We stay under it with a
client-side sliding window and back off on 429.
"""

import threading
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime

import httpx

from app.config import CH_BASE_URL

DEFAULT_MAX_REQUESTS = 600
DEFAULT_WINDOW_SECONDS = 300.0


class RateLimiter:
    """Sliding-window limiter: at most max_requests in any window_seconds."""

    def __init__(
        self,
        max_requests: int = DEFAULT_MAX_REQUESTS,
        window_seconds: float = DEFAULT_WINDOW_SECONDS,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
    ):
        self.max_requests = max_requests
        self.window_seconds = window_seconds
        self._clock = clock
        self._sleep = sleep
        self._stamps: deque[float] = deque()
        self._lock = threading.Lock()

    def acquire(self) -> None:
        with self._lock:
            while True:
                now = self._clock()
                while self._stamps and now - self._stamps[0] >= self.window_seconds:
                    self._stamps.popleft()
                if len(self._stamps) < self.max_requests:
                    self._stamps.append(now)
                    return
                self._sleep(self.window_seconds - (now - self._stamps[0]))


# Shared by every client the web app creates, because the published limit is per key, not
# per request. Held in memory for this process only: it starts empty when the app restarts.
process_limiter = RateLimiter()


class CompaniesHouseError(Exception):
    pass


@dataclass
class Fetched:
    """One API response with the provenance we keep alongside it."""

    api_url: str
    http_status: int
    fetched_at: datetime
    data: dict | None


class CompaniesHouseClient:
    def __init__(
        self,
        api_key: str,
        transport: httpx.BaseTransport | None = None,
        limiter: RateLimiter | None = None,
        sleep: Callable[[float], None] = time.sleep,
        max_retries: int = 5,
        base_url: str = CH_BASE_URL,
    ):
        if not api_key:
            raise CompaniesHouseError("COMPANIES_HOUSE_API_KEY is not set")
        self._http = httpx.Client(
            base_url=base_url,
            auth=(api_key, ""),
            transport=transport,
            timeout=30.0,
            headers={"Accept": "application/json"},
        )
        self._limiter = limiter or RateLimiter()
        self._sleep = sleep
        self.max_retries = max_retries
        self.base_url = base_url

    def close(self) -> None:
        self._http.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    def get(self, path: str, params: dict | None = None) -> Fetched:
        """GET a path. 404 returns Fetched with data=None (e.g. no PSC register)."""
        attempt = 0
        while True:
            self._limiter.acquire()
            try:
                resp = self._http.get(path, params=params)
            except httpx.TransportError as e:  # timeout, DNS, connection reset
                if attempt < self.max_retries:
                    self._sleep(2.0**attempt)
                    attempt += 1
                    continue
                raise CompaniesHouseError(
                    f"Could not reach Companies House for {path} ({type(e).__name__})"
                ) from e
            if resp.status_code == 429 and attempt < self.max_retries:
                self._sleep(_retry_after(resp, attempt))
                attempt += 1
                continue
            if resp.status_code >= 500 and attempt < self.max_retries:
                self._sleep(2.0**attempt)
                attempt += 1
                continue
            break
        fetched = Fetched(
            api_url=str(resp.request.url),
            http_status=resp.status_code,
            fetched_at=datetime.now(UTC),
            data=None,
        )
        if resp.status_code == 404:
            return fetched
        if resp.status_code == 401:
            raise CompaniesHouseError("Companies House rejected the API key (401)")
        if resp.status_code != 200:
            raise CompaniesHouseError(f"Companies House returned {resp.status_code} for {path}")
        fetched.data = resp.json()
        return fetched

    # Endpoints ---------------------------------------------------------------

    def search_companies(self, q: str, items_per_page: int = 20, start_index: int = 0) -> Fetched:
        return self.get(
            "/search/companies",
            {"q": q, "items_per_page": items_per_page, "start_index": start_index},
        )

    def company_profile(self, number: str) -> Fetched:
        return self.get(f"/company/{number}")

    def officers(self, number: str, start_index: int = 0, items_per_page: int = 100) -> Fetched:
        return self.get(
            f"/company/{number}/officers",
            {"start_index": start_index, "items_per_page": items_per_page},
        )

    def pscs(self, number: str, start_index: int = 0, items_per_page: int = 100) -> Fetched:
        return self.get(
            f"/company/{number}/persons-with-significant-control",
            {"start_index": start_index, "items_per_page": items_per_page},
        )

    def psc_statements(self, number: str) -> Fetched:
        return self.get(f"/company/{number}/persons-with-significant-control-statements")

    def filing_history(self, number: str, category: str | None = None) -> Fetched:
        params = {"items_per_page": 100}
        if category:
            params["category"] = category
        return self.get(f"/company/{number}/filing-history", params)

    def officer_appointments(
        self, appointments_path: str, start_index: int = 0, items_per_page: int = 50
    ) -> Fetched:
        # appointments_path comes from officer.links.officer.appointments
        return self.get(
            appointments_path, {"start_index": start_index, "items_per_page": items_per_page}
        )


def _retry_after(resp: httpx.Response, attempt: int) -> float:
    value = resp.headers.get("Retry-After")
    if value:
        try:
            return max(1.0, float(value))
        except ValueError:
            pass
    # No usable header: exponential back-off capped at the 5-minute window.
    return min(DEFAULT_WINDOW_SECONDS, 5.0 * (2**attempt))


def normalise_company_number(raw: str) -> str:
    """Companies House numbers are 8 characters; numeric ones are zero-padded."""
    n = raw.strip().upper().replace(" ", "")
    if n.isdigit() and len(n) < 8:
        n = n.zfill(8)
    return n
