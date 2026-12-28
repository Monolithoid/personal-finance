"""The tax page: child support (the children, what was paid for each in a year, operations that may
belong to it), other things that may be reported, and on request the proposals of the LLM. Only what the
owner confirms is added up."""

from __future__ import annotations

import csv
import io
from contextlib import closing
from datetime import date
from html import escape
from urllib.parse import urlencode

from fastapi import APIRouter, Form, Query
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from .. import llm, support, taxes
from ..store import connect
from .french import day, euros
from .layout import page
from . import advisor

_running = advisor.RUNNING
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


def _received_rows(rows, year: int, buttons: list[tuple[str, str]]) -> str:
    def line(r) -> str:
        reason = f'<br><small>{escape(r["reason"])}</small>' if r["status"] == support.PROPOSED and r["reason"] else ""
        choices = "".join(f'<button name="do" value="{do}">{text}</button> ' for do, text in buttons)
        return (f'<tr><td class="nowrap">{escape(day(r["date"]))}</td><td>{escape(r["label"])}{reason}</td>'
                f'<td class="amount">{euros(r["amount_cents"])}</td>'
                f'<td><form method="post" action="/support/received">{_hidden(year)}'
                f'<input type="hidden" name="tx" value="{r["id"]}">{choices}</form></td></tr>')

    return _table("".join(line(r) for r in rows))


def _received(conn, year: int, query: str) -> str:
    """Child support paid to the person signed in: what they keep, and where to report it."""
    kept = support.received(conn, year)
    others = support.received_candidates(conn, year, query)
    proposed = support.received(conn, year, support.PROPOSED)
    waiting = ""
    if proposed:
        waiting = (f'<section class="panel"><h3>Propositions du Conseiller IA ({len(proposed)})</h3>'
                   '<p class="muted">Pas comptées tant que vous ne les retenez pas.</p>'
                   f'{_received_rows(proposed, year, [("keep", "Retenir"), ("reject", "Écarter")])}</section>')
    total = sum(r["amount_cents"] for r in kept)
    listed = _received_rows(kept, year, [("drop", "Retirer")]) if kept else '<p class="muted">Aucune retenue.</p>'
    found = (_received_rows(others, year, [("keep", "C’est une pension")]) if others
             else '<p class="muted">Aucune opération. Cherchez par le nom de la personne qui verse.</p>')
    return (
        '<h2 id="received">Pensions alimentaires reçues</h2>'
        f'<section class="panel"><p>Total {year} repéré sur vos comptes : <strong>{euros(total)}</strong></p>'
        "<ul><li>Vous faites votre propre déclaration : case <strong>1AO</strong>.</li>"
        "<li>Vous êtes rattaché au foyer d’un parent : c’est ce parent qui la déclare (1CO ou 1DO si elle vous est "
        "versée directement, 1AO ou 1BO si elle lui est versée).</li></ul>"
        '<p class="muted">Le montant à déclarer est celui que la personne qui verse déduit : demandez-le-lui. Il peut '
        "comprendre des dépenses payées directement pour vous, absentes de vos comptes, et il est plafonné pour un "
        "enfant majeur. Il n’est jamais prérempli ; l’abattement de 10 % est appliqué automatiquement.</p>"
        f"{listed}</section>{waiting}"
        '<section class="panel"><h3>Ajouter une pension reçue</h3>'
        f'<form class="run" method="get" action="/support#received"><input type="hidden" name="year" value="{year}">'
        f'<label>Chercher dans les libellés <input name="r" value="{escape(query)}" maxlength="60"></label> '
        f"<button>Chercher</button></form>{found}</section>"
    )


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


