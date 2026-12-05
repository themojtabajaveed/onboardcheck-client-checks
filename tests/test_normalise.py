import pytest

from app.sanctions.normalise import fold, is_latin, normalise


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("SMITH, John Andrew", "john andrew smith"),
        ("Mr John A. Smith OBE", "john a smith"),
        ("Dr. Anna-Maria O'Neill", "anna maria oneill"),
        ("Józef Wrzątek-Malin", "jozef wrzatek malin"),
        ("Sir  Kasimir   DOVRENKO", "kasimir dovrenko"),
        ("Straße Ærø Łódź", "strasse aero lodz"),
        ("O'BRIEN, Seán", "sean obrien"),
    ],
)
def test_individuals(raw, expected):
    assert normalise(raw, is_individual=True) == expected


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("BP P.L.C.", "bp"),
        ("Marks & Spencer Group plc", "marks and spencer group"),
        ("ORVANE HOLDINGS LTD", "orvane holdings"),
        ("Orvane Holdings Limited", "orvane holdings"),
        ("Ardent Vellmore Trading L.L.C.", "ardent vellmore trading"),
        ("THE ROYAL BANK OF SCOTLAND PLC", "royal bank of scotland"),
        ("Limited", "limited"),  # never strip a name down to nothing
    ],
)
def test_organisations(raw, expected):
    assert normalise(raw, is_individual=False) == expected


def test_titles_only_stripped_from_the_front():
    # "Lord" as a surname at the end stays.
    assert normalise("Jack Lord", is_individual=True) == "jack lord"


def test_fold_and_latin_detection():
    assert fold("ÉMILE") == "emile"
    assert is_latin("Józef Wrzątek")
    assert not is_latin("Томаш Квиллейн")
