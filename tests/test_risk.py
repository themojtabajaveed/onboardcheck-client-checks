from datetime import UTC, datetime

import pytest

from app import risk
from app.lookup import run_lookup
from app.sanctions import screen

AS_AT = datetime(2026, 10, 21, 12, 0, tzinfo=UTC)


def make_check(db, ch_client, number, snapshot=None):
    check = run_lookup(db, ch_client, number, actor="tester")
    for s in check.sources:
        s.fetched_at = AS_AT  # pin "as at" so date rules are deterministic
    db.commit()
    scr = screen.run_screening(db, check, snapshot, 88, "tester") if snapshot else None
    return check, scr


def by_code(flags):
    return {f.rule.code: f for f in flags}


def test_rule_list_is_documented_and_complete():
    codes = [r.code for r in risk.RULES]
    assert codes == [
        "sanctions_candidate",
        "company_status",
        "strike_off",
        "recently_incorporated",
        "no_psc",
        "overseas_or_corporate_psc",
        "officer_resignations",
        "registered_office_changed",
        "overdue_filings",
    ]
    assert all(r.description and r.weight > 0 for r in risk.RULES)


def test_risky_company_fires_expected_rules(db, ch_client, fake_list):
    check, scr = make_check(db, ch_client, "09999901", fake_list)
    flags = by_code(risk.evaluate(check, scr))
    fired = {c for c, f in flags.items() if f.fired}
    assert fired == {
        "sanctions_candidate",
        "recently_incorporated",
        "no_psc",
        "overseas_or_corporate_psc",
        "officer_resignations",
        "registered_office_changed",
        "overdue_filings",
    }
    assert risk.total(list(flags.values())) == 50 + 10 + 20 + 15 + 15 + 10 + 20
    assert "psc-details-not-confirmed" in flags["no_psc"].reason
    assert "DOVRENKO, Kazimir with 3 resignation(s)" in flags["officer_resignations"].reason
    assert "14 Jul 2026" in flags["registered_office_changed"].reason
    assert "accounts" in flags["overdue_filings"].reason


def test_every_flag_carries_source_and_fetch_time(db, ch_client, fake_list):
    check, scr = make_check(db, ch_client, "09999901", fake_list)
    for f in risk.evaluate(check, scr):
        assert f.source_url, f.rule.code
        assert f.fetched_at is not None, f.rule.code
    ch = by_code(risk.evaluate(check, scr))
    assert ch["overdue_filings"].source_url.endswith("/company/09999901")
    assert ch["registered_office_changed"].source_url.endswith("filing-history?category=address")
    assert ch["sanctions_candidate"].source_url == "https://example.invalid/uksl_fake.csv"


def test_tidy_company_raises_nothing(db, ch_client, fake_list):
    check, scr = make_check(db, ch_client, "09999902", fake_list)
    flags = risk.evaluate(check, scr)
    assert [f.rule.code for f in flags if f.fired] == []
    assert risk.total(flags) == 0


def test_without_sanctions_list_rule_is_not_assessed(db, ch_client):
    check, _ = make_check(db, ch_client, "09999902")
    f = by_code(risk.evaluate(check, None))["sanctions_candidate"]
    assert not f.fired and not f.assessed


@pytest.mark.parametrize(
    "patch,code",
    [
        ({"company_status": "dissolved"}, "company_status"),
        ({"company_status": "liquidation"}, "company_status"),
        ({"accounts": {"last_accounts": {"type": "dormant"}}}, "company_status"),
        ({"confirmation_statement": {"overdue": True}}, "overdue_filings"),
        ({"date_of_creation": "2026-01-01"}, "recently_incorporated"),
    ],
)
def test_profile_driven_rules(db, ch_client, patch, code):
    check, _ = make_check(db, ch_client, "09999902")
    profile = check.sources[0]
    profile.raw_json = {**profile.raw_json, **patch}
    assert by_code(risk.evaluate(check, None))[code].fired


def _set(check, kind, **changes):
    rec = next(s for s in check.sources if s.kind == kind)
    rec.raw_json = {**rec.raw_json, **changes}


def test_limited_company_with_no_psc_is_a_20_point_flag(db, ch_client):
    check, _ = make_check(db, ch_client, "09999902")  # type "ltd"
    _set(check, "pscs", items=[])
    f = by_code(risk.evaluate(check, None))["no_psc"]
    assert f.fired and not f.check and f.points == 20


