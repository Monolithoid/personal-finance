"""The checks page: the findings of checks.py, the owner's decision on each, and the
opinion of the LLM on request."""

from __future__ import annotations

from contextlib import closing
from html import escape

from fastapi import APIRouter, Form
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from .. import checks, llm
from ..store import connect
from .french import day, euros
from .layout import page
from . import advisor

TITLES = {
    "double": "Doubles débits possibles",
    "increase": "Hausses",
    "missing": "Revenus attendus et absents",
    "unusual": "Montants inhabituels",
    "new": "Nouveaux bénéficiaires",
}
ADVICE = {checks.NORMAL: "normal", checks.VERIFY: "à vérifier"}
_running = advisor.RUNNING

router = APIRouter()


def _fact(f: checks.Finding) -> str:
    if f.kind == "double":
        return "le même jour qu’un débit identique" if not f.days else f"{f.days} j après un débit identique"
    if f.kind == "increase":
        return f"avant : {euros(f.usual_cents)}"
    if f.kind == "unusual":
        return f"d’habitude : {euros(f.usual_cents)}"
    if f.kind == "missing":
        return f"attendu, {f.days} j de retard à la dernière opération importée"
    return "jamais vu auparavant sur ce compte"


def _button(key: str, name: str, text: str) -> str:
    return f'<button name="{name}" value="{escape(key)}">{text}</button>'


def _row(f: checks.Finding) -> str:
    advice = ""
    if f.advice:
        advice = f'<br><small>Conseiller IA : {ADVICE[f.advice]}. {escape(f.note or "")}</small>'
    buttons = "" if f.verdict == checks.NORMAL else _button(f.key, "normal", "Normal")
    if f.verdict != checks.VERIFY:
        buttons += " " + _button(f.key, "verify", "À vérifier")
    if f.verdict:
        buttons += " " + _button(f.key, "reset", "Annuler")
    mark = ' class="differs"' if f.verdict == checks.VERIFY else ""
    tone = "pos" if f.amount_cents > 0 else "neg"
    return (
        f'<tr{mark}><td class="nowrap">{escape(day(f.on.isoformat()))}</td><td>{escape(f.account)}</td>'
        f"<td>{escape(f.label)}<br><small>{_fact(f)}</small>{advice}</td>"
        f'<td class="amount {tone}">{euros(f.amount_cents, plus=True)}</td><td class="nowrap">{buttons}</td></tr>'
    )


def _table(items: list[checks.Finding]) -> str:
    head = '<th>Date</th><th>Compte</th><th>Mouvement</th><th class="amount">Montant</th><th></th>'
    return (f'<div class="scroll"><table><thead><tr>{head}</tr></thead>'
            f'<tbody>{"".join(map(_row, items))}</tbody></table></div>')


def _ask_form(instruction: str) -> str:
    if not llm.configured():
        return '<p class="muted">Conseiller IA non configuré : seules les règles ci-dessous s’appliquent.</p>'
    return (
        '<form class="run" method="post" action="/checks/analyse" data-wait>'
        f'<p class="muted">Sont envoyés au modèle {escape(llm.model())} : les mouvements listés non jugés normaux '
        "(libellé aux chiffres et références masqués, pas les noms, montants, écarts en jours), votre profil et "
        "la consigne. Il donne un avis, il ne classe rien.</p>"
        '<label>Consigne (facultative) <textarea name="instruction" rows="2" '
        f'maxlength="{checks.MAX_INSTRUCTION}">\n{escape(instruction)}</textarea></label>'
        f'{advisor.reminder()}<p><button class="primary"{advisor.disabled()}>Demander l’analyse au Conseiller IA</button></p>'
        '<p class="wait" role="status" hidden><span class="spinner" aria-hidden="true"></span>'
        "Demande en cours. Gardez cette page ouverte.</p></form>"
    )


def _page(notice: str = "", status: int = 200, instruction: str = "", asked: bool = False) -> HTMLResponse:
    with closing(connect()) as conn:
        items = checks.findings(conn)
        said = checks.summary(conn)
    waiting = [f for f in items if f.verdict != checks.NORMAL]
    sections = ""
    for kind in checks.KINDS:
        group = [f for f in waiting if f.kind == kind]
        if group:
            sections += f'<section class="panel"><h2>{TITLES[kind]} ({len(group)})</h2>{_table(group)}</section>'
    if not sections:
        sections = '<p class="panel">Rien à regarder pour l’instant.</p>'
    normal = [f for f in items if f.verdict == checks.NORMAL]
    if normal:
        sections += f'<details class="panel"><summary>Jugés normaux ({len(normal)})</summary>{_table(normal)}</details>'
    opinion = ""
    if said:
        lines = "<br>".join(escape(said).split("\n"))
        opinion = f"<h2>Dernière analyse du Conseiller IA</h2><p>{lines}</p>"
    body = (
        f"{notice}"
        f'<p class="muted">Repérés par des règles fixes sur les {checks.RECENT_DAYS} derniers jours importés de chaque '
        "compte ; ceux marqués « à vérifier » restent listés. Une règle peut se tromper ou ne rien voir.</p>"
        f'<form class="decide" method="post" action="/checks">{sections}</form>'
        f'<details class="panel"{" open" if asked else ""}><summary>Demander l’avis du Conseiller IA</summary>'
        f"{_ask_form(instruction)}{opinion}</details>"
        '<script src="/static/wait.js" defer></script>'
    )
    return HTMLResponse(page("Vérifications", body, "/checks"), status_code=status)


@router.get("/checks", response_class=HTMLResponse)
def show() -> HTMLResponse:
    return _page()


@router.post("/checks")
def decide(normal: str = Form(""), verify: str = Form(""), reset: str = Form("")) -> Response:
    key, verdict = (normal, checks.NORMAL) if normal else (verify, checks.VERIFY) if verify else (reset, None)
    with closing(connect()) as conn:
        if not key or not checks.mark(conn, key, verdict):
            return _page('<p class="alert refused" role="alert">Ce mouvement n’est plus listé.</p>', 400)
    return RedirectResponse("/checks", status_code=303)


@router.post("/checks/analyse", response_class=HTMLResponse)
def analyse(instruction: str = Form("")) -> HTMLResponse:
    def refused(text: str, status: int) -> HTMLResponse:
        return _page(f'<p class="alert refused" role="alert">{text}</p>', status, instruction, asked=True)

    if not llm.configured():
        return refused("Conseiller IA non configuré.", 400)
    if advisor.exhausted():
        return refused(advisor.EXHAUSTED, 429)
    if not _running.acquire(blocking=False):  # a double click must not pay twice
        return refused("Une demande est déjà en cours.", 409)
    try:
        with closing(connect()) as conn:
            try:
                done = checks.analyse(conn, advisor.Metered(), instruction)
            except llm.LLMError:
                return refused("Le fournisseur du Conseiller IA n’a pas donné de réponse utilisable "
                               "(clé, modèle ou réseau à vérifier).", 502)
    finally:
        _running.release()
    text = f"Analyse reçue : un avis sur {done} mouvements." if done else "Aucun avis reçu sur un mouvement."
    return _page(f'<p class="notice" role="status">{text}</p>', instruction=instruction, asked=True)
