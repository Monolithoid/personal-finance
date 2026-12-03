"""The owner's pages: accounts, transactions, file import, export reminder.

They are protected by the gate in app.py. Every value coming from the ledger or the
request is escaped before it reaches the HTML.
"""

from __future__ import annotations

import os
import sqlite3
import tempfile
from contextlib import closing
from datetime import date, datetime, timedelta, timezone
from html import escape
from pathlib import Path
from urllib.parse import urlencode

from fastapi import APIRouter, File, Form, Query, UploadFile
from fastapi.responses import HTMLResponse, Response

from .. import service
from ..money import format_cents
from ..readers.csv_profile import list_profiles
from ..store import connect
from .layout import page

MAX_FILE_BYTES = 5 * 1024 * 1024  # years of one account fit; /tmp in the container is small
PAGE_SIZE = 50
DEFAULT_REMINDER_DAYS = 35

router = APIRouter()


def reminder_days() -> int:
    """Days without an import before the site asks for a new export."""
    try:
        days = int(os.environ.get("EXPORT_REMINDER_DAYS", ""))
    except ValueError:
        return DEFAULT_REMINDER_DAYS
    return days if days > 0 else DEFAULT_REMINDER_DAYS


def _reminder(conn: sqlite3.Connection) -> str:
    age = service.days_since_import(conn)
    if age is None:
        return '<p class="notice">Nothing imported yet. <a href="/import">Import an export</a>.</p>'
    last = service.last_import_date(conn).isoformat()
    if age <= reminder_days():
        return f"<p>Last import: {last}.</p>"
    return (
        f'<p class="alert" role="alert">Last import: {last}, {age} days ago. '
        'Download new exports from your bank, then <a href="/import">import them</a>. '
        '<a href="/export-reminder.ics">Add a monthly reminder to your calendar</a>.</p>'
    )


def _amount(cents: int) -> str:
    sign = "neg" if cents < 0 else "pos"
    return f'<td class="amount {sign}">{escape(format_cents(cents))}</td>'


@router.get("/", response_class=HTMLResponse)
def accounts() -> str:
    with closing(connect()) as conn:
        reminder = _reminder(conn)
        rows = service.list_accounts(conn)
        balances = service.account_balances(conn)
    lines = []
    for a in rows:
        label = a["label"]
        link = f'/transactions?{urlencode({"account": label})}'
        kind = f'card of {a["parent"]}' if a["parent"] else a["kind"]
        if label in balances:
            cents, day = balances[label]
            balance = f'<td class="amount">{escape(format_cents(cents))} <small>on {escape(day)}</small></td>'
        else:
            balance = '<td class="amount">–</td>'
        lines.append(
            f'<tr><td><a href="{escape(link)}">{escape(label)}</a></td><td>{escape(kind)}</td>'
            f'<td class="amount">{a["transactions"]}</td>'
            f'<td>{escape(a["last_date"] or "–")}</td>{balance}</tr>'
        )
    table = (
        '<div class="scroll"><table><thead><tr><th>Account</th><th>Kind</th><th>Operations</th>'
        "<th>Latest operation</th><th>Last exported balance</th></tr></thead>"
        f'<tbody>{"".join(lines)}</tbody></table></div>'
        if lines
        else "<p>No account yet.</p>"
    )
    return page("Accounts", reminder + table)


def _day(value: str) -> str | None:
    """An ISO date from a query string, or None when absent or malformed."""
    try:
        return date.fromisoformat(value).isoformat()
    except ValueError:
        return None


def _options(values: list[str], selected: str, empty: str) -> str:
    out = [f'<option value="">{escape(empty)}</option>']
    for v in values:
        mark = " selected" if v == selected else ""
        out.append(f'<option value="{escape(v)}"{mark}>{escape(v)}</option>')
    return "".join(out)


