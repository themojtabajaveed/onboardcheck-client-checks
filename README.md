# OnboardCheck

[![CI](https://github.com/themojtabajaveed/onboardcheck-client-checks/actions/workflows/ci.yml/badge.svg)](https://github.com/themojtabajaveed/onboardcheck-client-checks/actions/workflows/ci.yml)

A client-onboarding check for UK accountants: company lookup, sanctions screen and a
printable evidence pack.

Enter a company name or number. OnboardCheck pulls the public Companies House record,
screens the company, its officers and its persons with significant control (PSCs)
against the UK Sanctions List, applies a short list of documented risk rules, and
produces a printable evidence pack with a source and fetch time beside every flag.

It does not make decisions. Every sanctions candidate and every risk flag waits for a
signed-in reviewer to record a decision with a written reason. It is not legal advice,
and it does not check passports or other identity documents. It uses public data only.

Status: a working prototype for UK accountants. It runs locally, and its demo mode runs
on invented data only. It is not a compliance product. It has no two-factor sign-in and
no roles, so it is for your own computer or a private network only. There is no guidance
for the public internet, on purpose. [docs/https.md](docs/https.md) covers serving it
over HTTPS on a host you control.

Built with AI coding assistance (Claude Code). Every change was tested, and I merged each one.

Screenshots (demo mode, invented data only): [sign-in page](docs/screenshots/login.png)
and [a demo evidence pack](docs/screenshots/demo-evidence-pack.png). A short write-up is
in [docs/case-study.md](docs/case-study.md), and the questions a sceptical reviewer would
ask are answered in [docs/FAQ.md](docs/FAQ.md).

A captured run on five real public companies, with the live lookups, the screen, the rule table and the printed
evidence pack shown line by line: <https://themojtabajaveed.github.io/onboardcheck-client-checks/>.

## Architecture

One FastAPI process, server-rendered pages (Jinja2, no JavaScript), one Postgres database.
Only two outside services are contacted.

```mermaid
flowchart LR
    R["Reviewer's browser"] -->|"sign-in, CSRF token on every form"| W["FastAPI app<br/>app/main.py, app/auth.py"]
    W --> L["Lookup<br/>app/lookup.py"]
    L --> C["Companies House client<br/>rate limiter, 429 back-off<br/>app/ch_client.py"]
    C --> CH(["Companies House<br/>public data API"])
    W --> U["Sanctions list loader<br/>app/sanctions/uksl.py"]
    U --> GOV(["UK Sanctions List<br/>CSV on GOV.UK"])
    W --> S["Screening: normalise,<br/>fuzzy score, threshold<br/>app/sanctions/"]
    W --> K["9 risk rules<br/>app/risk.py"]
    W --> E["Review screen and<br/>printable evidence pack<br/>app/evidence.py, app/templates/"]
    L --- DB[("Postgres: raw JSON of every fetch,<br/>list snapshots, hits, decisions,<br/>audit log, users, sessions")]
    U --- DB
    S --- DB
    K --- DB
    E --- DB
    D["Demo mode: invented records<br/>and list, separate database<br/>app/demo/"] -.->|"replaces"| C
```

The flow for one check: look up the company and store every response as fetched;
screen every named party against the cached list snapshot; run the risk rules over the
stored evidence only; then wait for a signed-in reviewer to decide each candidate and
each fired flag. The pack is rendered from what was stored, so it can be re-printed
later with the same result.

---

## Setup

Requires Python 3.11+ and Docker (for local Postgres).

```bash
python -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt -c constraints.txt   # exact, tested versions

docker compose up -d db              # Postgres 16 on 127.0.0.1:5432 only

cp .env.example .env                 # then fill it in (never commit it)
python -c "import secrets; print(secrets.token_urlsafe(48))"   # paste as ONBOARDCHECK_SECRET_KEY
set -a; . ./.env; set +a             # export the variables into this shell

alembic upgrade head                 # create tables
python scripts/manage_users.py create alice --name "Alice Example"   # prompts for a password
python scripts/load_uksl.py          # download the UK Sanctions List into the cache
uvicorn app.main:app                 # http://127.0.0.1:8000, then sign in
```

`load_uksl.py --file path/to/UK-Sanctions-List.csv` loads a copy you downloaded yourself.
That snapshot records its source as `local file: <name>`, not the GOV.UK URL, so the pack
shows where the data actually came from; a download records the URL it was fetched from.
The home page also has a "Download latest list" button.

### Environment variables

| Variable | Required | Default | Purpose |
|---|---|---|---|
| `ONBOARDCHECK_SECRET_KEY` | yes | none | Signs sessions and CSRF tokens. At least 32 characters. The app refuses to start without it. |
| `COMPANIES_HOUSE_API_KEY` | for lookups | none | Companies House REST API key. Read from the environment only; never logged or printed. |
| `DATABASE_URL` | no | `postgresql+psycopg://onboardcheck:onboardcheck@localhost:5432/onboardcheck` | SQLAlchemy URL. |
| `MATCH_THRESHOLD` | no | `88` | Combined name score (0 to 100) at or above which a sanctions candidate is shown. |
| `ONBOARDCHECK_DEMO` | no | off | `1` turns on demo mode with sample data (see below). |
| `DEMO_DATABASE_URL` | no | `sqlite+pysqlite:///out/demo.db` | Where demo mode keeps its sample data. Never the real database. |
| `ONBOARDCHECK_ENV` | no | `production` | `test` is for the test suite only: it allows a built-in test key. Never set it otherwise. |

Get a Companies House key at https://developer.company-information.service.gov.uk/
(create an application, then a REST API key).

## How to run safely

Plain rules for running OnboardCheck. They matter because the database holds client
names, reviewer notes and decisions.

1. **Keep it on your own computer or a private network.** Start it with
   `uvicorn app.main:app`, which listens on 127.0.0.1 only. Do not put it on the public
   internet. There is no guidance for that here, by design.
2. **Set a strong secret key** and keep it out of the repository and out of chat. If it
   leaks, generate a new one: every session ends and everyone signs in again.
3. **Create each person's account from the command line.** There is no sign-up page.
   ```bash
   python scripts/manage_users.py create alice --name "Alice Example"
   python scripts/manage_users.py set-password alice    # also signs alice out everywhere
   python scripts/manage_users.py unlock alice          # after 5 wrong passwords
   python scripts/manage_users.py disable alice         # someone leaves the firm
   python scripts/manage_users.py list
   ```
   Passwords are typed at a hidden prompt, must be at least 12 characters, and are
   stored only as an argon2 hash.
4. **One account per person.** Decisions are recorded under the signed-in user's name,
   so shared accounts make the audit log meaningless.
5. **Off this computer, use HTTPS.** When the address is not localhost, or the request
   came over HTTPS, the session cookie is marked Secure, so a browser only sends it over
   HTTPS. Opened from another
   machine over plain HTTP, sign-in will not stick. That is deliberate. To reach it
   from other computers on your network, put a reverse proxy in front of it on the same
   host: see [docs/https.md](docs/https.md).
6. **Keep the database local.** `docker-compose.yml` publishes Postgres on 127.0.0.1
   only. Back it up like any other client file.

What the sign-in does:

- Every page and form needs a signed-in session; only the sign-in page is public. The
  automatic API pages (`/docs`, `/openapi.json`) are switched off.
- Sessions last 8 hours and end on sign-out. Signing in issues a fresh session and ends
  any session the browser already held. The cookie is HttpOnly and SameSite=Lax.
  The database stores only a keyed hash of each session token.
- Every form that changes something carries a CSRF token.
- 5 wrong passwords lock an account for 15 minutes. Separately, 20 failed attempts from
  one address within 15 minutes are refused. The message is the same for every failure,
  so it does not say whether a username exists. (Response times differ by a few
  milliseconds between an unknown username and a wrong password; with the limits above,
  that is a slow way to learn usernames, not passwords.) These counters for an address
  are held in memory and reset when the app restarts; account locks are stored in the
  database. See "What resets when the app restarts" below.
- Sign-in, failed sign-in and sign-out are written to the audit log, viewable on the
  Activity page with every other decision. **A failed sign-in never stores what was
  typed in the username box**, so a password typed there by mistake cannot appear. It
  records only whether the username exists, an 8-character reference made from the
  typed text with the secret key, the reason and the address. The reference does not
  contain the text. Someone who holds the secret key can test a guess against it (that
  is how the command below works), so keep the key as private as the database. To see
  whether failed sign-ins were aimed at a real account, run
  `python scripts/manage_users.py ref alice` and compare the reference. Failed sign-ins
  stored before milestone 3 had the typed text removed when the database was upgraded;
  copies or backups of the database taken before that upgrade still hold it.
- Pages are sent with headers that forbid framing and scripts and ask browsers not to
  cache them.

### What resets when the app restarts

Two rate limits are held in memory, not in the database. Stopping or restarting the app
clears them:

- **Failed sign-ins per address** (20 in 15 minutes). After a restart, an address that
  was refused can try again at once.
- **The Companies House request window** (600 requests in 5 minutes, shared by every
  lookup in the running app). After a restart it starts empty, so a restart in the
  middle of heavy use can send more than 600 requests in 5 minutes. Companies House
  then answers with HTTP 429; the client waits (as `Retry-After` says, else longer each
  time) and retries up to five times, and if it is still refused the check stops with
  an error instead of carrying on with missing data.

These survive a restart, because they are in the database: account locks and the count
of wrong passwords towards one, sessions (as long as the secret key is unchanged), and
the audit log (every failed sign-in included).

Why the two limits are not stored: the lock that protects each account's password is
already in the database, and a restart does not reset it, so restarting gives no one
more guesses at one account. The per-address limit is a second line on top of that.
Storing it would mean a new table, a migration and clearing out old rows, for a gain
that only appears after a restart. The Companies House window guards a limit that
Companies House enforces itself.

Run one app process. With `uvicorn --workers 2` or more, each process keeps its own
counters, so the per-address limit and the Companies House window are split between
them.

## Using it

1. Sign in.
2. Search by name and pick the right company (check the number and address: similar
   names are common), or enter a company number.
3. OnboardCheck fetches the profile, officers, PSCs, PSC statements, address filing
   history and every current officer's other appointments, page by page until the list
   ends (a full last page is followed by one more request, in case Companies House
   under-reports its total). Each response is stored as raw JSON
   with its API URL, public page URL, HTTP status and fetch time. The review screen and
   the pack say how many officers and PSCs Companies House reported and how many were
   fetched; if any are missing, a red banner says so, because those names were not
   screened.
4. Every named officer and PSC that was fetched is screened against the latest cached
   UK Sanctions List snapshot; records with no name are counted on screen and in the
   pack because they cannot be screened. On the
   review screen, long lists of officers and PSCs show 500 at a time ("Showing 1 to 500
   of 1,234") with next and previous links; the printable pack lists every one. The
   Activity page and the list of checks page the same way.
5. On the review screen, decide every candidate hit (confirmed match or false match) and
   every fired risk flag or Check (proceed, or escalate to the MLRO), each with a written
   reason. Decisions are saved under your name in the audit log with a timestamp. You can
   change a decision; both entries stay in the log. A decision on a flag never changes
   the score.
   **Re-screening** (for example after downloading a newer list) keeps your decisions
   where they still apply. A confirmed or false decision carries over when the same
   person or company matches the same list entry (same Unique ID) on the same list name,
   and the entry is unchanged: type, regime, dates of birth, nationalities, names (with their name type and alias strength) and
   last-updated date. The hit then shows "Carried over" with the original reviewer, date
   and reason. Anything new, or any match whose list entry or matched name changed,
   starts as "Awaiting reviewer decision", and a changed one shows "Needs a new
   decision" with the reason. Every carried and not-carried decision is written to the
   audit log.
6. Open the printable evidence pack and use the browser's Print command to print it or
   save it as PDF (A4 print styles included).

## Demo mode: a case study on sample data

For showing OnboardCheck to someone, for example on a screen share, without any real
client or real person on screen.

```bash
python scripts/seed_demo.py --reset              # demo database + invented sample list
ONBOARDCHECK_DEMO=1 python scripts/manage_users.py create demo --name "Demo Reviewer"
ONBOARDCHECK_DEMO=1 ONBOARDCHECK_SECRET_KEY=<your key> uvicorn app.main:app
```

Then sign in at http://127.0.0.1:8000 and open **Demo walk-through** in the header.

In demo mode:

- Every screen, including the sign-in page, shows a **SAMPLE DATA** banner, and every
  printed page carries "SAMPLE DATA: invented companies and people" at the top.
- Companies House data comes from three invented records, not the network. The
  sanctions list is an invented list in the UK Sanctions List CSV layout, not the real
  list, and the real list cannot be downloaded while demo mode is on.
- Data lives in a separate demo database (`out/demo.db` by default), never in
  `DATABASE_URL`.
- Every source link points at the reserved `sample-data.invalid` domain, so nothing can
  be mistaken for a real record.

| Number | Sample client | What it shows |
|---|---|---|
| DEMO0001 | EXAMPLE MEADOW PRINTERS LTD | Clean: no candidates, no flags, score 0. |
| DEMO0002 | EXAMPLE HARBOUR TRADING LTD | A director's name is close to a name on the sample list. |
| DEMO0003 | EXAMPLE CANAL HOLDINGS LTD | Owned by an overseas company; registered office moved recently. Two flags. |

### Walk-through: the reviewer, step by step

1. **Lookup.** Search for `example` and choose EXAMPLE HARBOUR TRADING LTD (or enter
   `DEMO0002`). OnboardCheck fetches the sample profile, officers, PSCs and filings and
   stores each record with its source and fetch time.
2. **Sanctions screen.** The company, both officers and the PSC are screened against
   the sample list. One name scores above the threshold: EXAMPLEWORTH, Bram Oskar
   against the listed "Bram Oskar Examplewerth" (score 97.0). It waits as "Awaiting
   reviewer decision". Nothing is marked false automatically.
3. **Evidence screen.** The candidate card shows the score and its parts, the list
   entry, the (invented) regime, and side by side: year of birth 1988 against 14/02/1957,
   nationality British against Exampleland. Both supporting signals read "mismatch".
4. **Decision with a written reason.** Choose "False match" and write what you
   compared, for example: "Year of birth 1988 v 1957 and nationality British v
   Exampleland differ. Not the listed person." Record it. The audit log now shows the
   decision under your name. For DEMO0003, record a decision on each of the two flags,
   for example "Escalate to MLRO", with your reason.
5. **Re-screen.** Press "Re-screen against latest cached list" on DEMO0002. The same
   candidate comes back, already marked "False match" and labelled "Carried over", with
   your name, date and reason: nothing to decide twice. The audit log shows the carry.
6. **Printable evidence pack.** Open the pack and print it or save it as PDF. It holds
   the company summary, risk flags with sources and fetch times, the candidate with the
   decision and reason, officers, PSCs, the audit log and the sources fetched. Every page
   ends with: "Client onboarding checks. Reviewer decision required. Not legal advice."

Screenshots (sample data only): [sign-in page](docs/screenshots/login.png) and
[a demo evidence pack](docs/screenshots/demo-evidence-pack.png). Regenerate them with
`python scripts/take_screenshots.py` (needs `pip install playwright` and a Chromium).

The demo shows how a reviewer works. It says nothing about how well matching performs on
real data.

## How matching works

1. **Normalise** both names: put Companies House "SURNAME, Forenames" into
   forename-first order; fold case and accents (`Józef Wrzątek` to `jozef wrzatek`,
   `ß` to `ss`, `ø` to `o`); drop punctuation (`P.L.C.` to `plc`, `O'Brien` to `obrien`,
   hyphens become spaces); drop leading titles (Mr, Dr, Sir...) and trailing honours
   (OBE, KC...) for people, and trailing legal-form words (Ltd, Limited, PLC, LLC, OOO,
   JSC...) for organisations. Code: `app/sanctions/normalise.py`.
2. **Score** each pair with two measures from `rapidfuzz`, both 0 to 100:
   - token-set ratio (ignores word order and tolerates a missing middle name);
   - Jaro-Winkler (catches one-letter spelling and transliteration variants), taken as
     the better of natural order and sorted-token order.

   **Score = mean of the two.** One guard: if the shorter name is a single word, the
   token-sort ratio is used instead, so "Ali" does not score 100 against
   "Ali Hassan Mohammed". Code: `app/sanctions/matching.py`.
3. **Compare like with like.** People (individual officers and PSCs) are screened
   against list entries with Designation Type "Individual"; the company and corporate
   officers and PSCs against every other entry ("Entity" and "Ship"). Every Latin-script
   name on the list is used: primary names, variations and aliases, including
   low-quality aliases (shown as such).
4. **Show** every list name scoring at or above `MATCH_THRESHOLD`, best name per
   designation. Each hit shows the score and both components, the matched list name and
   its name type and alias strength, the list's Unique ID, regime, and list date.
5. **Supporting signals only.** Year of birth and nationality are shown beside each
   individual hit as match, mismatch or unknown. They never create, hide or rescore a
   hit. They are there to help the reviewer.

### Limits: read these

- **False positives will happen.** Common names produce candidates. That is the
  intended trade-off: the reviewer decides.
- **False negatives are possible.** A designated person may be missed if their name on
  Companies House is spelt or transliterated very differently from every name on the
  list, if only a nickname or partial name is used, or if the threshold is set high.
- **Transliteration.** Names in non-Latin scripts (Cyrillic, Arabic, etc.) are stored
  but not matched; only the Latin-script names on the list are compared. The list
  often, but not always, carries Latin-script variants.
- **Nationality matching is simple**: a country must be a whole prefix of the demonym
  ("Russia" in "Russian"), plus an alias table for irregular ones ("British" for
  "United Kingdom"). Unusual spellings may read "mismatch"; the raw values are always
  shown beside the signal.
- **Super-secure PSCs** have no name on the public register and cannot be screened. The
  pack says so when one is present.
- Only the names Companies House returns are screened. Every page of officers and PSCs
  is fetched; if Companies House reports more than it returns, the review screen and
  pack show the shortfall in red. A safety ceiling of 200 pages (20,000 officers or
  PSCs) stops a runaway loop; reaching it is reported the same way. Shareholders who
  are not PSCs are not screened.
- Results depend on the cached list snapshot. The pack states the list date and
  download time; refresh before running checks.
- **Nothing is marked a false match automatically.** A score is a prompt, not a finding.

The threshold (default 88) was chosen against the invented test fixtures so that a
missing middle name or a one-letter variant is caught while "David Harlow" against
"Daniel James Harlow" (72.1) is not. Tune it on real data before relying on it.

## Risk flags

A plain rule list in `app/risk.py`. Score = sum of the weights of the rules that fired;
the pack shows the full breakdown, the reason, the source URL and the fetch time for
every rule. Dates are judged as at the profile fetch time, so a pack re-rendered later
gives the same result. The score is a prompt for review, not a verdict.

A rule can also come out as a **Check**: something the reviewer must confirm that public
data cannot settle. A Check scores 0 points, has its own style in the table, and is
repeated in a "Checks for the reviewer" box under the risk table with its reason, source
link and fetch time. Only the no-PSC rule uses it today.

Each fired flag and each Check asks for a reviewer decision (proceed, or escalate to the
MLRO) with a written reason. Sanctions candidates are decided hit by hit instead.

| Rule | Weight | Fires when |
|---|---|---|
| Sanctions candidate hit | 50 | Any hit not marked "false match" (pending or confirmed). |
| Proposal to strike off | 20 | The profile's `company_status_detail` is `active-proposal-to-strike-off`. See the note below. |
| Company dissolved, in insolvency or dormant | 25 | Status is dissolved, liquidation, administration, receivership, voluntary arrangement, insolvency proceedings, converted/closed, removed or closed; or the last accounts were dormant accounts. |
| Incorporated under 12 months ago | 10 | Date of creation less than 365 days before the fetch. |
| No PSC listed, or PSC statement says none identified | 20, or 0 as a Check | **Flag (20):** no current PSC, or a current PSC statement says none identified, not yet completed, not confirmed, no response, restrictions notice or failed to confirm. **Check (0):** the company type is `plc`, there is no current PSC **and** no PSC statement. Companies traded on a UK or EEA regulated market are exempt from the PSC regime, but Companies House has no "listed" field, so listing status is not confirmed: the reviewer must confirm it, and if the company is not listed, treat it as the 20-point flag. A plc with a "none identified" statement, or any non-plc with no PSC, stays a 20-point flag. |
| Overseas or corporate PSC | 15 | A current PSC is a corporate entity or legal person, or an individual resident outside the UK. |
| Officer with many recent resignations | 15 | A current officer resigned from 3 or more appointments (any company) in the last 365 days. Every current officer's appointment history is read, page by page (up to 2,000 appointments each; a shorter history than reported is shown as incomplete); the reason says how many histories were checked. |
| Registered office changed recently | 10 | An AD01 filing in the last 365 days. |
| Overdue accounts or confirmation statement | 20 | Companies House marks either as overdue. |

**About the strike-off flag.** It reads one field the company profile already returns,
`company_status_detail`. In Companies House's published list of values
(`constants.yml` in the `companieshouse/api-enumerations` repository) the only
strike-off value is `active-proposal-to-strike-off`; there is no separate
"proposal-to-strike-off" value, so none is assumed. Limits:

- The field is only present when Companies House sets a status detail. If it is absent,
  the flag does not fire and the reason says the field was not given.
- Gazette notices (for example the first Gazette notice for compulsory strike-off) are in
  the filing history, which OnboardCheck does not read for this rule. A proposal that is
  not yet reflected in the status detail is therefore not shown.
- The registrar's annotations about striking off under section 1002A are not read.

## Data sources

Only these two are contacted. No analytics, no other third parties. Demo mode contacts
neither.

- **Companies House public data API:**
  https://developer-specs.company-information.service.gov.uk/companies-house-public-data-api/reference
  Base URL `https://api.company-information.service.gov.uk`. Basic auth with the key as
  username and an empty password. Endpoints used: `/search/companies`,
  `/company/{n}`, `/company/{n}/officers`, `/company/{n}/persons-with-significant-control`
  (individual, corporate-entity and legal-person PSCs arrive in this one list, told apart
  by `kind`), `/company/{n}/persons-with-significant-control-statements`,
  `/company/{n}/filing-history?category=address`, `/officers/{id}/appointments`.
  Rate limit 600 requests per 5 minutes: the web app keeps one sliding-window limiter at
  that rate for every lookup it runs, backs off on HTTP 429 (honouring `Retry-After`,
  else exponential) and retries network errors. The limiter is held in memory (see "What
  resets when the app restarts").
- **UK Sanctions List (FCDO):** https://www.gov.uk/government/publications/the-uk-sanctions-list
  The single UK list since the OFSI Consolidated List closed on 28 January 2026. The CSV
  link is read from that page's documents section, falling back to
  `https://sanctionslist.fcdo.gov.uk/docs/UK-Sanctions-List.csv`. Format guide:
  https://www.gov.uk/guidance/format-guide-for-the-uk-sanctions-list .
  The file's first line is metadata (the list date), then a header row, then one row per
  name and address of each designation. Columns used, by header name: `Unique ID`,
  `Designation Type`, `Name 1` to `Name 6`, `Name type`, `Alias strength`,
  `Name non-latin script`, `Regime Name`, `D.O.B`, `Nationality(/ies)`,
  `Date Designated`, `Last Updated`. If a required column is missing the load fails
  loudly rather than guessing. These column names were confirmed against the real file
  (list date 16 Oct 2026, 6,408 designations). Each snapshot stores the source (URL, or
  `local file: <name>`), list date (and the raw metadata line), download time and
  SHA-256.

## Scripts

- `scripts/manage_users.py`: create, set-password, unlock, disable, enable and list
  accounts. The only way to add a user.
- `scripts/seed_demo.py`: set up demo mode (demo database plus the invented sample
  list); `--prerun` also runs the three sample checks.
- `scripts/take_screenshots.py`: regenerate `docs/screenshots` from demo mode.
- `scripts/run_five.py`: lookup, screen and pack for the first five numbers in
  `companies.txt` (default: BP, Tesco, Unilever, Shell, HSBC Holdings). Writes
  `out/<number>_<name>.html` and `out/<number>_sources.json`. Needs the key and network,
  so it is not run in CI. It runs without signing in because it is a local command, not
  a web page.
- `scripts/load_uksl.py`: download or load the sanctions list.
- `scripts/demo_pack.py`: renders `out/demo_pack.html` from the invented test fixtures.
  No key, no network.

## Tests

```bash
ruff check . && ruff format --check .
pytest -q                                   # SQLite in memory
docker compose exec db createdb -U onboardcheck onboardcheck_test   # once; tests drop its tables
TEST_DATABASE_URL=postgresql+psycopg://onboardcheck:onboardcheck@localhost:5432/onboardcheck_test pytest -q
pytest -q --cov=app                         # line coverage of the app package
```

Coverage: 96% of the lines in `app/` on Postgres 16 (as CI runs it), 97% on SQLite,
measured with `pytest-cov`. The `scripts/` folder is not counted; two of its scripts need
the network or a browser.

No key or network needed. Companies House responses are replayed from
`tests/fixtures/ch/`, and `tests/fixtures/uksl_fake.csv` is a small sanctions list in
the UKSL column layout. **Every company, person, country and regime in the fixtures is
invented.** The fixtures were written by hand to the published response shapes, not
recorded from live traffic (see "Assumptions"). The tests run in test mode
(`ONBOARDCHECK_ENV=test`), which supplies a fixed test-only secret key.

## What I would do next

Each item answers a limit stated in this README.

- **Measure matching on real data.** The threshold (88) was set on invented fixtures.
  Next: a labelled set of real names to measure false positives and misses before
  changing it.
- **Two-factor sign-in and roles** (reviewer and admin), before any use beyond one
  computer or a private network.
- **Store the two in-memory limits** (failed sign-ins per address, the Companies House
  window) in the database, so they survive restarts and work with more than one
  process.
- **Match non-Latin names** by transliterating them, instead of comparing only the
  Latin-script names on the list.
- **Read Gazette notices** from the filing history, so a proposal to strike off is shown
  before it reaches the company's status detail.
- **Replace the hand-built Companies House fixtures** with responses recorded from a
  live run, and carry decisions over between checks of the same company (today they
  carry over only within one check).

## Honest scope

Included: sign-in for one person or a small firm, lookup, raw evidence storage, UKSL
cache, fuzzy screening, reviewer decisions on candidates and flags with an audit log,
documented risk rules (including a proposal to strike off), review screen, printable
pack, paging with no silent cut-off, decisions carried over on re-screening, demo mode
with sample data, tests, CI.

Not included: roles or permissions (every signed-in user can do everything), two-factor
sign-in, password reset by email, guidance for the public internet, PDF generation on
the server (use the browser's print to PDF), ongoing monitoring, other sanctions or PEP
lists, adverse media, identity document checks, screening of non-PSC shareholders.

### Live run

Done once by hand, on a machine with network access, by running `scripts/run_five.py`
with a real key, before milestone 2. It needs a key and the network, so CI does not
repeat it, and a later run will see a newer list:

- Companies House: the 5 PLCs in `companies.txt` were looked up, screened and packed
  without errors.
- UK Sanctions List: the real CSV parsed without errors: list date 16 Oct 2026, 6,408
  designations. The column names used here are confirmed against that file.
- Result: 0 candidate hits across the 5 companies at the default threshold (88).

That is one run on five large, well-known companies. It shows the pipeline works end
to end on real data; it does not measure match quality.

### Assumptions to confirm

- The list date is read from the CSV's first line; several date styles are accepted. If
  none is found, the raw line is kept and shown instead.
- PSC statement wording is matched by keyword (see Risk flags), not an exhaustive list.
- The test fixtures for Companies House are hand-built to the published response
  shapes; they could be replaced with responses recorded during a live run
  (`out/<number>_sources.json`).

## Licence and security

MIT licence: see [LICENSE](LICENSE). To report a security problem, see
[SECURITY.md](SECURITY.md).
