"""Change the review and the accepted wordings in a case's case.toml, keeping everything else,
comments included.

Python reads TOML but does not write it, so these functions change the text. Each result is read
back and compared with what it should hold, so an unusual layout raises an error and is never
saved wrongly. Only comments inside the [[accepted_wordings]] and [[rejected_wordings]] sections
are lost, when the accepted wordings are rewritten.
"""

from __future__ import annotations

import json
import re
import tomllib
from collections.abc import Sequence
from datetime import date
from typing import Any

from sunstone.contract_evaluation.cases import DESCRIPTION_FILE
from sunstone.contract_evaluation.scoring import AcceptedWording

FIRST_TABLE = re.compile(r"^[ \t]*\[\[?[ \t]*\w", re.MULTILINE)


def with_review(text: str, reviewed_by: str, reviewed_on: date | None) -> str:
    """case.toml's text with the review filled in, or cleared by an empty name and no date."""
    changed = _with_line(text, "reviewed_by", f"reviewed_by = {_toml_text(reviewed_by)}")
    date_line = (
        "# reviewed_on = 2026-01-31"
        if reviewed_on is None
        else f"reviewed_on = {reviewed_on.isoformat()}"
    )
    changed = _with_line(changed, "reviewed_on", date_line)
    expected = tomllib.loads(text) | {"reviewed_by": reviewed_by}
    expected.pop("reviewed_on", None)
    if reviewed_on is not None:
        expected["reviewed_on"] = reviewed_on
    return _checked(changed, expected)


def with_accepted_wordings(text: str, wordings: Sequence[AcceptedWording]) -> str:
    """case.toml's text with these accepted wordings in place of the ones it has. The
    wordings the reviewer rejected are kept as they are."""
    first_table = FIRST_TABLE.search(text)
    description = text[: first_table.start()] if first_table else text
    sections = [
        "\n[[accepted_wordings]]\n"
        f"field = {_toml_text(wording.field)}\n"
        f"reviewed = {_toml_text(wording.reviewed)}\n"
        f"accepted = [{', '.join(_toml_text(accepted) for accepted in wording.accepted)}]\n"
        for wording in wordings
    ]
    expected = tomllib.loads(text)
    sections += [
        "\n[[rejected_wordings]]\n"
        f"field = {_toml_text(rejection['field'])}\n"
        f"rejected = [{', '.join(_toml_text(each) for each in rejection['rejected'])}]\n"
        for rejection in expected.get("rejected_wordings", [])
    ]
    expected.pop("accepted_wordings", None)
    if wordings:
        expected["accepted_wordings"] = [wording.model_dump() for wording in wordings]
    return _checked(description.rstrip() + "\n" + "".join(sections), expected)


def _with_line(text: str, key: str, line: str) -> str:
    """Replace the line that sets key, or its commented-out example, or add the line."""
    first_table = FIRST_TABLE.search(text)
    end = first_table.start() if first_table else len(text)
    description, tables = text[:end], text[end:]
    for comment in ("", "#[ \t]*"):
        pattern = re.compile(rf"^[ \t]*{comment}{key}[ \t]*=[^\r\n]*", re.MULTILINE)
        if pattern.search(description):
            return pattern.sub(lambda _: line, description, count=1) + tables
    return f"{description.rstrip()}\n{line}\n" + (f"\n{tables}" if tables else "")


def _toml_text(value: str) -> str:
    # A JSON string is also a TOML basic string.
    return json.dumps(value, ensure_ascii=False)


def _checked(changed: str, expected: dict[str, Any]) -> str:
    if tomllib.loads(changed) != expected:
        raise ValueError(
            f"{DESCRIPTION_FILE} is laid out in a way this change can't be made safely in, so "
            "nothing was saved. Edit the file by hand."
        )
    return changed
