"""Settings read from the environment. Nothing secret is ever logged or printed."""

import os
from dataclasses import dataclass

CH_BASE_URL = "https://api.company-information.service.gov.uk"
CH_WEB_URL = "https://find-and-update.company-information.service.gov.uk"
UKSL_PAGE_URL = "https://www.gov.uk/government/publications/the-uk-sanctions-list"
# Direct CSV link as listed in the "Documents" section of UKSL_PAGE_URL.
UKSL_CSV_URL = "https://sanctionslist.fcdo.gov.uk/docs/UK-Sanctions-List.csv"
UKSL_FORMAT_GUIDE_URL = "https://www.gov.uk/guidance/format-guide-for-the-uk-sanctions-list"

MIN_SECRET_KEY_LENGTH = 32
# Used only when ONBOARDCHECK_ENV=test, so the test suite needs no real secret.
_TEST_SECRET_KEY = "test-mode-only-secret-key-not-for-real-use-000000"
DEFAULT_DATABASE_URL = "postgresql+psycopg://onboardcheck:onboardcheck@localhost:5432/onboardcheck"
DEFAULT_DEMO_DATABASE_URL = "sqlite+pysqlite:///out/demo.db"


class ConfigError(RuntimeError):
    pass


@dataclass(frozen=True)
class Settings:
    database_url: str
    match_threshold: float
    companies_house_api_key: str | None
    env: str  # "production" (default) or "test"
    demo_mode: bool

    def __repr__(self) -> str:  # keep secrets out of tracebacks and logs
        return (
            f"Settings(database_url=..., match_threshold={self.match_threshold}, "
            f"env={self.env!r}, demo_mode={self.demo_mode})"
        )

    @property
    def is_test(self) -> bool:
        return self.env == "test"


def _flag(name: str) -> bool:
    return os.environ.get(name, "").strip().lower() in {"1", "true", "yes", "on"}


def get_settings() -> Settings:
    demo = _flag("ONBOARDCHECK_DEMO")
    real_url = os.environ.get("DATABASE_URL", DEFAULT_DATABASE_URL)
    if demo:
        # Demo mode never touches the real database: sample data stays in its own store.
        database_url = os.environ.get("DEMO_DATABASE_URL", DEFAULT_DEMO_DATABASE_URL)
        if database_url.strip() == real_url.strip():
            raise ConfigError(
                "DEMO_DATABASE_URL points at the real database. Demo mode needs its own "
                "database so sample data never mixes with client data."
            )
    else:
        database_url = real_url
    return Settings(
        database_url=database_url,
        match_threshold=float(os.environ.get("MATCH_THRESHOLD", "88")),
        companies_house_api_key=os.environ.get("COMPANIES_HOUSE_API_KEY") or None,
        env=os.environ.get("ONBOARDCHECK_ENV", "production").strip().lower(),
        demo_mode=demo,
    )


def get_secret_key() -> str:
    """The key that signs sessions and CSRF tokens. Required outside test mode."""
    key = os.environ.get("ONBOARDCHECK_SECRET_KEY", "")
    if key:
        if len(key) < MIN_SECRET_KEY_LENGTH:
            raise ConfigError(
                f"ONBOARDCHECK_SECRET_KEY must be at least {MIN_SECRET_KEY_LENGTH} characters."
            )
        return key
    if get_settings().is_test:
        return _TEST_SECRET_KEY
    raise ConfigError(
        "ONBOARDCHECK_SECRET_KEY is not set. Generate one with "
        '`python -c "import secrets; print(secrets.token_urlsafe(48))"` and export it.'
    )