LEAD_NAMES = {  # title, condition to check
    "donation_aid": ("Dons d’aide aux personnes en difficulté", "Reçu fiscal de l’organisme. Selon la date du don, "
                     "la notice peut prévoir une autre case (7UQ pour fin 2025)."),
    "donation": ("Autres dons", "Reçu fiscal de l’organisme."),
    "home_services": ("Emploi à domicile", "Salaires et charges, ou factures d’un organisme déclaré ; les aides "
                      "reçues se déclarent à part (7DR). Avec le CESU, le montant est souvent prérempli."),
    "childcare": ("Garde de jeunes enfants hors du domicile", "Enfant à charge de moins de 6 ans ; aides à déduire. "
                  "Une case par enfant (7GA, 7GB, 7GC)."),
    "schooling": ("Enfants scolarisés", "Nombre d’enfants à votre charge au collège (7EA), au lycée (7EC) ou dans "
                  "le supérieur (7EF) au 31 décembre. Rien à ce titre pour un enfant qui n’est pas à charge."),
    "union": ("Cotisations syndicales", "Attestation du syndicat. Rien si vous déclarez vos frais réels."),
    "retirement": ("Épargne retraite (PER)", "Versements volontaires, dans la limite du plafond de l’avis d’impôt."),
    "dependency": ("Hébergement d’une personne dépendante", "Hors soins, aides déduites."),
    "work_expenses": ("Frais réels", "Remplacent l’abattement de 10 % : à ne choisir que s’ils le dépassent. "
                      "Seule la part professionnelle compte, détail à joindre."),
}


def _operations(items: list[taxes.Operation], last: str) -> str:
    """Rows of a lead; `last` is the cell holding the box or button, with {id} for the operation."""
    rows = "".join(
        f'<tr><td class="nowrap">{escape(day(i.date))}</td><td>{escape(i.label)}</td>'
        f'<td class="amount">{euros(i.cents)}</td><td class="nowrap">{last.format(id=i.transaction_id)}</td></tr>'
        for i in items
    )
    return _table(rows)


def _lead(lead: taxes.Lead, year: int, query: str) -> str:
    kind = taxes.KINDS[lead.kind]
    name, condition = LEAD_NAMES[lead.kind]
    total = f' — <span class="amount">{euros(lead.total_cents)}</span> retenus' if lead.items else ""
    waiting = f" <small>({len(lead.proposed)} à examiner)</small>" if lead.proposed else ""
    why = f"<p><strong>Conseiller IA :</strong> {escape(lead.reason)}</p>" if lead.reason else ""
    body = f'<p class="muted">{condition}</p>{why}'
    if lead.proposed:
        seen = "".join(f'<input type="hidden" name="seen" value="{i.transaction_id}">' for i in lead.proposed)
        tick = '<input type="checkbox" name="tx" value="{id}" aria-label="Retenir" checked>'
        body += (f'<form method="post" action="/support/leads">{_hidden(year, query)}{seen}'
                 f"{_operations(lead.proposed, tick)}"
                 '<p><button class="primary" name="do" value="keep">Retenir les cochées, écarter les autres</button> '
                 '<button name="do" value="reject">Tout écarter</button></p></form>')
    if lead.items:
        remove = '<button name="release" value="{id}">Retirer</button>'
        body += (f'<form method="post" action="/support/leads">{_hidden(year, query)}'
                 f"{_operations(lead.items, remove)}</form>")
    return (f'<details class="panel"{" open" if lead.proposed else ""}><summary>{name} — case {kind.box}{total}{waiting}'
            f"</summary>{body}</details>")


def _leads_section(summary: str, found: list[taxes.Lead], year: int, query: str) -> str:
    said = f'<p class="panel"><strong>Conseiller IA :</strong> {escape(summary)}</p>' if summary else ""
    if not said and not found:
        said = '<p class="muted">Demandez au Conseiller IA pour repérer d’autres dépenses à déclarer.</p>'
    note = ('<p class="muted">Montants payés d’après vos comptes seulement : plafonds, taux et aides reçues ne '
            "sont pas appliqués.</p>" if found else "")
    return f"<h2>Autres pistes à déclarer</h2>{said}{note}" + "".join(_lead(lead, year, query) for lead in found)


