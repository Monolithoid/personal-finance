"""Colour of each category, and the spending charts.

Only a few hues stay distinct: the categories that cost the most over the whole ledger
get one each, the others share the grey of "Autres". The name is always written next to
the colour. The content security policy forbids inline styles: colours are CSS classes
and bar sizes are SVG attributes.
"""

from __future__ import annotations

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
    months: list[tuple[str, dict[str | None, int]]], income: dict[str, int], palette: Palette, chosen: str
) -> str:
    """Money in beside the spending stacked by category, per month. Each month links to its
    spending by category; `chosen` is the one shown there."""
    if not months:
        return ""
    stacks = [(key, palette.groups(totals), income.get(key, 0)) for key, totals in months]
    top = max(max(sum(cents for _, _, cents in groups), got) for _, groups, got in stacks) or 1
    columns, table = [], []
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
                f'<rect class="{css}" x="16" y="{y:.1f}" width="14" height="{max(height - 2, 1):.1f}">'
                f"<title>{escape(month(key))} · {escape(name)} : {euros(cents)}</title></rect>"
            )
        current = ' aria-current="true"' if key == chosen else ""
        told = f"{month(key)} : rentrées {euros(got)}, dépenses {euros(total)}. Voir par catégorie"
        columns.append(
            f'<a class="column" href="/?month={key}#month" aria-label="{escape(told)}"{current}>'
            f'<svg width="30" height="{BAR_HEIGHT}" aria-hidden="true">{"".join(rects)}</svg>'
            f'<span class="value">{MONTHS[int(key[5:]) - 1]}</span></a>'
        )
        table.append(
            f'<tr><th scope="row">{escape(month(key))}</th><td class="amount">{euros(got)}</td>'
            f'<td class="amount">{euros(total)}</td><td class="amount">{euros(got - total, plus=True)}</td></tr>'
        )
    used = [(n, c) for i, (n, c, _) in enumerate(stacks[0][1]) if any(g[i][2] for _, g, _ in stacks)]
    keys = _legend_item("Rentrées (barre de gauche)", INCOME) + "".join(_legend_item(n, c) for n, c in used)
    head = '<th>Mois</th><th class="amount">Rentrées</th><th class="amount">Dépenses</th><th class="amount">Reste</th>'
    return (
        f'<section class="panel"><h2>Rentrées et dépenses sur {len(months)} mois</h2>'
        f'<div class="scroll recent"><div class="timeline">{"".join(columns)}</div></div>'
        f'<p class="legend">{keys}</p>'
        f'<p class="muted">Échelle : la plus haute barre vaut {euros(top)}. Le dernier mois peut être incomplet. Cliquez sur un mois pour voir ses dépenses par catégorie.</p>'
        f'<details><summary>Totaux en tableau</summary><div class="scroll"><table><thead><tr>{head}</tr></thead>'
        f'<tbody>{"".join(table)}</tbody></table></div></details></section>'
    )


def category_bars(totals: dict[str | None, int], palette: Palette) -> str:
    """The spending of one month, one bar per hue."""
    groups = palette.groups(totals)
    biggest = max(cents for _, _, cents in groups)
    if not biggest:
        return "<p>Aucune dépense ce mois-là.</p>"
    rows = "".join(
        f'<li><span class="key"><span class="dot {css}" aria-hidden="true"></span>{escape(name)}</span>'
        f'<svg width="100%" height="12" aria-hidden="true"><rect class="{css}" width="{cents * 100 / biggest:.1f}%" height="12" rx="3"/></svg>'
        f'<span class="amount">{euros(cents)}</span></li>'
        for name, css, cents in sorted(groups, key=lambda g: (g[1] == OTHER, -g[2]))
        if cents
    )
    return f'<ul class="bars">{rows}</ul>'
