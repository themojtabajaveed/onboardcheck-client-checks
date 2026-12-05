"""Nothing is cut off at 500: every page is fetched, screened, listed and printed."""

import re
from datetime import date, timedelta

import httpx
import pytest
from sqlalchemy import func, select

from app.ch_client import CompaniesHouseClient, RateLimiter
from app.main import app, get_ch_client
from app.models import AuditEntry
from app.sanctions import screen

N_OFFICERS = 1234
N_PSCS = 650
LATE_HIT = 1200  # an officer far past the old 500-item cap who matches the fake list


def _officer(i: int) -> dict:
    if i == LATE_HIT:
        name = "DOVRENKO, Kasimir"
    else:
        name = f"TESTPERSON{i:04d}, Sample"
    item = {
        "name": name,
        "officer_role": "director",
        "appointed_on": "2010-01-01",
        "date_of_birth": {"month": 1, "year": 1960 + i % 30},
        "nationality": "British",
        "links": {"officer": {"appointments": f"/officers/BIG{i:04d}/appointments"}},
    }
    if i >= 3 and i != LATE_HIT:  # only a handful are current
        item["resigned_on"] = "2015-01-01"
    return item


def _psc(i: int) -> dict:
    return {
        "kind": "individual-person-with-significant-control",
        "name": f"Mr Sample Psc{i:04d}",
        "notified_on": "2016-04-06",
        "country_of_residence": "England",
        "natures_of_control": ["ownership-of-shares-25-to-50-percent"],
        **({"ceased_on": "2018-01-01"} if i >= 2 else {}),
    }


def _page(items, start, size, total=None):
    return {
        "items": items[start : start + size],
        "start_index": start,
        "items_per_page": size,
        "total_results": len(items) if total is None else total,
    }


def big_company_handler(report_officers=None, stop_officers_at=None):
    officers = [_officer(i) for i in range(N_OFFICERS)]
    pscs = [_psc(i) for i in range(N_PSCS)]
    recent = (date.today() - timedelta(days=30)).isoformat()
    busy = [
        {
            "appointed_to": {"company_number": f"X{i}"},
            "officer_role": "director",
            "appointed_on": "2001-01-01",
            **({"resigned_on": recent} if i >= 110 else {}),
        }
        for i in range(120)
    ]

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        start = int(request.url.params.get("start_index", 0))
        size = int(request.url.params.get("items_per_page", 100))
        if path == "/company/09999999":
            return httpx.Response(
                200,
                json={
                    "company_name": "SAMPLE BIG GROUP PLC",
                    "company_number": "09999999",
                    "company_status": "active",
                    "type": "plc",
                    "date_of_creation": "1990-01-01",
                },
            )
        if path == "/company/09999999/officers":
            listed = officers[:stop_officers_at] if stop_officers_at else officers
            return httpx.Response(
                200, json=_page(listed, start, size, report_officers or len(officers))
            )
        if path == "/company/09999999/persons-with-significant-control":
            return httpx.Response(200, json=_page(pscs, start, size))
        if path == "/company/09999999/filing-history":
            return httpx.Response(200, json={"items": []})
        if path == "/officers/BIG0000/appointments":  # 120 appointments, 10 recent resignations
            return httpx.Response(200, json=_page(busy, start, size))
        if path.startswith("/officers/"):
            return httpx.Response(200, json=_page([], start, size))
        return httpx.Response(404)

    return handler


def big_client(**kw):
    return CompaniesHouseClient(
        "k",
        transport=httpx.MockTransport(big_company_handler(**kw)),
        limiter=RateLimiter(sleep=lambda s: None),
        sleep=lambda s: None,
    )


@pytest.fixture
def big(client, fake_list):
    app.dependency_overrides[get_ch_client] = lambda: big_client()
    url = client.post(
        "/checks", data={"company_number": "09999999"}, follow_redirects=False
    ).headers["location"]
    return client, url


def text_of(html):
    return " ".join(
        re.sub(r"<[^>]+>", " ", re.sub(r"<style.*?</style>", "", html, flags=re.S)).split()
    )


def test_every_officer_and_psc_is_fetched_and_screened(big, db):
    from app.models import Check

    client, url = big
    check = db.get(Check, int(url.rsplit("/", 1)[1]))
    roles = [p.role for p in check.parties]
    assert roles.count("officer") == N_OFFICERS and roles.count("psc") == N_PSCS
    scr = screen.run_screening(db, check, check.screenings[-1].sanctions_list, 88, "t")
    assert scr.parties_screened == 1 + N_OFFICERS + N_PSCS
    assert {(h.party.name, h.entry.unique_id) for h in scr.hits} == {
        ("DOVRENKO, Kasimir", "FKE0001")
    }  # found at position 1,200


