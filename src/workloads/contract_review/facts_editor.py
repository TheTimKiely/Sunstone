"""A contract's facts on a page: read them beside the contract, and correct them.

FactsEditor shows the facts as panels of fields and saves each edit as soon as its field is left. An
edit that breaks a rule is not saved: a window says which rule and why, and the field goes back to
its saved value. Fields that depend on each other, such as an amount and its quote, can be changed
together in one edit. The rules are in sunstone.contract_fact_rules.

Where an edit is saved is the page's business: it passes save_facts. The page also loads
facts_editor.css, puts the facts in a container with key="answer", and calls show_open_window at its
end. With read_only, the same panels show facts that can't be changed. Used by the reviewed answer
editor (reviewed_answer_editor/) and the dashboard's Contracts page (metrics_dashboard/).
"""

from __future__ import annotations

import dataclasses
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any

import streamlit as st
from streamlit.delta_generator import DeltaGenerator

from sunstone.contract_extraction import ContractDocumentText, lines_of_quote
from sunstone.contract_fact_rules import (
    BrokenRule,
    FactPath,
    RulesBrokenError,
    with_item_added,
    with_item_removed,
    with_value,
)
from sunstone.contract_ontology import BillingFrequency, KeyTerm, PriceBasis, PriceType
from workloads.contract_review.contract_pane import contract_html

STYLE_SHEET = Path(__file__).with_name("facts_editor.css")
CHOICE_LABELS = {
    "unit_price": "one unit",
    "total_price": "the whole quantity",
    "semi_annual": "semi-annual",
    "one_time": "one time",
    "contract_period": "contract period",
    "billing_terms": "billing terms",
    "price_terms": "prices",
}


@dataclass(frozen=True)
class Field:
    """How one field of the answer is shown and edited."""

    name: str
    label: str
    # text, long_text, optional_text, optional_days, date, optional_date or choice
    kind: str = "text"
    choices: tuple[str, ...] = ()
    help: str | None = None
    is_number: bool = False  # lined up at the right of its column

    def shown(self, value: Any) -> Any:
        """The file's value as the widget holds it."""
        if self.kind == "optional_date" and value is None:
            return None
        if self.kind in ("date", "optional_date"):
            try:
                return date.fromisoformat(value)
            except ValueError:
                return None  # not a date in the file; the page lists the broken rule
        if self.kind == "choice":
            return value
        return "" if value is None else str(value)

    def entered(self, value: Any) -> Any:
        """The widget's value as the file holds it. A value of the wrong type is passed on as
        typed, so that the rules refuse it and can say what was entered."""
        if self.kind == "date":
            return value.isoformat() if value else ""
        if self.kind == "optional_date":
            return value.isoformat() if value else None
        if self.kind == "choice":
            return value
        text = " ".join(value.split())
        if self.kind == "optional_text":
            return text or None
        if self.kind == "optional_days":
            return int(text) if text.isdecimal() else (text or None)
        return text


def choices_of(enum: type[Any]) -> tuple[str, ...]:
    return tuple(member.value for member in enum)


SERVICE = Field("service_name", "Service")
PRICE_TYPE = Field(
    "price_type",
    "Price type",
    "choice",
    choices_of(PriceType),
    "contracted: what this customer pays. list: a public price shown for comparison.",
)
AMOUNT = Field("amount", "Amount", is_number=True)
UNIT = Field("pricing_unit", "Unit")
QUANTITY = Field(
    "quantity", "Quantity", "optional_text", help="Empty when none is bought.", is_number=True
)
CURRENCY = Field("billing_currency", "Currency")
PRICE_BASIS = Field("price_basis", "Pays for", "choice", choices_of(PriceBasis))
APPLIES_TO = Field("applies_to", "Applies to")
FREQUENCY = Field("billing_frequency", "Invoiced", "choice", choices_of(BillingFrequency))
DUE_DAYS = Field(
    "payment_due_days",
    "Due (days)",
    "optional_days",
    help="Empty when not stated.",
    is_number=True,
)
FIRST_DAY = Field("first_day", "First day", "date")
LAST_DAY = Field("last_day", "Last day", "date")
PRICE_FIRST_DAY = Field(
    "first_day",
    "Price starts",
    "optional_date",
    help="The first day of this price. Empty when it applies from the contract's first day.",
)
PRICE_LAST_DAY = Field(
    "last_day",
    "Price ends",
    "optional_date",
    help="The last day of this price. Empty when it applies until the contract's last day.",
)
TERM = Field("term", "Term", "choice", choices_of(KeyTerm))
DETAIL = Field("detail", "What is missing", "long_text")


