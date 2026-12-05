"""Demo mode: three invented sample clients and an invented sanctions list.

Nothing here is real. Company names start with EXAMPLE, numbers start with DEMO, people
and places are made up (Exampleland, Sampleland), and every source URL uses the reserved
.invalid domain so it can never point at a real record. Dates are relative to today, so
"recent" stays recent whenever the demo is run.

Turn it on with ONBOARDCHECK_DEMO=1. The app then reads Companies House data from here
instead of the network, and keeps its data in a separate demo database.
"""

import csv
import io
import json
from datetime import date, timedelta

import httpx

from app.ch_client import CompaniesHouseClient, RateLimiter

SAMPLE_API_BASE = "https://sample-data.invalid/companies-house-api"
SAMPLE_WEB_BASE = "https://sample-data.invalid/companies-house"
SAMPLE_LIST_SOURCE = "sample data: invented list in the UK Sanctions List CSV layout"

SAMPLE_CLIENTS = [
    {
        "number": "DEMO0001",
        "name": "EXAMPLE MEADOW PRINTERS LTD",
        "story": "Clean. Long-established, UK director and PSC, filings up to date.",
        "expect": "No sanctions candidates and no risk flags. Score 0.",
    },
    {
        "number": "DEMO0002",
        "name": "EXAMPLE HARBOUR TRADING LTD",
        "story": "A director's name is close to a name on the sample list.",
        "expect": "One sanctions candidate. Compare year of birth and nationality on the "
        "hit card, then mark it a false match with your reason.",
    },
    {
        "number": "DEMO0003",
        "name": "EXAMPLE CANAL HOLDINGS LTD",
        "story": "Owned by an overseas company; registered office moved recently.",
        "expect": "Two risk flags (overseas or corporate PSC, registered office changed). "
        "Record a decision with your reason, for example escalate to the MLRO.",
    },
]


def _ago(days: int) -> str:
    return (date.today() - timedelta(days=days)).isoformat()


def _ahead(days: int) -> str:
    return (date.today() + timedelta(days=days)).isoformat()


def _profile(number, name, created_days_ago, address):
    return {
        "company_name": name, "company_number": number, "company_status": "active",
        "type": "ltd", "jurisdiction": "england-wales", "date_of_creation": _ago(created_days_ago),
        "sic_codes": ["99999"], "registered_office_address": address,
        "accounts": {"overdue": False, "next_due": _ahead(150),
                     "last_accounts": {"made_up_to": _ago(215), "type": "micro-entity"}},
        "confirmation_statement": {"overdue": False, "next_due": _ahead(90)},
    }  # fmt: skip


def _officer(
    name,
    officer_id,
    role="director",
    appointed_days_ago=2000,
    nationality="British",
    dob=(1, 1970),
    residence="England",
):
    return {
        "name": name, "officer_role": role, "appointed_on": _ago(appointed_days_ago),
        "nationality": nationality, "country_of_residence": residence,
        "date_of_birth": {"month": dob[0], "year": dob[1]},
        "links": {"officer": {"appointments": f"/officers/{officer_id}/appointments"}},
    }  # fmt: skip


def _list(kind, items):
    return {"kind": kind, "total_results": len(items), "active_count": len(items),
            "items_per_page": 100, "start_index": 0, "items": items}  # fmt: skip


def _appointments(number, name):
    return {"kind": "personal-appointment", "total_results": 1, "items": [
        {"appointed_to": {"company_number": number, "company_name": name},
         "officer_role": "director", "appointed_on": _ago(2000)}]}  # fmt: skip


