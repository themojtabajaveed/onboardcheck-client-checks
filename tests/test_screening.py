import pytest

from app.lookup import run_lookup
from app.models import AuditEntry
from app.sanctions import screen


def test_screen_every_party_and_hits_start_pending(db, ch_client, fake_list):
    check = run_lookup(db, ch_client, "09999901", actor="tester")
    scr = screen.run_screening(db, check, fake_list, 88, "tester")
    assert scr.parties_screened == len(check.parties) == 8
    found = {(h.party.name, h.entry.unique_id) for h in scr.hits}
    assert found == {
        ("ORVANE HOLDINGS LTD", "FKE0007"),
        ("DOVRENKO, Kazimir", "FKE0001"),
        ("ARDENT VELLMORE TRADING L.L.C.", "FKE0003"),
        ("Mr Jozef Wrzatek Malin", "FKE0002"),
    }
    assert len(scr.hits) == 5  # Ardent Vellmore hits twice: as corporate officer and as PSC
    assert all(h.status == "pending" for h in scr.hits)
    kd = next(h for h in scr.hits if h.entry.unique_id == "FKE0001")
    assert kd.dob_signal == "match" and kd.nationality_signal == "match"
    assert kd.entry.regime_name and kd.score >= 88
    assert kd.matched_name in ("Kazimir Dovrenkov", "Kasimir Dovrenko")


def test_decision_requires_reviewer_and_note_and_is_audited(db, ch_client, fake_list):
    check = run_lookup(db, ch_client, "09999901", actor="tester")
    hit = screen.run_screening(db, check, fake_list, 88, "tester").hits[0]
    with pytest.raises(ValueError):
        screen.record_decision(db, hit, "false_match", "", "note")
    with pytest.raises(ValueError):
        screen.record_decision(db, hit, "false_match", "R", "  ")
    with pytest.raises(ValueError):
        screen.record_decision(db, hit, "cleared", "R", "n")
    screen.record_decision(db, hit, "false_match", "R. Reviewer", "DOB 1985 v 1968")
    entry = db.query(AuditEntry).filter_by(hit_id=hit.id).one()
    assert (entry.actor, entry.action, entry.note) == (
        "R. Reviewer",
        "decision:false_match",
        "DOB 1985 v 1968",
    )
    assert entry.at is not None and hit.decided_at is not None
