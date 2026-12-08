"""Colour of each category, and the spending charts.

Only a few hues stay distinct: the categories that cost the most over the whole ledger
get one each, the others share the grey of "Autres". The name is always written next to
the colour. The content security policy forbids inline styles: colours are CSS classes
and bar sizes are SVG attributes.
"""

from __future__ import annotations

from collections.abc import Callable
from html import escape

from .french import MONTHS, euros, month

SLOTS = ("c1", "c2", "c3", "c4", "c5", "c6", "c7", "c8")  # order checked for colour-blind separation when stacked
OTHER, INCOME = "c0", "cin"
BAR_HEIGHT = 160


class Palette:
    def __init__(self, spending: list[str], income: set[str]):
        self.hues = dict(zip(spending, SLOTS))
        self.income = income

    def css(self, category: str | None) -> str:
        return self.hues.get(category, INCOME if category in self.income else OTHER)

    def dot(self, category: str | None) -> str:
        return f'<span class="dot {self.css(category)}" aria-hidden="true"></span>'

    def groups(self, totals: dict[str | None, int]) -> list[tuple[str, str, int]]:
        """(name, class, cents) per hue in stacking order, the rest summed as "Autres"."""
        result = [(name, css, totals.get(name, 0)) for name, css in self.hues.items()]
        rest = sum(cents for name, cents in totals.items() if name not in self.hues)
        return [*result, ("Autres", OTHER, rest)]


def _legend_item(name: str, css: str) -> str:
    return f'<span class="key"><span class="dot {css}" aria-hidden="true"></span>{escape(name)}</span>'


def spending_charts(
    months: list[tuple[str, dict[str | None, int]]], income: dict[str, int], palette: Palette, chosen: str,
    survival: dict[str, dict[str | None, int]],
) -> str:
    """Money in beside the spending stacked by category, per month. Each month links to its
    spending by category; `chosen` is the one shown there. A red line across the spending
    of a month marks its administrative survival (`survival`: per month then category)."""
    if not months:
        return ""
    stacks = [(key, palette.groups(totals), income.get(key, 0)) for key, totals in months]
    kept = {key: sum(survival.get(key, {}).values()) for key, _, _ in stacks}
    top = max(max(sum(cents for _, _, cents in groups), got, kept[key]) for key, groups, got in stacks) or 1
    columns, table = [], []
    marked = any(kept.values())
    for key, groups, got in stacks:
        total = sum(cents for _, _, cents in groups)
        height = got * BAR_HEIGHT / top
        rects = [
            f'<rect class="{INCOME}" x="0" y="{BAR_HEIGHT - height:.1f}" width="14" height="{height:.1f}" rx="2">'
            f"<title>{escape(month(key))} · rentrées : {euros(got)}</title></rect>"
        ] if got else []
        y = float(BAR_HEIGHT)
        for name, css, cents in groups:
            if not cents:
                continue
            height = cents * BAR_HEIGHT / top
            y -= height
            rects.append(
                f'<rect class="{css}" x="18" y="{y:.1f}" width="14" height="{max(height - 2, 1):.1f}">'
                f"<title>{escape(month(key))} · {escape(name)} : {euros(cents)}</title></rect>"
            )
        current = ' aria-current="true"' if key == chosen else ""
        about = f"{month(key)} : rentrées {euros(got)}, dépenses {euros(total)}"
        if kept[key]:  # drawn last, wider than the column so that it shows on any colour
            rects.append(
                f'<rect class="survival" x="15" y="{BAR_HEIGHT - kept[key] * BAR_HEIGHT / top:.1f}" width="20" height="5">'
                f"<title>{escape(month(key))} · survie administrative : {euros(kept[key])}</title></rect>"
            )
            about += f", survie administrative {euros(kept[key])}"
        told = f"{about}. Voir par catégorie"
        columns.append(
            f'<a class="column" href="/?month={key}#month" aria-label="{escape(told)}"{current}>'
            f'<svg width="36" height="{BAR_HEIGHT}" aria-hidden="true">{"".join(rects)}</svg>'
            f'<span class="value">{MONTHS[int(key[5:]) - 1]}</span></a>'
        )
        table.append(
            f'<tr><th scope="row">{escape(month(key))}</th><td class="amount">{euros(got)}</td>'
            f'<td class="amount">{euros(total)}</td><td class="amount">{euros(got - total, plus=True)}</td>'
            + (f'<td class="amount">{euros(kept[key])}</td>' if marked else "") + "</tr>"
        )
    used = [(n, c) for i, (n, c, _) in enumerate(stacks[0][1]) if any(g[i][2] for _, g, _ in stacks)]
    keys = _legend_item("Rentrées (barre de gauche)", INCOME) + "".join(_legend_item(n, c) for n, c in used)
    if marked:
        keys += _legend_item("Survie administrative (trait rouge)", "survival")
    head = '<th>Mois</th><th class="amount">Rentrées</th><th class="amount">Dépenses</th><th class="amount">Reste</th>'
    if marked:
        head += '<th class="amount">Survie administrative</th>'
    return (
        f'<section class="panel"><h2>Rentrées et dépenses sur {len(months)} mois</h2>'
        f'<div class="scroll recent"><div class="timeline">{"".join(columns)}</div></div>'
        f'<p class="legend">{keys}</p>'
        f'<p class="muted">Échelle : la plus haute barre vaut {euros(top)}. Le dernier mois peut être incomplet. Cliquez sur un mois pour voir ses dépenses par catégorie.</p>'
        f'<details><summary>Totaux en tableau</summary><div class="scroll"><table><thead><tr>{head}</tr></thead>'
        f'<tbody>{"".join(table)}</tbody></table></div></details></section>'
    )


