"""The child support page: the children, what was paid for each in a year, operations that may
belong to it, and the proposals of the LLM on request. Only what the owner confirms is added up."""

from __future__ import annotations

import threading
from contextlib import closing
from datetime import date
from html import escape
from urllib.parse import urlencode

from fastapi import APIRouter, Form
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
}

router = APIRouter()


def _year(value: str | int | None, known: list[int]) -> int:
    try:
        year = int(value)
    except (TypeError, ValueError):
        year = 0
    return year if year in known else (known[0] if known else date.today().year)


def _hidden(year: int, query: str = "") -> str:
    return f'<input type="hidden" name="year" value="{year}"><input type="hidden" name="q" value="{escape(query)}">'


def _item_row(item: support.Item, year: int, query: str, buttons: str) -> str:
    shared = "" if item.cents == -item.amount_cents else f" <small>(part de {euros(item.amount_cents)})</small>"
    why = f"<br><small>LLM : {escape(item.reason)}</small>" if item.reason else ""
    return (
        f'<tr><td class="nowrap">{escape(day(item.date))}</td><td>{escape(item.label)}{why}</td>'
        f'<td class="amount">{euros(item.cents)}{shared}</td>'
        f'<td class="nowrap"><form method="post" action="/support/decide">{_hidden(year, query)}'
        f'<input type="hidden" name="tx" value="{item.transaction_id}">{buttons}</form></td></tr>'
    )


def _table(rows: str) -> str:
    return ('<div class="scroll"><table><thead><tr><th>Date</th><th>Opération</th><th class="amount">Payé</th>'
            f"<th></th></tr></thead><tbody>{rows}</tbody></table></div>")


def _child_panel(child: support.Child, year: int, query: str) -> str:
    detach = '<button name="do" value="release">Détacher</button>'
    rows = "".join(_item_row(i, year, query, detach) for i in child.items)
    body = _table(rows) if rows else '<p class="muted">Rien de rattaché pour cette année.</p>'
    return (
        f'<section class="panel"><h2>{escape(child.name)} <span class="amount">{euros(child.total_cents)}</span></h2>'
        f"{body}</section>"
    )


def _proposals(people: list[support.Child], year: int, query: str) -> str:
    seen: dict[int, tuple[support.Item, list[str]]] = {}
    for child in people:
        for item in child.proposed:
            seen.setdefault(item.transaction_id, (item, []))[1].append(child.name)
    if not seen:
        return ""
    accept = '<button class="primary" name="do" value="accept">Retenir</button> <button name="do" value="reject">Écarter</button>'
    rows = ""
    for item, names in sorted(seen.values(), key=lambda p: (p[0].date, p[0].transaction_id)):
        for_whom = "tous les enfants" if len(names) == len(people) > 1 else ", ".join(names)
        full = support.Item(item.transaction_id, item.date, f"{item.label} → {for_whom}", item.account,
                            -item.amount_cents, item.amount_cents, item.reason)
        rows += _item_row(full, year, query, accept)
    return (f'<section class="panel"><h2>Propositions du LLM ({len(seen)})</h2>'
            '<p class="muted">Pas comptées tant que vous ne les retenez pas.</p>'
            f"{_table(rows)}</section>")


def _candidates(conn, people: list[support.Child], year: int, query: str) -> str:
    found = support.candidates(conn, year, query)
    title = "Opérations contenant « " + escape(query) + " »" if query else "Opérations à regarder"
    if found:
        options = "".join(f'<option value="{c.id}">{escape(c.name)}</option>' for c in people)
        if len(people) > 1:
            options += '<option value="all">Tous les enfants</option>'
        rows = "".join(
            f'<tr><td class="nowrap">{escape(day(r["date"]))}</td><td>{escape(r["label"])}</td>'
            f'<td class="amount">{euros(-r["amount_cents"])}</td>'
            f'<td class="nowrap"><form method="post" action="/support/assign">{_hidden(year, query)}'
            f'<input type="hidden" name="tx" value="{r["id"]}">'
            f'<select name="child" aria-label="Enfant">{options}</select> <button>Rattacher</button></form></td></tr>'
            for r in found
        )
        table = _table(rows)
    else:
        table = '<p class="muted">Aucune opération.</p>'
    note = ("" if query else '<p class="muted">Ressemblent à une opération déjà rattachée, ou contiennent « pension ». '
            "Cherchez un libellé pour en voir d’autres.</p>")
    search = (
        '<form class="run" method="get" action="/support"><input type="hidden" name="year" '
        f'value="{year}"><label>Chercher dans les libellés <input name="q" value="{escape(query)}" maxlength="60"></label> '
        '<button>Chercher</button></form>'
    )
    return f'<section class="panel"><h2>{title}</h2>{note}{search}{table}</section>'


def _ask_form(year: int, instruction: str) -> str:
    if not llm.configured():
        return '<p class="muted">Aucune clé LLM configurée : seules les suggestions par règles sont affichées.</p>'
    return (
        '<form class="panel run" method="post" action="/support/ask" data-wait>'
        f'<input type="hidden" name="year" value="{year}">'
        f'<p class="muted">Sont envoyés au modèle {escape(llm.model())} : les prénoms des enfants, vos opérations '
        "de l’année non encore rattachées (date, libellé aux chiffres et références masqués, montant, les plus gros "
        "d’abord), celles déjà rattachées, votre profil et la consigne. Il propose, vous décidez.</p>"
        '<label>Consigne (facultative) <textarea name="instruction" rows="2" '
        f'maxlength="{support.MAX_INSTRUCTION}">\n{escape(instruction)}</textarea></label>'
        '<p><button class="primary">Retrouver les oublis avec le LLM</button></p>'
        '<p class="wait" role="status" hidden><span class="spinner" aria-hidden="true"></span>'
        "Demande en cours. Gardez cette page ouverte.</p></form>"
    )