def test_review_screen_pages_and_says_so(big):
    client, url = big
    t = text_of(client.get(url).text)
    assert "Showing 1 to 500 of 1,234." in t and "Next 500" in t
    assert "Showing 1 to 500 of 650." in t
    # current officers sort first (4 of them), so page 1 ends at former officer no. 498
    assert "TESTPERSON0498" in t and "TESTPERSON0499" not in t
    t3 = text_of(client.get(url, params={"officers_page": 3}).text)
    assert "Showing 1,001 to 1,234 of 1,234." in t3 and "Previous 500" in t3
    assert "TESTPERSON1233" in t3
    assert "Officers 1,234 of 1,234" in t3 and "Incomplete" not in t3
    assert "in full" not in t3


def test_evidence_pack_lists_every_row(big):
    client, url = big
    pack = text_of(client.get(url + "/evidence").text)
    assert "Showing 1 to 500" not in pack
    for name in (
        "TESTPERSON0000",
        "TESTPERSON0777",
        "TESTPERSON1233",
        "DOVRENKO, Kasimir",
        "Mr Sample Psc0000",
        "Mr Sample Psc0649",
    ):
        assert name in pack, name
    assert "Officers 1,234 of 1,234" in pack


def test_resignations_beyond_the_first_page_are_counted(big, db):
    from app import risk
    from app.models import Check

    client, url = big
    check = db.get(Check, int(url.rsplit("/", 1)[1]))
    flag = next(f for f in risk.evaluate(check, None) if f.rule.code == "officer_resignations")
    assert flag.fired, flag.reason  # all 10 recent resignations sit past item 100
    assert "with 10 resignation(s)" in flag.reason
    assert "histories checked for 4 of 4 current officers" in flag.reason


def test_shortfall_from_companies_house_is_shown(client, fake_list):
    # The neutral line still reads "fetched ... reported", never "in full".
    app.dependency_overrides[get_ch_client] = lambda: big_client(
        report_officers=2000, stop_officers_at=1000
    )
    url = client.post(
        "/checks", data={"company_number": "09999999"}, follow_redirects=False
    ).headers["location"]
    for page in (url, url + "/evidence"):
        t = text_of(client.get(page).text)
        assert "Incomplete data from Companies House." in t
        assert "Officers: 1,000 fetched of 2,000 reported." in t
        assert "were not screened" in t
        assert "Officers 1,000 of 2,000" in t and "in full" not in t


def test_activity_page_pages_instead_of_dropping(client, db):
    db.add_all(AuditEntry(actor="t", action="note", note=f"entry {i:04d}") for i in range(450))
    db.commit()
    total = db.scalar(select(func.count()).select_from(AuditEntry))
    t = text_of(client.get("/activity").text)
    assert f"{total:,} in all" in t and f"Showing 1 to 200 of {total:,}." in t
    t3 = text_of(client.get("/activity", params={"page": 3}).text)
    assert "entry 0000" in t3 and "Previous 200" in t3


def test_home_page_lists_every_check(client, db):
    from app.models import Check

    db.add_all(Check(company_number=f"{i:08d}", company_name=f"SAMPLE {i}") for i in range(120))
    db.commit()
    t = text_of(client.get("/").text)
    assert "Showing 1 to 50 of 120." in t
    t3 = text_of(client.get("/", params={"page": 3}).text)
    assert "SAMPLE 0 " in t3 + " " and "Showing 101 to 120 of 120." in t3


def test_checks_stored_before_paging_still_report_their_histories(client, db):
    """Checks saved by milestone 2 kept one appointments page per officer under an older
    key. They must still count, not show as '0 of 0'."""
    from app.evidence import completeness
    from app.models import Check

    url = client.post(
        "/checks", data={"company_number": "09999901"}, follow_redirects=False
    ).headers["location"]
    check = db.get(Check, int(url.rsplit("/", 1)[1]))
    for p in check.parties:
        ids = (p.extra or {}).get("appointments_source_ids")
        if ids:
            p.extra = {k: v for k, v in p.extra.items() if k != "appointments_source_ids"} | {
                "appointments_source_id": ids[0]
            }
    db.commit()
    row = next(r for r in completeness(check) if "appointment" in r["label"])
    assert (row["fetched"], row["reported"]) == (4, 4)


