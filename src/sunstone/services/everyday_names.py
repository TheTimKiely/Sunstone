"""Everyday names: "support", "CS" and "help desk" all mean Customer Support.

Official names come from the data; the other words people use for them are kept as data in
src/sunstone/config/everyday_names.toml (metrics keep theirs in the metric catalog). A name
resolves when exactly one thing has it as its ID, official name or alias, in that order of
preference. Otherwise Sunstone offers the options ("did you mean") rather than guessing: when
several things share an alias, when the words appear in several names, or when the words
look like a misspelling of a name.
"""

from __future__ import annotations

import difflib
import functools
import logging
import re
import tomllib
from collections.abc import Sequence
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path

import pandas as pd
from pydantic import BaseModel, Field

from sunstone.services.input_errors import InputNotUnderstoodError

logger = logging.getLogger(__name__)

EVERYDAY_NAMES_PATH = Path(__file__).resolve().parents[1] / "config" / "everyday_names.toml"
# How alike a misspelling must be to a name to be offered (difflib's ratio, 0 to 1).
CLOSE_MATCH_CUTOFF = 0.75
_NOT_A_NAME_CHARACTER = re.compile(r"[^a-z0-9&]+")


class NameKind(StrEnum):
    TEAM = "team"
    USE_CASE = "use case"
    PROJECT = "project"
    PROVIDER = "provider"
    METRIC = "metric"


# The section of everyday_names.toml for each kind, and the group_names kind it matches.
_SECTION = {
    NameKind.TEAM: "teams",
    NameKind.USE_CASE: "use_cases",
    NameKind.PROJECT: "projects",
    NameKind.PROVIDER: "providers",
}
_GROUP_NAMES_KIND = {
    NameKind.TEAM: "division",
    NameKind.USE_CASE: "use_case",
    NameKind.PROJECT: "project",
}


@dataclass(frozen=True)
class KnownName:
    """Something a user can name: its kind, official ID and name, and everyday aliases."""

    kind: NameKind
    id: str
    name: str
    aliases: tuple[str, ...] = ()
    team_id: str | None = None  # for use cases and projects: the team they belong to


@dataclass(frozen=True)
class NameOptions:
    """The words fit more than one thing: offer these, best first."""

    query: str
    kind: NameKind
    options: tuple[KnownName, ...]


class NameOption(BaseModel):
    name: str = Field(description="The official name: pass it back to choose this option.")
    kind: str
    id: str
    team: str | None = Field(default=None, description="For use cases and projects: the team.")


class NameChoice(BaseModel):
    """The answer when a name fits several things: ask the user which they meant."""

    did_you_mean: str
    rows: list[NameOption]


def name_choice(options: NameOptions, team_names: dict[str, str] | None = None) -> NameChoice:
    """The options as an answer, with each one's team when it has one."""
    team_names = team_names or {}
    listed = ", ".join(f"{option.name}" for option in options.options)
    return NameChoice(
        did_you_mean=f"{options.query!r} could mean more than one {options.kind.value}: "
        f"{listed}. Ask the user which one they meant.",
        rows=[
            NameOption(
                name=option.name,
                kind=option.kind.value,
                id=option.id,
                team=team_names.get(option.team_id, option.team_id) if option.team_id else None,
            )
            for option in options.options
        ],
    )


def normalize(text: str) -> str:
    """Lowercase words without punctuation or extra spaces: "Help-Desk!" is "help desk"."""
    return " ".join(_NOT_A_NAME_CHARACTER.sub(" ", text.lower()).split())


@functools.cache
def everyday_aliases() -> dict[str, dict[str, tuple[str, ...]]]:
    """Aliases from everyday_names.toml, by section and official ID."""
    text = EVERYDAY_NAMES_PATH.read_text(encoding="utf-8")
    raw = tomllib.loads(text)
    aliases = {
        section: {official: tuple(words) for official, words in entries.items()}
        for section, entries in raw.items()
    }
    logger.info(
        "Read everyday names from %s: %d aliases (%d bytes).",
        EVERYDAY_NAMES_PATH,
        sum(len(words) for entries in aliases.values() for words in entries.values()),
        len(text.encode("utf-8")),
    )
    return aliases


def known_names(kind: NameKind, group_names: pd.DataFrame) -> list[KnownName]:
    """The teams, use cases or projects in the data (SunstoneData.group_names), with their
    aliases."""
    aliases = everyday_aliases().get(_SECTION[kind], {})
    rows = group_names[group_names["kind"] == _GROUP_NAMES_KIND[kind]]
    return [
        KnownName(
            kind=kind,
            id=str(row.id),
            name=str(row.name),
            aliases=aliases.get(str(row.id), ()),
            team_id=None
            if kind is NameKind.TEAM or pd.isna(row.division_id)
            else str(row.division_id),
        )
        for row in rows.itertuples(index=False)
    ]


def known_providers(provider_names: Sequence[str]) -> list[KnownName]:
    aliases = everyday_aliases().get(_SECTION[NameKind.PROVIDER], {})
    return [
        KnownName(kind=NameKind.PROVIDER, id=name, name=name, aliases=aliases.get(name, ()))
        for name in provider_names
    ]


def matching_names(query: str, known: Sequence[KnownName]) -> tuple[list[KnownName], bool]:
    """The things the words could mean, and whether the match is exact (an ID, official name
    or alias) rather than partial or a possible misspelling."""
    words = normalize(query)
    if not words:
        return [], False
    exact = [item for item in known if words in {normalize(item.id), normalize(item.name)}]
    if exact:
        return exact, True
    by_alias = [item for item in known if words in {normalize(alias) for alias in item.aliases}]
    if by_alias:
        return by_alias, True
    query_words = set(words.split())
    partial = [
        item
        for item in known
        if words in normalize(item.name) or query_words <= set(normalize(item.name).split())
    ]
    if partial:
        return partial, False
    spellings = {normalize(item.name): item for item in known} | {
        normalize(alias): item for item in known for alias in item.aliases
    }
    close = difflib.get_close_matches(words, list(spellings), n=3, cutoff=CLOSE_MATCH_CUTOFF)
    return list(dict.fromkeys(spellings[spelling] for spelling in close)), False


def resolve_name(
    query: str, known: Sequence[KnownName], kind: NameKind
) -> KnownName | NameOptions:
    """The one thing the words mean, or the options when they could mean several.

    Raises InputNotUnderstoodError, listing valid names, when nothing fits.
    """
    matches, is_exact = matching_names(query, known)
    if len(matches) == 1 and (is_exact or normalize(query) in normalize(matches[0].name)):
        return matches[0]
    if matches:
        return NameOptions(query=query, kind=kind, options=tuple(matches))
    examples = ", ".join(f"'{item.name}'" for item in known[:6])
    raise InputNotUnderstoodError(
        f"Sunstone has no {kind.value} called {query!r}. Try one of: {examples}."
    )
