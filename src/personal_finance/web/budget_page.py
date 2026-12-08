"""The budget page: the figures of budget.py, with what they assume written next to them."""

from __future__ import annotations

from contextlib import closing
from datetime import timedelta
from html import escape
from statistics import median

from fastapi import APIRouter, Form
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from .. import budget, fixed, llm, service
from ..store import connect
from . import advisor
from .budget_charts import balance_chart, months_chart, split_bars
from .categories import Palette
from .french import day, euros, month
from .layout import page

CADENCE = {1: "tous les mois", 3: "tous les trimestres", 12: "tous les ans"}

KINDS = {"subscription": "Abonnements", "housing": "Loyer et logement", "loan": "Crédits et emprunts",
         "insurance": "Assurances", "tax": "Impôts et taxes", "other": "Autre"}
UNSORTED = "À classer"

router = APIRouter()


def _table(head: list[tuple[str, bool]], rows: list[list[tuple[str, str]]], total: list[tuple[str, str]] | None = None) -> str:
    """head: (title, is an amount); rows and total: cells as (trusted markup, class)."""
    amount_class = ' class="amount"'
    titles = "".join(f"<th{amount_class if amount else ''}>{name}</th>" for name, amount in head)

    def line(row: list[tuple[str, str]]) -> str:
        return "<tr>" + "".join(f'<td class="{css}">{text}</td>' for text, css in row) + "</tr>"

    foot = f"<tfoot>{line(total)}</tfoot>" if total else ""
    return (f'<div class="scroll"><table><thead><tr>{titles}</tr></thead>'
            f'<tbody>{"".join(map(line, rows))}</tbody>{foot}</table></div>')


def _category(name: str | None, palette: Palette) -> tuple[str, str]:
    if not name:
        return "<small>sans catégorie</small>", ""
    return f'<span class="pill">{palette.dot(name)}{escape(name)}</span>', ""


def _money(cents: int) -> tuple[str, str]:
    return euros(cents, plus=True), "amount pos" if cents > 0 else "amount neg"


def _figure(title: str, cents: int, note: str) -> str:
    return (f'<div class="panel card"><strong>{title}</strong><span class="figure">{euros(cents)}</span>'
            f"<small>{note}</small></div>")


def card_note(due: budget.CardDue) -> str:
    if not due.statement:
        return "aucun prélèvement de relevé de carte repéré : rien n’est retiré"
    if due.since is None:
        return f"rien en attente, carte connue jusqu’au {day(due.until.isoformat())}"
    how = "relevé précédent retrouvé au centime" if due.exact else "estimation : relevé précédent non retrouvé"
    return f"achats du {day(due.since.isoformat())} au {day(due.until.isoformat())}, {how}"


def _horizon(p: budget.Projection) -> list[str]:
    return [day((p.as_of + timedelta(days=n)).isoformat()) for n in range(budget.HORIZON_DAYS + 1)]


def _projection(p: budget.Projection | None, due: budget.CardDue | None, palette: Palette, everyday: int | None) -> str:
    if p is None:
        return ('<p class="alert">Aucun solde connu pour un compte courant : importez un export CSV du compte '
                "pour obtenir la projection.</p>")
    cards = (
        _figure("Solde des comptes courants", p.balance_cents, f"au {day(p.as_of.isoformat())}")
        + _figure("Carte à débiter", p.card_cents, card_note(due) if due else "aucune carte importée")
        + _figure(f"Estimation à {budget.HORIZON_DAYS} jours", p.result_cents,
                  f"après {euros(p.income_cents)} d’entrées et {euros(p.debit_cents)} de sorties récurrentes")
    )
    series = [("Récurrent seul", "c3", budget.balance_path(p))]
    if everyday is not None:
        cards += _figure("Avec les dépenses courantes", p.result_cents - everyday,
                         f"en retirant aussi {euros(everyday)} d’un mois habituel")
        series.append(("Avec les dépenses courantes", "c2", budget.balance_path(p, everyday)))
    rows = [
        [(escape(day(u.on.isoformat())), "nowrap"), (escape(u.item.label), ""),
         _category(u.item.category, palette), _money(u.item.amount_cents)]
        for u in p.upcoming
    ]
    total = [("TOTAL", ""), ("", ""), ("", ""), _money(p.income_cents - p.debit_cents)]
    head = [("Attendu le", False), ("Libellé", False), ("Catégorie", False), ("Montant", True)]
    listing = _table(head, rows, total) if rows else "<p>Rien de récurrent attendu.</p>"
    return (
        f'<div class="cards">{cards}</div>'
        '<p class="muted">La première estimation ne compte que la carte en attente et ce qui revient régulièrement. '
        "Les dépenses courantes sont réparties également sur les jours, comme si elles étaient débitées aussitôt.</p>"
        f'<section class="panel"><h2>Solde estimé sur {budget.HORIZON_DAYS} jours</h2>{balance_chart(_horizon(p), series)}</section>'
        f'<section class="panel"><h2>Prochaines opérations attendues</h2>{listing}</section>'
    )


