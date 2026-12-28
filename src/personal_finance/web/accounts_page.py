"""The home page, "where do I stand": three figures, one card per account and the spending
of a chosen month."""

from __future__ import annotations

from calendar import monthrange
from collections.abc import Callable
from contextlib import closing
from html import escape
from urllib.parse import urlencode

from fastapi import APIRouter
from fastapi.responses import HTMLResponse

from .. import advice, budget, service
from ..store import connect, is_guest
from .categories import Palette, category_bars
from .french import KINDS, day, euros, month
from .layout import page
from . import tutorial_page
from .pages import PRIVACY, reminder

router = APIRouter()


def _link(label: str) -> str:
    return escape(f'/transactions?{urlencode({"account": label})}')


def _figures(account: dict, balances: dict, totals: dict) -> tuple[str, str]:
    """The main figure of an account and what it is."""
    label = account["label"]
    if label in balances:
        cents, on = balances[label]
        figure, note = euros(cents), f"solde exporté au {day(on)}"
    elif account["kind"] == "card" and label in totals:
        on, cents = totals[label]
        figure, note = euros(cents), f"total des opérations, {month(on)}"
    else:
        figure, note = "–", "aucun solde dans les exports"
    count = f'{account["transactions"]} opération{"s" if account["transactions"] > 1 else ""}'
    if account["last_date"]:
        count += f', la dernière le {day(account["last_date"])}'
    return figure, f"{note} · {count}"


def _card(account: dict, cards: list[dict], balances: dict, totals: dict) -> str:
    """An account, with the payment cards debited from it."""
    label = account["label"]
    figure, note = _figures(account, balances, totals)
    kind = " · ".join(filter(None, (KINDS.get(account["kind"], account["kind"]), account["bank"])))
    attached = ""
    for card in cards:
        amount, about = _figures(card, balances, totals)
        attached += (
            f'<li><a href="{_link(card["label"])}"><span>{escape(card["label"])}</span>'
            f'<span class="amount">{amount}</span><small>{escape(about)}</small></a></li>'
        )
    if attached:
        attached = f'<ul class="subcards">{attached}</ul>'
    return (
        f'<div class="panel card"><a class="main" href="{_link(label)}"><span class="head"><strong>{escape(label)}</strong>'
        f'<span>{escape(kind)}</span></span><span class="figure">{figure}</span>'
        f"<small>{escape(note)}</small></a>{attached}</div>"
    )


def _figure(title: str, cents: int | None, note: str) -> str:
    value = "inconnu" if cents is None else euros(cents)
    return (f'<div class="panel card"><strong>{title}</strong><span class="figure">{value}</span>'
            f"<small>{note}</small></div>")


def _savable(s: advice.Situation) -> str:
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


def _overview(accounts: list[dict], balances: dict, s: advice.Situation) -> str:
    """What is owned according to the latest balances, what can be spent and saved."""
    held = [a["label"] for a in accounts if a["kind"] != "card"]
    known = [balances[label] for label in held if label in balances]
    if not known:
        return ""
    total = sum(cents for cents, _ in known)
    dates = sorted(on for _, on in known)
    note = f"au {day(dates[0])}" if dates[0] == dates[-1] else f"soldes du {day(dates[0])} au {day(dates[-1])}"
    missing = len(held) - len(known)
    if missing:
        note += f" · {missing} compte{'s' if missing > 1 else ''} sans solde, non compté{'s' if missing > 1 else ''}"
    spare = ("plus bas solde attendu sur 30 jours, dépenses courantes comprises, moins la marge et l’épargne "
             '(<a href="/settings#money">réglées ici</a>)')
    return (f'<div class="cards">{_figure("Total des soldes", total, note)}'
            f'{_figure("Disponible aujourd’hui", s.spare_cents, spare)}{_savable(s)}</div>')


def _accounts(accounts: list[dict], balances: dict, totals: dict) -> str:
    if not accounts:
        start = '<p>Aucun compte pour l’instant. <a href="/settings#import">Importez un fichier OFX</a> de votre banque.</p>'
        return start + (PRIVACY if is_guest() else "")
    labels = {a["label"] for a in accounts}
    top = [a for a in accounts if a["parent"] not in labels]
    return '<div class="cards">' + "".join(
        _card(a, [c for c in accounts if c["parent"] == a["label"]], balances, totals) for a in top
    ) + "</div>"


