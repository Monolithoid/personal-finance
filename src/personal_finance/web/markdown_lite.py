"""A tiny Markdown to HTML converter for the tutorial text, which stays a plain file anyone
can edit. Supports `#`/`##` headings, paragraphs, `-` and `1.` lists, **bold** and
[links](/path) to pages of the site. All text is escaped; other links are left as text."""

from __future__ import annotations

import re
from html import escape

_INLINE = re.compile(r"\*\*(.+?)\*\*|\[([^\]]+)\]\((/[^)\s]*)\)")
_ORDERED = re.compile(r"\d+\.\s+")


def inline(text: str) -> str:
    out, last = [], 0
    for found in _INLINE.finditer(text):
        out.append(escape(text[last:found.start()]))
        if found.group(1) is not None:
            out.append(f"<strong>{inline(found.group(1))}</strong>")
        else:
            out.append(f'<a href="{escape(found.group(3))}">{escape(found.group(2))}</a>')
        last = found.end()
    out.append(escape(text[last:]))
    return "".join(out)


def blocks(source: str) -> list[tuple[str, list[str]]]:
    """(kind, lines) for each block: h1, h2, p, ul, ol."""
    found: list[tuple[str, list[str]]] = []
    for line in source.splitlines():
        line = line.strip()
        if not line:
            found.append(("", []))
        elif line.startswith("## "):
            found.append(("h2", [line[3:]]))
        elif line.startswith("# "):
            found.append(("h1", [line[2:]]))
        elif line.startswith("- "):
            found.append(("ul", [line[2:]]))
        elif _ORDERED.match(line):
            found.append(("ol", [_ORDERED.sub("", line, count=1)]))
        else:
            found.append(("p", [line]))
    merged: list[tuple[str, list[str]]] = []
    for kind, lines in found:
        if not kind:
            merged.append(("", []))  # a blank line ends a paragraph
        elif merged and merged[-1][0] == kind and kind in ("ul", "ol", "p"):
            merged[-1][1].extend(lines)
        else:
            merged.append((kind, lines))
    return [b for b in merged if b[0]]


def render(source: str) -> str:
    """HTML of the text: each `##` section is wrapped in <section class="tuto">."""
    html, open_section = [], False
    for kind, lines in blocks(source):
        if kind == "h2":
            html.append("</section>" if open_section else "")
            html.append(f'<section class="tuto"><h2>{inline(lines[0])}</h2>')
            open_section = True
        elif kind == "h1":
            html.append(f'<h2 id="tutorial-title">{inline(lines[0])}</h2>')
        elif kind == "p":
            muted = ' class="muted"' if not open_section else ""
            html.append(f"<p{muted}>{inline(' '.join(lines))}</p>")
        else:
            items = "".join(f"<li>{inline(item)}</li>" for item in lines)
            html.append(f"<{kind}>{items}</{kind}>")
    if open_section:
        html.append("</section>")
    return "".join(html)