@router.get("/transactions", response_class=HTMLResponse)
def transactions(
    account: str = "", category: str = "", since: str = "", until: str = "", q: str = "", number_: str = Query("", alias="page")
) -> str:
    filters = {
        "account": account or None,
        "category": category or None,
        "since": _day(since),
        "until": _day(until),
        "text": q.strip() or None,
    }
    with closing(connect()) as conn:
        labels = [a["label"] for a in service.list_accounts(conn)]
        categories = service.list_categories(conn)
        total = service.count_transactions(conn, **filters)
        pages = max(1, -(-total // PAGE_SIZE))
        number = min(max(int(number_), 1), pages) if number_.isdecimal() and len(number_) < 10 else 1
        rows = service.list_transactions(
            conn, **filters, limit=PAGE_SIZE, offset=(number - 1) * PAGE_SIZE
        )
    form = (
        '<form class="filters" method="get" action="/transactions">'
        f'<label>Account <select name="account">{_options(labels, account, "all")}</select></label>'
        f'<label>Category <select name="category">{_options(categories, category, "all")}</select></label>'
        f'<label>From <input type="date" name="since" value="{escape(filters["since"] or "")}"></label>'
        f'<label>To <input type="date" name="until" value="{escape(filters["until"] or "")}"></label>'
        f'<label>Label contains <input type="search" name="q" value="{escape(q)}"></label>'
        "<button>Filter</button></form>"
    )
    lines = []
    for t in rows:
        category_text = " / ".join(filter(None, (t["category"], t["subcategory"]))) or "–"
        internal = " <small>(internal, not spending)</small>" if t["is_internal"] else ""
        lines.append(
            f'<tr><td>{escape(t["date"])}</td><td>{escape(t["account"])}</td>'
            f'<td>{escape(t["label"])}{internal}</td><td>{escape(category_text)}</td>'
            f'{_amount(t["amount_cents"])}</tr>'
        )
    table = (
        '<div class="scroll"><table><thead><tr><th>Date</th><th>Account</th><th>Label</th>'
        f'<th>Category</th><th>Amount</th></tr></thead><tbody>{"".join(lines)}</tbody></table></div>'
        if lines
        else "<p>No operation matches.</p>"
    )
    query = {"account": account, "category": category, "since": since, "until": until, "q": q}
    query = {k: v for k, v in query.items() if v}

    def link(n: int, text: str) -> str:
        return f'<a href="/transactions?{escape(urlencode({**query, "page": n}))}">{text}</a>'

    nav = [f"{total} operations, page {number} of {pages}"]
    if number > 1:
        nav.append(link(number - 1, "Newer"))
    if number < pages:
        nav.append(link(number + 1, "Older"))
    return page("Transactions", f'{form}{table}<p class="pager">{" · ".join(nav)}</p>')


def _import_page(message: str = "", status: int = 200) -> HTMLResponse:
    with closing(connect()) as conn:
        labels = [a["label"] for a in service.list_accounts(conn) if not a["parent"]]
    suggestions = "".join(f'<option value="{escape(v)}">' for v in labels)
    profiles = _options(list_profiles(), "", "none (OFX file)")
    body = (
        f"{message}"
        '<form class="stack" method="post" action="/import" enctype="multipart/form-data">'
        f'<label>File (OFX or CSV, {MAX_FILE_BYTES // (1024 * 1024)} MB at most) '
        '<input type="file" name="file" accept=".ofx,.csv" required></label>'
        f'<label>CSV layout <select name="profile">{profiles}</select></label>'
        '<label>Account name (required for CSV; never an account number) '
        f'<input name="account" list="accounts" maxlength="40"></label><datalist id="accounts">{suggestions}</datalist>'
        "<button>Import</button></form>"
    )
    return HTMLResponse(page("Import", body), status_code=status)


def _refused(reason: str, status: int = 400) -> HTMLResponse:
    return _import_page(f'<p class="alert" role="alert">Nothing imported: {escape(reason)}.</p>', status)


@router.get("/import", response_class=HTMLResponse)
def import_form() -> HTMLResponse:
    return _import_page()


@router.post("/import", response_class=HTMLResponse)
def import_upload(
    file: UploadFile = File(...), profile: str = Form(""), account: str = Form("")
) -> HTMLResponse:
    # The name sent by the browser is only used to tell OFX from CSV: it may hold an
    # account number, so it is never stored, shown or logged.
    suffix = Path(file.filename or "").suffix.lower()
    if suffix not in (".ofx", ".csv"):
        return _refused("only .ofx and .csv files are accepted")
    account = account.strip()
    if len(account) > 40 or not account.isprintable():
        return _refused("the account name must be at most 40 printable characters")
    if suffix == ".csv":
        if profile not in list_profiles():  # never a path chosen by the client
            return _refused("choose the CSV layout")
        if not account:
            return _refused("a CSV file needs an account name")
    content = file.file.read(MAX_FILE_BYTES + 1)
    if len(content) > MAX_FILE_BYTES:
        return _refused("the file is too large", 413)
    try:
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / f"upload{suffix}"
            path.write_bytes(content)
            with closing(connect()) as conn:  # closing without commit rolls back
                result = service.import_file(
                    conn, path, profile=profile if suffix == ".csv" else None, account=account or None
                )
    except UnicodeError:
        return _refused("the file encoding does not match this layout")
    except ValueError as error:  # messages of our own readers: no path, no reference
        return _refused(str(error))
    except Exception:  # noqa: BLE001 - details could hold a path or a reference
        return _refused("the file could not be imported")
    warnings = "".join(f"<li>{escape(w)}</li>" for w in result.warnings)
    message = (
        f'<p class="notice" role="status">Imported: {result.inserted} new, {result.merged} already known, '
        f'{result.internal} internal. <a href="/transactions">See the transactions</a>.</p>'
        + (f'<ul class="alert">{warnings}</ul>' if warnings else "")
    )
    return _import_page(message)


def reminder_calendar(today: date, stamp: datetime) -> str:
    """A monthly all-day event, starting one month from now. Holds no personal data."""
    start = today + timedelta(days=30)
    start = start.replace(day=min(start.day, 28))  # a day every month has
    lines = [
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        "PRODID:-//personal-finance//export reminder//EN",
        "BEGIN:VEVENT",
        "UID:export-reminder@personal-finance",
        f"DTSTAMP:{stamp:%Y%m%dT%H%M%SZ}",
        f"DTSTART;VALUE=DATE:{start:%Y%m%d}",
        "RRULE:FREQ=MONTHLY",
        "SUMMARY:Download the bank exports and import them",
        "TRANSP:TRANSPARENT",
        "END:VEVENT",
        "END:VCALENDAR",
    ]
    return "\r\n".join(lines) + "\r\n"


@router.get("/export-reminder.ics")
def export_reminder() -> Response:
    now = datetime.now(timezone.utc)
    return Response(
        reminder_calendar(now.date(), now),
        media_type="text/calendar",
        headers={"Content-Disposition": 'attachment; filename="export-reminder.ics"'},
    )