def _operations_of(chosen: str) -> Callable[[str | None], str]:
    """Where the operations of a category during the chosen month are listed."""
    year, number = int(chosen[:4]), int(chosen[5:7])
    period = {"since": f"{chosen}-01", "until": f"{chosen}-{monthrange(year, number)[1]:02d}"}
    return lambda category: f'/transactions?{urlencode({"category": category or service.NO_CATEGORY, **period})}'


def _targets_note(totals: dict, targets: dict[str, int]) -> str:
    if not targets:
        return '<p class="muted">Aucun objectif : ils se règlent dans <a href="/advice">Conseils</a>.</p>'
    spent, aimed = sum(totals.get(name, 0) for name in targets), sum(targets.values())
    passed = sum(totals.get(name, 0) > cents for name, cents in targets.items())
    return (f'<p class="muted">Catégories avec objectif : {euros(spent)} dépensés sur {euros(aimed)}, '
            f'{passed} dépassée{"s" if passed > 1 else ""}. Ce sont les objectifs actuels, '
            'réglés dans <a href="/advice">Conseils</a>.</p>')


def _chosen(months: list, asked: str) -> str:
    """The month asked for, or the latest one when it holds nothing to show."""
    if not months:
        return ""
    return asked if asked in dict(months) else months[-1][0]


def _survival_note(survival: dict, coming: dict) -> str:
    if not survival:
        return ""
    ahead = sum(coming.values())
    told = f", dont {euros(ahead)} pas encore payés" if ahead else ""
    return f'<p class="muted">Survie administrative : {euros(sum(survival.values()))}{told} (trait rouge sur les barres).</p>'


def _month_panel(
    months: list, income: dict, chosen: str, palette: Palette, targets: dict[str, int], survival: dict, coming: dict
) -> str:
    if not months:
        return ""
    by_month = dict(months)
    options = "".join(
        f'<option value="{key}"{" selected" if key == chosen else ""}>{escape(month(key))}</option>'
        for key, _ in reversed(months)
    )
    spent, got = sum(by_month[chosen].values()), income.get(chosen, 0)
    partial = " Dernier mois importé, peut-être incomplet." if chosen == months[-1][0] else ""
    return (
        '<section class="panel" id="month"><h2>Dépenses par catégorie</h2>'
        f'<form class="filters" method="get" action="/#month"><label>Mois <select name="month">{options}</select></label>'
        "<button>Afficher</button></form>"
        f'<p class="muted">Dépenses {euros(spent)}, rentrées {euros(got)}, reste {euros(got - spent, plus=True)}.{partial}</p>'
        + _survival_note(survival, coming) +
        '<p class="muted">Cliquez sur une catégorie pour voir ses opérations du mois.</p>'
        f"{category_bars(by_month[chosen], palette, targets, _operations_of(chosen), survival, coming)}{_targets_note(by_month[chosen], targets)}</section>"
    )


def marks_by_month(conn, months: list) -> tuple[dict, dict]:
    """Per month then category, the administrative survival (what is paid and what is still
    to come), and the part still to come."""
    survival = budget.survival_spending(conn)
    coming = budget.survival_expected(budget.recurring(conn), [key for key, _ in months])
    for key, totals in coming.items():
        paid = survival.get(key, {})
        survival[key] = {c: paid.get(c, 0) + totals.get(c, 0) for c in paid.keys() | totals.keys()}
    return survival, coming


def _page(asked: str = "", tutorial: str = "") -> HTMLResponse:
    with closing(connect()) as conn:
        told = reminder(conn)
        accounts = service.list_accounts(conn)
        balances = service.account_balances(conn)
        totals = service.latest_month_totals(conn)
        situation = advice.situation(conn)
        palette = Palette(*service.category_ranking(conn))
        months = service.monthly_spending(conn, None)
        income = service.monthly_income(conn)
        targets = advice.targets(conn)
        chosen = _chosen(months, asked)
        survival, coming = marks_by_month(conn, months)
    body = (
        tutorial_page.wanted(tutorial) + told + _overview(accounts, balances, situation) + _accounts(accounts, balances, totals)
        + _month_panel(months, income, chosen, palette, targets, survival.get(chosen, {}), coming.get(chosen, {}))
        + ('<script src="/static/filters.js" defer></script>' if months else "")
    )
    return HTMLResponse(page("Accueil", body, "/"))


@router.get("/", response_class=HTMLResponse)
def show(month: str = "", tutorial: str = "") -> HTMLResponse:
    return _page(month, tutorial)
