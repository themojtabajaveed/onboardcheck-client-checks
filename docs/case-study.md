# OnboardCheck: case study

## What it is

OnboardCheck is a small Python web application for checking a company at client onboarding, built for UK accountants. It is a working prototype that runs locally, not a compliance product, and it is meant for one computer or a private network. In normal use it reads real public data from Companies House and the UK Sanctions List. Only its demo mode and its test suite use invented companies, people and sanctions entries, and every example in this case study comes from them.

## The problem it addresses

Onboarding a company as a client typically involves looking it up on Companies House, checking the names involved against the UK Sanctions List, noting warning signs and recording each decision. Done by hand, the reasoning behind a decision can be hard to reconstruct later.

## What it does

- **Lookup.** Fetches the public Companies House record for a company name or number: profile, officers, persons with significant control (PSCs), PSC statements, address filings and officers' other appointments. If Companies House reports more records than it returned, a red banner says so.
- **Sanctions screen.** Screens the company, officers and PSCs against a cached snapshot of the UK Sanctions List. Names are normalised, then scored as the mean of a token-set ratio and Jaro-Winkler similarity. Names at or above a configurable threshold (default 88) become candidates. Year of birth and nationality appear beside each candidate as supporting signals only.
- **Risk rules.** Applies nine documented rules. Each fired rule shows its weight, reason, source URL and fetch time.
- **Reviewer decisions.** The tool records no decisions itself. Each sanctions candidate, and each other fired flag or Check, waits for a signed-in reviewer to record a decision with a written reason, kept in an audit log. On re-screening, a decision carries over only if the same person matches the same, unchanged list entry.
- **Evidence pack.** A printable page whose footer reads: "Client onboarding checks. Reviewer decision required. Not legal advice."

## How it is built

- FastAPI and Jinja2, SQLAlchemy with Alembic migrations, Postgres for normal use and SQLite for demo mode and, by default, the tests.
- An `httpx` Companies House client with a rate limiter and back-off on HTTP 429; `rapidfuzz` for name scoring.
- Sign-in with argon2 password hashes, server-side sessions stored as keyed hashes, CSRF tokens on every form that changes something and a lockout after five wrong passwords.
- Demo mode: three invented clients, a separate database, source links on the reserved `sample-data.invalid` domain and a "SAMPLE DATA" banner on every screen.
- A pytest suite that replays hand-written fixtures with no network or API key. GitHub Actions runs linting, migrations and the tests.

## What it does not do

It does not make decisions, give legal advice or check identity documents. It has no roles or permissions, no two-factor sign-in, no ongoing monitoring, no PEP or adverse media checks, and it does not screen shareholders who are not PSCs.

## Limits

- **Matching is fuzzy.** Common names are expected to produce false candidates, and a designated person can be missed if their name is spelt or transliterated very differently. Non-Latin-script names are not matched.
- **The threshold was set on invented fixtures** and would need tuning on real data before anyone relied on it. The demo shows how a reviewer works, not how well matching performs.
- **Only names Companies House returns are screened.** Super-secure PSCs have no public name.
- **Local use only.** The README says to keep it on your own computer or a private network, and gives no deployment guidance on purpose.

## What was learnt

- **Small rules hide edge cases.** The nationality signal first compared five letters, so Austrian matched Australia and Nigerian matched Niger. It was rewritten and tested.
- **Public data cannot settle everything.** A plc with no PSC may be exempt because it is listed, but the Companies House data it reads has no "listed" field. That case became a zero-point "Check" for the reviewer rather than a guessed flag.
- **Silent truncation is a risk.** An unfetched name is an unscreened name, so lists are paged until they end (with a 200-page safety ceiling) and any shortfall is shown in red.
- **Audit logs can leak.** Failed sign-ins once stored the typed username, which might be a mistyped password. A migration removed that text from older rows, and new rows keep only a short keyed reference. Backups taken before the upgrade still hold it.
