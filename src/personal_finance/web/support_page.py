"""The tax page, for now child support: the children, what was paid for each in a year, operations
that may belong to it, and on request the proposals of the LLM. Only what the owner confirms is added up."""

from __future__ import annotations

import csv
import io
import threading
from contextlib import closing
from datetime import date
from html import escape
from urllib.parse import urlencode

from fastapi import APIRouter, Form, Query
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from .. import llm, support
from ..store import connect
from .french import day, euros
from .layout import page

_running = threading.Lock()
CHILD_ERRORS = {
    "empty": "Indiquez un prénom.",
    "long": f"Le prénom ne peut pas dépasser {support.MAX_NAME} caractères.",
    "many": f"Pas plus de {support.MAX_CHILDREN} enfants.",
    "taken": "Un enfant porte déjà ce prénom.",
    "unknown": "Cet enfant n’existe plus.",
    "used": "Des opérations confirmées sont rattachées à cet enfant : détachez-les d’abord.",
    "date": "Date de naissance invalide.",
}

router = APIRouter()


def _year(value: str | int | None, known: list[int]) -> int:
    try:
        year = int(value)
    except (TypeError, ValueError):
        year = 0
    return year if year in known else (known[0] if known else date.today().year)


def _hidden(year: int, query: str = "", opened: int = 0) -> str:
    """`opened`: the child whose panel stays unfolded after the action."""
    kept = f'<input type="hidden" name="open" value="{opened}">' if opened else ""
    return f'<input type="hidden" name="year" value="{year}"><input type="hidden" name="q" value="{escape(query)}">{kept}'


def _ticks(people: list[support.Child], ticked: set[int]) -> str:
    """One box per child; an only child is ticked in advance."""
    return "".join(
        f'<label class="tick"><input type="checkbox" name="child" value="{c.id}"'
        f'{" checked" if c.id in ticked or len(people) == 1 else ""}> {escape(c.name)}</label>'
        for c in people
    )


def _item_row(item: support.Item, year: int, query: str, buttons: str, opened: int = 0) -> str:
    shared = "" if item.cents == -item.amount_cents else f" <small>(part de {euros(item.amount_cents)})</small>"
    why = f"<br><small>Conseiller IA : {escape(item.reason)}</small>" if item.reason else ""
    return (
        f'<tr><td class="nowrap">{escape(day(item.date))}</td><td>{escape(item.label)}{why}</td>'
        f'<td class="amount">{euros(item.cents)}{shared}</td>'
        f'<td class="nowrap"><form method="post" action="/support/decide">{_hidden(year, query, opened)}'
        f'<input type="hidden" name="tx" value="{item.transaction_id}">{buttons}</form></td></tr>'
    )


def _table(rows: str) -> str:
    return ('<div class="scroll"><table><thead><tr><th>Date</th><th>Opération</th><th class="amount">Payé</th>'
            f"<th></th></tr></thead><tbody>{rows}</tbody></table></div>")


def _box(child: support.Child) -> str:
    if not child.box:
        return ""
    said = {support.NO_BOX: "a priori rien à déduire", support.UNKNOWN_BOX: "case à préciser"}.get(
        child.box, f"case {child.box}")
    why = f" — {escape(child.box_reason)}" if child.box_reason else ""
    return f"<p><strong>Conseiller IA : {escape(said)}</strong>{why}</p>"


def _age(child: support.Child, year: int) -> str:
    since = child.majority
    if not since:
        return ""
    if since <= f"{year}-01-01":
        return f"Majeur toute l’année {year}"
    if since > f"{year}-12-31":
        return f"Mineur toute l’année {year}"
    return f"Majorité le {day(since)} : {euros(child.adult_cents)} payés à partir de ce jour"


def _child_panel(child: support.Child, people: list[support.Child], tied: dict[int, set[int]], year: int,
                 query: str, opened: bool) -> str:
    rows = ""
    for item in child.items:
        change = (
            '<button name="do" value="release">Détacher</button>'
            '<details><summary>Enfants concernés</summary>'
            f'{_ticks(people, tied[item.transaction_id])}<button name="do" value="assign">Enregistrer</button></details>'
        )
        rows += _item_row(item, year, query, change, child.id)
    body = _table(rows) if rows else '<p class="muted">Rien de rattaché pour cette année.</p>'
    age = _age(child, year)
    return (
        f'<details class="panel"{" open" if opened else ""}><summary>{escape(child.name)} — '
        f'<span class="amount">{euros(child.total_cents)}</span> <small>({len(child.items)} opération(s))</small></summary>'
        f'{f"<p>{age}</p>" if age else ""}{_box(child)}{body}</details>'
    )


