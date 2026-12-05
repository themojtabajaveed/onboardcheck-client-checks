"""Demo mode: the three invented clients, the walk-through, and SAMPLE DATA everywhere."""

import re

import pytest
from sqlalchemy import select

from app.demo import (
    SAMPLE_CLIENTS,
    SAMPLE_LIST_SOURCE,
    DemoCompaniesHouseClient,
    sample_list_csv,
)
from app.main import app, get_ch_client
from app.models import AuditEntry
from app.sanctions import uksl
from tests.conftest import AppClient

FOOTER = "Client onboarding checks. Reviewer decision required. Not legal advice."
BANNED = re.compile(
    r"guarantee|\bverified\b|\bcleared\b|complian|accura|production[- ]ready|"
    r"passport check|id check|identity check|\bkyc\b",
    re.I,
)


def text_of(html: str) -> str:
    html = re.sub(r"<style.*?</style>", "", html, flags=re.S)
    return " ".join(re.sub(r"<[^>]+>", " ", html).split())


@pytest.fixture
def demo(db, user, monkeypatch):
    monkeypatch.setenv("ONBOARDCHECK_DEMO", "1")
    text = sample_list_csv()
    uksl.store_list(db, uksl.parse_csv(text), SAMPLE_LIST_SOURCE, text)
    demo_ch = DemoCompaniesHouseClient()
    c = AppClient(db, demo_ch)
    app.dependency_overrides[get_ch_client] = lambda: demo_ch
    assert c.login().status_code == 303
    yield c
    app.dependency_overrides.clear()


def run(demo, number):
    url = demo.post("/checks", data={"company_number": number}, follow_redirects=False).headers[
        "location"
    ]
    return url, demo.get(url).text


def test_sample_clients_are_obviously_invented():
    assert len(SAMPLE_CLIENTS) == 3
    for c in SAMPLE_CLIENTS:
        assert c["name"].startswith("EXAMPLE ") and c["number"].startswith("DEMO")
    assert "(SAMPLE DATA)" in sample_list_csv().splitlines()[0]


def test_every_demo_name_is_obviously_synthetic():
    """No sample person, company or list entry may look like a real one."""
    from app.demo import _LIST_ROWS, _records

    marker = re.compile(r"sample|test|demo|example", re.I)
    names = []
    for body in _records().values():
        names += [i.get("name") for i in body.get("items", []) if i.get("name")]
        names += [body["company_name"]] if "company_name" in body else []
    names += [" ".join(p for p in (n1, n2, n6) if p) for _, _, n6, n1, n2, *_ in _LIST_ROWS]
    assert len(names) >= 12
    for name in names:
        assert marker.search(name), f"not obviously synthetic: {name!r}"


def test_demo_uses_its_own_database(monkeypatch):
    from app.config import get_settings

    monkeypatch.setenv("DATABASE_URL", "postgresql+psycopg://real/db")
    monkeypatch.setenv("ONBOARDCHECK_DEMO", "1")
    assert get_settings().database_url != "postgresql+psycopg://real/db"
    assert "demo" in get_settings().database_url


@pytest.mark.parametrize("real", [None, "postgresql+psycopg://real/db"])
def test_demo_refuses_the_real_database(monkeypatch, real):
    from app.config import DEFAULT_DATABASE_URL, ConfigError, get_settings
    from scripts import seed_demo

    if real:
        monkeypatch.setenv("DATABASE_URL", real)
    else:
        monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setenv("DEMO_DATABASE_URL", real or DEFAULT_DATABASE_URL)
    monkeypatch.setenv("ONBOARDCHECK_DEMO", "1")
    with pytest.raises(ConfigError, match="points at the real database"):
        get_settings()
    with pytest.raises(SystemExit, match="points at the real database"):
        seed_demo.main([])


def test_lookup_search_finds_the_three_samples(demo):
    page = text_of(demo.get("/search", params={"q": "example"}).text)
    for c in SAMPLE_CLIENTS:
        assert c["name"] in page


def test_clean_client(demo):
    _, page = run(demo, "DEMO0001")
    t = text_of(page)
    assert "No names scored at or above the threshold" in t
    assert "await a reviewer decision" not in t
    assert re.search(r"\b0 points", t)


def test_candidate_hit_marked_false_with_reason(demo, db):
    url, page = run(demo, "DEMO0002")
    hits = re.findall(r'action="/hits/(\d+)/decision"', page)
    assert len(hits) == 1
    t = text_of(page)
    assert "risk flag(s) or Check(s) await" not in t  # the hit is the only decision
    assert "EXAMPLEWORTH, Bram Oskar" in t and "Bram Oskar Examplewerth" in t
    assert "party 1988" in t and "14/02/1957" in t  # evidence the reviewer compares
    reason = (
        "Year of birth 1988 v 1957 and nationality British v Exampleland differ. "
        "Not the listed person."
    )
    demo.post(f"/hits/{hits[0]}/decision", data={"decision": "false_match", "note": reason})
    pack = text_of(demo.get(url + "/evidence").text)
    assert "False match (reviewer)" in pack and reason in pack
    assert "Test Reviewer" in pack
    assert FOOTER in pack
    entry = db.scalars(select(AuditEntry).where(AuditEntry.hit_id == int(hits[0]))).one()
    assert entry.action == "decision:false_match" and entry.note == reason


