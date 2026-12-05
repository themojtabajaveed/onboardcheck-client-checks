"""Re-screening keeps reviewer decisions that still apply, and only those."""

import re

from sqlalchemy import select

from app import risk
from app.lookup import run_lookup
from app.models import AuditEntry
from app.sanctions import screen, uksl
from tests.conftest import FAKE_UKSL

REASON = "Different person: year of birth and nationality differ."


def new_snapshot(db, edit=None):
    text = FAKE_UKSL.read_text(encoding="utf-8")
    if edit:
        text = edit(text)
    return uksl.store_list(db, uksl.parse_csv(text), "https://example.invalid/v2.csv", text)


def decide_all(db, scr, decision="false_match"):
    for h in scr.hits:
        screen.record_decision(db, h, decision, "R. Reviewer", REASON)


def by_entry(scr):
    return {h.entry.unique_id + ":" + h.party.name: h for h in scr.hits}


def test_unchanged_decisions_carry_over(db, ch_client, fake_list):
    check = run_lookup(db, ch_client, "09999901", actor="t")
    first = screen.run_screening(db, check, fake_list, 88, "t")
    decide_all(db, first)
    second = screen.run_screening(db, check, new_snapshot(db), 88, "t")  # same content
    assert len(second.hits) == len(first.hits) == 5
    for h in second.hits:
        assert h.status == "false_match" and h.reviewer == "R. Reviewer"
        assert h.decision_note == REASON and h.carried_from_hit_id is not None
        assert h.carry_note.startswith(f"Carried over from screening #{first.id}")
    actions = [a.action for a in db.scalars(select(AuditEntry))]
    assert actions.count("decision_carried_over") == 5
    summary = [a.note for a in db.scalars(select(AuditEntry)) if a.action == "screen"][-1]
    assert "5 earlier decision(s) carried over, 0 awaiting review" in summary
    # The flag still reads the carried decisions: all false, so no sanctions flag.
    flag = next(f for f in risk.evaluate(check, second) if f.rule.code == "sanctions_candidate")
    assert not flag.fired


def test_new_candidate_starts_pending(db, ch_client, fake_list):
    check = run_lookup(db, ch_client, "09999901", actor="t")
    decide_all(db, screen.run_screening(db, check, fake_list, 88, "t"))

    def add_entry(text):
        row = text.splitlines()[-1].split(",")
        row[1], row[4], row[5], row[6] = "FKE0099", "Harlow", "David", ""
        return text + ",".join(row) + "\n"

    second = screen.run_screening(db, check, new_snapshot(db, add_entry), 88, "t")
    hits = by_entry(second)
    new = hits["FKE0099:HARLOW, David"]
    assert new.status == "pending" and new.carried_from_hit_id is None and not new.carry_note
    assert sum(1 for h in second.hits if h.carried_from_hit_id) == 5


def test_changed_list_entry_is_not_carried(db, ch_client, fake_list):
    check = run_lookup(db, ch_client, "09999901", actor="t")
    decide_all(db, screen.run_screening(db, check, fake_list, 88, "t"))
    second = screen.run_screening(
        db, check, new_snapshot(db, lambda t: t.replace("12/03/1968", "12/03/1969")), 88, "t"
    )
    h = by_entry(second)["FKE0001:DOVRENKO, Kazimir"]
    assert h.status == "pending" and h.carried_from_hit_id is None
    assert "the list entry FKE0001 changed" in h.carry_note
    assert (
        db.scalars(select(AuditEntry).where(AuditEntry.action == "decision_not_carried_over"))
        .one()
        .hit_id
        == h.id
    )
    others = [x for x in second.hits if x.id != h.id]
    assert others and all(x.status == "false_match" for x in others)