def _ask_form(year: int, instruction: str) -> str:
    if not llm.configured():
        return '<p class="muted">Conseiller IA non configuré : seules les suggestions de pensions par règles sont affichées.</p>'
    return (
        '<form class="run" method="post" action="/support/ask" data-wait>'
        f'<input type="hidden" name="year" value="{year}">'
        f'<p class="muted">Sont envoyés au modèle {escape(llm.model())} : les prénoms et dates de naissance des '
        "enfants, vos dépenses et vos rentrées de l’année (libellés aux chiffres et références masqués, dates, montants, "
        "les plus grosses d’abord), les pensions déjà rattachées ou retenues, votre profil et la consigne. Il propose, vous "
        "décidez. Précisez votre situation dans « Réglages » ou la consigne : garde des enfants, emploi, "
        "logement.</p>"
        '<label>Consigne (facultative) <textarea name="instruction" rows="2" '
        f'maxlength="{support.MAX_INSTRUCTION}">\n{escape(instruction)}</textarea></label>'
        f'{advisor.reminder()}<p><button class="primary"{advisor.disabled()}>Demander au Conseiller IA : pensions et autres déductions</button></p>'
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


def _csv(people: list[support.Child], year: int, summary: str, found: list[taxes.Lead], got: list) -> str:
    """For a French spreadsheet: semicolons, decimal commas. Child support (children, boxes, operations),
    then the other leads."""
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
    write([])
    write(["Autres pistes à déclarer", _cell(summary)])
    write(["Piste", "Case", "Total retenu", "Explication du Conseiller IA"])
    for lead in found:
        kind = taxes.KINDS[lead.kind]
        write([LEAD_NAMES[lead.kind][0], kind.box, _decimal(lead.total_cents) if kind.summed else "",
               _cell(lead.reason)])
    write([])
    write(["Piste", "Date", "Opération", "Compte", "Montant", "Case", "État"])
    for lead in found:
        for items, state in ((lead.items, "retenue"), (lead.proposed, "proposée, non comptée")):
            for i in items:
                write([LEAD_NAMES[lead.kind][0], day(i.date), _cell(i.label), _cell(i.account), _decimal(i.cents),
                       taxes.KINDS[lead.kind].box, state])
    write([])
    write(["Pensions alimentaires reçues", "Case 1AO sur votre propre déclaration",
           _decimal(sum(r["amount_cents"] for r in got))])
    write(["Date", "Opération", "Compte", "Montant"])
    for r in got:
        write([day(r["date"]), _cell(r["label"]), _cell(r["account"]), _decimal(r["amount_cents"])])
    return "\ufeff" + out.getvalue()  # the mark tells Excel the file is UTF-8


def _page(year: str | int | None = None, query: str = "", notice: str = "", status: int = 200,
          instruction: str = "", opened: str = "", received_query: str = "", asked: bool = False) -> HTMLResponse:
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
        paid = sections
        others = _received(conn, chosen, received_query[:60] if received_query.strip() else "")
        others += _leads_section(taxes.summary(conn, chosen), taxes.leads(conn, chosen), chosen, query)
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
        "(jugement ou convention, relevés).</small></p>"
        if people else ""
    )
    export = f'<p><a href="/support/export.csv?year={chosen}">Télécharger le détail {chosen} (CSV)</a></p>'
    children = _children_form(people, chosen, query)
    needed = not people or any(not c.birth_date for c in people)  # unfolded, and then first
    body = (
        f"{notice}{top}<h2>Pensions alimentaires versées</h2>{children if needed else ''}{recap}{paid}"
        f"{_boxes_panel(people, chosen)}{'' if needed else children}{others}"
        f'<details class="panel"{" open" if asked else ""}><summary>Demander au Conseiller IA</summary>'
        f"{_ask_form(chosen, instruction)}</details>"
        f'<details class="panel"><summary>Exporter</summary>{export}</details>'
        '<script src="/static/filters.js" defer></script><script src="/static/wait.js" defer></script>'
    )
    return HTMLResponse(page("Impôts", body, "/support"), status_code=status)


