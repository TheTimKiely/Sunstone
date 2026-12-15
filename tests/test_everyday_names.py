"""Everyday names: aliases from everyday_names.toml resolve to official names, and words that
fit several things come back as "did you mean" options."""

import pandas as pd
import pytest

from sunstone.services.everyday_names import (
    KnownName,
    NameKind,
    NameOptions,
    known_names,
    name_choice,
    resolve_name,
)
from sunstone.services.input_errors import InputNotUnderstoodError

GROUP_NAMES = pd.DataFrame(
    [
        ("division", "DIV-SUPPORT", "Customer Support", "DIV-SUPPORT"),
        ("division", "DIV-ENG", "Engineering", "DIV-ENG"),
        ("division", "DIV-FINOPS", "Finance Operations", "DIV-FINOPS"),
        ("use_case", "UC-SUPPORT-01", "Support reply drafting", "DIV-SUPPORT"),
        ("use_case", "UC-SUPPORT-02", "Support onboarding summaries", "DIV-SUPPORT"),
        ("use_case", "UC-ENG-02", "Code review", "DIV-ENG"),
    ],
    columns=["kind", "id", "name", "division_id"],
)
TEAMS = known_names(NameKind.TEAM, GROUP_NAMES)
USE_CASES = known_names(NameKind.USE_CASE, GROUP_NAMES)


@pytest.mark.parametrize("words", ["support", "CS", "help desk", "Help-Desk", "Customer Support"])
def test_everyday_words_for_support_all_mean_customer_support(words):
    team = resolve_name(words, TEAMS, NameKind.TEAM)

    assert isinstance(team, KnownName)
    assert team.id == "DIV-SUPPORT"


def test_an_official_id_resolves():
    assert resolve_name("div-eng", TEAMS, NameKind.TEAM).name == "Engineering"


def test_a_misspelling_is_offered_back_rather_than_assumed():
    options = resolve_name("Enginering", TEAMS, NameKind.TEAM)

    assert isinstance(options, NameOptions)
    assert [option.name for option in options.options] == ["Engineering"]


def test_words_that_fit_two_use_cases_come_back_as_options():
    options = resolve_name("support", USE_CASES, NameKind.USE_CASE)

    assert isinstance(options, NameOptions)
    assert [option.id for option in options.options] == ["UC-SUPPORT-01", "UC-SUPPORT-02"]


def test_the_options_say_which_team_each_belongs_to():
    options = resolve_name("support", USE_CASES, NameKind.USE_CASE)

    choice = name_choice(options, {"DIV-SUPPORT": "Customer Support"})

    assert "could mean more than one use case" in choice.did_you_mean
    assert [row.team for row in choice.rows] == ["Customer Support", "Customer Support"]


def test_a_use_case_knows_its_team():
    code_review = resolve_name("PR review", USE_CASES, NameKind.USE_CASE)

    assert code_review.team_id == "DIV-ENG"


def test_an_unknown_name_is_refused_with_valid_names():
    with pytest.raises(InputNotUnderstoodError, match="Try one of: 'Customer Support'"):
        resolve_name("legal", TEAMS, NameKind.TEAM)