def test_plc_with_no_psc_and_no_statement_is_a_check_worth_0(db, ch_client):
    check, _ = make_check(db, ch_client, "09999902")  # no PSC statements (404)
    _set(check, "profile", type="plc")
    _set(check, "pscs", items=[])
    flags = risk.evaluate(check, None)
    f = by_code(flags)["no_psc"]
    assert f.check and not f.fired and f.points == 0
    assert "regulated market" in f.reason
    assert "not confirmed from Companies House" in f.reason
    assert "reviewer should confirm" in f.reason
    assert f.source_url.endswith("/company/09999902/persons-with-significant-control")
    assert f.fetched_at is not None
    assert risk.checks(flags) == [f]
    assert risk.total(flags) == 0


def test_plc_with_a_psc_is_unchanged(db, ch_client):
    check, _ = make_check(db, ch_client, "09999902")
    _set(check, "profile", type="plc")
    f = by_code(risk.evaluate(check, None))["no_psc"]
    assert not f.fired and not f.check and f.points == 0
    assert f.reason == "1 current PSC(s) registered."


def test_plc_with_no_psc_but_a_none_identified_statement_stays_a_flag(db, ch_client):
    check, _ = make_check(db, ch_client, "09999901")  # has psc-details-not-confirmed
    _set(check, "profile", type="plc")
    _set(check, "pscs", items=[])
    f = by_code(risk.evaluate(check, None))["no_psc"]
    assert f.fired and not f.check and f.points == 20


def test_overseas_individual_psc(db, ch_client):
    check, _ = make_check(db, ch_client, "09999902")
    psc = next(s for s in check.sources if s.kind == "pscs")
    item = {**psc.raw_json["items"][0], "country_of_residence": "Freedonia"}
    psc.raw_json = {**psc.raw_json, "items": [item]}
    assert by_code(risk.evaluate(check, None))["overseas_or_corporate_psc"].fired


def test_false_match_decisions_turn_sanctions_flag_off_confirmed_keeps_it(db, ch_client, fake_list):
    check, scr = make_check(db, ch_client, "09999901", fake_list)
    assert scr.hits and all(h.status == "pending" for h in scr.hits)
    for h in scr.hits:
        screen.record_decision(db, h, "false_match", "A Reviewer", "Different DOB and nationality")
    assert not by_code(risk.evaluate(check, scr))["sanctions_candidate"].fired
    screen.record_decision(db, scr.hits[0], "confirmed_match", "A Reviewer", "Same person")
    assert by_code(risk.evaluate(check, scr))["sanctions_candidate"].fired


def test_proposal_to_strike_off_is_a_flag_with_source(db, ch_client):
    check, _ = make_check(db, ch_client, "09999902")
    _set(check, "profile", company_status_detail="active-proposal-to-strike-off")
    f = by_code(risk.evaluate(check, None))["strike_off"]
    assert f.fired and f.points == 20 and not f.check
    assert "active-proposal-to-strike-off" in f.reason
    assert f.source_url.endswith("/company/09999902") and f.fetched_at == AS_AT


@pytest.mark.parametrize(
    "detail,fragment",
    [
        (None, "no company status detail"),
        ("transferred-from-uk", "not a proposal to strike off"),
    ],
)
def test_no_strike_off_flag_otherwise(db, ch_client, detail, fragment):
    check, _ = make_check(db, ch_client, "09999902")
    if detail:
        _set(check, "profile", company_status_detail=detail)
    f = by_code(risk.evaluate(check, None))["strike_off"]
    assert not f.fired and fragment in f.reason


def test_strike_off_in_the_pack_and_open_to_a_decision(client, db):
    from app.models import Check

    url = client.post(
        "/checks", data={"company_number": "09999902"}, follow_redirects=False
    ).headers["location"]
    check = db.get(Check, int(url.rsplit("/", 1)[1]))
    _set(check, "profile", company_status_detail="active-proposal-to-strike-off")
    db.commit()
    assert 'flags/strike_off/decision"' in client.get(url).text
    client.post(
        url + "/flags/strike_off/decision",
        data={"decision": "escalate", "note": "Strike-off pending; ask the client."},
    )
    pack = " ".join(client.get(url + "/evidence").text.split())
    assert "Proposal to strike off" in pack and "Strike-off pending; ask the client." in pack
