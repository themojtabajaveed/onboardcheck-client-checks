from datetime import date

import pytest

from app.sanctions.uksl import UKSLFormatError, parse_csv, parse_list_date
from tests.conftest import FAKE_UKSL


def parsed():
    return parse_csv(FAKE_UKSL.read_text(encoding="utf-8"))


def test_list_date_from_metadata_line():
    p = parsed()
    assert p.list_date == date(2026, 10, 15)
    assert p.list_date_raw == "Report Date: 15/10/2026"


@pytest.mark.parametrize(
    "line,expected",
    [
        ("Report Date: 15/10/2026", date(2026, 10, 15)),
        ("Last Updated,2026-10-15", date(2026, 10, 15)),
        ("Report date 3 September 2026", date(2026, 9, 3)),
        ("Report Date: 03-Sep-2026", date(2026, 9, 3)),
        ("no date here", None),
    ],
)
def test_parse_list_date_formats(line, expected):
    assert parse_list_date(line) == expected


def test_rows_grouped_by_unique_id_and_names_deduplicated():
    entries = {e.unique_id: e for e in parsed().entries}
    assert len(entries) == 8
    kd = entries["FKE0001"]
    assert kd.designation_type == "Individual"
    # two address rows for the primary name collapse to one name
    assert list(kd.names) == ["Kasimir Dovrenko", "Kazimir Dovrenkov", "Kaz"]
    assert kd.names["Kazimir Dovrenkov"] == ("Alias", "Good quality a.k.a", False)
    assert kd.dob_years == [1968]
    assert kd.nationalities == ["Ruritania"]
    assert kd.regime_name == "Fictional Regime A (Test Fixture Only)"


def test_partial_and_multiple_dobs():
    entries = {e.unique_id: e for e in parsed().entries}
    assert entries["FKE0002"].dob_years == [1975]  # "dd/mm/1975"
    assert entries["FKE0008"].dob_years == [1970, 1971]


def test_non_latin_name_kept_and_marked():
    q = {e.unique_id: e for e in parsed().entries}["FKE0005"]
    assert q.names["Томаш Квиллейн"] == ("Non-latin script", None, True)


def test_missing_columns_fail_loudly():
    with pytest.raises(UKSLFormatError, match="Name 6"):
        parse_csv("Report Date: 01/01/2026\nUnique ID,Designation Type,Name 1\nX,Individual,A\n")


def test_store_and_reload(db, fake_list):
    assert fake_list.entry_count == 8
    assert fake_list.name_count == 12  # incl. one non-Latin name
    assert fake_list.list_date == date(2026, 10, 15)
    assert len(fake_list.sha256) == 64


def test_load_file_records_local_file_not_official_url(db):
    from app.sanctions.uksl import load_file

    snap = load_file(db, str(FAKE_UKSL))
    assert snap.source_url == "local file: uksl_fake.csv"
    assert "gov.uk" not in snap.source_url


def _gov_uk_transport(page_html: str | None):
    import httpx

    csv_text = FAKE_UKSL.read_text(encoding="utf-8")

    def handler(request):
        if request.url.host == "www.gov.uk":
            if page_html is None:
                return httpx.Response(503)
            return httpx.Response(200, text=page_html)
        if request.url.path.endswith("UK-Sanctions-List.csv"):
            return httpx.Response(200, content=csv_text.encode("utf-8"))
        return httpx.Response(404)

    return httpx.Client(transport=httpx.MockTransport(handler))


def test_download_records_link_found_on_gov_uk_page(db):
    from app.sanctions.uksl import refresh

    page = (
        '<section id="documents"><a href="https://sanctionslist.fcdo.gov.uk/docs/'
        'UK-Sanctions-List.csv">CSV</a></section>'
    )
    snap = refresh(db, _gov_uk_transport(page))
    assert snap.source_url == "https://sanctionslist.fcdo.gov.uk/docs/UK-Sanctions-List.csv"
    assert snap.entry_count == 8


def test_download_falls_back_to_official_url_if_page_unavailable(db):
    from app.config import UKSL_CSV_URL
    from app.sanctions.uksl import refresh

    snap = refresh(db, _gov_uk_transport(None))
    assert snap.source_url == UKSL_CSV_URL
