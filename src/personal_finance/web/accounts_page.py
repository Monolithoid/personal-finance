"""The accounts page: what is owned, one card per account, money in and out over a year,
the spending of a chosen month, the balances over time, and renaming or deleting an account."""

from __future__ import annotations

from calendar import monthrange
from collections.abc import Callable
from contextlib import closing
from html import escape
from urllib.parse import urlencode

from fastapi import APIRouter, Form
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from .. import advice, budget, checks, service
from ..store import connect, is_guest
from .budget_charts import balance_chart
from .budget_page import card_note
from .categories import Palette, category_bars, spending_charts
from .french import KINDS, day, euros, month
from .layout import page
from .pages import PRIVACY, reminder

router = APIRouter()

_REFUSALS = {
    "invalid account name": f"le nom doit faire de 1 à {service.MAX_ACCOUNT_NAME} caractères affichables",
    "account name already used": "ce nom est déjà pris",
    "unknown account": "compte inconnu",
}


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


def _figure(title: str, cents: int, note: str) -> str:
    return (f'<div class="panel card"><strong>{title}</strong><span class="figure">{euros(cents)}</span>'
            f"<small>{note}</small></div>")


def _overview(accounts: list[dict], balances: dict, due: budget.CardDue | None) -> str:
    """What is owned according to the latest balances, and what the card will take."""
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
    figures = _figure("Total des soldes", total, note)
    if due and due.statement:  # without a known card debit, nothing can be taken off
        figures += _figure("Carte à débiter", due.cents, card_note(due))
        figures += _figure("Reste après la carte", total - due.cents, "total des soldes moins la carte à débiter")
    return f'<div class="cards">{figures}</div>'


def _accounts(accounts: list[dict], balances: dict, totals: dict) -> str:
    if not accounts:
        start = '<p>Aucun compte pour l’instant. <a href="/import">Importez un fichier OFX</a> de votre banque.</p>'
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


def _balances(history: dict[str, list[tuple[str, int]]]) -> str:
    charts = "".join(
        f'<section class="panel"><h2>Solde en fin de mois : {escape(label)}</h2>'
        f'{balance_chart([month(key) for key, _ in points], [(escape(label), "c3", [c for _, c in points])])}</section>'
        for label, points in history.items()
        if len(points) > 1
    )
    return charts


def _rename(accounts: list[dict], open_: bool) -> str:
    if not accounts:
        return ""
    options = "".join(f'<option value="{escape(a["label"])}">{escape(a["label"])}</option>' for a in accounts)
    return (
        f'<details class="panel"{" open" if open_ else ""}><summary>Renommer un compte</summary>'
        '<form class="stack" method="post" action="/accounts/rename">'
        f'<label>Compte <select name="account">{options}</select></label>'
        f'<label>Nouveau nom (jamais un numéro de compte) <input name="name" maxlength="{service.MAX_ACCOUNT_NAME}" required></label>'
        "<button>Renommer</button></form></details>"
    )


def _delete(accounts: list[dict]) -> str:
    if not accounts:
        return ""
    options = "".join(f'<option value="{escape(a["label"])}">{escape(a["label"])}</option>' for a in accounts)
    return (
        '<details class="panel"><summary>Supprimer un compte</summary>'
        '<form class="stack" method="get" action="/accounts/delete">'
        f'<label>Compte <select name="account">{options}</select></label>'
        "<button>Voir ce qui serait supprimé</button></form></details>"
    )