def _records() -> dict[str, dict]:
    """API path -> JSON body, built fresh so dates are relative to today."""
    r: dict[str, dict] = {}

    # 1. Clean -----------------------------------------------------------------------
    n, name = "DEMO0001", "EXAMPLE MEADOW PRINTERS LTD"
    r[f"/company/{n}"] = _profile(
        n,
        name,
        6200,
        {
            "address_line_1": "1 Sample Street",
            "locality": "Exampleton",
            "postal_code": "ZZ1 1AA",
            "country": "England",
        },
    )
    r[f"/company/{n}/officers"] = _list(
        "officer-list",
        [_officer("TESTWELL, Sample Ann", "DEMOOFF01", appointed_days_ago=6200, dob=(4, 1966))],
    )
    r[f"/company/{n}/persons-with-significant-control"] = _list(
        "persons-with-significant-control#list",
        [
            {
                "kind": "individual-person-with-significant-control",
                "name": "Mrs Sample Ann Testwell",
                "nationality": "British",
                "country_of_residence": "England",
                "notified_on": _ago(3600),
                "date_of_birth": {"month": 4, "year": 1966},
                "natures_of_control": ["ownership-of-shares-75-to-100-percent"],
            }
        ],
    )
    r[f"/company/{n}/filing-history"] = {"total_count": 0, "items": []}
    r["/officers/DEMOOFF01/appointments"] = _appointments(n, name)

    # 2. Sanctions-style candidate ----------------------------------------------------
    n, name = "DEMO0002", "EXAMPLE HARBOUR TRADING LTD"
    r[f"/company/{n}"] = _profile(
        n,
        name,
        3300,
        {
            "address_line_1": "7 Quay Example Road",
            "locality": "Sampleport",
            "postal_code": "ZZ2 2BB",
            "country": "England",
        },
    )
    r[f"/company/{n}/officers"] = _list(
        "officer-list",
        [
            _officer(
                "EXAMPLEWORTH, Bram Oskar", "DEMOOFF02", appointed_days_ago=3300, dob=(9, 1988)
            ),
            _officer(
                "DEMOSON, Priya Lane",
                "DEMOOFF03",
                role="secretary",
                appointed_days_ago=3300,
                dob=(2, 1979),
            ),
        ],
    )
    r[f"/company/{n}/persons-with-significant-control"] = _list(
        "persons-with-significant-control#list",
        [
            {
                "kind": "individual-person-with-significant-control",
                "name": "Ms Priya Lane Demoson",
                "nationality": "British",
                "country_of_residence": "England",
                "notified_on": _ago(3300),
                "date_of_birth": {"month": 2, "year": 1979},
                "natures_of_control": ["ownership-of-shares-75-to-100-percent"],
            }
        ],
    )
    r[f"/company/{n}/filing-history"] = {"total_count": 0, "items": []}
    r["/officers/DEMOOFF02/appointments"] = _appointments(n, name)
    r["/officers/DEMOOFF03/appointments"] = _appointments(n, name)

    # 3. Risk flags for a reviewer decision -------------------------------------------
    n, name = "DEMO0003", "EXAMPLE CANAL HOLDINGS LTD"
    r[f"/company/{n}"] = _profile(
        n,
        name,
        3000,
        {
            "address_line_1": "Unit 3, 20 Lock Example Lane",
            "locality": "Exampleton",
            "postal_code": "ZZ3 3CC",
            "country": "England",
        },
    )
    r[f"/company/{n}/officers"] = _list(
        "officer-list",
        [_officer("SAMPLEFORD, Theo Marcus", "DEMOOFF04", appointed_days_ago=3000, dob=(6, 1975))],
    )
    r[f"/company/{n}/persons-with-significant-control"] = _list(
        "persons-with-significant-control#list",
        [
            {
                "kind": "corporate-entity-person-with-significant-control",
                "name": "EXAMPLE PARENT GROUP S.A.",
                "notified_on": _ago(900),
                "natures_of_control": ["ownership-of-shares-75-to-100-percent"],
                "identification": {
                    "legal_authority": "Sampleland Companies Act (invented)",
                    "legal_form": "Societe anonyme",
                    "country_registered": "Sampleland",
                    "registration_number": "SL-000123",
                },
                "address": {
                    "address_line_1": "1 Example Plaza",
                    "locality": "Sample City",
                    "country": "Sampleland",
                },
            }
        ],
    )
    r[f"/company/{n}/filing-history"] = {
        "total_count": 1,
        "items": [
            {
                "category": "address",
                "type": "AD01",
                "date": _ago(60),
                "description": "change-registered-office-address-company-with-date-"
                "old-address-new-address",
            }
        ],
    }
    r["/officers/DEMOOFF04/appointments"] = _appointments(n, name)
    return r