def _proposals(people: list[support.Child], year: int, query: str) -> str:
    seen: dict[int, tuple[support.Item, set[int]]] = {}
    for child in people:
        for item in child.proposed:
            seen.setdefault(item.transaction_id, (item, set()))[1].add(child.id)
    if not seen:
        return ""
    rows = ""
    for item, ids in sorted(seen.values(), key=lambda p: (p[0].date, p[0].transaction_id)):
        accept = (f'{_ticks(people, ids)}<button class="primary" name="do" value="accept">Retenir</button> '
                  '<button name="do" value="reject">Écarter</button>')
        full = support.Item(item.transaction_id, item.date, item.label, item.account,
                            -item.amount_cents, item.amount_cents, item.reason)
        rows += _item_row(full, year, query, accept)
    return (f'<section class="panel"><h2>Propositions du Conseiller IA ({len(seen)})</h2>'
            '<p class="muted">Pas comptées tant que vous ne les retenez pas. Corrigez les enfants cochés au besoin.</p>'
            f"{_table(rows)}</section>")


def _candidates(conn, people: list[support.Child], year: int, query: str) -> str:
    found = support.candidates(conn, year, query)
    title = "Opérations contenant « " + escape(query) + " »" if query else "Opérations à regarder"
    if found:
        rows = "".join(
            f'<tr><td class="nowrap">{escape(day(r["date"]))}</td><td>{escape(r["label"])}</td>'
            f'<td class="amount">{euros(-r["amount_cents"])}</td>'
            f'<td><form method="post" action="/support/assign">{_hidden(year, query)}'
            f'<input type="hidden" name="tx" value="{r["id"]}">'
            f'{_ticks(people, set())}<button>Rattacher</button></form></td></tr>'
            for r in found
        )
        table = _table(rows)
    else:
        table = '<p class="muted">Aucune opération.</p>'
    note = ('<p class="muted">Cochez chaque enfant concerné : le montant est partagé à parts égales entre eux.'
            + ("" if query else " Sont listées ici les opérations qui ressemblent à une opération déjà rattachée, "
               "ou contiennent « pension ». Cherchez un libellé pour en voir d’autres.") + "</p>")
    search = (
        '<form class="run" method="get" action="/support"><input type="hidden" name="year" '
        f'value="{year}"><label>Chercher dans les libellés <input name="q" value="{escape(query)}" maxlength="60"></label> '
        '<button>Chercher</button></form>'
    )
    return f'<section class="panel"><h2>{title}</h2>{note}{search}{table}</section>'


def _boxes_panel(people: list[support.Child], year: int) -> str:
    totals = support.box_totals(people)
    summed = ""
    if totals:
        order = (*support.BOXES[:3], "autres")
        listed = " ; ".join(
            f'{"autres enfants majeurs (voir la notice)" if box == "autres" else box} : <strong>{euros(totals[box])}</strong>'
            for box in order if box in totals)
        summed = (f"<p>Montants {year} par case, d’après les dates de naissance (à défaut, l’avis du Conseiller IA) — "
                  f"{listed}</p>")
    return (
        '<div class="panel"><p>Cases a priori (déclaration 2042, charges déductibles) : <strong>6GU</strong> pour un '
        "enfant mineur dont vous n’avez pas la garde ; <strong>6EL</strong> (1er enfant) et <strong>6EM</strong> (2e) "
        "pour un enfant majeur non compté à votre charge. Rien à déduire pour un enfant compté dans votre foyer "
        f"ou en résidence alternée.</p>{summed}"
        '<p class="muted">À vérifier avec la notice de l’année (plafonds, décision de justice antérieure à 2006, '
        "plus de deux enfants majeurs).</p></div>"
    )


def _ask_form(year: int, instruction: str) -> str:
    if not llm.configured():
        return '<p class="muted">Conseiller IA non configuré : seules les suggestions par règles sont affichées.</p>'
    return (
        '<form class="panel run" method="post" action="/support/ask" data-wait>'
        f'<input type="hidden" name="year" value="{year}">'
        f'<p class="muted">Sont envoyés au modèle {escape(llm.model())} : les prénoms et dates de naissance des enfants, vos opérations '
        "de l’année non encore rattachées (date, libellé aux chiffres et références masqués, montant, les plus gros "
        "d’abord), celles déjà rattachées, votre profil et la consigne. Il propose, vous décidez. Pour qu’il "
        "indique la case de chaque enfant, saisissez les dates de naissance et précisez la garde dans « Mon profil » "
        "ou dans la consigne.</p>"
        '<label>Consigne (facultative) <textarea name="instruction" rows="2" '
        f'maxlength="{support.MAX_INSTRUCTION}">\n{escape(instruction)}</textarea></label>'
        '<p><button class="primary">Demander au Conseiller IA : oublis et cases</button></p>'
        '<p class="wait" role="status" hidden><span class="spinner" aria-hidden="true"></span>'
        "Demande en cours. Gardez cette page ouverte.</p></form>"
    )


