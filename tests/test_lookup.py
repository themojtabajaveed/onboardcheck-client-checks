import pytest

from app.ch_client import CompaniesHouseError
from app.lookup import run_lookup
from app.models import Check


def test_lookup_stores_every_response_with_provenance(db, ch_client):
    check = run_lookup(db, ch_client, "9999901", actor="tester")
    assert check.company_number == "09999901"
    kinds = [s.kind for s in check.sources]
    assert kinds[:5] == ["profile", "officers", "pscs", "psc_statements", "filing_history_address"]
    assert kinds.count("officer_appointments") == 4  # current officers only
    for s in check.sources:
        assert s.api_url.startswith("https://api.company-information.service.gov.uk/")
        assert s.fetched_at is not None
        assert s.raw_json is not None
    profile = check.sources[0]
    assert profile.public_url == (
        "https://find-and-update.company-information.service.gov.uk/company/09999901"
    )


def test_parties_built_from_raw(db, ch_client):
    check = run_lookup(db, ch_client, "09999901", actor="tester")
    by_name = {p.name: p for p in check.parties}
    assert by_name["ORVANE HOLDINGS LTD"].role == "company"
    kd = by_name["DOVRENKO, Kazimir"]
    assert (kd.role, kd.is_individual, kd.dob_year, kd.nationality) == (
        "officer",
        True,
        1968,
        "Ruritanian",
    )
    assert by_name["ARDENT VELLMORE TRADING L.L.C."].is_individual is False
    assert by_name["SMITH, John"].is_current is False
    psc = by_name["Mr Jozef Wrzatek Malin"]
    assert psc.role == "psc" and psc.is_individual
    assert len(check.parties) == 1 + 5 + 2


def test_missing_psc_statements_is_stored_as_404(db, ch_client):
    check = run_lookup(db, ch_client, "09999902", actor="tester")
    stmt = next(s for s in check.sources if s.kind == "psc_statements")
    assert stmt.http_status == 404 and stmt.raw_json is None


def test_a_malformed_number_is_refused_and_nothing_is_stored(db, ch_client):
    # "09999901?x=1" used to fetch the profile for every request, so the officers and
    # PSCs were never screened and the pack still read as complete.
    for raw in ("09999901?x=1", "09999901#", "../09999901", "0999990123"):
        with pytest.raises(CompaniesHouseError, match="not a company number"):
            run_lookup(db, ch_client, raw, actor="tester")
    assert db.query(Check).count() == 0
