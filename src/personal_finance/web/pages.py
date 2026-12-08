"""The owner's pages: accounts, transactions, file import, export reminder.

They are protected by the gate in app.py. Every value coming from the ledger or the
request is escaped before it reaches the HTML.
"""

from __future__ import annotations

import json
import os
import sqlite3
import tempfile
from contextlib import closing
from datetime import date, datetime, timedelta, timezone
from html import escape
from pathlib import Path
from urllib.parse import parse_qsl, urlencode

from fastapi import APIRouter, File, Form, HTTPException, Query, UploadFile
from fastapi import Path as PathParam
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from .. import advice, categorize, guests, llm, quota, service
from ..store import connect, guest_email, is_guest
from .advice_page import amount, typed
from .categories import Palette
from .french import day, euros, message, month
from .layout import page
from . import advisor, auth

MAX_FILE_BYTES = 5 * 1024 * 1024  # years of one account fit; /tmp in the container is small
PAGE_SIZE = 50
DEFAULT_REMINDER_DAYS = 35
MAX_NAME = categorize.MAX_NAME  # characters of a category or subcategory
SURE = 0.8  # proposals of a rule at least this sure come already ticked
_running = advisor.RUNNING
FILTER_KEYS = ("account", "category", "since", "until", "q", "opinion", "page")
DECISIONS = {"accept": "validées", "reject": "rejetées"}
TransactionId = PathParam(ge=1, le=2**62)

router = APIRouter()


def reminder_days() -> int:
    """Days without an import before the site asks for a new export."""
    try:
        days = int(os.environ.get("EXPORT_REMINDER_DAYS", ""))
    except ValueError:
        return DEFAULT_REMINDER_DAYS
    return days if days > 0 else DEFAULT_REMINDER_DAYS


def reminder(conn: sqlite3.Connection) -> str:
    age = service.days_since_import(conn)
    if age is None:
        return '<p class="alert">Rien n’a encore été importé. <a href="/import">Importer un export</a>.</p>'
    last = day(service.last_import_date(conn).isoformat())
    if age <= reminder_days():
        return f'<p class="muted">Dernier import : {last}.</p>'
    return (
        f'<p class="alert" role="alert"><strong>Export en retard.</strong> Dernier import il y a {age} jours, le {last}. '
        'Téléchargez de nouveaux exports auprès de votre banque, puis <a href="/import">importez-les</a>. '
        '<a href="/export-reminder.ics">Ajouter un rappel mensuel à l’agenda</a>.</p>'
    )


def _day(value: str) -> str | None:
    """An ISO date from a query string, or None when absent or malformed."""
    try:
        return date.fromisoformat(value).isoformat()
    except ValueError:
        return None


def _back(query: str) -> str:
    """The filters of the list to return to. Rebuilt from known keys only, so that the
    value sent by the browser can never lead anywhere else."""
    return urlencode([(k, v) for k, v in parse_qsl(query[:1000]) if k in FILTER_KEYS])


def _options(values: list[str], selected: str, empty: str, names: dict[str, str] | None = None) -> str:
    out = [f'<option value="">{escape(empty)}</option>']
    for v in values:
        mark = " selected" if v == selected else ""
        out.append(f'<option value="{escape(v)}"{mark}>{escape((names or {}).get(v, v))}</option>')
    return "".join(out)


def _pill(category: str | None, subcategory: str | None, palette: Palette) -> str:
    text = " / ".join(filter(None, (category, subcategory)))
    return f"{palette.dot(category)}{escape(text)}"


def _opinion(p: dict | None, palette: Palette) -> tuple[str, str, str]:
    """For one operation: the tick box, the opinion and the "Corriger" button."""
    if p is None:
        return "", "–", ""
    new = " <small>(nouvelle catégorie)</small>" if p["new"] else ""
    origin = "règle" if p["source"] == "regle" else "Conseiller IA"
    verdict = " <small>différent</small>" if p["differs"] else ""
    text = (
        f'<span class="pill">{_pill(p["category"], p["subcategory"], palette)}</span>{new}{verdict}'
        f'<br><small>{origin}, {round(p["confidence"] * 100)} %</small>'
    )
    if not p["waiting"]:
        return '<span aria-label="accord">✓</span>', text, ""
    # neither the LLM's proposals nor the replacement of a real category are ticked in advance
    checked = " checked" if p["source"] == "regle" and p["confidence"] >= SURE and not p["differs"] else ""
    box = f'<input type="checkbox" name="ids" value="{p["id"]}" aria-label="Choisir"{checked}>'
    box += f'<input type="hidden" name="seen" value="{p["id"]}:{categorize.fingerprint(p)}">'
    return box, text, f'<button name="one" value="{p["id"]}">Corriger</button>'


