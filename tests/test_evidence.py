"""End-to-end through the web app: lookup, screen, decide, render the pack."""

import re

from app.main import app, get_ch_client

BANNED = re.compile(r"guarantee[sd]? compliance|\bverified\b|\bcleared\b", re.I)
FOOTER = "Client onboarding checks. Reviewer decision required. Not legal advice."


def visible_text(html: str) -> str:
    html = re.sub(r"<style.*?</style>", "", html, flags=re.S)
    return re.sub(r"<[^>]+>", " ", html)


def test_home_and_search(client):
    r = client.get("/")
    assert r.status_code == 200 and "client onboarding checks" in r.text.lower()
    r = client.get("/search", params={"q": "orvane"})
    assert "ORVANE HOLDINGS LTD" in r.text and "09999903" in r.text


def test_full_flow_renders_evidence_pack(client, db, fake_list):
    r = client.post(
        "/checks",
        data={"company_number": "09999901"},
        follow_redirects=False,
    )
    assert r.status_code == 303
    url = r.headers["location"]
    review = client.get(url).text
    assert "5 candidate hit(s) await a reviewer decision" in review
    assert review.count('action="/hits/') == 5

    hit_id = re.search(r'action="/hits/(\d+)/decision"', review).group(1)
    r = client.post(
        f"/hits/{hit_id}/decision",
        data={
            "decision": "false_match",
            "note": "Different date of birth",
        },
        follow_redirects=False,
    )
    assert r.status_code == 303

    pack = client.get(url + "/evidence").text
    text = visible_text(pack)
    assert FOOTER in text
    assert "Evidence pack: ORVANE HOLDINGS LTD" in text
    assert "15 Oct 2026" in text  # UKSL list date
    assert "https://example.invalid/uksl_fake.csv" in pack
    assert "https://find-and-update.company-information.service.gov.uk/company/09999901" in pack
    assert "filing-history?category=address" in pack
    assert "False match (reviewer)" in text and "Different date of birth" in text
    assert "Fictional Regime A (Test Fixture Only)" in text
    assert "FKE0001" in text
    assert "4 sanctions candidate hit(s) have no reviewer decision yet" in text
    assert "decision:false_match" in text  # audit log
    assert 'action="/hits/' not in pack  # the pack has no forms
    assert not BANNED.search(text), BANNED.search(text)
    for title in (
        "Sanctions candidate hit",
        "Overdue accounts or confirmation statement",
        "Officer with many recent resignations",
        "Registered office changed recently",
    ):
        assert title in text


def test_decision_without_note_is_refused(client, fake_list):
    url = client.post(
        "/checks", data={"company_number": "09999901"}, follow_redirects=False
    ).headers["location"]
    hit_id = re.search(r'action="/hits/(\d+)/decision"', client.get(url).text).group(1)
    r = client.post(f"/hits/{hit_id}/decision", data={"decision": "false_match", "note": ""})
    assert "both required" in r.text
    assert "%20" in r.history[0].headers["location"]  # error text is URL-encoded
    assert "Awaiting reviewer decision" in client.get(url).text


def test_pack_without_sanctions_list_says_not_screened(client):
    url = client.post(
        "/checks", data={"company_number": "09999902"}, follow_redirects=False
    ).headers["location"]
    text = visible_text(client.get(url + "/evidence").text)
    assert "Not screened" in text and FOOTER in text
    assert not BANNED.search(text)


def test_templates_never_use_banned_wording():
    from pathlib import Path

    for p in (Path(__file__).parents[1] / "app" / "templates").glob("*.html"):
        assert not BANNED.search(p.read_text()), p.name


def test_rescreen_without_list_reports_error(client):
    url = client.post(
        "/checks", data={"company_number": "09999902"}, follow_redirects=False
    ).headers["location"]
    r = client.post(url + "/screen")
    assert "No sanctions list loaded" in r.text


