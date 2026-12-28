"""The advice page: a purchase or a subscription weighed by advice.py, the opinion of the
LLM on request, and the monthly targets of the owner."""

from __future__ import annotations

import json
from contextlib import closing
from html import escape

from fastapi import APIRouter, Form
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from .. import advice, llm, service
from ..money import parse_amount_auto
from ..store import connect
from .categories import Palette
from .french import day, euros, month
from .layout import page
from . import advisor

_running = advisor.RUNNING

router = APIRouter()

_SENT = (
    "solde, carte à débiter, estimations, totaux par mois (nommés) et par catégorie, opérations récurrentes (avec la survie administrative) "
    f"et les {advice.MAX_LABELS} libellés les plus lourds des mois complets, avec leur total "
    "(chiffres et références masqués, pas les noms). Avec une demande ou une consigne, un premier appel "
    f"envoie la liste des libellés des {advice.HISTORY_MONTHS} derniers mois pour repérer ceux concernés ; "
    "leurs totaux par semaine et par mois et leurs dernières opérations datées sont alors envoyés aussi"
)


def amount(text: str) -> int | None:
    """What the owner typed, in cents; None when empty. ValueError if not an amount."""
    text = text.replace("€", "").strip()
    if not text:
        return None
    cents = parse_amount_auto(text)
    if not 0 <= cents <= advice.MAX_CENTS:
        raise ValueError("amount out of range")
    return cents


def typed(cents: int | None) -> str:
    return "" if cents is None else f"{cents // 100},{cents % 100:02d}"


def _figure(title: str, cents: int | None, note: str) -> str:
    value = "inconnu" if cents is None else euros(cents)
    return (f'<div class="panel card"><strong>{title}</strong><span class="figure">{value}</span>'
            f"<small>{note}</small></div>")


def savable_card(s: advice.Situation) -> str:
    """The estimate of what can be put into savings at the end of the month."""
    found = s.savable_cents
    if found is None:
        return _figure("Épargne possible en fin de mois", None, "il faut un solde connu et un mois complet importé")
    note = "solde estimé à cette date, dépenses courantes comprises, moins la marge"
    if found < s.savings_cents:
        note += (f". Il manque {euros(s.savings_cents - found)} pour épargner {euros(s.savings_cents)}"
                 if s.savings_cents else f". Il manque {euros(-found)} pour garder la marge")
    elif s.savings_cents:
        note += f". L’épargne prévue de {euros(s.savings_cents)} est couverte"
    return _figure(f"Épargne possible au {day(s.month_end.isoformat())}", max(found, 0), note)


def _answers(s: advice.Situation, price: int | None, monthly: int | None) -> str:
    """What the code says of the purchase and the subscription asked about."""
    said = []
    if (price is not None or monthly is not None) and s.spare_cents is None:
        said.append("Pas assez de données : il faut un solde connu et au moins un mois complet.")
    elif price is not None:
        found = advice.purchase(s, price)
        if found.now:
            said.append(f"Achat de {euros(price)} : possible maintenant, il resterait {euros(s.spare_cents - price)} "
                        "au-delà de la marge et de l’épargne prévue.")
        elif found.months is None:
            said.append(f"Achat de {euros(price)} : pas à ce rythme, un mois habituel ne laisse rien à mettre de côté.")
        else:
            kept = f" dont {euros(s.savings_cents)} épargnés" if s.savings_cents else ""
            said.append(f"Achat de {euros(price)} : dans environ {found.months} mois, si chaque mois laisse "
                        f"{euros(s.left_cents)}{kept}.")
    if monthly is not None and s.spare_cents is not None:
        after = advice.subscription(s, monthly)
        verdict = "il rentre" if after >= 0 else "il ne rentre pas"
        kept = " après l’épargne prévue" if s.savings_cents else ""
        said.append(f"Abonnement de {euros(monthly)} par mois : {verdict}, un mois habituel laisserait{kept} "
                    f"{euros(after, plus=True)} (soit {euros(monthly * 12)} par an).")
    return "".join(f'<p class="notice" role="status">{line}</p>' for line in said)


def _period(months: list[dict]) -> str:
    if not months:
        return "Aucun mois complet importé pour l’instant."
    count = len(months)
    return (f"Fondé sur {count} mois complet{'s' if count > 1 else ''}, de {month(months[0]['month'])} "
            f"à {month(months[-1]['month'])} (au plus {advice.MONTHS}).")