def _row(t: dict, p: dict | None, palette: Palette, back: str) -> str:
    mine = _pill(t["category"], t["subcategory"], palette) if t["category"] else "Catégoriser"
    link = f'/transactions/{t["id"]}?{urlencode({"back": back})}'
    box, opinion, fix = _opinion(p, palette)
    internal = " <small>(interne, hors dépenses)</small>" if t["is_internal"] else ""
    tone = "internal" if t["is_internal"] else "pos" if t["amount_cents"] > 0 else "neg"
    mark = ' class="differs"' if p and p["differs"] else ""
    return (
        f'<tr{mark}><td>{box}</td><td class="nowrap">{escape(day(t["date"]))}</td><td>{escape(t["account"])}</td>'
        f'<td>{escape(t["label"])}{internal}</td><td><a class="pill" href="{escape(link)}">{mine}</a></td>'
        f'<td>{opinion}</td><td class="amount {tone}">{euros(t["amount_cents"], plus=True)}</td><td>{fix}</td></tr>'
    )


def _run_form(choices: list[tuple[str, int, bool]], selected: set[str] | None, again: bool, open_: bool) -> str:
    if not choices:
        return ""
    boxes = "".join(
        f'<label class="check"><input type="checkbox" name="categories" value="{escape(name)}"'
        f'{" checked" if (default if selected is None else name in selected) else ""}> '
        f'{escape("sans catégorie" if name == service.NO_CATEGORY else name)} <small>({n})</small></label>'
        for name, n, default in choices
    )
    setup = (
        f'<p class="muted">Le modèle {escape(llm.model())} juge une catégorie sans la voir sur l’opération. Lui sont envoyés : '
        "le libellé (chiffres et références masqués, pas les noms) et le montant, votre profil, la liste de vos "
        "catégories et des nouvelles déjà proposées, et jusqu’à 80 libellés déjà classés en exemple. "
        "Sans catégorie, les règles apprises passent d’abord.</p>"
        if llm.configured()
        else '<p class="alert">Conseiller IA non configuré : seules les règles apprises de vos opérations proposent.</p>'
    )
    off = ""
    if llm.configured():
        setup, off = advisor.reminder() + setup, advisor.disabled()
    return (
        f'<details class="panel"{" open" if open_ else ""}><summary>Demander l’avis du Conseiller IA</summary>'
        f'<form class="run" method="post" action="/proposals/run" data-wait>{setup}<fieldset><legend>Catégories à vérifier</legend>'
        f'<div class="choices">{boxes}</div></fieldset>'
        f'<label class="check"><input type="checkbox" name="again" value="1"{" checked" if again else ""}> '
        "Revoir aussi les opérations déjà examinées (en attente, confirmées ou rejetées)</label>"
        f'<p><button class="primary"{off}>Proposer des catégories</button></p>'
        '<p class="wait" role="status" hidden><span class="spinner" aria-hidden="true"></span>'
        "Demande en cours, cela peut prendre quelques minutes. Gardez cette page ouverte.</p></form></details>"
    )


def _pager(number: int, pages: int, total: int, link) -> str:
    """Précédent | 1 | … | 4 | 5 | 6 | … | Dernière | Suivant"""
    shown = sorted({1, pages, *range(max(1, number - 2), min(pages, number + 2) + 1)})
    items = [link(number - 1, "Précédent") if number > 1 else "<span>Précédent</span>"]
    previous = 0
    for n in shown:
        if n - previous > 1:
            items.append("<span>…</span>")
        previous = n
        if n < pages:
            items.append(f'<span aria-current="page">{n}</span>' if n == number else link(n, str(n)))
    last = f"Dernière ({pages})"
    items.append(f'<span aria-current="page">{last}</span>' if number == pages else link(pages, last))
    items.append(link(number + 1, "Suivant") if number < pages else "<span>Suivant</span>")
    return (
        f'<nav class="pager" aria-label="Pages"><span>{total} opérations, page {number} sur {pages}</span>'
        f'<span class="numbers">{"".join(items)}</span></nav>'
    )


