# OnboardCheck: questions a sceptical reviewer would ask

Every answer points to the code or tests it rests on. Where something has not been
measured, the answer says so.

## 1. Why these risk rules?

They are the warning signs that the public Companies House record can show on its own:
sanctions candidates, an adverse company status, a proposal to strike off, a company
under 12 months old, no PSC or a PSC statement saying none was identified, an overseas
or corporate PSC, an officer with 3 or more resignations in 365 days, a registered
office change in 365 days, and overdue filings. That is 9 rules, listed in `RULES` in
`app/risk.py` and tested in `tests/test_risk.py`.

The weights (10 to 50) are judgement, not calibrated on data. The score is a plain sum
and the pack shows every rule's reason, source URL and fetch time, so a reviewer can see
exactly why a number came out as it did. Where public data cannot settle a point (a plc
with no PSC might be exempt because it is listed, and Companies House has no "listed"
field) the rule becomes a 0-point **Check** for the reviewer instead of a guess.

## 2. Why fuzzy matching, and why a threshold of 88?

Names on Companies House and on the sanctions list differ in order, accents, titles,
punctuation and transliteration, so exact matching would miss real matches. Names are
normalised (`app/sanctions/normalise.py`), then scored as the mean of two `rapidfuzz`
measures, token-set ratio and Jaro-Winkler (`app/sanctions/matching.py`).

88 was chosen against the **invented** test list in `tests/test_matching.py`: at 88, a
missing middle name, reordered names, dropped accents, an alias and one-letter spelling
variants are caught, while "David Harlow" against "Daniel James Harlow" (72.1), "John
Smith", "Daniel Harper" and "Kaz Brown" are not. It has not been tuned on real data. The
threshold is a setting (`MATCH_THRESHOLD`), and a test checks that lowering it to 70
brings the Harlow pair back.

## 3. What are the false-positive (and false-negative) risks?

- **False positives:** common names will produce candidates. That is intended: nothing is
  marked a false match automatically, and every candidate waits for a reviewer.
- **False negatives:** a designated person can be missed if their name is spelt or
  transliterated very differently, if only part of a name is used, or if the threshold is
  raised. Non-Latin-script names are stored but not matched (a test pins this).
- **Supporting signals** (year of birth, nationality) only help the reviewer; they never
  create, hide or rescore a hit.
- **Not measured:** the false-positive and miss rates on real data. One live run on five
  large plcs gave 0 candidates, which shows the pipeline works on real data, not how
  well it matches.

## 4. Why no two-factor sign-in?

Scope. It is a prototype for one computer or a private network, and the README says not
to put it on the public internet. What it does have, all in `app/auth.py` and tested in
`tests/test_auth.py`: argon2id password hashes with a 12-character minimum, a lock after
5 wrong passwords for 15 minutes, a limit of 20 failed sign-ins per address in 15
minutes, server-side sessions stored only as a keyed hash, 8-hour sessions, a CSRF
token on every form (a test walks every POST route), Secure cookies over HTTPS, and no
sign-up page. It has no roles either: every signed-in user can do everything. Both are on
the "What I would do next" list in the README.

## 5. How is data handled?

- **Outside contact:** only the Companies House API and GOV.UK (for the sanctions list).
  No analytics or other third parties. Demo mode contacts neither.
- **What is stored, in your own Postgres** (published on 127.0.0.1 only): the raw JSON of
  every Companies House response with its URL and fetch time, list snapshots with their
  SHA-256, hits, reviewer decisions, the audit log, users and sessions
  (`app/models.py`). This includes what the public register shows about officers and
  PSCs, such as names, month and year of birth, nationality and service addresses.
- **Secrets** (`ONBOARDCHECK_SECRET_KEY`, `COMPANIES_HOUSE_API_KEY`) come from the
  environment only. The app has no logging code of its own; the web server's access
  log (uvicorn) records request paths, which include search terms.
- **Failed sign-ins** never store the text typed in the username box, so a password
  typed there by mistake is not kept.
- **Retention:** there is none built in. Checks and evidence stay in the database until
  someone deletes them.
- **Demo mode** uses invented records, an invented list and a separate database, and
  refuses to start if that database is the real one.

## 6. How was it tested?

- 242 tests on Postgres 16 (241 passed and 1 skipped on SQLite, where the
  Postgres-only migration test does not run). Line coverage of `app/` is 96% on
  Postgres and 97% on SQLite.
- Companies House responses are hand-built fixtures in the published response shapes,
  with invented companies and people, replayed without a network or API key. The
  sanctions list fixture is a small invented file in the real CSV layout.
- CI (GitHub Actions) runs ruff, the database migrations up and down, and the tests
  against Postgres 16 on pushes to `main` and on pull requests.
- Outside the tests: one manual run against the real services, with a real key, on the
  five plcs in `companies.txt` (0 candidates; real list dated 16 Oct 2026, 6,408
  designations). CI cannot repeat it, because it needs the key and the network.

## 7. What did AI do, and what did the author do?

The code and tests were written with Claude Code, an AI coding assistant. This
repository is a single-commit copy; in the original development history, 70 of 76
commits were written by Claude Code, and the other 6 are the author's first commit and
the merges of five pull requests, one per milestone.

What the history shows: the author merged every milestone and decided what is
published here. The pull request descriptions refer to written requirements for each
milestone and record the fixes made along the way (for example, the
nationality signal that treated "Austrian" as a match for "Australia"). The live run
was done outside the assistant's environment, which could not reach Companies House.
This FAQ and the architecture diagram were drafted by Claude Code;
the test counts and coverage figures in it come from a real test run.

What the history cannot show is how each change was tested. That rests on the author's
statement in the README: "Every change was tested, and I merged each one."

## 8. What is not done?

Two-factor sign-in, roles, password reset by email, guidance for the public internet,
server-side PDFs, ongoing monitoring, other sanctions or PEP lists, adverse media,
identity document checks, screening of shareholders who are not PSCs, matching of
non-Latin names, and reading Gazette notices. The two rate limits are held in memory, so
they reset on restart and split across processes. Decisions carry over on re-screening
within one check, not between checks of the same company. It is a prototype, not a
compliance product, and it is not legal advice: the reviewer decides.