def _back(year: str, query: str, opened: str = "") -> Response:
    kept = {"year": year, "q": query, **({"open": opened} if opened else {})}
    return RedirectResponse("/support?" + urlencode(kept), status_code=303)


def _refused(text: str, year: str, query: str, status: int = 400) -> HTMLResponse:
    return _page(year, query, f'<p class="alert refused" role="alert">{escape(text)}</p>', status)


@router.get("/support", response_class=HTMLResponse)
def show(year: str = "", q: str = "", r: str = "", opened: str = Query("", alias="open")) -> HTMLResponse:
    return _page(year, q, opened=opened, received_query=r)


@router.post("/support/received")
def decide_received(tx: int = Form(0), do: str = Form(""), year: str = Form("")) -> Response:
    with closing(connect()) as conn:
        if do == "drop":
            support.drop_received(conn, tx)
        elif do not in ("keep", "reject") or not (support.keep_received if do == "keep" else support.reject_received)(conn, tx):
            return _refused("Cette opération n’existe plus.", year, "")
    return RedirectResponse("/support?" + urlencode({"year": year}) + "#received", status_code=303)


@router.get("/support/export.csv")
def export(year: str = "") -> Response:
    with closing(connect()) as conn:
        chosen = _year(year, support.years(conn))
        content = _csv(support.recap(conn, chosen), chosen, taxes.summary(conn, chosen), taxes.leads(conn, chosen),
                       support.received(conn, chosen))
    return Response(content, media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="impots-{chosen}.csv"'})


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


@router.post("/support/leads")
def leads(do: str = Form(""), tx: list[int] = Form([]), seen: list[int] = Form([]), release: int = Form(0),
          year: str = Form(""), q: str = Form("")) -> Response:
    with closing(connect()) as conn:
        if release:
            taxes.release(conn, release)
        elif do in ("keep", "reject"):
            kept = set(tx) & set(seen) if do == "keep" else set()
            if not taxes.decide(conn, kept, set(seen) - kept):
                return _refused("Ces propositions n’existent plus.", year, q)
        else:
            return _refused("Action inconnue.", year, q)
    return _back(year, q)


@router.post("/support/ask", response_class=HTMLResponse)
def ask(year: str = Form(""), instruction: str = Form("")) -> HTMLResponse:
    def refused(text: str, status: int) -> HTMLResponse:
        return _page(year, "", f'<p class="alert refused" role="alert">{text}</p>', status, instruction, asked=True)

    if not llm.configured():
        return refused("Conseiller IA non configuré.", 400)
    if advisor.exhausted():
        return refused(advisor.EXHAUSTED, 429)
    if not _running.acquire(blocking=False):  # a double click must not pay twice
        return refused("Une demande est déjà en cours.", 409)
    try:
        with closing(connect()) as conn:
            chosen = _year(year, support.years(conn))
            failed = "Le fournisseur du Conseiller IA n’a pas donné de réponse utilisable (clé, modèle ou réseau à vérifier)."
            client = advisor.Metered()  # one click, one request
            try:
                kept = support.ask(conn, client, chosen, instruction)
            except llm.LLMError:
                return refused(failed, 502)
            try:
                kept += taxes.ask(conn, client, chosen, instruction)
            except llm.LLMError:
                return refused(failed + " L’analyse des pensions est enregistrée, pas celle des autres déductions.", 502)
            try:
                kept += support.ask_received(conn, client, chosen, instruction)
            except llm.LLMError:
                return refused(failed + " Le reste est enregistré, pas la recherche des pensions reçues.", 502)
    finally:
        _running.release()
    text = f"{kept} opération(s) proposée(s), à examiner." if kept else "Aucune nouvelle opération proposée."
    return _page(year, "", f'<p class="notice" role="status">{text}</p>', instruction=instruction, asked=True)
