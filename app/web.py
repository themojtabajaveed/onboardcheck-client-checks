"""Jinja2 environment shared by the app and the offline pack writer."""

from datetime import UTC, date, datetime
from pathlib import Path

from fastapi.templating import Jinja2Templates

from app.config import get_settings

TEMPLATES_DIR = Path(__file__).parent / "templates"
templates = Jinja2Templates(directory=str(TEMPLATES_DIR))


def fmt_dt(value) -> str:
    if value is None:
        return "-"
    if isinstance(value, datetime):
        if value.tzinfo is None:
            value = value.replace(tzinfo=UTC)
        return value.astimezone(UTC).strftime("%d %b %Y, %H:%M UTC")
    if isinstance(value, date):
        return value.strftime("%d %b %Y")
    try:
        return date.fromisoformat(str(value)).strftime("%d %b %Y")
    except ValueError:
        return str(value)


def humanise(value) -> str:
    text = str(value or "").replace("-", " ").replace("_", " ").strip().capitalize()
    text = text.replace("Psc ", "PSC ").replace(" psc ", " PSC ").replace("Llp", "LLP")
    return text or "-"


SOURCE_LABELS = {
    "profile": "Company profile",
    "officers": "Officers",
    "pscs": "PSC register",
    "psc_statements": "PSC statements",
    "filing_history_address": "Filing history (address)",
    "officer_appointments": "Officer appointments",
}

STATUS_LABELS = {
    "pending": "Awaiting reviewer decision",
    "confirmed_match": "Confirmed match (reviewer)",
    "false_match": "False match (reviewer)",
}

templates.env.filters["dt"] = fmt_dt
templates.env.filters["human"] = humanise
templates.env.globals["STATUS_LABELS"] = STATUS_LABELS
templates.env.globals["SOURCE_LABELS"] = SOURCE_LABELS
templates.env.globals["demo_mode"] = lambda: get_settings().demo_mode


def render(name: str, **context) -> str:
    return templates.env.get_template(name).render(**context)


class Paged:
    """One page of a long list, with 'Showing x to y of N' and next/previous links.

    Nothing is dropped: every item is reachable through the links, and the printable
    pack does not page at all.
    """

    def __init__(
        self,
        items: list,
        page: int,
        size: int,
        request=None,
        param: str = "page",
        total: int | None = None,
    ):
        # Pass total when items is already one page fetched from the database.
        self.total = len(items) if total is None else total
        self.size = size
        self.pages = max(1, -(-self.total // size))
        self.page = min(max(1, page), self.pages)
        self.start = (self.page - 1) * size
        self.items = items[self.start : self.start + size] if total is None else items
        self.first = self.start + 1 if self.total else 0
        self.last = self.start + len(self.items)
        self.param = param
        self._request = request

    def url(self, page: int) -> str | None:
        if self._request is None or not 1 <= page <= self.pages:
            return None
        return str(self._request.url.include_query_params(**{self.param: page}))

    @staticmethod
    def clamp(page: int, size: int, total: int) -> int:
        return min(max(1, page), max(1, -(-total // size)))

    @property
    def prev_url(self):
        return self.url(self.page - 1)

    @property
    def next_url(self):
        return self.url(self.page + 1)