def _choice(r: budget.Recurring) -> list[tuple[str, str]]:
    """The two cells where the owner says what a debit is, filled with the proposal when
    nothing was said yet."""
    proposed = bool(r.proposed_kind) and not r.kind and not r.survival
    kind = r.proposed_kind if proposed else r.kind
    survival = r.proposed_survival if proposed else r.survival
    options = "".join(
        f'<option value="{value}"{" selected" if value == (kind or "") else ""}>{name}</option>'
        for value, name in (("", UNSORTED), *KINDS.items())
    )
    note = "<br><small>proposé, à enregistrer</small>" if proposed else ""
    name = escape(r.label)
    ties = " ".join(fixed.SURVIVAL_KINDS)
    return [
        (f'<input type="hidden" name="key" value="{r.key}">'
         f'<select name="kind" aria-label="Type : {name}" data-ties="{ties}">{options}</select>{note}', ""),
        (f'<input type="checkbox" name="survival" value="{r.key}" aria-label="Survie administrative : {name}"'
         f'{" checked" if survival else ""}>', ""),
    ]


def _debits(items: list[budget.Recurring], palette: Palette) -> str:
    """The recurring debits, one table per kind, in a form to sort them."""
    head = [("Libellé", False), ("Catégorie", False), ("Compte", False), ("Rythme", False), ("Dernière", False),
            ("Montant", True), ("Par mois", True), ("Type", False), ("Survie administrative", False)]
    tables, summary = "", []
    for kind, title in (*KINDS.items(), (None, UNSORTED)):
        group = [r for r in items if r.kind == kind]
        if not group:
            continue
        monthly = -sum(r.monthly_cents for r in group)
        yearly = -sum(r.amount_cents * (12 // r.months) for r in group)
        survival = -sum(r.monthly_cents for r in group if r.survival)
        summary.append((title, monthly, yearly, survival))
        rows = [
            [(escape(r.label), ""), _category(r.category, palette), (escape(r.account), ""),
             (CADENCE[r.months], "nowrap"), (escape(day(r.last.isoformat())), "nowrap"), _money(r.amount_cents),
             _money(r.monthly_cents), *_choice(r)]
            for r in group
        ]
        tables += f"<h3>{title} : {euros(monthly)} par mois, {euros(yearly)} par an</h3>{_table(head, rows)}"
    totals = [sum(line[i] for line in summary) for i in (1, 2, 3)]
    cells = lambda values: [(euros(v), "amount") for v in values]  # noqa: E731
    overview = _table(
        [("Type", False), ("Par mois", True), ("Par an", True), ("Dont survie, par mois", True)],
        [[(title, ""), *cells(values)] for title, *values in summary],
        [("TOTAL", ""), *cells(totals)],
    )
    return (
        f'{overview}<form class="decide" method="post" action="/budget/recurring">{tables}'
        '<p><button class="primary">Enregistrer les types</button></p></form>'
    )


def _propose(items: list[budget.Recurring]) -> str:
    if not llm.configured() or not fixed.unsorted(items):
        return ""
    return (
        '<form class="run" method="post" action="/budget/recurring/ask" data-wait>'
        f'<p><button{advisor.disabled()}>Proposer les types avec le Conseiller IA</button></p>{advisor.reminder()}'
        '<p class="muted">Envoyés : les prélèvements à classer (libellés sans chiffres ni références, catégorie, '
        "rythme, montant) et votre profil.</p>"
        '<p class="wait" role="status" hidden><span class="spinner" aria-hidden="true"></span>'
        "Demande en cours. Gardez cette page ouverte.</p></form>"
    )


def _recurring(items: list[budget.Recurring], palette: Palette) -> str:
    if not items:
        return ('<section class="panel" id="recurring"><h2>Ce qui revient régulièrement</h2>'
                "<p>Rien de détecté pour l’instant (il faut quelques mois d’opérations).</p></section>")
    income = [r for r in items if r.amount_cents > 0]
    debits = [r for r in items if r.amount_cents < 0]
    coming = sum(r.monthly_cents for r in income)
    going = -sum(r.monthly_cents for r in debits)
    survival = -sum(r.monthly_cents for r in debits if r.survival)
    told = f"Par mois : {euros(coming)} d’entrées, {euros(going)} de sorties"
    if survival:
        told += (f", dont {euros(survival)} de survie administrative. Entrées récurrentes moins survie "
                 f"administrative : {euros(coming - survival, plus=True)}")
    received = ""
    if income:
        rows = [
            [(escape(r.label), ""), _category(r.category, palette), (escape(r.account), ""), (CADENCE[r.months], "nowrap"),
             (escape(day(r.last.isoformat())), "nowrap"), _money(r.amount_cents), _money(r.monthly_cents)]
            for r in income
        ]
        head = [("Libellé", False), ("Catégorie", False), ("Compte", False), ("Rythme", False), ("Dernière", False),
                ("Montant", True), ("Par mois", True)]
        received = f"<h3>Entrées</h3>{_table(head, rows)}"
    return (
        '<section class="panel decide" id="recurring"><h2>Ce qui revient régulièrement</h2>'
        f'<p>{told}.</p>{_propose(items) if debits else ""}{_debits(debits, palette) if debits else ""}{received}</section>'
    )


def _charges(used: list[str], charges: list[budget.Charge]) -> str:
    if not used or not charges:
        return ('<section class="panel"><h2>Charges d’un mois habituel</h2>'
                "<p>Il faut au moins un mois complet importé.</p></section>")
    parts = [(c.category or "sans catégorie", c.survival_cents, c.fixed_cents - c.survival_cents, c.everyday_cents)
             for c in charges]
    rows = [
        [(escape(name), ""), *[(euros(v), "amount") for v in (*values, sum(values))]]
        for name, *values in parts
    ]
    sums = [sum(line[i] for line in parts) for i in (1, 2, 3)]
    total = [("TOTAL", ""), *[(euros(v), "amount") for v in (*sums, sum(sums))]]
    head = [("Catégorie", False), ("Survie administrative", True), ("Autre récurrent", True), ("Courant", True),
            ("Par mois", True)]
    return (
        '<section class="panel"><h2>Charges d’un mois habituel</h2>'
        '<p class="muted">Récurrent : part mensuelle de ce qui revient régulièrement, la survie administrative '
        '(<a href="#recurring">à cocher plus bas</a>) en rouge. Courant : mois médian du reste, de '
        f"{escape(month(used[0]))} à {escape(month(used[-1]))}. Une dépense présente moins d’un mois sur deux n’y "
        "compte pas ; les virements vers vos autres comptes y comptent.</p>"
        f"{split_bars(parts)}{_table(head, rows, total)}</section>"
    )


def _months(months: list[dict]) -> str:
    if not months:
        return ""
    rows = [
        [(escape(month(m["month"])), "nowrap"), (euros(m["income"]), "amount"), (euros(m["spending"]), "amount"),
         _money(m["left"])]
        for m in reversed(months)
    ]
    usual = int(median(m["left"] for m in months))
    worst = min(months, key=lambda m: m["left"])
    head = [("Mois", False), ("Entrées", True), ("Sorties", True), ("Reste", True)]
    return (
        '<section class="panel"><h2>Mois complets</h2>'
        f"<p>Reste d’un mois habituel : {euros(usual, plus=True)}. Mois le plus faible : "
        f"{escape(month(worst['month']))}, {euros(worst['left'], plus=True)}.</p>"
        '<p class="muted">Les virements vers vos autres comptes comptent comme des sorties.</p>'
        f"{months_chart(months)}{_table(head, rows)}</section>"
    )


def _page(notice: str = "", status: int = 200) -> HTMLResponse:
    with closing(connect()) as conn:
        items = budget.recurring(conn)
        projection = budget.projection(conn, items)
        due = budget.card_due(conn)
        months = budget.months_overview(conn)
        used, charges = budget.usual_charges(conn, items)
        palette = Palette(*service.category_ranking(conn))
    everyday = sum(c.everyday_cents for c in charges) if used else None
    body = (notice + _projection(projection, due, palette, everyday) + _charges(used, charges)
            + _months(months) + _recurring(items, palette)
            + '<script src="/static/wait.js" defer></script><script src="/static/survival.js" defer></script>')
    return HTMLResponse(page("Budget", body, "/budget"), status_code=status)


def _refused(text: str, status: int = 400) -> HTMLResponse:
    return _page(f'<p class="alert refused" role="alert">{text}</p>', status)


@router.get("/budget", response_class=HTMLResponse)
def show(saved: str = "") -> HTMLResponse:
    return _page('<p class="notice toast" role="status">Types enregistrés.</p>' if saved else "")


@router.post("/budget/recurring")
def sort(key: list[str] = Form([]), kind: list[str] = Form([]), survival: list[str] = Form([])) -> Response:
    if len(key) != len(kind):
        return _refused("Formulaire incomplet.")
    ticked = set(survival)
    with closing(connect()) as conn:
        try:
            fixed.save(conn, {k: (v, k in ticked) for k, v in zip(key, kind)})
        except ValueError:
            return _refused("Type inconnu : rien n’a été enregistré.")
    return RedirectResponse("/budget?saved=1#recurring", status_code=303)


@router.post("/budget/recurring/ask", response_class=HTMLResponse)
def ask() -> HTMLResponse:
    if not llm.configured():
        return _refused("Conseiller IA non configuré.")
    if advisor.exhausted():
        return _refused(advisor.EXHAUSTED, 429)
    if not advisor.RUNNING.acquire(blocking=False):  # a double click must not pay twice
        return _refused("Une demande est déjà en cours.", 409)
    try:
        with closing(connect()) as conn:
            try:
                count = fixed.propose(conn, advisor.Metered())
            except llm.LLMError:
                return _refused("Le fournisseur du Conseiller IA n’a pas donné de réponse utilisable "
                                "(clé, modèle ou réseau à vérifier).", 502)
    finally:
        advisor.RUNNING.release()
    return _page(f'<p class="notice" role="status">{count} types proposés, plus bas dans « À classer » : '
                 "vérifiez-les puis enregistrez.</p>")
