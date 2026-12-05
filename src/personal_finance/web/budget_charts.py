"""Charts of the budget page, in SVG. The content security policy forbids inline styles:
colours are CSS classes, sizes are SVG attributes. Texts stay in HTML, so that they do not
shrink with the drawing; hovering a mark gives its figure, and tables give them all."""

from __future__ import annotations

from datetime import date, timedelta
from html import escape

from .french import MONTHS, day, euros, month

HEIGHT = 160
LINE_WIDTH = 600


def legend(*keys: tuple[str, str]) -> str:
    items = "".join(f'<span class="key"><span class="dot {css}" aria-hidden="true"></span>{name}</span>'
                    for name, css in keys)
    return f'<p class="legend">{items}</p>'


def _bar(css: str, x: float, cents: int, top: int, title: str) -> str:
    height = max(cents * HEIGHT / top, 1) if cents else 0
    return (f'<rect class="{css}" x="{x}" y="{HEIGHT - height:.1f}" width="14" height="{height:.1f}" rx="2">'
            f"<title>{escape(title)} : {euros(cents)}</title></rect>")


def months_chart(months: list[dict]) -> str:
    """Money in and out side by side, per complete month."""
    top = max(max(m["income"], m["spending"]) for m in months) or 1
    columns = "".join(
        f'<div class="column"><svg width="30" height="{HEIGHT}" aria-hidden="true">'
        f'{_bar("cin", 0, m["income"], top, month(m["month"]) + " · entrées")}'
        f'{_bar("c3", 16, m["spending"], top, month(m["month"]) + " · sorties")}</svg>'
        f'<span class="value">{MONTHS[int(m["month"][5:]) - 1]}</span></div>'
        for m in months
    )
    return (f'<div class="scroll"><div class="timeline">{columns}</div></div>'
            f'{legend(("Entrées", "cin"), ("Sorties", "c3"))}'
            f'<p class="muted">Échelle : la plus haute barre vaut {euros(top)}.</p>')


def split_bars(rows: list[tuple[str, int, int]]) -> str:
    """rows: (name, fixed cents, everyday cents), as bars of one common scale."""
    top = max(fixed + everyday for _, fixed, everyday in rows) or 1
    items = ""
    for name, fixed, everyday in rows:
        width = fixed * 100 / top
        items += (
            f'<li><span>{escape(name)}</span><svg width="100%" height="12" aria-hidden="true">'
            f'<rect class="c1" width="{width:.1f}%" height="12" rx="2">'
            f"<title>{escape(name)} · fixe : {euros(fixed)}</title></rect>"
            f'<rect class="c2" x="{width + (0.4 if fixed else 0):.1f}%" width="{everyday * 100 / top:.1f}%" height="12" rx="2">'
            f"<title>{escape(name)} · courant : {euros(everyday)}</title></rect></svg>"
            f'<span class="amount">{euros(fixed + everyday)}</span></li>'
        )
    return f'<ul class="bars">{items}</ul>{legend(("Fixe (récurrent)", "c1"), ("Courant", "c2"))}'


def balance_chart(start: date, series: list[tuple[str, str, list[int]]]) -> str:
    """series: (name, class, one balance per day from `start`). Zero is always in view."""
    values = [v for _, _, points in series for v in points]
    low, high = min(0, *values), max(0, *values)
    span = (high - low) or 1
    days = len(series[0][2]) - 1

    def x(i: int) -> float:
        return i * LINE_WIDTH / (days or 1)

    def y(cents: int) -> float:
        return 4 + (high - cents) * (HEIGHT - 8) / span

    marks = f'<line class="zero" x1="0" x2="{LINE_WIDTH}" y1="{y(0):.1f}" y2="{y(0):.1f}"/>'
    for name, css, points in series:
        path = " ".join(f"{x(i):.1f},{y(v):.1f}" for i, v in enumerate(points))
        marks += f'<polyline class="line {css}" fill="none" points="{path}"/>'
    width = LINE_WIDTH / (days or 1)
    for i in range(days + 1):  # a whole column answers the pointer, not only the line
        told = " · ".join(f"{name} : {euros(points[i])}" for name, _, points in series)
        marks += (f'<rect class="hit" fill="transparent" x="{x(i) - width / 2:.1f}" y="0" width="{width:.1f}" height="{HEIGHT}">'
                  f"<title>{day((start + timedelta(days=i)).isoformat())} · {escape(told)}</title></rect>")
    ends = "".join(
        f"<li>{escape(name)} : au plus bas {euros(min(points))}, à la fin {euros(points[-1])}</li>"
        for name, _, points in series
    )
    return (
        f'<svg class="balance" viewBox="0 0 {LINE_WIDTH} {HEIGHT}" preserveAspectRatio="none" aria-hidden="true">{marks}</svg>'
        f'<p class="axis"><span>{day(start.isoformat())}</span>'
        f'<span>{day((start + timedelta(days=days)).isoformat())}</span></p>'
        f"{legend(*[(name, css) for name, css, _ in series])}<ul>{ends}</ul>"
        f'<p class="muted">Le trait gris marque zéro ; haut du graphique : {euros(high)}.</p>'
    )