def _list_page(
    query: dict[str, str], *, notice: str = "", status: int = 200,
    selected: set[str] | None = None, again: bool = False, run_open: bool = False,
) -> HTMLResponse:
    """The operations, filtered by `query`, with what the LLM or the rules think of them."""
    account, category, q = query.get("account", ""), query.get("category", ""), query.get("q", "")
    opinion, number_ = query.get("opinion", ""), query.get("page", "")
    filters = {
        "account": account or None,
        "category": category or None,
        "since": _day(query.get("since", "")),
        "until": _day(query.get("until", "")),
        "text": q if q.strip() else None,
        "waiting": opinion == "waiting",
    }
    with closing(connect()) as conn:
        labels = [a["label"] for a in service.list_accounts(conn)]
        categories = service.list_categories(conn)
        palette = Palette(*service.category_ranking(conn))
        differing = categorize.differing_ids(conn)
        if opinion == "differs":
            filters["only"] = differing
        total = service.count_transactions(conn, **filters)
        pages = max(1, -(-total // PAGE_SIZE))
        number = min(max(int(number_), 1), pages) if number_.isdecimal() and len(number_) < 10 else 1
        rows = service.list_transactions(
            conn, **filters, limit=PAGE_SIZE, offset=(number - 1) * PAGE_SIZE
        )
        opinions = {p["id"]: p for p in categorize.compared(conn, PAGE_SIZE, [t["id"] for t in rows])}
        waiting = categorize.count_pending(conn)
        choices = categorize.checkable(conn)
    form = (
        '<form class="panel filters" method="get" action="/transactions">'
        f'<label>Compte <select name="account">{_options(labels, account, "tous")}</select></label>'
        f'<label>Catégorie <select name="category">{_options([service.NO_CATEGORY, *categories], category, "toutes", {service.NO_CATEGORY: "sans catégorie"})}</select></label>'
        f'<label>Avis <select name="opinion">{_options(["waiting", "differs"], opinion, "tous", {"waiting": f"à corriger ({waiting})", "differs": f"en désaccord, en rouge ({len(differing)})"})}</select></label>'
        f'<label>Du <input type="date" name="since" value="{escape(filters["since"] or "")}"></label>'
        f'<label>Au <input type="date" name="until" value="{escape(filters["until"] or "")}"></label>'
        f'<label>Libellé contient <input type="search" name="q" value="{escape(q)}"></label>'
        '<button class="primary">Filtrer</button></form>'
    )
    kept = {k: query[k] for k in FILTER_KEYS if k != "page" and query.get(k)}
    here = urlencode({**kept, "page": number})
    lines = "".join(_row(t, opinions.get(t["id"]), palette, here) for t in rows)
    table = "<p>Aucune opération ne correspond.</p>"
    if lines:
        table = (
            '<div class="panel scroll"><table><thead><tr><th></th><th>Date</th><th>Compte</th><th>Libellé</th>'
            f'<th>Moi</th><th>Conseiller IA ou règle</th><th class="amount">Montant</th><th></th></tr></thead><tbody>{lines}</tbody></table></div>'
        )
    if any(p["waiting"] for p in opinions.values()):
        table = (
            '<form method="post" action="/proposals" class="decide">'
            # first button of the form: what the Enter key presses, so it must change nothing
            f'<button name="action" value="show" hidden></button><input type="hidden" name="back" value="{escape(here)}">{table}'
            '<p><button class="primary" name="action" value="accept">Remplacer la sélection par la proposition</button> '
            '<button name="action" value="reject">Garder ma catégorie</button></p></form>'
        )

    def link(n: int, text: str) -> str:
        return f'<a href="/transactions?{escape(urlencode({**kept, "page": n}))}">{text}</a>'

    pager = _pager(number, pages, total, link)
    run = _run_form(choices, selected, again, run_open)
    script = '<script src="/static/filters.js" defer></script><script src="/static/wait.js" defer></script>'
    body = f"{notice}{run}{form}{pager}{table}{pager}{script}"
    return HTMLResponse(page("Opérations", body, "/transactions"), status_code=status)


@router.get("/transactions", response_class=HTMLResponse)
def transactions(
    account: str = "", category: str = "", since: str = "", until: str = "", q: str = "", opinion: str = "",
    number_: str = Query("", alias="page"), did: str = "", done: str = "",
    stale: str = "",
) -> HTMLResponse:
    notice = ""
    if did in DECISIONS and done.isdecimal() and len(done) < 10:
        changed = ""
        if stale.isdecimal() and 0 < len(stale) < 10 and int(stale):
            changed = f" {int(stale)} laissées de côté : elles ont changé depuis l’affichage, relisez-les."
        notice = f'<p class="notice toast" role="status">{int(done)} propositions {DECISIONS[did]}.{changed}</p>'
    query = {"account": account, "category": category, "since": since, "until": until, "q": q,
             "opinion": opinion, "page": number_}
    return _list_page(query, notice=notice)


def _choices(pairs: list[tuple[str, str | None]], current: tuple[str | None, str | None]) -> str:
    """A drop-down of the categories in use, grouped; the value is the JSON of the pair."""
    groups: dict[str, list[str]] = {}
    for category, subcategory in pairs:
        if categorize.is_placeholder(category):
            continue
        value = escape(json.dumps([category, subcategory or ""]))
        mark = " selected" if (category, subcategory) == current else ""
        groups.setdefault(category, []).append(f'<option value="{value}"{mark}>{escape(subcategory or category)}</option>')
    options = "".join(f'<optgroup label="{escape(name)}">{"".join(items)}</optgroup>' for name, items in groups.items())
    return f'<select name="choice"><option value="">choisir…</option>{options}</select>'


def _pair(choice: str) -> tuple[str, str]:
    """The pair sent by the drop-down, or empty strings when absent or malformed."""
    try:
        value = json.loads(choice[:500])
    except (ValueError, RecursionError):
        return "", ""
    if isinstance(value, list) and len(value) == 2 and all(isinstance(v, str) for v in value):
        return value[0], value[1]
    return "", ""


def _category_page(transaction_id: int, back: str, error: str = "", status: int = 200) -> HTMLResponse:
    with closing(connect()) as conn:
        t = service.get_transaction(conn, transaction_id)
        if t is None:
            raise HTTPException(404, "Opération inconnue.")
        pairs = service.list_category_pairs(conn)

    same = (
        f'<label class="check"><input type="checkbox" name="same_label" value="1"> Appliquer aussi aux '
        f'{t["same_label"]} autres opérations au même libellé (sauf celles classées à la main)</label>'
        if t["same_label"]
        else ""
    )
    alert = f'<p class="alert refused" role="alert">{escape(error)}</p>' if error else ""
    body = (
        f'{alert}<p class="panel">{escape(day(t["date"]))} · {escape(t["account"])} · {escape(t["label"])} · '
        f'<strong>{euros(t["amount_cents"], plus=True)}</strong></p>'
        f'<form class="panel stack" method="post" action="/transactions/{transaction_id}">'
        f'<label>Catégorie {_choices(pairs, (t["category"], t["subcategory"]))}</label>'
        '<fieldset><legend>Ou en créer une nouvelle</legend>'
        f'<label>Nouvelle catégorie <input name="category" maxlength="{MAX_NAME}"></label>'
        f'<label>Nouvelle sous-catégorie (facultative) <input name="subcategory" maxlength="{MAX_NAME}"></label></fieldset>'
        f'{same}<input type="hidden" name="back" value="{escape(back)}">'
        f'<button class="primary">Enregistrer</button> <a href="/transactions?{escape(back)}">Annuler</a></form>'
    )
    return HTMLResponse(page("Catégorie", body, "/transactions"), status_code=status)


@router.get("/transactions/{transaction_id}", response_class=HTMLResponse)
def category_form(transaction_id: int = TransactionId, back: str = "") -> HTMLResponse:
    return _category_page(transaction_id, _back(back))


@router.post("/transactions/{transaction_id}")
def save_category(
    transaction_id: int = TransactionId,
    category: str = Form(""),
    subcategory: str = Form(""),
    choice: str = Form(""),
    same_label: str = Form(""),
    back: str = Form(""),
) -> Response:
    category, subcategory, back = category.strip(), subcategory.strip(), _back(back)
    if not category:  # nothing typed: the drop-down, to which a new subcategory may be added
        category, listed = _pair(choice)
        subcategory = subcategory or listed
    names = (category, subcategory)
    if not category or category == service.NO_CATEGORY or any(len(n) > MAX_NAME or not n.isprintable() for n in names):
        return _category_page(
            transaction_id, back, f"Une catégorie est obligatoire ; {MAX_NAME} caractères affichables au maximum.", 400
        )
    with closing(connect()) as conn:
        if service.get_transaction(conn, transaction_id) is None:
            raise HTTPException(404, "Opération inconnue.")
        service.set_category(conn, transaction_id, category, subcategory or None, same_label=bool(same_label))
    return RedirectResponse(f"/transactions?{back}", status_code=303)


@router.get("/proposals")
def proposals() -> Response:
    """The review page of earlier versions: opinions now show in the operations list."""
    return RedirectResponse("/transactions?opinion=waiting", status_code=303)


@router.post("/proposals/run", response_class=HTMLResponse)
def run_proposals(categories: list[str] = Form([]), again: str = Form("")) -> HTMLResponse:
    selected = set(categories)

    def show(kind: str, text: str, status: int = 200, query: dict[str, str] | None = None) -> HTMLResponse:
        role = "status" if kind == "notice" else "alert"
        return _list_page(query or {}, notice=f'<p class="{kind}" role="{role}">{text}</p>', status=status,
                          selected=selected, again=bool(again), run_open=True)

    if not selected:
        return show("alert", "Choisissez au moins une catégorie à vérifier.", 400)
    if llm.configured() and advisor.exhausted():
        return show("alert refused", advisor.EXHAUSTED, 429)
    if not _running.acquire(blocking=False):  # a double click must not pay twice
        return show("alert", "Une demande est déjà en cours.", 409)
    try:
        with closing(connect()) as conn:
            try:
                client = advisor.Metered() if llm.configured() else None
                counts = categorize.propose(conn, client, categories=selected, again=bool(again))
            except llm.LLMError:
                return show("alert refused", "Le fournisseur du Conseiller IA n’a pas donné de réponse utilisable "
                            "(clé, modèle ou réseau à vérifier). Les propositions précédentes et celles déjà obtenues sont gardées.", 502)
    finally:
        _running.release()
    if not counts["targets"]:
        return show("notice", "Rien de nouveau à examiner dans cette sélection. Cochez « Revoir aussi » pour recommencer.")
    found = counts["regle"] + counts["llm"]
    return show(
        "notice",
        f'{counts["targets"]} opérations examinées. Nouvelles propositions : {counts["regle"]} par les règles, '
        f'{counts["llm"]} par le Conseiller IA ; {counts["confirmed"]} catégories confirmées ; {counts["left"]} sans avis '
        "(relancez pour continuer).",
        query={"opinion": "waiting"} if found else None,
    )


@router.post("/proposals")
def decide(
    action: str = Form(""), ids: list[int] = Form([]), one: str = Form(""), back: str = Form(""),
    seen: list[str] = Form([]),
) -> Response:
    back = _back(back)
    if one.isdecimal() and len(one) < 19:  # "Corriger" on a line: that proposal only
        action, ids = "accept", [int(one)]
    if action == "show":
        return RedirectResponse(f"/transactions?{back}", status_code=303)
    if action not in DECISIONS:
        return _list_page(dict(parse_qsl(back)), status=400)
    chosen = [i for i in ids[:PAGE_SIZE] if 0 < i < 2**62]
    shown = {int(n): mark for n, _, mark in (v.partition(":") for v in seen[:PAGE_SIZE]) if n.isdecimal() and len(n) < 19}
    with closing(connect()) as conn:
        current = categorize.unchanged(conn, chosen, shown)
        done = (categorize.accept if action == "accept" else categorize.reject)(conn, current)
    result = urlencode({"did": action, "done": done, **({"stale": len(chosen) - len(current)} if len(current) < len(chosen) else {})})
    return RedirectResponse(f"/transactions?{back}&{result}", status_code=303)


PRIVACY = (
    '<p class="alert">Vos données sont séparées de celles des autres utilisateurs. La personne qui '
    "administre ce site peut techniquement les lire, et s’engage à ne pas le faire. Pour le suivi "
    "technique, elle voit la date de votre dernier accès, votre nombre de demandes au Conseiller IA et "
    "si un fichier a été importé. Les demandes au Conseiller IA envoient une partie de vos données à OpenAI.</p>"
)


def _banks_form(accounts: list[dict]) -> str:
    """The bank of each account: read in an export when it says it, otherwise typed here."""
    forms = "".join(
        '<form class="stack" method="post" action="/profile/bank">'
        f'<input type="hidden" name="account" value="{escape(a["label"])}">'
        f'<label>Banque du compte {escape(a["label"])} <input name="bank" maxlength="{service.MAX_ACCOUNT_NAME}" '
        f'value="{escape(a["bank"] or "")}"></label><button>Enregistrer la banque</button></form>'
        for a in accounts if not a["parent"]
    )
    return f'<section class="panel stack"><h2>Mes banques</h2>{forms}</section>' if forms else ""


def _quota_panel() -> str:
    """For a guest: what is left this month, and asking the owner for more."""
    email = guest_email()
    if not email or not llm.configured():
        return ""
    now = quota.get(email)
    if now.remaining is None:
        text, form = "Vos demandes au Conseiller IA ne sont pas limitées.", ""
    else:
        text = f"Demandes restantes ce mois-ci : <strong>{now.remaining}</strong> sur {now.limit + now.extra}."
        form = ('<p class="notice" role="status">Votre demande est transmise à l’administrateur.</p>' if now.asked else
                '<form method="post" action="/profile/more"><button>Demander plus de demandes</button></form>')
    return f'<section class="panel stack" id="advisor"><h2>Conseiller IA</h2><p>{text}</p>{form}</section>'


def _delete_panel() -> str:
    """For a guest: leaving, with everything they stored here."""
    email = guest_email()
    if not email:
        return ""
    return (
        '<details class="panel" id="delete"><summary>Supprimer mon compte et mes données</summary>'
        '<form class="stack" method="post" action="/profile/delete">'
        "<p>Efface définitivement de ce site vos opérations, catégories, objectifs, profil et réglages, "
        "puis ferme votre accès. <strong>Aucun retour en arrière.</strong> Pour garder une copie, "
        '<a href="/backup">téléchargez d’abord une sauvegarde</a>.</p>'
        '<p class="muted">Ce qui a déjà été envoyé à OpenAI par le Conseiller IA n’est pas concerné.</p>'
        f'<label>Pour confirmer, saisissez votre adresse ({escape(email)}) '
        '<input name="confirm" autocomplete="off" required></label>'
        "<button>Supprimer définitivement</button></form></details>"
    )


def _profile_page(notice: str = "", status: int = 200, text: str | None = None) -> HTMLResponse:
    with closing(connect()) as conn:
        margin = typed(advice.get_margin(conn))
        accounts = service.list_accounts(conn)
        if text is None:
            text = service.get_profile(conn)
    body = (
        f"{notice}"
        f"{PRIVACY if is_guest() else ''}{_quota_panel()}"
        '<p class="alert">Rappel : ce profil est envoyé à OpenAI tel que vous l’écrivez (seuls les IBAN, numéros de carte '
        "masqués et adresses e-mail sont remplacés). Évitez téléphone, adresse, noms complets et tout ce que vous "
        "ne voulez pas transmettre.</p>"
        '<form class="panel run" method="post" action="/profile">'
        "<p>Décrivez ce qui aide à comprendre vos dépenses : foyer et enfants, voiture, magasins des courses, "
        "logement, loisirs, abonnements, ou vos propres règles de classement.</p>"
        '<p class="muted">Il est conservé dans votre base privée et joint à chaque demande d’avis.</p>'
        f'<label>Mon profil <textarea name="profile" rows="16" maxlength="{service.MAX_PROFILE}">\n{escape(text)}</textarea></label>'
        '<p><button class="primary">Enregistrer</button></p></form>'
        '<form class="panel stack" method="post" action="/profile/margin">'
        "<p>La marge de sécurité est la somme que les conseils laissent toujours de côté sur vos comptes courants.</p>"
        f'<label>Marge de sécurité (€) <input name="margin" inputmode="decimal" value="{margin}"></label>'
        '<button class="primary">Enregistrer la marge</button></form>'
        f"{_banks_form(accounts)}"
        f"{_delete_panel()}"
    )
    return HTMLResponse(page("Mon profil", body, "/profile"), status_code=status)


@router.get("/profile", response_class=HTMLResponse)
def profile_form(saved: str = "") -> HTMLResponse:
    return _profile_page('<p class="notice" role="status">Profil enregistré.</p>' if saved else "")


@router.post("/profile")
def save_profile(profile: str = Form("")) -> Response:
    with closing(connect()) as conn:
        try:
            service.set_profile(conn, profile)
        except ValueError:  # what was typed is shown again, not lost
            return _profile_page(
                f'<p class="alert refused" role="alert">Profil non enregistré : {service.MAX_PROFILE} '
                "caractères affichables au maximum.</p>", 400, profile
            )
    return RedirectResponse("/profile?saved=1", status_code=303)


@router.post("/profile/more")
def ask_for_more() -> Response:
    email = guest_email()
    if email:
        try:
            quota.ask_more(email)
        except quota.UnreadableQuota:
            return _profile_page('<p class="alert refused" role="alert">Demande non transmise : '
                                 "prévenez l’administrateur.</p>", 500)
    return RedirectResponse("/profile#advisor", status_code=303)


@router.post("/profile/delete")
def delete_account(confirm: str = Form("")) -> Response:
    def refused(text: str, status: int = 400) -> HTMLResponse:
        return _profile_page(f'<p class="alert refused" role="alert">Rien n’a été supprimé : {text}.</p>', status)

    email = guest_email()
    if not email:
        return refused("le compte administrateur ne se supprime pas ici", 403)
    if confirm.strip().lower() != email:
        return refused("l’adresse saisie ne correspond pas")
    if not advisor.RUNNING.acquire(blocking=False):  # an answer on its way would be written back
        return refused("une demande au Conseiller IA est en cours, réessayez ensuite", 409)
    try:
        guests.delete_account(email)
    except (OSError, ValueError):
        return HTMLResponse(page("Mon profil", '<p class="alert refused" role="alert">La suppression a échoué, '
                                 "peut-être en partie : prévenez l’administrateur.</p>", "/profile"), status_code=500)
    finally:
        advisor.RUNNING.release()
    response = RedirectResponse("/signin?deleted=1", status_code=303)
    auth.forget_session(response)
    return response


@router.post("/profile/bank")
def save_bank(account: str = Form(""), bank: str = Form("")) -> Response:
    with closing(connect()) as conn:
        try:
            service.set_bank(conn, account, bank)
        except ValueError:
            return _profile_page('<p class="alert refused" role="alert">Banque non enregistrée : '
                                 f"{service.MAX_ACCOUNT_NAME} caractères affichables au maximum.</p>", 400)
    return RedirectResponse("/profile?saved=1", status_code=303)


@router.post("/profile/margin")
def save_margin(margin: str = Form("")) -> Response:
    try:
        cents = amount(margin[:30]) or 0
    except ValueError:
        return _profile_page('<p class="alert refused" role="alert">Marge non enregistrée : montant illisible.</p>', 400)
    with closing(connect()) as conn:
        advice.set_margin(conn, cents)
    return RedirectResponse("/profile?saved=1", status_code=303)


def _import_page(notice: str = "", status: int = 200) -> HTMLResponse:
    with closing(connect()) as conn:
        accounts = [a for a in service.list_accounts(conn) if not a["parent"]]
        known = service.ofx_accounts(conn)
    labels = [a["label"] for a in accounts]
    if any(not a["bank"] for a in accounts):
        notice += '<p class="muted">Indiquez le nom de votre banque dans <a href="/profile">Mon profil</a>.</p>'
    suggestions = "".join(f'<option value="{escape(v)}">' for v in labels)
    body = (
        f"{notice}"
        '<form class="panel stack" method="post" action="/import" enctype="multipart/form-data">'
        "<h2>1. Les opérations (OFX)</h2>"
        f'<label>Fichier OFX ({MAX_FILE_BYTES // (1024 * 1024)} Mo au maximum) '
        '<input type="file" name="file" accept=".ofx" required></label>'
        '<label>Nom du compte (facultatif ; pour un compte déjà listé, reprenez son nom ; jamais un numéro de compte) '
        f'<input name="account" list="accounts" maxlength="40"></label><datalist id="accounts">{suggestions}</datalist>'
        '<button class="primary">Importer</button></form>'
        f"{_csv_form(known)}"
        f"{PRIVACY if is_guest() else ''}"
        '<script src="/static/wait.js" defer></script>'
    )
    return HTMLResponse(page("Import", body, "/import"), status_code=status)


def _csv_form(accounts: list[str]) -> str:
    """The second step, open once an OFX file has been imported."""
    title = "<h2>2. Les catégories de la banque (CSV, facultatif)</h2>"
    if not accounts:
        return f'<section class="panel stack">{title}<p class="muted">Importez d’abord le fichier OFX de votre compte (et pas seulement celui d’une carte).</p></section>'
    return (
        f'<form class="panel stack" method="post" action="/import" enctype="multipart/form-data" data-wait>{title}'
        "<p>Si l’export CSV de votre banque contient des catégories, il complète les opérations déjà importées.</p>"
        '<label>Fichier CSV <input type="file" name="file" accept=".csv" required></label>'
        '<p class="muted">Les colonnes sont reconnues automatiquement, quelle que soit la banque. Pour un format '
        "jamais vu, le Conseiller IA lit une fois les premières lignes du fichier (envoyées à OpenAI, numéros de "
        "compte masqués), puis le format est mémorisé.</p>"
        f'<label>Compte <select name="account" required>{_options(accounts, "", "choisir…")}</select></label>'
        '<button>Ajouter le CSV</button><p class="wait" role="status" hidden>Lecture du fichier…</p></form>'
    )


def _refused(reason: str, status: int = 400) -> HTMLResponse:
    return _import_page(
        f'<p class="alert refused" role="alert"><strong>Rien n’a été importé :</strong> {escape(reason)}.</p>', status
    )


class _LayoutAdvisor:
    """The AI advisor, asked only when a CSV layout was never seen: within the quota."""

    def ask(self, *args):
        if not _running.acquire(blocking=False):
            raise ValueError("AI advisor busy")
        try:
            if advisor.exhausted():
                raise ValueError("AI advisor quota exhausted")
            return advisor.Metered().ask(*args)
        finally:
            _running.release()


@router.get("/import", response_class=HTMLResponse)
def import_form() -> HTMLResponse:
    return _import_page()


@router.post("/import", response_class=HTMLResponse)
def import_upload(file: UploadFile = File(...), account: str = Form("")) -> HTMLResponse:
    # The name sent by the browser is only used to tell OFX from CSV: it may hold an
    # account number, so it is never stored, shown or logged.
    suffix = Path(file.filename or "").suffix.lower()
    if suffix not in (".ofx", ".csv"):
        return _refused("seuls les fichiers .ofx et .csv sont acceptés")
    account = account.strip()
    if len(account) > 40 or not account.isprintable():
        return _refused("le nom du compte doit faire au plus 40 caractères affichables")
    if suffix == ".csv":
        with closing(connect()) as conn:
            if account not in service.ofx_accounts(conn):
                return _refused("importez d’abord le fichier OFX de ce compte (en reprenant son nom s’il existe déjà), puis choisissez-le")
    content = file.file.read(MAX_FILE_BYTES + 1)
    if len(content) > MAX_FILE_BYTES:
        return _refused("le fichier est trop volumineux", 413)
    try:
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / f"upload{suffix}"
            path.write_bytes(content)
            with closing(connect()) as conn:  # closing without commit rolls back
                result = service.import_file(
                    conn, path, account=account or None, client=_LayoutAdvisor() if llm.configured() else None
                )
    except llm.LLMError:
        return _refused("le Conseiller IA n’a pas donné de réponse utilisable pour reconnaître les colonnes", 502)
    except UnicodeError:
        return _refused("l’encodage du fichier ne correspond pas à ce format")
    except ValueError as error:  # messages of our own readers: no path, no reference
        return _refused(message(str(error)))
    except Exception:  # noqa: BLE001 - details could hold a path or a reference
        return _refused("le fichier n’a pas pu être importé")
    warnings = "".join(f"<li>{escape(message(w, 'avertissement à la lecture du fichier'))}</li>" for w in result.warnings)
    names = {"date": "date", "value_date": "date de valeur", "label": "libellé", "amount": "montant", "debit": "débit",
             "credit": "crédit", "category": "catégorie", "subcategory": "sous-catégorie", "balance": "solde", "card": "carte"}
    found = ", ".join(f"{names[k]} « {v} »" for k, v in result.learned.items())
    notice = (
        (f'<p class="notice">Nouveau format mémorisé : {escape(found)}.</p>' if found else "") +
        f'<p class="notice" role="status"><strong>Import réussi.</strong> {result.inserted} nouvelles, {result.merged} déjà connues, '
        f'{result.internal} internes. <a href="/transactions">Voir les opérations</a>.</p>'
        + (f'<ul class="alert">{warnings}</ul>' if warnings else "")
    )
    return _import_page(notice)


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
        "SUMMARY:Télécharger les exports bancaires et les importer",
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