def test_risk_flags_need_and_get_a_decision(demo):
    url, page = run(demo, "DEMO0003")
    t = text_of(page)
    assert "2 risk flag(s) or Check(s) await a reviewer decision" in t
    assert re.search(r"\b25 points", t)
    reason = "Owned via an overseas company and the office moved recently. Escalating."
    demo.post(
        f"{url}/flags/overseas_or_corporate_psc/decision",
        data={"decision": "escalate", "note": reason},
    )
    pack = text_of(demo.get(url + "/evidence").text)
    assert "Escalate to MLRO by Test Reviewer" in pack and reason in pack
    assert "1 risk flag(s) or Check(s) have no reviewer decision yet" in pack
    assert FOOTER in pack


def test_every_screen_says_sample_data_and_keeps_the_wording(demo):
    urls = ["/", "/search?q=example", "/activity", "/demo"]
    for number in ("DEMO0001", "DEMO0002", "DEMO0003"):
        url, _ = run(demo, number)
        urls += [url, url + "/evidence"]
    for u in urls:
        html = demo.get(u).text
        t = text_of(html)
        assert "SAMPLE DATA" in t, u
        assert "—" not in html, f"em dash on {u}"
        assert not BANNED.search(t), (u, BANNED.search(t))
        assert "UKSL list date" not in t and "UK Sanctions List snapshot" not in t, u
    # The sign-in page is a screen too.
    demo.raw.cookies.clear()
    login_page = demo.raw.get("/login").text
    assert "SAMPLE DATA" in login_page and "—" not in login_page


def test_pack_points_only_at_invented_sources(demo):
    url, _ = run(demo, "DEMO0002")
    pack = demo.get(url + "/evidence").text
    links = re.findall(r'href="(https?://[^"]+)"', pack)
    assert links and all(".invalid/" in link for link in links), links
    assert "company-information.service.gov.uk" not in pack
    assert "Invented sample list" in text_of(pack)
    assert "SAMPLE DATA: invented companies and people" in pack  # printed page header


def test_demo_cannot_download_the_real_list(demo):
    r = demo.post("/sanctions/refresh")
    assert r.status_code == 400 and "sample list only" in r.text


def test_non_sample_numbers_are_not_found(demo):
    r = demo.post("/checks", data={"company_number": "00445790"})
    assert r.status_code == 502 and "No company found" in r.text


def test_walkthrough_page_follows_the_steps(demo):
    t = text_of(demo.get("/demo").text)
    for step in (
        "Lookup.",
        "Sanctions screen.",
        "Evidence screen.",
        "Decision with a written reason.",
        "Re-screen.",
        "Printable evidence pack.",
    ):
        assert step in t
    assert FOOTER in t


def test_walkthrough_page_hidden_outside_demo_mode(client):
    assert client.get("/demo").status_code == 404


def test_seed_script(tmp_path, monkeypatch, capsys):
    import app.db as appdb
    from scripts import seed_demo

    monkeypatch.setenv("ONBOARDCHECK_DEMO", "0")  # so teardown restores "0"; main() sets "1"
    monkeypatch.setenv("DEMO_DATABASE_URL", f"sqlite+pysqlite:///{tmp_path}/demo.db")
    monkeypatch.setattr(appdb, "_engine", None)
    monkeypatch.setattr(appdb, "_SessionLocal", None)
    try:
        assert seed_demo.main(["--prerun"]) == 0
        out = capsys.readouterr().out
        assert "EXAMPLE HARBOUR TRADING LTD (SAMPLE DATA)" in out
        assert (tmp_path / "demo.db").exists()
    finally:
        appdb.get_engine().dispose()


@pytest.mark.parametrize("script,argv", [("load_uksl", ["--file", "x.csv"]), ("run_five", [])])
def test_real_data_scripts_refuse_demo_mode(monkeypatch, capsys, script, argv):
    import importlib

    monkeypatch.setenv("ONBOARDCHECK_DEMO", "1")
    monkeypatch.setenv("COMPANIES_HOUSE_API_KEY", "not-a-real-key")
    mod = importlib.import_module(f"scripts.{script}")
    assert mod.main(argv) == 2
    assert "Demo mode is on" in capsys.readouterr().err


def test_demo_mode_never_uses_the_real_companies_house(monkeypatch):
    from app.main import get_ch_client

    monkeypatch.setenv("ONBOARDCHECK_DEMO", "1")
    monkeypatch.setenv("COMPANIES_HOUSE_API_KEY", "not-a-real-key")
    gen = get_ch_client()
    client = next(gen)
    assert isinstance(client, DemoCompaniesHouseClient)
    gen.close()


def test_walkthrough_rescreen_step_carries_the_decision(demo):
    url, page = run(demo, "DEMO0002")
    hit_id = re.findall(r'action="/hits/(\d+)/decision"', page)[0]
    reason = "Year of birth 1988 v 1957 and nationality British v Exampleland differ."
    demo.post(f"/hits/{hit_id}/decision", data={"decision": "false_match", "note": reason})
    demo.post(url + "/screen")
    t = text_of(demo.get(url).text)
    assert "Carried over" in t and "False match (reviewer)" in t and reason in t
    assert "await a reviewer decision" not in t
    assert "1 decision(s) carried over from the previous screening" in t
    assert "SAMPLE DATA" in t and "\u2014" not in t
