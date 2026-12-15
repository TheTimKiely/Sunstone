"""Errors in what a caller asked for, as opposed to errors in Sunstone.

An adapter shows an InputNotUnderstoodError message to the user as it is: each one says what was
wrong and gives a valid example. Any other exception is a fault, logged with its traceback.
"""

from __future__ import annotations

from enum import StrEnum
from typing import TypeVar

EnumT = TypeVar("EnumT", bound=StrEnum)


class InputNotUnderstoodError(ValueError):
    """An input Sunstone cannot use. The message says what was wrong and gives an example."""


def choose_option(enum_class: type[EnumT], value: str, what: str, example: str) -> EnumT:
    """value as one of a closed list of options; InputNotUnderstoodError lists them if it is not."""
    try:
        return enum_class(value)
    except ValueError as err:
        options = ", ".join(str(member.value) for member in enum_class)
        raise InputNotUnderstoodError(
            f"{value!r} is not a {what}. Choose one of: {options}; for example {example}."
        ) from err