@dataclass(frozen=True)
class FactKind:
    """A kind of fact that has quotes, and its fields in the order the file has them."""

    name: str
    fields: tuple[Field, ...]


FACT_KINDS = {
    "contract_period": FactKind("contract period", (FIRST_DAY, LAST_DAY)),
    "billing_terms": FactKind("billing term", (APPLIES_TO, FREQUENCY, DUE_DAYS)),
    "price_terms": FactKind(
        "price",
        (
            SERVICE,
            PRICE_TYPE,
            PRICE_BASIS,
            AMOUNT,
            CURRENCY,
            UNIT,
            QUANTITY,
            PRICE_FIRST_DAY,
            PRICE_LAST_DAY,
        ),
    ),
}


@dataclass(frozen=True)
class RefusedEdit:
    broken: list[BrokenRule]
    fact_path: FactPath | None  # the fact it changed, when its fields can be changed together
    fact: dict[str, Any] | None  # that fact with the refused edit in it


state = st.session_state  # the widgets' values, by key


def nothing_to_save(_facts: dict[str, Any]) -> bool:
    raise RuntimeError("The page did not say where edits are saved (save_facts).")


@dataclass
class FactsEditor:
    """One contract's facts, open on a page. The page keeps it in the session's state, so that an
    edit made before the page is run again is saved to the same facts."""

    name: str = ""  # which contract, as part of every widget's key
    facts: dict[str, Any] = dataclasses.field(default_factory=dict)  # as saved
    documents: Sequence[ContractDocumentText] = ()
    # Saves edited facts and puts what was saved in .facts. False: they were changed elsewhere, so
    # nothing was saved. Raises RulesBrokenError when the edit breaks a rule.
    save_facts: Callable[[dict[str, Any]], bool] = nothing_to_save
    read_only: bool = False  # every field is shown, and none can be changed
    version: int = 0
    selected: FactPath | None = None  # the fact whose quotes are shown
    refused: RefusedEdit | None = None  # the edit that the open window explains
    together: tuple[Any, ...] | None = None  # the fact that the open window changes

    # Saving

    def save(
        self, new_facts: dict[str, Any], fact_path: FactPath | None = None
    ) -> RulesBrokenError | None:
        """Save edited facts. Returns the refusal when the edit breaks a rule."""
        try:
            saved = self.save_facts(new_facts)
        except RulesBrokenError as refused:
            return refused
        if saved and fact_path is not None:
            self.selected = fact_path
        return None

    def show_saved_values(self) -> None:
        """Give every widget a new key, so each is made again from what the file holds."""
        self.version += 1

    def save_edit(self, new_facts: dict[str, Any], fact_path: FactPath | None = None) -> bool:
        """Save an edit made on the page itself. A refused edit opens the window that explains it."""
        refused = self.save(new_facts, fact_path)
        if refused is None:
            return True
        fact: Any = None
        if fact_path is not None:
            fact = new_facts
            for part in fact_path:
                fact = fact[part]
        self.refused = RefusedEdit(refused.broken_rules, fact_path if fact else None, fact)
        self.show_saved_values()
        return False

    def field_edited(self, key: str, path: FactPath, field: Field) -> None:
        value = field.entered(state[key])
        saved = self.save_edit(with_value(self.facts, path, value), fact_path_of(path))
        if saved and state[key] != field.shown(value):
            self.show_saved_values()  # extra spaces were removed

    def quote_edited(self, quote_key: str, place_key: str, path: FactPath) -> None:
        quote = evidence_quote(state[quote_key], state[place_key])
        self.save_edit(with_value(self.facts, path, quote), fact_path_of(path))

    def quote_added(self, quote_key: str, place_key: str, fact_path: FactPath) -> None:
        quote = evidence_quote(state[quote_key], state[place_key])
        self.save_edit(with_item_added(self.facts, (*fact_path, "evidence"), quote), fact_path)
        self.show_saved_values()

    def term_added(self, term_key: str, detail_key: str) -> None:
        item = {"term": state[term_key], "detail": DETAIL.entered(state[detail_key])}
        self.save_edit(with_item_added(self.facts, ("terms_not_found",), item))
        self.show_saved_values()

    def item_removed(self, path: FactPath) -> None:
        fact_path = fact_path_of(path)
        if path == ("contract_period",):
            new_facts = with_value(self.facts, path, None)
        else:
            new_facts = with_item_removed(self.facts, path)
        removes_fact = path == fact_path
        if self.save_edit(new_facts, None if removes_fact else fact_path) and removes_fact:
            self.selected = None
        self.show_saved_values()

    def select(self, path: FactPath | None) -> None:
        self.selected = path

    def close_window(self) -> None:
        self.refused = None
        self.together = None

    def edit_together(self, path: tuple[Any, ...], fact: dict[str, Any] | None) -> None:
        """Open the window that changes all of a fact's fields at once. A path that ends in None is
        a new fact."""
        self.close_window()
        self.together = (path, fact)
        self.show_saved_values()

    def selection_exists(self) -> bool:
        match self.selected:
            case ("contract_period",):
                return self.facts["contract_period"] is not None
            case (str(list_name), int(index)):
                return index < len(self.facts[list_name])
        return self.selected is None

    # Widgets

    def key_for(self, *parts: object) -> str:
        return "-".join(str(part) for part in (self.version, self.name, *parts))

    def show_field(
        self,
        field: Field,
        value: Any,
        key: str,
        *,
        path: FactPath | None = None,
        label: str | None = None,
        width: int | None = None,
    ) -> None:
        """One field's widget. With a path, each change is saved there at once. A label given here is
        only for screen readers, because the field's column has a heading."""
        if key not in state:
            state[key] = field.shown(value)
        options: dict[str, Any] = {
            "key": key,
            "label_visibility": "collapsed" if label else "visible",
            "help": None if label else field.help,
            "width": width or "stretch",
            "disabled": self.read_only,
        }
        if path is not None:
            options |= {"on_change": self.field_edited, "args": (key, path, field)}
        label = label or field.label
        if field.kind in ("date", "optional_date"):
            st.date_input(
                label,
                min_value=date(1990, 1, 1),
                max_value=date(2100, 12, 31),
                format="YYYY-MM-DD",
                **options,
            )
        elif field.kind == "choice":
            choices = list(field.choices)
            if state[key] not in choices:  # not an allowed value; the page lists the broken rule
                choices.append(state[key])
            st.selectbox(label, choices, format_func=lambda c: CHOICE_LABELS.get(c, c), **options)
        elif field.kind == "long_text":
            st.text_area(label, height="content", **options)
        else:
            st.text_input(label, **options)

    def show_cell(self, field: Field, path: FactPath, value: Any, row_name: str) -> None:
        """A field in a table row."""
        field_path = (*path, field.name)
        self.show_field(
            field,
            value,
            self.key_for(*field_path),
            path=field_path,
            label=f"{field.label}, {row_name}",
        )

    def places(self) -> list[tuple[str, int]]:
        return [
            (document.document_file, number)
            for document in self.documents
            for number in range(1, len(document.pages) + 1)
        ]

    def show_quote_fields(
        self,
        quote: dict[str, Any] | None,
        quote_key: str,
        place_key: str,
        *,
        in_row: bool = False,
        **options: Any,
    ) -> None:
        """A quote and where it is found, one above the other or in a row."""
        choices = self.places()
        if quote_key not in state:
            state[quote_key] = quote["quote"] if quote else ""
        if place_key not in state:
            state[place_key] = (quote["document_file"], quote["page"]) if quote else choices[0]
        if state[place_key] not in choices:
            choices.append(state[place_key])
        if in_row:
            place_column, quote_column = st.columns([1.2, 2.65], gap="xsmall")
        else:
            quote_column, place_column = st.container(), st.container()
        quote_column.text_area(
            "Quote, copied exactly from the contract",
            key=quote_key,
            height="content",
            label_visibility="collapsed",
            placeholder="Copy the exact words from the contract",
            disabled=self.read_only,
            **options,
        )
        place_column.selectbox(
            "Found in",
            choices,
            key=place_key,
            format_func=lambda place: f"{place[0]}, page {place[1]}",
            label_visibility="collapsed",
            disabled=self.read_only,
            **options,
        )
        if in_row and quote and (line := self.line_in_contract(quote)):
            place_column.caption(line)

    def line_in_contract(self, quote: dict[str, Any]) -> str | None:
        """Where a quote is on its page, such as Line 23. None when it is not on the page; the page
        lists the broken rule."""
        for document in self.documents:
            page = quote["page"]
            if document.document_file == quote["document_file"] and page <= len(document.pages):
                lines = lines_of_quote(document.pages[page - 1], quote["quote"])
                if lines:
                    first, last = lines
                    return f"Line {first}" if first == last else f"Lines {first} to {last}"
        return None

    def show_remove(self, path: FactPath, what: str, *, icon_only: bool = False) -> None:
        if self.read_only:
            return
        label = ":material/delete:" if icon_only else f"Remove {what}"
        with st.popover(label, type="tertiary", help=f"Remove this {what}" if icon_only else None):
            st.write(f"Remove this {what}?")
            st.button(
                f"Remove {what}",
                key=self.key_for("remove", *path),
                on_click=self.item_removed,
                args=(path,),
                type="primary",
            )

    def show_select_button(self, path: FactPath, what: str) -> None:
        selected = self.selected == path
        st.button(
            ":material/expand_less:" if selected else ":material/format_quote:",
            key=self.key_for("select", *path),
            help=f"Hide this {what}'s quotes" if selected else f"Show this {what}'s quotes",
            type="tertiary",
            on_click=self.select,
            args=(None if selected else path,),
        )

    def show_fact_details(self, path: FactPath, fact: dict[str, Any]) -> None:
        """What opens under the chosen fact: its quotes, and the fields that are not in its row."""
        kind = FACT_KINDS[str(path[0])]
        with st.container(key="details", gap="xsmall"):
            for index, quote in enumerate(fact["evidence"]):
                quote_path = (*path, "evidence", index)
                quote_key, place_key = (
                    self.key_for(*quote_path, "quote"),
                    self.key_for(*quote_path, "place"),
                )
                quote_column, remove_column = st.columns([14, 1], gap="xsmall")
                with quote_column:
                    self.show_quote_fields(
                        quote,
                        quote_key,
                        place_key,
                        in_row=True,
                        on_change=self.quote_edited,
                        args=(quote_key, place_key, quote_path),
                    )
                with remove_column:
                    self.show_remove(quote_path, "quote", icon_only=True)
            with st.container(
                key="details-fields", horizontal=True, vertical_alignment="center", gap="small"
            ):
                if path[0] == "price_terms":
                    for field, width in (
                        (PRICE_BASIS, 205),
                        (CURRENCY, 120),
                        (PRICE_FIRST_DAY, 212),
                        (PRICE_LAST_DAY, 212),
                    ):
                        field_path = (*path, field.name)
                        self.show_field(
                            field,
                            fact.get(field.name),  # an older answer has no dates for a price
                            self.key_for(*field_path),
                            path=field_path,
                            width=width,
                        )
                if self.read_only:
                    return
                with st.popover(":material/add: Quote", type="tertiary", help="Add a quote"):
                    quote_key, place_key = (
                        self.key_for(*path, "new quote"),
                        self.key_for(*path, "new place"),
                    )
                    self.show_quote_fields(None, quote_key, place_key)
                    st.button(
                        "Add quote",
                        key=self.key_for(*path, "add quote"),
                        type="primary",
                        on_click=self.quote_added,
                        args=(quote_key, place_key, path),
                    )
                st.button(
                    "Change fields together",
                    key=self.key_for(*path, "together"),
                    type="tertiary",
                    help="Save several changes as one edit, such as an amount and its quote.",
                    on_click=self.edit_together,
                    args=(path, fact),
                )
                self.show_remove(path, kind.name)

    # Windows

    def show_open_window(self) -> None:
        """Only one window can be open. It stays until it is closed or its changes are saved."""
        if self.refused:
            self.show_refused_edit(self.refused)
        elif self.together:
            self.show_together(*self.together)

    def show_refused_edit(self, refused: RefusedEdit) -> None:
        @st.dialog(
            "This change breaks a rule, so it wasn't saved",
            width="medium",
            icon=":material/error:",
            on_dismiss=self.close_window,
        )
        def window() -> None:
            show_broken_rules(refused.broken)
            st.write("The earlier value is still saved.")
            with st.container(horizontal=True):
                if st.button("Keep the saved value", type="primary"):
                    self.close_window()
                    st.rerun()
                if refused.fact_path is not None and st.button(
                    "Change fields together",
                    help="Start from your change, and change the other fields it depends on as well.",
                ):
                    self.edit_together(refused.fact_path, refused.fact)
                    st.rerun()

        window()

    def show_together(self, path: tuple[Any, ...], fact: dict[str, Any] | None) -> None:
        """The window with all of one fact's fields, saved as one edit, beside the contract to copy
        quotes from. For a new fact, fact is None."""
        kind = FACT_KINDS[path[0]]
        title = f"Add {kind.name}" if fact is None else "Change fields together"

        @st.dialog(title, width="large", icon=":material/edit_note:", on_dismiss=self.close_window)
        def window() -> None:
            fields_column, contract_column = st.columns([1.4, 1], gap="medium")
            with fields_column:
                self.show_together_fields(path, fact)
            with contract_column:
                evidence = fact["evidence"] if fact else []
                st.iframe(contract_html(self.documents, evidence), height=560, alt="The contract")

        window()

    def show_together_fields(self, path: tuple[Any, ...], fact: dict[str, Any] | None) -> None:
        """The fields, the quotes and the Save button of that window."""
        kind = FACT_KINDS[path[0]]
        st.write(
            f"Fill in the new {kind.name}. It is saved when you select Save."
            if fact is None
            else "These changes are checked and saved as one edit."
        )
        keys = {}
        for start in range(0, len(kind.fields), 3):
            for column, field in zip(st.columns(3), kind.fields[start : start + 3], strict=False):
                keys[field.name] = self.key_for("together", *path, field.name)
                new_value: Any = field.choices[0] if field.kind == "choice" else ""
                if field.kind == "optional_date":
                    new_value = None
                with column:
                    value = fact.get(field.name) if fact else new_value
                    self.show_field(field, value, keys[field.name])
        st.caption("Quotes. An empty one is ignored.")
        quote_keys = []
        # One empty quote more than the fact has, so a quote can be added in the same edit.
        for index, quote in enumerate([*(fact["evidence"] if fact else []), None]):
            quote_key = self.key_for("together", *path, "quote", index)
            place_key = self.key_for("together", *path, "place", index)
            self.show_quote_fields(quote, quote_key, place_key)
            quote_keys.append((quote_key, place_key))

        if st.button("Save", type="primary"):
            quotes = [evidence_quote(state[quote], state[place]) for quote, place in quote_keys]
            new_fact = {"evidence": [quote for quote in quotes if quote["quote"]]} | {
                field.name: field.entered(state[keys[field.name]]) for field in kind.fields
            }
            if path[-1] is None:
                fact_path = (path[0], len(self.facts[path[0]]))
                new_facts = with_item_added(self.facts, path[:1], new_fact)
            else:
                fact_path = path
                new_facts = with_value(self.facts, path, new_fact)
            refused = self.save(new_facts, fact_path)
            if refused:
                st.error("Nothing was saved, because these changes break a rule.")
                show_broken_rules(refused.broken_rules)
            else:
                self.close_window()
                self.show_saved_values()
                st.rerun()

    # The panels

    def show_prices(self) -> None:
        self.show_facts(
            "price_terms",
            "Prices",
            (SERVICE, PRICE_TYPE, AMOUNT, UNIT, QUANTITY),
            [4.35, 1.95, 1.2, 2.2, 1.2, 0.6],
        )

    def show_billing_terms(self) -> None:
        self.show_facts(
            "billing_terms",
            "Billing terms",
            (APPLIES_TO, FREQUENCY, DUE_DAYS),
            [7, 2.3, 1.6, 0.6],
        )

    def show_vendor_and_period(self) -> None:
        path: FactPath = ("contract_period",)
        period = self.facts["contract_period"]
        _, facts = show_section("vendor", "Vendor and period")
        with facts:
            with st.container(key="vendor-fields"):
                vendor, first, last, button = st.columns(
                    [4.2, 2.8, 2.8, 0.5], gap="xsmall", vertical_alignment="center"
                )
            with vendor:
                self.show_field(
                    Field("service_provider_name", "Vendor"),
                    self.facts["service_provider_name"],
                    self.key_for("service_provider_name"),
                    path=("service_provider_name",),
                )
            if period is None and self.read_only:
                first.text("No period stated")
                return
            if period is None:
                with first:
                    st.button(
                        ":material/add: Add period",
                        key=self.key_for("add period"),
                        type="tertiary",
                        on_click=self.edit_together,
                        args=(path, None),
                    )
                return
            for column, field in ((first, FIRST_DAY), (last, LAST_DAY)):
                field_path = (*path, field.name)
                with column:
                    self.show_field(
                        field, period[field.name], self.key_for(*field_path), path=field_path
                    )
            with button:
                self.show_select_button(path, "contract period")
            if self.selected == path:
                self.show_fact_details(path, period)

    def show_facts(
        self, list_name: str, title: str, fields: tuple[Field, ...], widths: list[float]
    ) -> None:
        """A list of facts as a table: one row each, with the chosen fact's details under its row."""
        kind = FACT_KINDS[list_name]
        facts = self.facts[list_name]
        strip, rows = show_section(list_name, title, len(facts))
        if not self.read_only:
            strip.button(
                ":material/add: Add",
                key=self.key_for("add", list_name),
                type="tertiary",
                help=f"Add a {kind.name}",
                on_click=self.edit_together,
                args=((list_name, None), None),
            )
        with rows:
            if facts:
                with st.container(key=f"headings-{list_name}"):
                    show_column_headings(fields, widths)
            for index, fact in enumerate(facts):
                path = (list_name, index)
                selected = self.selected == path
                row = f"{'selected-row' if selected else 'row'}-{list_name}-{index}"
                with st.container(key=row, gap=None):
                    columns = st.columns(widths, gap=None, vertical_alignment="center", wrap=False)
                for column, field in zip(columns, fields, strict=False):
                    with column:
                        self.show_cell(field, path, fact[field.name], f"{kind.name} {index + 1}")
                with columns[-1]:
                    self.show_select_button(path, kind.name)
                if selected:
                    self.show_fact_details(path, fact)

    def show_terms_not_found(self) -> None:
        terms = self.facts["terms_not_found"]
        strip, rows = show_section("terms_not_found", "Not found", len(terms))
        if not self.read_only:
            with (
                strip,
                st.popover(":material/add: Add", type="tertiary", help="Add a term not found"),
            ):
                term_key, detail_key = self.key_for("new term"), self.key_for("new detail")
                self.show_field(TERM, TERM.choices[0], term_key)
                self.show_field(DETAIL, "", detail_key)
                st.button(
                    "Add term",
                    key=self.key_for("add term"),
                    type="primary",
                    on_click=self.term_added,
                    args=(term_key, detail_key),
                )
        with rows:
            for index, item in enumerate(terms):
                path = ("terms_not_found", index)
                with st.container(key=f"row-terms_not_found-{index}", gap=None):
                    term, detail, remove = st.columns([1.6, 7, 0.55], gap=None)
                with term:
                    self.show_cell(TERM, path, item["term"], f"term {index + 1}")
                with detail:
                    self.show_cell(DETAIL, path, item["detail"], f"term {index + 1}")
                with remove:
                    self.show_remove(path, "term", icon_only=True)

    def show_contract(self) -> None:
        """The contract, with the chosen fact's quotes highlighted."""
        evidence = []
        if self.selected:
            fact: Any = self.facts
            for part in self.selected:
                fact = fact[part]
            evidence = fact["evidence"]
        with st.container(key="contract", gap=None):
            st.iframe(contract_html(self.documents, evidence), height=800, alt="The contract")