def test_pack_shows_local_list_source_as_text_not_link(client, db):
    from app.sanctions import uksl
    from tests.conftest import FAKE_UKSL

    uksl.load_file(db, str(FAKE_UKSL))
    url = client.post(
        "/checks", data={"company_number": "09999901"}, follow_redirects=False
    ).headers["location"]
    pack = client.get(url + "/evidence").text
    assert "local file: uksl_fake.csv" in visible_text(pack)
    assert 'href="local file' not in pack


def test_plc_without_psc_shows_check_under_risk_table(client, db):
    from app.models import Check

    url = client.post(
        "/checks", data={"company_number": "09999902"}, follow_redirects=False
    ).headers["location"]
    check = db.get(Check, int(url.rsplit("/", 1)[1]))
    for rec in check.sources:
        if rec.kind == "profile":
            rec.raw_json = {**rec.raw_json, "type": "plc"}
        if rec.kind == "pscs":
            rec.raw_json = {**rec.raw_json, "items": []}
    db.commit()
    for page in (url, url + "/evidence"):
        html = client.get(page).text
        text = visible_text(html)
        assert 'class="pill check"' in html
        assert "Checks for the reviewer" in text
        # the check box comes after the risk table and before the sanctions section
        assert (
            text.index("Total")
            < text.index("Checks for the reviewer")
            < text.index("Sanctions screen")
        )
        assert "not confirmed from Companies House" in text
        assert "persons-with-significant-control" in html
        assert not BANNED.search(text)


def test_network_failure_shows_message_not_500(client):
    import httpx

    from app.ch_client import CompaniesHouseClient, RateLimiter

    def handler(request):
        raise httpx.ReadTimeout("timed out", request=request)

    down = CompaniesHouseClient(
        "k",
        transport=httpx.MockTransport(handler),
        limiter=RateLimiter(sleep=lambda s: None),
        sleep=lambda s: None,
        max_retries=1,
    )
    app.dependency_overrides[get_ch_client] = lambda: down
    r = client.post("/checks", data={"company_number": "09999901"})
    assert r.status_code == 502
    assert "Could not reach Companies House" in r.text


def test_reviewer_decision_on_a_flag(client, db, fake_list):
    from sqlalchemy import select

    from app.models import AuditEntry

    url = client.post(
        "/checks", data={"company_number": "09999901"}, follow_redirects=False
    ).headers["location"]
    check_id = url.rsplit("/", 1)[1]
    review = client.get(url).text
    assert "risk flag(s) or Check(s) await a reviewer decision" in review
    assert f'action="/checks/{check_id}/flags/overdue_filings/decision"' in review

    # A reason is required.
    r = client.post(f"{url}/flags/overdue_filings/decision", data={"decision": "escalate"})
    assert "write the reason" in r.text
    # Sanctions candidates are decided per hit, never as a flag.
    assert 'flags/sanctions_candidate/decision"' not in review
    r = client.post(
        f"{url}/flags/sanctions_candidate/decision",
        data={"decision": "proceed", "note": "x"},
        follow_redirects=False,
    )
    assert r.status_code == 409
    # A rule that did not fire cannot be "decided".
    r = client.post(
        f"{url}/flags/company_status/decision",
        data={"decision": "proceed", "note": "n/a"},
        follow_redirects=False,
    )
    assert r.status_code == 409

    client.post(
        f"{url}/flags/overdue_filings/decision",
        data={"decision": "escalate", "note": "Accounts 3 weeks overdue; ask client."},
    )
    entry = db.scalars(
        select(AuditEntry).where(AuditEntry.action == "flag:overdue_filings:escalate")
    ).one()
    assert entry.actor == "Test Reviewer"

    pack = " ".join(visible_text(client.get(url + "/evidence").text).split())
    assert "Escalate to MLRO by Test Reviewer" in pack
    assert "Accounts 3 weeks overdue; ask client." in pack
    assert "140" in pack  # the decision does not change the score
