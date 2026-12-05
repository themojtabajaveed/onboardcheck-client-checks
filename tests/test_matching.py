"""Fuzzy matching against the invented fixture list, at the default threshold 88."""

import pytest

from app.sanctions.matching import prefilter_cutoff, score
from app.sanctions.normalise import normalise
from app.sanctions.screen import candidates, dob_signal, nationality_signal

THRESHOLD = 88


def ids(db, snap, name, individual):
    from app.models import SanctionsEntry

    return {
        db.get(SanctionsEntry, e).unique_id
        for _, e, _ in candidates(db, snap.id, name, individual, THRESHOLD)
    }


@pytest.mark.parametrize(
    "name,individual,expected",
    [
        # true matches, including reordering, titles, accents and aliases
        ("DOVRENKO, Kasimir", True, "FKE0001"),
        ("Mr Kasimir Dovrenko", True, "FKE0001"),
        ("Kazimir DOVRENKOV", True, "FKE0001"),  # alias
        ("Józef Wrzątek-Malin", True, "FKE0002"),
        ("Mr Jozef Wrzatek Malin", True, "FKE0002"),  # accents dropped, hyphen to space
        ("ORVANE HOLDINGS LTD", False, "FKE0007"),
        ("ARDENT VELLMORE TRADING L.L.C.", False, "FKE0003"),
        ("HARLOW, Daniel", True, "FKE0004"),  # middle name missing
        # near-misses: one-letter spelling / transliteration variants
        ("DOVRENKO, Kazimir", True, "FKE0001"),
        ("Kasimir Dowrenko", True, "FKE0001"),
        ("Haddan Osim Al Zabiri", True, "FKE0008"),
    ],
)
def test_true_and_near_matches(db, fake_list, name, individual, expected):
    assert expected in ids(db, fake_list, name, individual)


@pytest.mark.parametrize(
    "name,individual",
    [
        # common-name false positives must stay below the threshold
        ("HARLOW, David", True),  # shares only a surname with Daniel James Harlow
        ("SMITH, John", True),
        ("Daniel Harper", True),
        ("Kaz Brown", True),  # low-quality one-word alias "Kaz" must not catch every Kaz
        ("ORVANE BAKERY LTD", False),
        ("SILVER BIRCH LIMITED", False),
    ],
)
def test_common_name_false_positives_not_raised(db, fake_list, name, individual):
    assert ids(db, fake_list, name, individual) == set()


def test_people_not_screened_against_entities(db, fake_list):
    assert ids(db, fake_list, "Orvane Holdings", True) == set()
    assert ids(db, fake_list, "Kasimir Dovrenko", False) == set()


def test_non_latin_names_not_matched(db, fake_list):
    # Transliteration is a known limit: the Cyrillic name is stored but not matched.
    assert ids(db, fake_list, "Томаш Квиллейн", True) == set()
    assert "FKE0005" in ids(db, fake_list, "Tomasz Quillane", True)


def test_single_token_subset_does_not_score_100():
    s = score(normalise("Ali", True), normalise("Ali Hassan Mohammed", True))
    assert s.token_set < 50 and s.combined < THRESHOLD


def test_prefilter_is_safe():
    # combined <= (raw token-set + 100) / 2, so this cutoff never drops a real candidate
    assert prefilter_cutoff(88) == 76
    pairs = [
        ("kasimir dovrenko", "kazimir dovrenkov"),
        ("ali", "ali hassan"),
        ("john smith", "john andrew smith"),
        ("bp", "bp trading"),
    ]
    from rapidfuzz import fuzz

    for a, b in pairs:
        assert score(a, b).combined <= (fuzz.token_set_ratio(a, b) + 100) / 2 + 0.05


def test_threshold_is_configurable(db, fake_list):
    from app.models import SanctionsEntry

    # "david harlow" v "daniel james harlow" scores 72.1: hidden at 88, shown at 70
    lower = {
        db.get(SanctionsEntry, e).unique_id
        for _, e, _ in candidates(db, fake_list.id, "HARLOW, David", True, 70)
    }
    assert "FKE0004" in lower


def test_supporting_signals():
    assert dob_signal(1968, [1968]) == "match"
    assert dob_signal(1970, [1968]) == "mismatch"
    assert dob_signal(None, [1968]) == "unknown"
    assert nationality_signal("Ruritanian", ["Ruritania"]) == "match"
    assert nationality_signal("British", ["United Kingdom"]) == "match"
    assert nationality_signal("British", ["Ruritania"]) == "mismatch"
    assert nationality_signal(None, ["Ruritania"]) == "unknown"


@pytest.mark.parametrize(
    "party,listed,expected",
    [
        # same country
        ("Russian", "Russia", "match"),
        ("Iranian", "Iran", "match"),
        ("Syrian", "Syria", "match"),
        ("Chinese", "China", "match"),
        ("German", "Germany", "match"),
        ("Iraqi", "Iraq", "match"),
        ("Guinean", "Guinea", "match"),
        ("Nigerian", "Nigeria", "match"),
        ("Afghan", "Afghanistan", "match"),
        ("British", "United Kingdom", "match"),
        ("American", "United States of America", "match"),
        ("Congolese", "Congo (Democratic Republic)", "match"),
        # different countries that share a 5-letter prefix must not be called a match
        ("Austrian", "Australia", "mismatch"),
        ("Nigerian", "Niger", "mismatch"),
        ("Guinean", "Guinea-Bissau", "mismatch"),
        ("Iranian", "Iraq", "mismatch"),
        ("Indian", "Indonesia", "mismatch"),
        ("Malian", "Malawi", "mismatch"),
    ],
)
def test_nationality_signal_pairs(party, listed, expected):
    assert nationality_signal(party, [listed]) == expected