def _date_input(value: str = "") -> str:
    return (f'<label>Né(e) le <input type="date" name="birth_date" value="{escape(value)}" min="1900-01-01" '
            f'max="{date.today().isoformat()}"></label>')


def _children_form(people: list[support.Child], year: int, query: str) -> str:
    items = "".join(
        f'<li><form class="run" method="post" action="/support/children/birth">{_hidden(year, query)}'
        f'<input type="hidden" name="child" value="{c.id}"><strong>{escape(c.name)}</strong> '
        f'{_date_input(c.birth_date or "")} <button>Enregistrer</button> '
        '<button formaction="/support/children/remove">Retirer</button></form></li>'
        for c in people
    )
    listing = f'<ul class="plain">{items}</ul>' if items else '<p class="muted">Aucun enfant pour l’instant.</p>'
    missing = any(not c.birth_date for c in people)
    return (
        f'<details class="panel"{"" if people and not missing else " open"}><summary>Enfants ({len(people)})</summary>{listing}'
        f'<form class="run" method="post" action="/support/children">{_hidden(year, query)}'
        f'<label>Prénom <input name="name" maxlength="{support.MAX_NAME}" required></label> {_date_input()} '
        "<button>Ajouter</button></form></details>"
    )


def _cell(value: object) -> str:
    """A text a spreadsheet must not take for a formula."""
    text = str(value or "")
    return "'" + text if text.startswith(("=", "+", "-", "@", "\t", "\r")) else text


def _decimal(cents: int) -> str:
    return f"{cents / 100:.2f}".replace(".", ",")


def _box_name(box: str | None) -> str:
    return {None: "à préciser", support.UNKNOWN_BOX: "à préciser", support.NO_BOX: "rien à déduire",
            "autres": "autres enfants majeurs (voir la notice)"}.get(box, box)


def _csv(people: list[support.Child], year: int) -> str:
    """For a French spreadsheet: semicolons, decimal commas. Three blocks: children, boxes, operations."""
    out = io.StringIO()
    write = csv.writer(out, delimiter=";").writerow
    write([f"Pensions alimentaires {year}", "Cases indicatives, à vérifier avec la notice"])
    write([])
    write(["Enfant", "Né(e) le", "Total retenu", "Case selon le Conseiller IA", "Explication du Conseiller IA"])
    for c in people:
        write([_cell(c.name), day(c.birth_date) if c.birth_date else "", _decimal(c.total_cents),
               _box_name(c.box) if c.box else "", _cell(c.box_reason)])
    write([])
    write(["Case", "Total retenu"])
    for box, cents in sorted(support.box_totals(people).items()):
        write([_box_name(box), _decimal(cents)])
    write([])
    write(["Enfant", "Date", "Opération", "Compte", "Part de l’enfant", "Montant de l’opération", "Case", "État",
           "Commentaire du Conseiller IA"])
    plan = support.box_plan(people)
    for c in people:
        for items, state in ((c.items, "retenue"), (c.proposed, "proposée, non comptée")):
            for i in items:
                write([_cell(c.name), day(i.date), _cell(i.label), _cell(i.account), _decimal(i.cents),
                       _decimal(-i.amount_cents), _box_name(support.box_of(plan, c, i.date)), state, _cell(i.reason)])
    return "\ufeff" + out.getvalue()  # the mark tells Excel the file is UTF-8


def _page(year: str | int | None = None, query: str = "", notice: str = "", status: int = 200,
          instruction: str = "", opened: str = "") -> HTMLResponse:
    query = query[:60] if query.strip() else ""
    with closing(connect()) as conn:
        known = support.years(conn)
        chosen = _year(year, known)
        people = support.recap(conn, chosen)
        sections = _proposals(people, chosen, query)
        if people:
            tied: dict[int, set[int]] = {}
            for child in people:
                for item in child.items:
                    tied.setdefault(item.transaction_id, set()).add(child.id)
            sections += "".join(_child_panel(c, people, tied, chosen, query, str(c.id) == opened) for c in people)
            sections += _candidates(conn, people, chosen, query)
    choices = "".join(
        f'<option value="{y}"{" selected" if y == chosen else ""}>{y}</option>' for y in (known or [chosen])
    )
    total = sum(c.total_cents for c in people)
    top = (
        '<form class="panel filters" method="get" action="/support">'
        f'<label>Année <select name="year">{choices}</select></label>'
        '<button>Afficher</button></form>'  # filters.js hides it and submits on change
    )
    recap = (
        f'<p class="panel">Total {chosen} : <strong>{euros(total)}</strong> pour {len(people)} enfant(s). '
        "<small>Pour reporter à la main : l’outil ne dépose rien et les cases sont indicatives. Gardez les justificatifs "
        "(jugement ou convention, relevés).</small><br>"
        f'<a href="/support/export.csv?year={chosen}">Télécharger le détail {chosen} (CSV)</a></p>'
        if people else ""
    )
    body = (
        f"{notice}{top}<h2>Pensions alimentaires</h2>{_children_form(people, chosen, query)}{recap}"
        f"{_boxes_panel(people, chosen)}"
        f"{_ask_form(chosen, instruction) if people else ''}{sections}"
        '<script src="/static/filters.js" defer></script><script src="/static/wait.js" defer></script>'
    )
    return HTMLResponse(page("Impôts", body, "/support"), status_code=status)