def test_different_matched_name_is_not_carried(db, ch_client, fake_list):
    check = run_lookup(db, ch_client, "09999901", actor="t")
    decide_all(db, screen.run_screening(db, check, fake_list, 88, "t"))

    def exact_alias(text):  # an alias identical to the officer's name now matches best
        rows = text.splitlines()
        alias = [r for r in rows[1:] if r.split(",")[1] == "FKE0001" and ",Alias," in r][0]
        cols = alias.split(",")
        cols[4], cols[5] = "Dovrenko", "Kazimir"
        return text + ",".join(cols) + "\n"

    h = by_entry(screen.run_screening(db, check, new_snapshot(db, exact_alias), 88, "t"))[
        "FKE0001:DOVRENKO, Kazimir"
    ]
    assert h.matched_name == "Kazimir Dovrenko" and h.status == "pending"
    assert "this match is on 'Kazimir Dovrenko'" in h.carry_note


def test_undecided_hits_stay_pending(db, ch_client, fake_list):
    check = run_lookup(db, ch_client, "09999901", actor="t")
    screen.run_screening(db, check, fake_list, 88, "t")
    second = screen.run_screening(db, check, new_snapshot(db), 88, "t")
    assert all(h.status == "pending" and not h.carry_note for h in second.hits)


def test_rescreen_on_screen_and_in_pack(client, db, fake_list):
    url = client.post(
        "/checks", data={"company_number": "09999901"}, follow_redirects=False
    ).headers["location"]
    for hit_id in re.findall(r'action="/hits/(\d+)/decision"', client.get(url).text):
        client.post(f"/hits/{hit_id}/decision", data={"decision": "false_match", "note": REASON})
    client.post(url + "/screen")
    page = client.get(url).text
    assert page.count(">Carried over<") == 5
    assert "5 decision(s) carried over from the previous screening" in page
    assert "candidate hit(s) await a reviewer decision" not in page
    pack = client.get(url + "/evidence").text
    assert pack.count(">Carried over<") == 5 and REASON in pack
    # A carried decision can still be changed, and the change is recorded.
    hit_id = re.findall(r'action="/hits/(\d+)/decision"', page)[0]
    client.post(
        f"/hits/{hit_id}/decision", data={"decision": "confirmed_match", "note": "Looked again."}
    )
    assert "Confirmed match (reviewer)" in client.get(url).text


def test_a_decision_never_moves_to_a_different_person_with_the_same_name(db, ch_client, fake_list):
    """Two officers called DOVRENKO, Kazimir: deciding one must not decide the other."""
    from app.models import Party

    check = run_lookup(db, ch_client, "09999901", actor="t")
    first_kd = next(p for p in check.parties if p.name == "DOVRENKO, Kazimir")
    twin = Party(
        check=check,
        source=first_kd.source,
        role="officer",
        is_individual=True,
        name="DOVRENKO, Kazimir",
        detail="secretary",
        is_current=True,
        dob_year=1990,
        nationality="British",
        extra={},
    )
    db.add(twin)
    db.commit()
    first = screen.run_screening(db, check, fake_list, 88, "t")
    kd_hits = [h for h in first.hits if h.party.name == "DOVRENKO, Kazimir"]
    assert len(kd_hits) == 2
    screen.record_decision(
        db,
        next(h for h in kd_hits if h.party_id == first_kd.id),
        "false_match",
        "R. Reviewer",
        REASON,
    )
    second = screen.run_screening(db, check, new_snapshot(db), 88, "t")
    by_party = {h.party_id: h for h in second.hits if h.party.name == "DOVRENKO, Kazimir"}
    assert by_party[first_kd.id].status == "false_match"
    assert by_party[twin.id].status == "pending" and not by_party[twin.id].carry_note


def test_a_change_of_name_type_or_alias_strength_is_a_changed_entry(db, ch_client, fake_list):
    check = run_lookup(db, ch_client, "09999901", actor="t")
    decide_all(db, screen.run_screening(db, check, fake_list, 88, "t"))
    weaker = new_snapshot(
        db, lambda t: t.replace("Alias,Good quality a.k.a", "Alias,Low quality a.k.a")
    )
    h = by_entry(screen.run_screening(db, check, weaker, 88, "t"))["FKE0001:DOVRENKO, Kazimir"]
    assert h.status == "pending" and "changed" in h.carry_note
