"""The contract beside the answer: each document as a readable page, with the chosen fact's
quotes highlighted and scrolled into view."""

from __future__ import annotations

import html
import re
from collections.abc import Sequence
from typing import Any

from sunstone.contract_extraction import ContractDocumentText, comparable

# Marks around highlighted text, from Unicode's private use area, until the text is HTML.
START, END = "\ue000", "\ue001"
TABLE_LINE = re.compile(r"^\s*\|?[\s:|-]+\|[\s:|-]*$")  # |---|---|
# The characters a quote may write differently from the page (contract_extraction.comparable).
SAME_CHARACTER_PATTERNS = {
    "'": "['\u2018\u2019]",
    '"': '["\u201c\u201d]',
    "-": "[-\u2013\u2014]",
}
STYLE = """
body { margin: 0; padding: 0 14px 14px; color: #101c36; background: #fff;
       font: 13.5px/1.5 "Segoe UI", sans-serif; }
h1 { font-size: 13px; color: #1c46c4; font-weight: 600; margin: 0 -14px 8px; padding: 6px 14px;
     background: #fff; border-bottom: 1px solid #b4c5e2; position: sticky; top: 0; }
h2 { font-size: 14.5px; margin: 12px 0 4px; }
p { margin: 0 0 7px; }
table { border-collapse: collapse; margin: 0 0 10px; width: 100%; font-size: 13px; }
td { border: 1px solid #b4c5e2; padding: 4px 7px; vertical-align: top; }
tr:first-child td { background: #e3ebfa; font-weight: 600; }
mark { background: #ffcf33; color: inherit; padding: 1px 0; }
"""
SCROLL_TO_QUOTE = """
const mark = document.querySelector("mark");
if (mark) {
  document.scrollingElement.scrollTop =
    mark.getBoundingClientRect().top + window.scrollY - window.innerHeight / 3;
}
"""


def contract_html(
    documents: Sequence[ContractDocumentText], evidence: Sequence[dict[str, Any]]
) -> str:
    """The whole contract as an HTML page, with the quotes in evidence highlighted."""
    parts = []
    for document in documents:
        for number, page in enumerate(document.pages, start=1):
            name = document.document_file
            if len(document.pages) > 1:
                name += f", page {number}"
            quotes = [
                quote["quote"]
                for quote in evidence
                if quote["document_file"] == document.document_file and quote["page"] == number
            ]
            parts.append(f"<h1>{html.escape(name)}</h1>{page_html(page, quotes)}")
    return (
        f'<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><style>{STYLE}</style></head>'
        f"<body>{''.join(parts)}<script>{SCROLL_TO_QUOTE}</script></body></html>"
    )


def page_html(page: str, quotes: Sequence[str]) -> str:
    """One page: Markdown headings, tables and paragraphs. Everything else is shown as written."""
    text = _with_marks(page.replace(START, "").replace(END, ""), quotes)
    blocks: list[str] = []
    paragraph: list[str] = []
    rows: list[str] = []
    marked = False  # whether a highlight that began earlier is still open

    def as_html(fragment: str) -> str:
        nonlocal marked
        result = "<mark>" if marked else ""
        for piece in re.split(f"([{START}{END}])", fragment):
            if piece == START:
                result += "<mark>"
                marked = True
            elif piece == END:
                result += "</mark>"
                marked = False
            else:
                result += html.escape(piece)
        return result + ("</mark>" if marked else "")

    def close_blocks() -> None:
        if paragraph:
            blocks.append(f"<p>{' '.join(paragraph)}</p>")
            paragraph.clear()
        if rows:
            blocks.append(f"<table>{''.join(rows)}</table>")
            rows.clear()

    for line in text.splitlines():
        plain = line.replace(START, "").replace(END, "").strip()
        if not plain:
            close_blocks()
        elif plain.startswith("|"):
            if paragraph:
                close_blocks()
            if not TABLE_LINE.match(plain):
                cells = "".join(f"<td>{as_html(cell)}</td>" for cell in _table_cells(line))
                rows.append(f"<tr>{cells}</tr>")
        elif plain.startswith("#"):
            close_blocks()
            heading = re.sub("#+ ?", "", line, count=1).strip()
            blocks.append(f"<h2>{as_html(heading)}</h2>")
        else:
            if rows:
                close_blocks()
            paragraph.append(as_html(line.strip()))
    close_blocks()
    return "".join(blocks)


def _table_cells(line: str) -> list[str]:
    """A Markdown table row's cells. A mark outside the outer bars moves into the nearest cell."""
    cells = line.strip().split("|")
    if len(cells) > 1:
        cells[1] = cells[0].strip() + cells[1]
        cells = cells[1:]
    if len(cells) > 1 and not cells[-1].strip(f" {START}{END}"):
        cells[-2] += cells[-1].strip()
        cells = cells[:-1]
    return [cell.strip() for cell in cells]


def _with_marks(page: str, quotes: Sequence[str]) -> str:
    """The page's text with a mark at each end of every highlighted stretch."""
    highlighted = [False] * len(page)
    for quote in quotes:
        words = comparable(quote).split()
        if not words:
            continue
        pattern = r"[\s|]+".join(
            "".join(SAME_CHARACTER_PATTERNS.get(letter, re.escape(letter)) for letter in word)
            for word in words
        )
        found = re.search(pattern, page)
        if found:
            highlighted[found.start() : found.end()] = [True] * (found.end() - found.start())
    result = []
    before = False
    for letter, now in zip(page, highlighted, strict=True):
        if now != before:
            result.append(START if now else END)
            before = now
        result.append(letter)
    return "".join(result) + (END if before else "")
