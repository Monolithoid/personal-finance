"""Colour of each category, and the spending charts.

Only a few hues stay distinct: the categories that cost the most over the whole ledger
get one each, the others share the grey of "Autres". The name is always written next to
the colour. The content security policy forbids inline styles: colours are CSS classes
and bar sizes are SVG attributes.
"""

from __future__ import annotations

from html import escape

from .french import MONTHS, euros, month

SLOTS = ("c1", "c2", "c3", "c4", "c5")  # order checked for colour-blind separation when stacked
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


def spending_charts(months: list[tuple[str, dict[str | None, int]]], palette: Palette) -> str:
    if not months:
        return ""
    stacks = [(key, palette.groups(totals)) for key, totals in months]
    top = max(sum(cents for _, _, cents in groups) for _, groups in stacks)
    columns, table = [], []
    for key, groups in stacks:
        total = sum(cents for _, _, cents in groups)
        y, rects = float(BAR_HEIGHT), []
        for name, css, cents in groups:
            if not cents:
                continue
            height = cents * BAR_HEIGHT / top
            y -= height
            rects.append(
                f'<rect class="{css}" x="0" y="{y:.1f}" width="32" height="{max(height - 2, 1):.1f}">'
                f"<title>{escape(month(key))} · {escape(name)} : {euros(cents)}</title></rect>"
            )
        columns.append(
            f'<div class="column"><span class="value">{round(total / 100)}\u00a0€</span>'
            f'<svg width="32" height="{BAR_HEIGHT}" aria-hidden="true">{"".join(rects)}</svg>'
            f'<span class="value">{MONTHS[int(key[5:]) - 1]}</span></div>'
        )
        table.append(f'<tr><th scope="row">{escape(month(key))}</th><td class="amount">{euros(total)}</td></tr>')
    used = [(n, c) for i, (n, c, _) in enumerate(stacks[0][1]) if any(g[i][2] for _, g in stacks)]
    last_key, last = stacks[-1]
    biggest = max(cents for _, _, cents in last)
    rows = "".join(
        f'<li><span class="key"><span class="dot {css}" aria-hidden="true"></span>{escape(name)}</span>'
        f'<svg width="100%" height="12" aria-hidden="true"><rect class="{css}" width="{cents * 100 / biggest:.1f}%" height="12" rx="3"/></svg>'
        f'<span class="amount">{euros(cents)}</span></li>'
        for name, css, cents in sorted(last, key=lambda g: (g[1] == OTHER, -g[2]))
        if cents
    )
    return (
        '<div class="charts"><section class="panel"><h2>Dépenses par mois</h2>'
        f'<div class="columns">{"".join(columns)}</div>'
        f'<p class="legend">{"".join(_legend_item(n, c) for n, c in used)}</p>'
        f'<details><summary>Totaux en tableau</summary><table>{"".join(table)}</table></details></section>'
        f'<section class="panel"><h2>Par catégorie, {escape(month(last_key))}</h2>'
        f'<ul class="bars">{rows}</ul></section></div>'
    )