def _page(asked: str = "", notice: str = "", status: int = 200, renaming: bool = False) -> HTMLResponse:
    with closing(connect()) as conn:
        told = reminder(conn)
        accounts = service.list_accounts(conn)
        balances = service.account_balances(conn)
        totals = service.latest_month_totals(conn)
        due = budget.card_due(conn)
        palette = Palette(*service.category_ranking(conn))
        months = service.monthly_spending(conn, None)
        income = service.monthly_income(conn)
        history = service.balance_history(conn)
        targets = advice.targets(conn)
        chosen = _chosen(months, asked)
        survival = budget.survival_spending(conn)
        coming = budget.survival_expected(budget.recurring(conn), [key for key, _ in months])
    for key, totals in coming.items():  # the marks show what is paid and what is still to come
        paid = survival.get(key, {})
        survival[key] = {c: paid.get(c, 0) + totals.get(c, 0) for c in paid.keys() | totals.keys()}
    body = (
        notice + told + _overview(accounts, balances, due) + _accounts(accounts, balances, totals)
        + spending_charts(months[-12:], income, palette, chosen, survival) + _month_panel(months, income, chosen, palette, targets, survival.get(chosen, {}), coming.get(chosen, {}))
        + _balances(history) + _rename(accounts, renaming) + _delete(accounts)
        + ('<script src="/static/filters.js" defer></script>' if months else "")
    )
    return HTMLResponse(page("Comptes", body, "/"), status_code=status)


@router.get("/", response_class=HTMLResponse)
def show(month: str = "", renamed: str = "", deleted: str = "") -> HTMLResponse:
    told = "Compte renommé." if renamed else "Compte supprimé." if deleted else ""
    return _page(month, f'<p class="notice" role="status">{told}</p>' if told else "")


def _unknown() -> HTMLResponse:
    return _page(notice='<p class="alert refused" role="alert">Compte inconnu : rien n’a été supprimé.</p>', status=400)


@router.get("/accounts/delete", response_class=HTMLResponse)
def confirm_deletion(account: str = "") -> HTMLResponse:
    with closing(connect()) as conn:
        try:
            lost = service.deletion(conn, account)
        except ValueError:
            return _unknown()
        card = any(a["label"] == account and a["kind"] == "card" for a in service.list_accounts(conn))
    names = "".join(f"<li>{escape(name)}</li>" for name in lost["accounts"])
    count = lost["operations"]
    facts = f"{count} opération{'s' if count > 1 else ''} effacée{'s' if count > 1 else ''}."
    if lost["for_taxes"]:
        facts += f" Parmi elles, {lost['for_taxes']} retenue(s) pour les pensions ou les impôts."
    if card:
        facts += (" S’il ne reste aucune carte sur son compte, les lignes de relevé de carte comptent de nouveau "
                  "comme des dépenses ; pour remettre la carte, réimportez aussi le fichier du compte.")
    body = (
        f'<section class="panel"><h2>Supprimer « {escape(account)} » ?</h2><ul>{names}</ul><p>{facts}</p>'
        '<p>Ceci ne s’annule pas : <a href="/backup">faites d’abord une sauvegarde</a>.</p>'
        '<form class="stack" method="post" action="/accounts/delete">'
        f'<input type="hidden" name="account" value="{escape(account)}">'
        '<label class="check"><input type="checkbox" name="sure" value="1" required> Oui, supprimer définitivement</label>'
        '<button>Supprimer</button></form><p><a href="/">Annuler</a></p></section>'
    )
    return HTMLResponse(page("Comptes", body, "/"))


@router.post("/accounts/delete")
def delete(account: str = Form(""), sure: str = Form("")) -> Response:
    if sure != "1":
        return RedirectResponse("/", status_code=303)
    with closing(connect()) as conn:
        try:
            checks.delete_account(conn, account)
        except ValueError:
            return _unknown()
    return RedirectResponse("/?deleted=1", status_code=303)


@router.post("/accounts/rename")
def rename(account: str = Form(""), name: str = Form("")) -> Response:
    with closing(connect()) as conn:
        try:
            checks.rename_account(conn, account, name)
        except ValueError as error:
            reason = _REFUSALS.get(str(error), "nom refusé")
            return _page(notice=f'<p class="alert refused" role="alert">Compte non renommé : {reason}.</p>',
                         status=400, renaming=True)
    return RedirectResponse("/?renamed=1", status_code=303)