def _search(q: str) -> dict:
    q = q.strip().casefold()
    items = [
        {
            "kind": "searchresults#company",
            "title": c["name"],
            "company_number": c["number"],
            "company_status": "active",
            "company_type": "ltd",
            "address_snippet": "Sample address (invented)",
        }
        for c in SAMPLE_CLIENTS
        if q and (q in c["name"].casefold() or q in c["number"].casefold())
    ]
    return {"kind": "search#companies", "total_results": len(items), "items": items}


def _handler(request: httpx.Request) -> httpx.Response:
    path = request.url.path.removeprefix("/companies-house-api")
    if path == "/search/companies":
        return httpx.Response(200, json=_search(request.url.params.get("q", "")))
    body = _records().get(path)
    if body is None:
        return httpx.Response(404, json={"errors": [{"error": "not-found"}]})
    return httpx.Response(200, json=json.loads(json.dumps(body)))


class DemoCompaniesHouseClient(CompaniesHouseClient):
    """Same client, same code path, but the 'network' is the invented records above."""

    def __init__(self):
        super().__init__(
            "demo-mode-no-key",
            transport=httpx.MockTransport(_handler),
            limiter=RateLimiter(sleep=lambda s: None),
            sleep=lambda s: None,
            base_url=SAMPLE_API_BASE,
        )


# Invented sanctions list, in the UKSL CSV layout -------------------------------------------

_LIST_COLUMNS = [
    "Last Updated",
    "Unique ID",
    "OFSI Group ID",
    "UN Reference Number",
    "Name 6",
    "Name 1",
    "Name 2",
    "Name 3",
    "Name 4",
    "Name 5",
    "Name type",
    "Alias strength",
    "Title",
    "Name non-latin script",
    "Non-latin script type",
    "Non-latin script language",
    "Regime Name",
    "Designation Type",
    "Designation source",
    "Date Designated",
    "D.O.B",
    "Nationality(/ies)",
]
_LIST_ROWS = [
    # Unique ID, type, Name 6, Name 1, Name 2, name type, D.O.B, nationality, regime
    (
        "DMO0001",
        "Individual",
        "Examplewerth",
        "Bram",
        "Oskar",
        "Primary name",
        "14/02/1957",
        "Exampleland",
        "Sample Regime A (invented for the demo)",
    ),
    (
        "DMO0001",
        "Individual",
        "Examplewerth",
        "Bram",
        "",
        "Alias",
        "14/02/1957",
        "Exampleland",
        "Sample Regime A (invented for the demo)",
    ),
    (
        "DMO0002",
        "Entity",
        "Northwind Sample Shipping Co",
        "",
        "",
        "Primary name",
        "",
        "",
        "Sample Regime B (invented for the demo)",
    ),
    (
        "DMO0003",
        "Individual",
        "Samplova",
        "Testa",
        "Marigold",
        "Primary name",
        "dd/mm/1969",
        "Sampleland",
        "Sample Regime B (invented for the demo)",
    ),
    (
        "DMO0004",
        "Ship",
        "Sample Gull",
        "",
        "",
        "Primary name",
        "",
        "",
        "Sample Regime A (invented for the demo)",
    ),
]


def sample_list_csv() -> str:
    out = io.StringIO()
    out.write(f"Report Date: {date.today().strftime('%d/%m/%Y')} (SAMPLE DATA)\n")
    w = csv.DictWriter(out, fieldnames=_LIST_COLUMNS, lineterminator="\n", extrasaction="ignore")
    w.writeheader()
    for uid, dtype, n6, n1, n2, ntype, dob, nat, regime in _LIST_ROWS:
        w.writerow(
            {c: "" for c in _LIST_COLUMNS}
            | {
                "Unique ID": uid,
                "Designation Type": dtype,
                "Name 6": n6,
                "Name 1": n1,
                "Name 2": n2,
                "Name type": ntype,
                "D.O.B": dob,
                "Nationality(/ies)": nat,
                "Regime Name": regime,
                "Designation source": "Sample",
                "Date Designated": "01/01/2024",
            }
        )
    return out.getvalue()