def category_bars(
    totals: dict[str | None, int], palette: Palette, targets: dict[str, int], link: Callable[[str | None], str],
    survival: dict[str | None, int] | None = None, coming: dict[str | None, int] | None = None,
) -> str:
    """The spending of one month: one bar per category with a target, which shows what is
    left of it or by how much it is passed, one per other hue, and the rest as "Autres",
    whose categories are listed under it. `link` gives the address of the operations of a
    category (None: those without one). `survival`: the part of each category that is
    administrative survival, shown by a red upright mark on its bar, even an empty one;
    `coming`: how much of it is not paid yet."""
    survival, coming = survival or {}, coming or {}
    shown = {name: palette.css(name) for name in targets}
    shown |= {name: css for name, css in palette.hues.items() if totals.get(name)}
    shown |= {name: palette.css(name) for name in survival if name and not totals.get(name)}
    rows = [(name, css, totals.get(name, 0), targets.get(name)) for name, css in shown.items()]
    rest = sum(cents for name, cents in totals.items() if name not in shown)
    if rest or any(name not in shown for name in survival):
        rows.append(("Autres", OTHER, rest, None))
    if not rows:
        return "<p>Aucune dépense ce mois-là.</p>"
    rows.sort(key=lambda r: (r[0] == "Autres" and r[1] == OTHER, -r[2], r[0]))
    def of(name: str, amounts: dict[str | None, int]) -> int:
        """What a row holds of amounts given per category."""
        if name == "Autres" and name not in shown:
            return sum(cents for key, cents in amounts.items() if key not in shown)
        return amounts.get(name, 0)

    biggest = max(max(spent, target or 0, of(name, survival)) for name, _, spent, target in rows) or 1

    def part(css: str, start: int, cents: int, told: str) -> str:
        if cents <= 0:
            return ""
        gap = ' transform="translate(2)"' if start else ""
        return (f'<rect class="{css}" x="{start * 100 / biggest:.1f}%" width="{cents * 100 / biggest:.1f}%" '
                f'y="3" height="12" rx="3"{gap}><title>{escape(told)}</title></rect>')

    items = ""
    for name, css, spent, target in rows:
        within = spent if target is None else min(spent, target)
        bar = part(css, 0, within, f"{name} · dépensé : {euros(spent)}")
        note = ""
        if target is not None:
            left = target - spent
            told = f"reste {euros(left)}" if left >= 0 else f"dépassement de {euros(-left)}"
            bar += part("left" if left >= 0 else "over", within, abs(left), f"{name} · {told}")
            note = f'<small class="goal">Objectif {euros(target)} · {"<strong>" if left < 0 else ""}{told}{"</strong>" if left < 0 else ""}</small>'
        kept, ahead = of(name, survival), of(name, coming)
        if kept:  # drawn last, taller than the bar so that it shows on any colour
            told = f"Survie administrative {euros(kept)}"
            bar += (f'<rect class="survival" x="{kept * 100 / biggest:.1f}%" width="3" height="18" '
                    f'transform="translate(-3)"><title>{escape(name)} · {told}</title></rect>')
            if ahead:
                told += f" · {euros(ahead)} pas encore payés"
            note += f'<small class="goal">{told}</small>'
        line = (f'<span class="key"><span class="dot {css}" aria-hidden="true"></span>{escape(name)}</span>'
                f'<svg width="100%" height="18" aria-hidden="true">{bar}</svg>'
                f'<span class="amount">{euros(spent)}</span>{note}')
        if name == "Autres" and name not in shown:  # several categories: one link each
            grouped = sorted((k for k in totals if k not in shown), key=lambda k: -totals[k])
            links = " · ".join(
                f'<a href="{escape(link(k))}">{escape(k or "sans catégorie")} {euros(totals[k])}</a>' for k in grouped
            )
            items += f'<li><div class="row">{line}<small class="goal">{links}</small></div></li>'
        else:
            items += f'<li><a class="row" href="{escape(link(name))}">{line}</a></li>'

    keys = ""
    if targets:
        keys = (f'<p class="legend">{_legend_item("Reste sur l’objectif", "left")}'
                f'{_legend_item("Dépassement", "over")}</p>')
    return f'<ul class="bars linked">{items}</ul>{keys}'