def _list_api(actual, reported="same", page_cap=100, honour_start=True, echo_start=True):
    calls = []

    def handler(request):
        start = int(request.url.params.get("start_index", 0)) if honour_start else 0
        size = min(int(request.url.params.get("items_per_page", 100)), page_cap)
        calls.append(start)
        body = {"items": [{"name": f"P{i}"} for i in range(start, min(start + size, actual))]}
        if reported is not None:
            body["total_results"] = actual if reported == "same" else reported
        if echo_start:
            body["start_index"] = start
        return httpx.Response(200, json=body)

    client = CompaniesHouseClient(
        "k", transport=httpx.MockTransport(handler), limiter=RateLimiter(sleep=lambda s: None)
    )
    return client, calls


def _fetched(pages):
    return [i["name"] for p in pages for i in (p.data or {}).get("items") or []]


@pytest.mark.parametrize(
    "actual,calls_expected",
    [
        (0, 1),
        (1, 1),
        (99, 1),
        (100, 2),
        (101, 2),
        (500, 6),
        (501, 6),
    ],
)
def test_paging_boundaries(actual, calls_expected):
    from app.lookup import _paged

    client, calls = _list_api(actual)
    names = _fetched(_paged(client.officers, "X", 100))
    assert names == [f"P{i}" for i in range(actual)]  # all, in order, no duplicates
    assert len(calls) == calls_expected


@pytest.mark.parametrize(
    "kw",
    [
        {"reported": 200},  # Companies House under-reports the total
        {"reported": None},  # no total at all
        {"page_cap": 35},  # API returns fewer per page than asked for
    ],
)
def test_paging_never_stops_short(kw):
    from app.lookup import _paged

    client, _ = _list_api(300, **kw)
    assert len(_fetched(_paged(client.officers, "X", 100))) == 300


def test_paging_stops_when_the_api_ignores_start_index():
    from app.lookup import _paged

    for echo in (True, False):
        client, calls = _list_api(250, honour_start=False, echo_start=echo)
        names = _fetched(_paged(client.officers, "X", 100))
        assert names == [f"P{i}" for i in range(100)] and len(calls) == 2  # no duplicates


def test_search_results_page_instead_of_stopping_at_20(client):
    seen = []

    def handler(request):
        start = int(request.url.params.get("start_index", 0))
        size = int(request.url.params.get("items_per_page", 20))
        seen.append((start, size))
        items = [
            {"title": f"SAMPLE RESULT {i:02d} LTD", "company_number": f"0999{i:04d}"}
            for i in range(start, min(start + size, 45))
        ]
        return httpx.Response(200, json={"items": items, "total_results": 45})

    search_client = CompaniesHouseClient(
        "k", transport=httpx.MockTransport(handler), limiter=RateLimiter(sleep=lambda s: None)
    )
    app.dependency_overrides[get_ch_client] = lambda: search_client
    t = text_of(client.get("/search", params={"q": "sample"}).text)
    assert "45 result(s)" in t and "Showing 1 to 20 of 45." in t and "Next 20" in t
    assert "SAMPLE RESULT 19 LTD" in t and "SAMPLE RESULT 20 LTD" not in t
    t3 = text_of(client.get("/search", params={"q": "sample", "page": 3}).text)
    assert "Showing 41 to 45 of 45." in t3 and "SAMPLE RESULT 44 LTD" in t3
    assert seen == [(0, 20), (40, 20)]


def test_nameless_psc_records_are_called_out_not_dropped(client, db):
    from app.models import Check

    url = client.post(
        "/checks", data={"company_number": "09999902"}, follow_redirects=False
    ).headers["location"]
    check = db.get(Check, int(url.rsplit("/", 1)[1]))
    rec = next(s for s in check.sources if s.kind == "pscs")
    rec.raw_json = {
        **rec.raw_json,
        "items": rec.raw_json["items"]
        + [
            {"kind": "super-secure-person-with-significant-control", "notified_on": "2020-01-01"},
            {"kind": "individual-person-with-significant-control", "notified_on": "2020-01-01"},
        ],
    }
    off = next(s for s in check.sources if s.kind == "officers")
    off.raw_json = {**off.raw_json, "items": off.raw_json["items"] + [{"officer_role": "director"}]}
    db.commit()
    for page in (url, url + "/evidence"):
        t = text_of(client.get(page).text)
        assert "2 PSC record(s) with no name" in t and "could not be screened" in t
        assert "1 officer record(s) with no name." in t