def _back(year: str, query: str, opened: str = "") -> Response:
    kept = {"year": year, "q": query, **({"open": opened} if opened else {})}
    return RedirectResponse("/support?" + urlencode(kept), status_code=303)


def _refused(text: str, year: str, query: str, status: int = 400) -> HTMLResponse:
    return _page(year, query, f'<p class="alert refused" role="alert">{escape(text)}</p>', status)


@router.get("/support", response_class=HTMLResponse)
def show(year: str = "", q: str = "", opened: str = Query("", alias="open")) -> HTMLResponse:
    return _page(year, q, opened=opened)


@router.get("/support/export.csv")
def export(year: str = "") -> Response:
    with closing(connect()) as conn:
        chosen = _year(year, support.years(conn))
        content = _csv(support.recap(conn, chosen), chosen)
    return Response(content, media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="pensions-{chosen}.csv"'})


@router.post("/support/children")
def add_child(name: str = Form(""), birth_date: str = Form(""), year: str = Form(""), q: str = Form("")) -> Response:
    with closing(connect()) as conn:
        error = support.add_child(conn, name, birth_date)
    return _refused(CHILD_ERRORS[error], year, q) if error else _back(year, q)


@router.post("/support/children/birth")
def set_birth_date(child: int = Form(0), birth_date: str = Form(""), year: str = Form(""), q: str = Form("")) -> Response:
    with closing(connect()) as conn:
        error = support.set_birth_date(conn, child, birth_date)
    return _refused(CHILD_ERRORS[error], year, q) if error else _back(year, q)


@router.post("/support/children/remove")
def remove_child(child: int = Form(0), year: str = Form(""), q: str = Form("")) -> Response:
    with closing(connect()) as conn:
        error = support.remove_child(conn, child)
    return _refused(CHILD_ERRORS[error], year, q) if error else _back(year, q)


NO_CHILD = "Cochez au moins un enfant."


@router.post("/support/assign")
def assign(tx: int = Form(0), child: list[int] = Form([]), year: str = Form(""), q: str = Form("")) -> Response:
    if not child:
        return _refused(NO_CHILD, year, q)
    with closing(connect()) as conn:
        done = support.assign(conn, tx, child)
    return _back(year, q) if done else _refused("Cette opération ou cet enfant n’existe plus.", year, q)


@router.post("/support/decide")
def decide(tx: int = Form(0), do: str = Form(""), child: list[int] = Form([]), year: str = Form(""),
           q: str = Form(""), opened: str = Form("", alias="open")) -> Response:
    if do in ("assign", "accept") and not child:
        return _refused(NO_CHILD, year, q)
    with closing(connect()) as conn:
        if do == "release":
            support.release(conn, tx)
        elif do == "assign":
            if not support.assign(conn, tx, child):
                return _refused("Cette opération ou cet enfant n’existe plus.", year, q)
        elif do in ("accept", "reject"):
            if not support.decide(conn, tx, do == "accept", child if do == "accept" else None):
                return _refused("Cette proposition ou cet enfant n’existe plus.", year, q)
        else:
            return _refused("Action inconnue.", year, q)
    return _back(year, q, opened)


@router.post("/support/ask", response_class=HTMLResponse)
def ask(year: str = Form(""), instruction: str = Form("")) -> HTMLResponse:
    def refused(text: str, status: int) -> HTMLResponse:
        return _page(year, "", f'<p class="alert refused" role="alert">{text}</p>', status, instruction)

    if not llm.configured():
        return refused("Conseiller IA non configuré.", 400)
    if not _running.acquire(blocking=False):  # a double click must not pay twice
        return refused("Une demande est déjà en cours.", 409)
    try:
        with closing(connect()) as conn:
            try:
                chosen = _year(year, support.years(conn))
                kept = support.ask(conn, llm.OpenAI(), chosen, instruction)
            except llm.LLMError:
                return refused("Le fournisseur du Conseiller IA n’a pas donné de réponse utilisable "
                               "(clé, modèle ou réseau à vérifier).", 502)
    finally:
        _running.release()
    text = f"{kept} proposition(s) à examiner." if kept else "Le Conseiller IA n’a rien trouvé de plus."
    return _page(year, "", f'<p class="notice" role="status">{text}</p>', instruction=instruction)