def _children_form(people: list[support.Child], year: int, query: str) -> str:
    items = "".join(
        f'<li>{escape(c.name)} <form class="inline" method="post" action="/support/children/remove">{_hidden(year, query)}'
        f'<input type="hidden" name="child" value="{c.id}"><button>Retirer</button></form></li>'
        for c in people
    )
    listing = f'<ul class="plain">{items}</ul>' if items else '<p class="muted">Aucun enfant pour l’instant.</p>'
    return (
        f'<details class="panel"{"" if people else " open"}><summary>Enfants ({len(people)})</summary>{listing}'
        f'<form class="run" method="post" action="/support/children">{_hidden(year, query)}'
        f'<label>Prénom <input name="name" maxlength="{support.MAX_NAME}" required></label> <button>Ajouter</button></form>'
        "</details>"
    )


def _page(year: str | int | None = None, query: str = "", notice: str = "", status: int = 200,
          instruction: str = "") -> HTMLResponse:
    query = " ".join(query.split())[:60]
    with closing(connect()) as conn:
        known = support.years(conn)
        chosen = _year(year, known)
        people = support.recap(conn, chosen)
        sections = _proposals(people, chosen, query)
        if people:
            sections += "".join(_child_panel(c, chosen, query) for c in people)
            sections += _candidates(conn, people, chosen, query)
    choices = "".join(
        f'<option value="{y}"{" selected" if y == chosen else ""}>{y}</option>' for y in (known or [chosen])
    )
    total = sum(c.total_cents for c in people)
    top = (
        '<form class="panel filters" method="get" action="/support">'
        f'<label>Année <select name="year">{choices}</select></label>'
        '<noscript><button>Afficher</button></noscript></form>'
    )
    recap = (
        f'<p class="panel">Total {chosen} : <strong>{euros(total)}</strong> pour {len(people)} enfant(s). '
        "<small>Pour reporter à la main : l’outil ne dépose rien et ne conseille pas fiscalement. Gardez les justificatifs "
        "(jugement ou convention, relevés).</small></p>"
        if people else ""
    )
    body = (
        f"{notice}{top}{_children_form(people, chosen, query)}{recap}"
        f"{_ask_form(chosen, instruction) if people else ''}{sections}"
        '<script src="/static/filters.js" defer></script><script src="/static/wait.js" defer></script>'
    )
    return HTMLResponse(page("Pensions", body, "/support"), status_code=status)


def _back(year: str, query: str) -> Response:
    return RedirectResponse("/support?" + urlencode({"year": year, "q": query}), status_code=303)


def _refused(text: str, year: str, query: str, status: int = 400) -> HTMLResponse:
    return _page(year, query, f'<p class="alert refused" role="alert">{escape(text)}</p>', status)


@router.get("/support", response_class=HTMLResponse)
def show(year: str = "", q: str = "") -> HTMLResponse:
    return _page(year, q)


@router.post("/support/children")
def add_child(name: str = Form(""), year: str = Form(""), q: str = Form("")) -> Response:
    with closing(connect()) as conn:
        error = support.add_child(conn, name)
    return _refused(CHILD_ERRORS[error], year, q) if error else _back(year, q)


@router.post("/support/children/remove")
def remove_child(child: int = Form(0), year: str = Form(""), q: str = Form("")) -> Response:
    with closing(connect()) as conn:
        error = support.remove_child(conn, child)
    return _refused(CHILD_ERRORS[error], year, q) if error else _back(year, q)


@router.post("/support/assign")
def assign(tx: int = Form(0), child: str = Form(""), year: str = Form(""), q: str = Form("")) -> Response:
    with closing(connect()) as conn:
        done = support.assign(conn, tx, None if child == "all" else int(child) if child.isdigit() else 0)
    return _back(year, q) if done else _refused("Cette opération ou cet enfant n’existe plus.", year, q)


@router.post("/support/decide")
def decide(tx: int = Form(0), do: str = Form(""), year: str = Form(""), q: str = Form("")) -> Response:
    with closing(connect()) as conn:
        if do == "release":
            support.release(conn, tx)
        elif do in ("accept", "reject"):
            if not support.decide(conn, tx, do == "accept"):
                return _refused("Cette proposition n’existe plus.", year, q)
        else:
            return _refused("Action inconnue.", year, q)
    return _back(year, q)


@router.post("/support/ask", response_class=HTMLResponse)
def ask(year: str = Form(""), instruction: str = Form("")) -> HTMLResponse:
    def refused(text: str, status: int) -> HTMLResponse:
        return _page(year, "", f'<p class="alert refused" role="alert">{text}</p>', status, instruction)

    if not llm.configured():
        return refused("Aucune clé LLM configurée.", 400)
    if not _running.acquire(blocking=False):  # a double click must not pay twice
        return refused("Une demande est déjà en cours.", 409)
    try:
        with closing(connect()) as conn:
            try:
                chosen = _year(year, support.years(conn))
                kept = support.ask(conn, llm.OpenAI(), chosen, instruction)
            except llm.LLMError:
                return refused("Le fournisseur LLM n’a pas donné de réponse utilisable "
                               "(clé, modèle ou réseau à vérifier).", 502)
    finally:
        _running.release()
    text = f"{kept} proposition(s) à examiner." if kept else "Le LLM n’a rien trouvé de plus."
    return _page(year, "", f'<p class="notice" role="status">{text}</p>', instruction=instruction)
