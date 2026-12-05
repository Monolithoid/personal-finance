"""The budget page: the figures of budget.py, with what they assume written next to them."""

from __future__ import annotations

from contextlib import closing
from datetime import timedelta
from html import escape
from statistics import median

from fastapi import APIRouter
from fastapi.responses import HTMLResponse

from .. import budget, service
from ..store import connect
from .budget_charts import balance_chart, months_chart, split_bars
from .categories import Palette
from .french import day, euros, month
from .layout import page

CADENCE = {1: "tous les mois", 3: "tous les trimestres", 12: "tous les ans"}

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


def _recurring(items: list[budget.Recurring], palette: Palette) -> str:
    if not items:
        return ('<section class="panel"><h2>Ce qui revient régulièrement</h2>'
                "<p>Rien de détecté pour l’instant (il faut quelques mois d’opérations).</p></section>")
    rows = [
        [(escape(r.label), ""), _category(r.category, palette), (escape(r.account), ""), (CADENCE[r.months], "nowrap"),
         (escape(day(r.last.isoformat())), "nowrap"), _money(r.amount_cents), _money(r.monthly_cents)]
        for r in items
    ]
    income = sum(r.monthly_cents for r in items if r.amount_cents > 0)
    debit = -sum(r.monthly_cents for r in items if r.amount_cents < 0)
    head = [("Libellé", False), ("Catégorie", False), ("Compte", False), ("Rythme", False), ("Dernière", False), ("Montant", True),
            ("Par mois", True)]
    # amounts of different paces do not add up: only the monthly column is totalled
    total = [("TOTAL", ""), *[("", "")] * 5, _money(sum(r.monthly_cents for r in items))]
    return (
        '<section class="panel"><h2>Ce qui revient régulièrement</h2>'
        f"<p>Par mois : {euros(income)} d’entrées, {euros(debit)} de sorties.</p>{_table(head, rows, total)}</section>"
    )


def _charges(used: list[str], charges: list[budget.Charge]) -> str:
    if not used or not charges:
        return ('<section class="panel"><h2>Charges d’un mois habituel</h2>'
                "<p>Il faut au moins un mois complet importé.</p></section>")
    rows = [
        [(escape(c.category or "sans catégorie"), ""), (euros(c.fixed_cents), "amount"), (euros(c.everyday_cents), "amount"),
         (euros(c.total_cents), "amount")]
        for c in charges
    ]
    fixed, everyday = sum(c.fixed_cents for c in charges), sum(c.everyday_cents for c in charges)
    total = [("TOTAL", ""), (euros(fixed), "amount"), (euros(everyday), "amount"), (euros(fixed + everyday), "amount")]
    head = [("Catégorie", False), ("Fixe", True), ("Courant", True), ("Par mois", True)]
    bars = split_bars([(c.category or "sans catégorie", c.fixed_cents, c.everyday_cents) for c in charges])
    return (
        '<section class="panel"><h2>Charges d’un mois habituel</h2>'
        f'<p class="muted">Fixe : part mensuelle de ce qui revient régulièrement. Courant : mois médian du reste, de '
        f"{escape(month(used[0]))} à {escape(month(used[-1]))}. Une dépense présente moins d’un mois sur deux n’y "
        "compte pas ; les virements vers vos autres comptes y comptent.</p>"
        f"{bars}{_table(head, rows, total)}</section>"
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


@router.get("/budget", response_class=HTMLResponse)
def show() -> str:
    with closing(connect()) as conn:
        items = budget.recurring(conn)
        projection = budget.projection(conn, items)
        due = budget.card_due(conn)
        months = budget.months_overview(conn)
        used, charges = budget.usual_charges(conn, items)
        palette = Palette(*service.category_ranking(conn))
    everyday = sum(c.everyday_cents for c in charges) if used else None
    body = (_projection(projection, due, palette, everyday) + _charges(used, charges)
            + _months(months) + _recurring(items, palette))
    return page("Budget", body, "/budget")