def _review(months: list[dict], focus: str) -> str:
    """Advice without any question."""
    if not llm.configured():
        return ""
    return (
        '<form class="panel run" method="post" action="/advice/ask" data-wait><h2>Un conseil sans question</h2>'
        f"<p>Le Conseiller IA passe en revue votre situation : ce qui mérite attention, et quoi faire. {_period(months)}</p>"
        f'<p class="muted">Au modèle {escape(llm.model())} sont envoyés : {_SENT}, votre profil et la consigne.</p>'
        '<label>Consigne (facultative) <textarea name="focus" rows="2" '
        f'maxlength="{advice.MAX_INSTRUCTION}">\n{escape(focus)}</textarea></label>'
        f'{advisor.reminder()}<p><button class="primary"{advisor.disabled()}>Me conseiller</button></p>'
        '<p class="wait" role="status" hidden><span class="spinner" aria-hidden="true"></span>'
        "Demande en cours. Gardez cette page ouverte.</p></form>"
    )


def _question(price: str, monthly: str, instruction: str) -> str:
    ai = '<p class="muted">Conseiller IA non configuré : seul le calcul est disponible.</p>'
    if llm.configured():
        ai = (
            f'<p class="muted">Au modèle {escape(llm.model())} sont envoyés : {_SENT}, votre profil et la consigne.</p>'
            '<label>Consigne (facultative) <textarea name="instruction" rows="2" '
            f'maxlength="{advice.MAX_INSTRUCTION}">\n{escape(instruction)}</textarea></label>'
        )
    button = (f'<button class="primary" formaction="/advice/ask"{advisor.disabled()}>Demander conseil au Conseiller IA</button>'
              if llm.configured() else "")
    return (
        f'<form class="panel run" method="post" action="/advice"{" data-wait" if llm.configured() else ""}><h2>Une question</h2>'
        f'<label>Prix d’un achat envisagé (€) <input name="price" inputmode="decimal" value="{escape(price)}"></label>'
        '<label>Prix mensuel d’un abonnement envisagé (€) '
        f'<input name="monthly" inputmode="decimal" value="{escape(monthly)}"></label>'
        f"{ai}{advisor.reminder() if llm.configured() else ''}<p><button>Calculer</button> {button}</p>"
        '<p class="wait" role="status" hidden><span class="spinner" aria-hidden="true"></span>'
        "Demande en cours. Gardez cette page ouverte.</p></form>"
    )


def _targets(lines: list[advice.Line], latest: str | None, palette: Palette) -> str:
    if not lines:
        return '<p class="panel">Les objectifs demandent au moins un mois complet de dépenses classées.</p>'
    rows = ""
    for line in lines:
        over = line.target_cents is not None and line.spent_cents > line.target_cents
        proposal = ""
        if line.proposed_cents is not None:
            value = escape(json.dumps([line.category, line.proposed_cents]))
            proposal = (
                f"<strong>{euros(line.proposed_cents)}</strong> <small>soit {euros(line.saving_cents)} économisés "
                f'par mois. {escape(line.reason or "")}</small><br><button name="adopt" value="{value}">Adopter</button> '
                f'<button name="dismiss" value="{value}">Écarter</button>'
            )
        state = "<br><small>objectif dépassé</small>" if over else ""
        rows += (
            f'<tr{" class=differs" if over else ""}><td><span class="pill">{palette.dot(line.category)}'
            f'{escape(line.category)}</span></td>'
            f'<td class="amount">{euros(line.usual_cents)}</td><td class="amount">{euros(line.spent_cents)}{state}</td>'
            f'<td><input type="hidden" name="category" value="{escape(line.category)}">'
            f'<input type="hidden" name="was" value="{typed(line.target_cents)}">'
            f'<input name="target" inputmode="decimal" size="9" aria-label="Objectif : {escape(line.category)}" '
            f'value="{typed(line.target_cents)}"></td><td>{proposal}</td></tr>'
        )
    total = sum(line.target_cents for line in lines if line.target_cents is not None)
    head = (f'<th>Catégorie</th><th class="amount">Mois habituel</th><th class="amount">{escape(month(latest))}</th>'
            "<th>Objectif par mois</th><th>Proposition du Conseiller IA</th>")
    return (
        '<form class="panel decide" method="post" action="/advice/targets"><h2>Objectifs par catégorie</h2>'
        # first button of the form: what the Enter key presses
        '<button name="save" value="1" hidden></button>'
        f'<div class="scroll"><table><thead><tr>{head}</tr></thead><tbody>{rows}</tbody>'
        f'<tfoot><tr><td>TOTAL des objectifs</td><td></td><td></td><td>{euros(total)}</td><td></td></tr></tfoot>'
        "</table></div>"
        f'<p class="muted">{escape(month(latest))} est le dernier mois importé, peut-être incomplet.</p>'
        '<p><button class="primary" name="save" value="1">Enregistrer les objectifs</button></p></form>'
    )