def fact_path_of(path: FactPath) -> FactPath | None:
    """The fact a field is in: ("price_terms", 0) for ("price_terms", 0, "amount")."""
    if path[0] == "contract_period":
        return path[:1]
    return path[:2] if path[0] in FACT_KINDS else None


def evidence_quote(quote: str, place: tuple[str, int]) -> dict[str, Any]:
    document_file, page = place
    return {"document_file": document_file, "page": page, "quote": quote.strip()}


def show_broken_rules(broken: list[BrokenRule]) -> None:
    for each in broken:
        with st.container(border=True, gap="xsmall"):
            # Text from the contract is shown as written: "$" and "*" are not formatting.
            st.text(each.where)
            for heading, text in (
                ("The rule", each.rule),
                ("How this breaks it", each.explanation),
            ):
                st.caption(heading)
                st.text(text)


def show_section(name: str, title: str, count: int | None = None) -> tuple[DeltaGenerator, ...]:
    """A panel for one kind of fact: the strip at its left with the title, and the space for the
    facts."""
    with st.container(key=f"section-{name}", horizontal=True, gap=None, wrap=False):
        strip = st.container(key=f"rail-{name}", width=104, gap=None)
        facts = st.container(key=f"facts-{name}", gap=None)
    counted = "" if count is None else f'<div class="count">{count}</div>'
    strip.html(f"<h2>{title}</h2>{counted}")
    return strip, facts


def show_column_headings(fields: Sequence[Field], widths: list[float]) -> None:
    for column, field in zip(st.columns(widths, gap=None, wrap=False), fields, strict=False):
        kind = " number" if field.is_number else ""
        column.html(f'<span class="column-heading{kind}">{field.label}</span>')
