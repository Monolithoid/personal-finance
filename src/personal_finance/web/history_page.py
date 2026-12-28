"""How things evolve: a year of money in and out, the complete months, what a usual month
costs and the balances over time."""

from __future__ import annotations

from contextlib import closing
from html import escape
from statistics import median

from fastapi import APIRouter
from fastapi.responses import HTMLResponse

from .. import budget, service
from ..store import connect
from .accounts_page import marks_by_month
from .budget_charts import balance_chart, months_chart, split_bars
from .budget_page import _money, _table
from .categories import Palette, spending_charts
from .french import euros, month
from .layout import page

router = APIRouter()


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
        '(<a href="/budget#recurring">à cocher dans « À venir »</a>) en rouge. Courant : mois médian du reste, de '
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


def _balances(history: dict[str, list[tuple[str, int]]]) -> str:
    return "".join(
        f'<section class="panel"><h2>Solde en fin de mois : {escape(label)}</h2>'
        f'{balance_chart([month(key) for key, _ in points], [(escape(label), "c3", [c for _, c in points])])}</section>'
        for label, points in history.items()
        if len(points) > 1
    )


@router.get("/history", response_class=HTMLResponse)
def show() -> HTMLResponse:
    with closing(connect()) as conn:
        spending = service.monthly_spending(conn, None)
        income = service.monthly_income(conn)
        survival, _ = marks_by_month(conn, spending)
        complete = budget.months_overview(conn)
        used, usual = budget.usual_charges(conn, budget.recurring(conn))
        history = service.balance_history(conn)
        palette = Palette(*service.category_ranking(conn))
    if not spending:
        body = '<p class="panel">Rien à montrer pour l’instant : <a href="/settings#import">importez un export</a>.</p>'
    else:
        body = (spending_charts(spending[-12:], income, palette, "", survival) + _months(complete)
                + _charges(used, usual) + _balances(history))
    return HTMLResponse(page("Évolution", body, "/history"))