def _page(
    notice: str = "", status: int = 200, price: str = "", monthly: str = "", instruction: str = "", focus: str = ""
) -> HTMLResponse:
    with closing(connect()) as conn:
        s = advice.situation(conn)
        lines = advice.lines(conn, s)
        latest = advice.latest_month(conn)
        said = advice.last_answer(conn)
        palette = Palette(*service.category_ranking(conn))
    try:
        answers = _answers(s, amount(price), amount(monthly))
    except ValueError:
        answers, status = '<p class="alert refused" role="alert">Montant illisible.</p>', 400
    cards = (
        '<div class="cards">'
        + _figure("Disponible aujourd’hui", s.spare_cents,
                  "plus bas solde attendu sur 30 jours, dépenses courantes comprises, moins la marge et l’épargne")
        + _figure("Reste d’un mois habituel", s.left_cents, "mois médian des derniers mois complets")
        + _figure("Marge de sécurité", s.margin_cents, '<a href="/profile">réglée dans Mon profil</a>')
        + _figure("Épargne de fin de mois", s.savings_cents, '<a href="/profile">réglée dans Mon profil</a>')
        + savable_card(s)
        + "</div>"
    )
    opinion = ""
    if said:
        text = "<br>".join(escape(said).split("\n"))
        opinion = f'<section class="panel"><h2>Dernier conseil du Conseiller IA</h2><p>{text}</p></section>'
    body = (f"{notice}{cards}{_review(s.months, focus)}{opinion}{_question(price, monthly, instruction)}{answers}{_targets(lines, latest, palette)}"
            '<script src="/static/wait.js" defer></script>')
    return HTMLResponse(page("Conseils", body, "/advice"), status_code=status)


def _refused(text: str, status: int = 400, **kept) -> HTMLResponse:
    return _page(f'<p class="alert refused" role="alert">{text}</p>', status, **kept)


@router.get("/advice", response_class=HTMLResponse)
def show() -> HTMLResponse:
    return _page()


@router.post("/advice", response_class=HTMLResponse)
def compute(price: str = Form(""), monthly: str = Form(""), instruction: str = Form("")) -> HTMLResponse:
    return _page(price=price[:30], monthly=monthly[:30], instruction=instruction)


@router.post("/advice/ask", response_class=HTMLResponse)
def ask(
    price: str = Form(""), monthly: str = Form(""), instruction: str = Form(""), focus: str = Form("")
) -> HTMLResponse:
    # focus: the instruction of the review without a question, kept apart to refill its own box
    kept = {"price": price[:30], "monthly": monthly[:30], "instruction": instruction, "focus": focus}
    try:
        cents, per_month = amount(kept["price"]), amount(kept["monthly"])
    except ValueError:
        return _page(**kept)  # says which is wrong, sends nothing
    if not llm.configured():
        return _refused("Conseiller IA non configuré.", **kept)
    if advisor.exhausted():
        return _refused(advisor.EXHAUSTED, 429, **kept)
    if not _running.acquire(blocking=False):  # a double click must not pay twice
        return _refused("Une demande est déjà en cours.", 409, **kept)
    try:
        with closing(connect()) as conn:
            try:
                count = advice.ask(conn, advisor.Metered(), instruction or focus, cents, per_month)
            except llm.LLMError:
                return _refused("Le fournisseur du Conseiller IA n’a pas donné de réponse utilisable "
                                "(clé, modèle ou réseau à vérifier).", 502, **kept)
    finally:
        _running.release()
    return _page(f'<p class="notice" role="status">Conseil reçu, avec {count} objectifs proposés.</p>', **kept)


@router.post("/advice/targets")
def targets(
    category: list[str] = Form([]), target: list[str] = Form([]), was: list[str] = Form([]),
    adopt: str = Form(""), dismiss: str = Form(""), save: str = Form(""),
) -> Response:
    with closing(connect()) as conn:
        if adopt or dismiss:
            try:
                name, cents = json.loads((adopt or dismiss)[:500])
                done = isinstance(name, str) and isinstance(cents, int) and advice.decide(conn, name, cents, bool(adopt))
            except (ValueError, TypeError, OverflowError, RecursionError):
                done = False
            if not done:
                return _refused("Cette proposition a changé : relisez-la.")
        known = {line.category for line in advice.lines(conn, advice.situation(conn))}
        if len(category) != len(target) or len(category) != len(was):
            return _refused("Formulaire incomplet.")
        try:
            changed = {c: amount(t[:30]) for c, t, w in zip(category, target, was) if t.strip() != w and c in known}
        except ValueError:
            return _refused("Montant illisible : rien n’a été enregistré.")
        for name, cents in changed.items():  # what was typed beside a decision is kept too
            advice.set_target(conn, name, cents)
    return RedirectResponse("/advice", status_code=303)
