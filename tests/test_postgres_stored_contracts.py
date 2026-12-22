"""Contracts stored in PostgreSQL, on a disposable database (docs/contracts_page_plan.md,
section 9). No model is called: a stand-in answers.

Set SUNSTONE_TEST_DATABASE_URL to an admin connection whose role may create databases. The
supplied database is never modified. The contract is the fictional order form and its Amendment 1.
Expected prices and dates are read from those two files, and the overcharge is worked out by hand:
98,055,892 tokens x $3 / 1,000,000 = $294.17.
"""

from __future__ import annotations

import json
import logging
import os
from datetime import date
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest

psycopg = pytest.importorskip("psycopg")
pytest.importorskip("anthropic")
pytest.importorskip("pypdf")
from psycopg import sql  # noqa: E402
from psycopg.conninfo import make_conninfo  # noqa: E402
from psycopg.rows import dict_row  # noqa: E402
from sample_contract_packet import (  # noqa: E402
    AMENDMENT,
    LARGE_MODEL_OUTPUT,
    ORDER_FORM,
    amended_facts,
    order_form_facts,
)

from sunstone.config import REPO_ROOT, Settings  # noqa: E402
from sunstone.contract_extraction import comparable  # noqa: E402
from sunstone.contract_fact_rules import RulesBrokenError, with_value  # noqa: E402
from sunstone.db import initialize_database  # noqa: E402
from sunstone.ollama_client import ModelServerError  # noqa: E402
from sunstone.provenance import ProvenanceRun, read_provenance_events  # noqa: E402
from sunstone.stored_contracts import (  # noqa: E402
    ContractActionRefusedError,
    ContractChangedError,
    ContractFile,
    ContractStatus,
    LinesToConfirmError,
    UnusableFileError,
    add_amendment,
    add_contract,
    approve,
    check_contract_tables_exist,
    discard_changes,
    list_contracts,
    read_stored_contract,
    read_with_model,
    remove_contract,
    save_edit,
    start_change,
)
from sunstone.structured_answers import (  # noqa: E402
    AnswerRefusedError,
    ModelReply,
    StopReason,
    TokenCounts,
)

pytestmark = pytest.mark.skipif(
    not os.getenv("SUNSTONE_TEST_DATABASE_URL"),
    reason="Set SUNSTONE_TEST_DATABASE_URL to run disposable PostgreSQL tests",
)

ORDER_FORM_FILE = ContractFile(ORDER_FORM.name, ORDER_FORM.read_bytes())
AMENDMENT_FILE = ContractFile(AMENDMENT.name, AMENDMENT.read_bytes())
VENDOR = "Example AI Vendor, Inc."


class StandInModel:
    """Gives the same answer to every question, or raises it. before_answering runs first."""

    api_name = "a stand-in"
    model = "stand-in-1"

    def __init__(self, answer, before_answering=lambda: None) -> None:
        self.answer = answer
        self.before_answering = before_answering

    def ask(self, **_) -> ModelReply:
        self.before_answering()
        if isinstance(self.answer, Exception):
            raise self.answer
        return ModelReply(
            text=json.dumps(self.answer),
            model=self.model,
            stop_reason=StopReason.FINISHED,
            tokens=TokenCounts(input=1000, cache_write=0, cache_read=0, output=200),
            raw_reply={},
        )


@pytest.fixture(scope="module")
def database_url():
    admin_dsn = os.environ["SUNSTONE_TEST_DATABASE_URL"]
    name = "sunstone_test_" + uuid4().hex
    with psycopg.connect(admin_dsn, autocommit=True) as admin:
        admin.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
        try:
            url = make_conninfo(admin_dsn, dbname=name)
            initialize_database(Settings(database_url=url, sql_dir=REPO_ROOT / "sql"))
            yield url
        finally:
            admin.execute(sql.SQL("DROP DATABASE {} WITH (FORCE)").format(sql.Identifier(name)))


@pytest.fixture
def store(database_url, tmp_path: Path):
    """The contract functions on an empty database, with their usual arguments filled in."""
    settings = Settings(database_url=database_url, sql_dir=REPO_ROOT / "sql")
    raw = tmp_path / "raw"
    run = ProvenanceRun.start(tmp_path / "events.jsonl")
    with psycopg.connect(database_url) as conn:
        conn.execute("TRUNCATE sunstone.ingestion_batch, sunstone.vendor_contract CASCADE")
        conn.commit()

        def rows(query: str, *parameters) -> list[dict]:
            with conn.cursor(row_factory=dict_row) as cursor:
                found = cursor.execute(query, parameters).fetchall()
            conn.commit()
            return found

        def contract(contract_id: UUID):
            found = read_stored_contract(conn, contract_id)
            conn.commit()
            return found

        def approve_draft(contract_id: UUID, **options) -> None:
            revision = contract(contract_id).draft.revision
            approve(conn, contract_id, revision, "Test Reviewer", run, **options)

        yield SimpleNamespace(
            conn=conn,
            settings=settings,
            raw=raw,
            run=run,
            rows=rows,
            contract=contract,
            approve=approve_draft,
            add=lambda *files: add_contract(conn, files, raw, run),
            amend=lambda contract_id, *files: add_amendment(conn, contract_id, files, raw, run),
            read=lambda contract_id, answer, **options: read_with_model(
                settings, contract_id, StandInModel(answer, **options), "anthropic", run
            ),
            edit=lambda contract_id, revision, facts: save_edit(
                conn, contract_id, revision, facts
            ),
            events=lambda: read_provenance_events(run.events_path),
        )


@pytest.fixture
def order_form(store) -> UUID:
    """The order form, read and approved."""
    contract_id = store.add(ORDER_FORM_FILE).contract_id
    store.read(contract_id, order_form_facts())
    store.approve(contract_id)
    return contract_id


@pytest.fixture
def amended(store, order_form: UUID) -> UUID:
    """The order form with its amendment, approved again."""
    store.amend(order_form, AMENDMENT_FILE)
    store.read(order_form, amended_facts())
    store.approve(order_form)
    return order_form


def prices(store, contract_id: UUID, version: int) -> list[dict]:
    return store.rows(
        "SELECT p.*, l.line_name FROM sunstone.contract_price AS p "
        "JOIN sunstone.contract_line AS l USING (contract_id, contract_line_id) "
        "WHERE p.contract_id = %s AND p.version = %s ORDER BY p.price_position",
        contract_id,
        version,
    )


def large_model_output(store, contract_id: UUID, version: int) -> list[dict]:
    return [
        price
        for price in prices(store, contract_id, version)
        if price["line_name"] == LARGE_MODEL_OUTPUT and price["price_type"] == "contracted"
    ]


# --- adding files ---------------------------------------------------------------------------


def test_the_same_files_added_twice_give_one_contract(store):
    first = store.add(ORDER_FORM_FILE)
    second = store.add(ORDER_FORM_FILE)

    assert first.is_new and not second.is_new
    assert second.contract_id == first.contract_id
    (listed,) = list_contracts(store.conn)
    assert (listed.status, listed.document_files) == (ContractStatus.NOT_READ, ("order_form.md",))
    folder = store.raw / "contracts" / str(first.contract_id)
    assert (folder / "order_form.md").read_bytes() == ORDER_FORM_FILE.content


def test_the_stored_text_is_what_the_file_says(store):
    contract = store.contract(store.add(ORDER_FORM_FILE).contract_id)

    (document,) = contract.documents
    assert document.pages == (ORDER_FORM.read_text(encoding="utf-8"),)
    assert document.sha256 == ORDER_FORM_FILE.sha256
    assert document.size_bytes == len(ORDER_FORM_FILE.content)


@pytest.mark.parametrize(
    ("files", "reason"),
    [
        ([ContractFile("scan.md", b"  \n ")], "has no text"),
        ([ContractFile("prices.xlsx", b"PK")], "must be PDF"),
        ([ContractFile("broken.pdf", b"not a pdf")], "broken.pdf"),
        ([ContractFile("latin.txt", "é".encode("latin-1"))], "UTF-8"),
        ([ORDER_FORM_FILE, ContractFile("ORDER_FORM.md", b"other")], "Two files are named"),
        ([ContractFile("../order_form.md", b"text")], "not a file name"),
        ([], "at least one file"),
    ],
)
def test_a_file_that_cannot_be_used_saves_nothing(store, files, reason):
    with pytest.raises(UnusableFileError, match=reason):
        store.add(*files)

    assert store.rows("SELECT * FROM sunstone.vendor_contract") == []
    assert store.rows("SELECT * FROM sunstone.ingestion_batch") == []
    assert not [path for path in store.raw.rglob("*") if path.is_file()]


# --- reading and correcting -----------------------------------------------------------------


@pytest.mark.parametrize(
    ("answer", "error"),
    [
        (ModelServerError("the server is off"), ModelServerError),
        (order_form_facts() | {"contract_period": None}, AnswerRefusedError),
    ],
)
def test_a_failed_reading_saves_no_facts(store, answer, error):
    contract_id = store.add(ORDER_FORM_FILE).contract_id

    with pytest.raises(error):
        store.read(contract_id, answer)

    assert store.rows("SELECT * FROM sunstone.contract_facts") == []
    assert list_contracts(store.conn)[0].status is ContractStatus.NOT_READ
    assert store.events()[-1].status == "failure"


def test_a_refused_answer_leaves_no_contract_text_in_the_log_or_events(store, caplog):
    contract_id = store.add(ORDER_FORM_FILE).contract_id
    wrong = with_value(
        order_form_facts(), ("price_terms", 0, "evidence", 0, "quote"), "$40.00 8 x"
    )
    caplog.set_level(logging.DEBUG)

    with pytest.raises(AnswerRefusedError, match="40.00 8 x"):  # the page can still show it
        store.read(contract_id, wrong)

    assert "40.00" not in caplog.text
    assert "40.00" not in store.run.events_path.read_text(encoding="utf-8")


def test_a_draft_has_no_prices(store):
    contract_id = store.add(ORDER_FORM_FILE).contract_id
    store.read(contract_id, order_form_facts())

    contract = store.contract(contract_id)
    assert contract.draft.facts == contract.draft.facts | order_form_facts()
    assert (contract.draft.model, contract.approved) == ("stand-in-1", None)
    assert store.rows("SELECT * FROM sunstone.contract_price") == []
    (listed,) = list_contracts(store.conn)
    assert (listed.status, listed.vendor) == (ContractStatus.NEEDS_CHECK, VENDOR)


def test_an_edit_changes_the_facts_and_keeps_what_the_model_wrote(store):
    contract_id = store.add(ORDER_FORM_FILE).contract_id
    store.read(contract_id, order_form_facts())
    corrected = with_value(order_form_facts(), ("service_provider_name",), "Example AI Vendor")

    assert store.edit(contract_id, 1, corrected) == 2

    (row,) = store.rows("SELECT facts, model_facts FROM sunstone.contract_facts")
    assert row["facts"]["service_provider_name"] == "Example AI Vendor"
    assert row["model_facts"]["service_provider_name"] == VENDOR


def test_an_edit_based_on_an_old_revision_is_refused(store):
    contract_id = store.add(ORDER_FORM_FILE).contract_id
    store.read(contract_id, order_form_facts())
    store.edit(contract_id, 1, with_value(order_form_facts(), ("service_provider_name",), "First"))

    with pytest.raises(ContractChangedError):
        store.edit(
            contract_id, 1, with_value(order_form_facts(), ("service_provider_name",), "Second")
        )

    assert store.contract(contract_id).draft.facts["service_provider_name"] == "First"


def test_an_edit_that_breaks_a_rule_is_refused(store):
    contract_id = store.add(ORDER_FORM_FILE).contract_id
    store.read(contract_id, order_form_facts())

    with pytest.raises(RulesBrokenError, match="41.00"):
        store.edit(
            contract_id, 1, with_value(order_form_facts(), ("price_terms", 0, "amount"), "41.00")
        )

    assert store.contract(contract_id).draft.revision == 1


def test_a_reading_is_not_saved_over_an_edit_made_meanwhile(store):
    contract_id = store.add(ORDER_FORM_FILE).contract_id
    store.read(contract_id, order_form_facts())
    edited = with_value(order_form_facts(), ("service_provider_name",), "Edited")

    with pytest.raises(ContractChangedError):
        store.read(
            contract_id,
            order_form_facts(),
            before_answering=lambda: store.edit(contract_id, 1, edited),
        )

    assert store.contract(contract_id).draft.facts["service_provider_name"] == "Edited"


def test_reading_again_replaces_the_draft(store):
    contract_id = store.add(ORDER_FORM_FILE).contract_id
    store.read(contract_id, order_form_facts())
    store.edit(
        contract_id, 1, with_value(order_form_facts(), ("service_provider_name",), "Edited")
    )

    store.read(contract_id, order_form_facts())

    draft = store.contract(contract_id).draft
    assert (draft.version, draft.revision) == (1, 3)
    assert draft.facts["service_provider_name"] == VENDOR


# --- approving ------------------------------------------------------------------------------


def test_the_prices_are_exactly_the_approved_facts_prices(store, order_form):
    facts = store.contract(order_form).approved.facts
    stored = prices(store, order_form, 1)

    assert [price["price_position"] for price in stored] == list(range(8))
    for price, term in zip(stored, facts["price_terms"], strict=True):
        assert price["amount"] == Decimal(term["amount"])
        assert price["quantity"] == (term["quantity"] and Decimal(term["quantity"]))
        for column in ("price_type", "price_basis", "billing_currency", "pricing_unit"):
            assert price[column] == term[column]
        assert price["line_name"] == term["service_name"]
        assert (price["effective_from"], price["effective_to"]) == (
            date(2026, 5, 1),
            date(2027, 5, 1),
        )


def test_each_price_leads_back_to_its_quote_in_the_contract(store, amended):
    found = store.rows(
        """
        SELECT quote ->> 'quote' AS quote, p.amount,
            d.page_texts[(quote ->> 'page')::integer] AS page
        FROM sunstone.contract_price AS p
        JOIN sunstone.contract_facts AS f USING (contract_id, version)
        CROSS JOIN LATERAL jsonb_array_elements(
            f.facts -> 'price_terms' -> p.price_position -> 'evidence') AS quote
        JOIN sunstone.contract_document AS d
            ON d.contract_id = p.contract_id AND d.document_file = quote ->> 'document_file'
        WHERE f.status = 'approved' AND p.price_type = 'contracted'
        """
    )

    assert len(found) >= 7
    for row in found:
        assert comparable(row["quote"]) in comparable(row["page"])
    assert Decimal("12.00") in {row["amount"] for row in found if "$12.00" in row["quote"]}


def test_approving_records_who_and_how_it_was_done(store, order_form):
    approved = store.contract(order_form).approved
    events = {event.event_id: event for event in store.events()}

    assert approved.approved_by == "Test Reviewer"
    approval = events[str(approved.approval_event_id)]
    assert (approval.destination, approval.row_count) == ("sunstone.contract_price", 8)
    (reading_id,) = approval.inputs
    assert reading_id == str(approved.draft_event_id)
    (call_id,) = events[reading_id].inputs
    call = events[call_id]
    assert (call.event_type, call.provider) == ("api_request", "anthropic")
    assert call.request_parameters["OutputTokens"] == 200
    (load,) = [event for event in store.events() if event.event_type == "file_load"]
    assert (load.sha256, load.provider) == (ORDER_FORM_FILE.sha256, "sunstone")


def test_an_approval_needs_a_name(store):
    contract_id = store.add(ORDER_FORM_FILE).contract_id
    store.read(contract_id, order_form_facts())

    with pytest.raises(ContractActionRefusedError, match="name"):
        approve(store.conn, contract_id, 1, "  ", store.run)


def test_approving_a_change_keeps_the_old_version_and_its_prices(store, order_form):
    before = prices(store, order_form, 1)
    start_change(store.conn, order_form)
    (listed,) = list_contracts(store.conn)
    assert listed.status is ContractStatus.CHANGES_WAITING
    draft = store.contract(order_form).draft
    renamed = with_value(draft.facts, ("service_provider_name",), "Example AI Vendor")
    store.edit(order_form, draft.revision, renamed)
    assert store.contract(order_form).approved.facts["service_provider_name"] == VENDOR

    store.approve(order_form)

    versions = store.rows("SELECT version, status, facts FROM sunstone.contract_facts ORDER BY 1")
    assert [(row["version"], row["status"]) for row in versions] == [
        (1, "replaced"),
        (2, "approved"),
    ]
    assert versions[0]["facts"]["service_provider_name"] == VENDOR
    assert prices(store, order_form, 1) == before
    assert len(prices(store, order_form, 2)) == 8
    assert list_contracts(store.conn)[0].status is ContractStatus.APPROVED


def test_two_contracted_prices_for_one_line_on_one_day_are_refused(store, order_form):
    store.amend(order_form, AMENDMENT_FILE)
    store.read(order_form, amended_facts(old_price_last_day=None))

    with pytest.raises(RulesBrokenError, match="from 1 October 2026 to 30 April 2027"):
        store.approve(order_form)

    contract = store.contract(order_form)
    assert (contract.approved.version, contract.draft.version) == (1, 2)
    assert prices(store, order_form, 2) == []


# --- amendments and lines -------------------------------------------------------------------


def test_an_amendment_keeps_the_line_and_dates_both_prices(store, amended):
    (before,) = large_model_output(store, amended, 1)
    old, new = large_model_output(store, amended, 2)

    assert before["contract_line_id"] == old["contract_line_id"] == new["contract_line_id"]
    assert (old["amount"], old["effective_from"], old["effective_to"]) == (
        Decimal("15.00"),
        date(2026, 5, 1),
        date(2026, 10, 1),
    )
    assert (new["amount"], new["effective_from"], new["effective_to"]) == (
        Decimal("12.00"),
        date(2026, 10, 1),
        date(2027, 5, 1),
    )
    assert store.rows("SELECT count(*) AS lines FROM sunstone.contract_line") == [{"lines": 6}]


def test_the_approved_facts_stay_in_force_while_an_amendment_waits(store, order_form):
    store.amend(order_form, AMENDMENT_FILE)

    (listed,) = list_contracts(store.conn)
    assert listed.status is ContractStatus.CHANGES_WAITING
    contract = store.contract(order_form)
    assert [each.document_file for each in contract.documents_not_read] == ["amendment_1.md"]
    assert contract.approved.version == 1


def test_a_draft_that_does_not_cover_a_new_file_cannot_be_approved(store, order_form):
    start_change(store.conn, order_form)
    store.amend(order_form, AMENDMENT_FILE)

    with pytest.raises(ContractActionRefusedError, match="Read the contract again"):
        store.approve(order_form)


def test_a_file_already_in_the_contract_or_with_its_name_is_refused(store, order_form):
    with pytest.raises(ContractActionRefusedError, match="already in this contract"):
        store.amend(order_form, ContractFile("copy.md", ORDER_FORM_FILE.content))
    with pytest.raises(ContractActionRefusedError, match="Rename one"):
        store.amend(order_form, ContractFile("order_form.md", b"Another document"))

    saved = store.raw / "contracts" / str(order_form) / "order_form.md"
    assert saved.read_bytes() == ORDER_FORM_FILE.content


def test_a_new_name_is_confirmed_by_a_person_and_then_remembered(store, order_form):
    (before,) = large_model_output(store, order_form, 1)
    renamed = amended_facts()
    renamed["price_terms"][-1]["service_name"] = "Large model output"
    store.amend(order_form, AMENDMENT_FILE)
    store.read(order_form, renamed)

    with pytest.raises(LinesToConfirmError) as asked:
        store.approve(order_form)
    assert asked.value.new_names == ("Large model output",)
    assert len(asked.value.lines) == 6

    store.approve(order_form, same_lines={"Large model output": before["contract_line_id"]})
    assert {price["contract_line_id"] for price in large_model_output(store, order_form, 2)} == {
        before["contract_line_id"]
    }
    assert len(large_model_output(store, order_form, 2)) == 2
    start_change(store.conn, order_form)
    store.approve(order_form)  # the name is known now, so nobody is asked again


def test_a_new_name_can_be_a_new_line(store, order_form):
    renamed = amended_facts()
    renamed["price_terms"][-1]["service_name"] = "Large model output"
    store.amend(order_form, AMENDMENT_FILE)
    store.read(order_form, renamed)

    store.approve(order_form, same_lines={"Large model output": None})

    assert store.rows("SELECT count(*) AS lines FROM sunstone.contract_line") == [{"lines": 7}]


# --- removing -------------------------------------------------------------------------------


def test_a_contract_never_approved_can_be_removed_with_its_files(store):
    contract_id = store.add(ORDER_FORM_FILE).contract_id
    store.read(contract_id, order_form_facts())

    remove_contract(store.conn, contract_id, store.raw)

    assert list_contracts(store.conn) == []
    assert not (store.raw / "contracts" / str(contract_id)).exists()
    assert store.add(ORDER_FORM_FILE).is_new


def test_an_approved_contract_cannot_be_removed(store, order_form):
    with pytest.raises(ContractActionRefusedError, match="was approved"):
        remove_contract(store.conn, order_form, store.raw)

    assert len(prices(store, order_form, 1)) == 8


def test_discarding_changes_goes_back_to_the_approved_facts(store, order_form):
    store.amend(order_form, AMENDMENT_FILE)
    store.read(order_form, amended_facts())

    discard_changes(store.conn, order_form, store.raw)

    contract = store.contract(order_form)
    assert contract.draft is None and len(contract.documents) == 1
    assert list_contracts(store.conn)[0].status is ContractStatus.APPROVED
    folder = store.raw / "contracts" / str(order_form)
    assert [path.name for path in folder.iterdir()] == ["order_form.md"]


# --- the bill -------------------------------------------------------------------------------

BILL = [
    # (month, description, quantity billed, the price the vendor charged for a million tokens)
    ("2026-09", "Output tokens, large model", 40_000_000, "15.00"),
    ("2026-10", "Output tokens, large model", 49_863_892, "15.00"),
    ("2026-11", "Output tokens, large model", 48_192_000, "15.00"),
    ("2026-11", "Input tokens, large model", 90_000_000, "3.00"),
]
RECONCILIATION_SQL = """
-- Step 4 in small: each charge, its contract line, and the price in force on its day.
WITH contract_match (description, line_name, billed_units_per_contract_unit) AS (VALUES
    ('Output tokens, large model', 'Model API - Large model, output tokens', 1000000),
    ('Input tokens, large model', 'Model API - Large model, input tokens', 1000000)
)
SELECT to_char(c.charge_period_start AT TIME ZONE 'UTC', 'YYYY-MM') AS month,
    count(*) AS charges,
    sum(c.contracted_cost) - sum(p.amount * c.pricing_quantity / m.billed_units_per_contract_unit)
        AS overcharged
FROM sunstone.fact_cost AS c
JOIN contract_match AS m ON m.description = c.charge_description
JOIN sunstone.contract_line AS l ON l.line_name = m.line_name
JOIN sunstone.contract_price AS p ON p.contract_line_id = l.contract_line_id
    AND p.price_type = 'contracted'
    AND (c.charge_period_start AT TIME ZONE 'UTC')::date >= p.effective_from
    AND (c.charge_period_start AT TIME ZONE 'UTC')::date < p.effective_to
JOIN sunstone.contract_facts AS f ON f.contract_id = p.contract_id AND f.version = p.version
    AND f.status = 'approved'
GROUP BY 1 ORDER BY 1
"""


@pytest.fixture
def bill(store):
    """Four made-up charges, all in US dollars."""
    store.conn.execute("DELETE FROM sunstone.fact_cost")
    store.conn.execute(
        "INSERT INTO sunstone.dim_use_case (use_case_id, name) VALUES ('UC-TEST', 'Test') "
        "ON CONFLICT DO NOTHING"
    )
    for number, (month, description, quantity, price) in enumerate(BILL):
        cost = Decimal(quantity) * Decimal(price) / 1_000_000
        store.conn.execute(
            "INSERT INTO sunstone.fact_cost (cost_id, use_case_id, charge_period_start, "
            "charge_period_end, provider_name, service_name, charge_description, "
            "billing_currency, billed_cost, effective_cost, contracted_cost, pricing_quantity, "
            "source_system, source_record_id) "
            "VALUES (%s, 'UC-TEST', %s, %s, 'Example AI Vendor', 'Model API', %s, 'USD', %s, %s, "
            "%s, %s, 'test', %s)",
            (
                f"C-{number}",
                f"{month}-01T00:00:00Z",
                f"{month}-02T00:00:00Z",
                description,
                cost,
                cost,
                cost,
                quantity,
                str(number),
            ),
        )
    store.conn.commit()


def test_the_bill_agrees_with_the_order_form_alone(store, bill, order_form):
    found = store.rows(RECONCILIATION_SQL)

    assert [(row["month"], row["charges"], row["overcharged"]) for row in found] == [
        ("2026-09", 1, 0),
        ("2026-10", 1, 0),
        ("2026-11", 2, 0),
    ]


def test_the_amendment_shows_the_overcharge_from_its_first_day(store, bill, amended):
    found = {row["month"]: row["overcharged"] for row in store.rows(RECONCILIATION_SQL)}

    assert found == {
        "2026-09": 0,
        "2026-10": Decimal("149.591676"),
        "2026-11": Decimal("144.576"),
    }
    assert round(sum(found.values()), 2) == Decimal("294.17")


def test_approving_a_contract_changes_nothing_in_the_bill(store, bill):
    question = "SELECT * FROM sunstone.fact_cost ORDER BY cost_id"
    before = store.rows(question)
    contract_id = store.add(ORDER_FORM_FILE).contract_id
    store.read(contract_id, order_form_facts())

    store.approve(contract_id)

    assert store.rows(question) == before
    assert len(before) == 4


# --- the database's own rules ---------------------------------------------------------------


def test_a_price_cannot_name_another_contracts_line(store, order_form):
    other = store.add(AMENDMENT_FILE).contract_id
    (line,) = store.rows("SELECT contract_line_id FROM sunstone.contract_line LIMIT 1")
    store.conn.execute(
        "INSERT INTO sunstone.contract_facts (contract_id, version, status, documents_read, "
        "facts, ontology_version, focus_version) VALUES (%s, 1, 'draft', 1, '{}', '4', '1.4')",
        (other,),
    )

    with pytest.raises(psycopg.errors.ForeignKeyViolation):
        store.conn.execute(
            "INSERT INTO sunstone.contract_price (contract_id, version, price_position, "
            "contract_line_id, price_type, price_basis, amount, billing_currency, pricing_unit) "
            "VALUES (%s, 1, 0, %s, 'contracted', 'unit_price', 1, 'USD', 'token')",
            (other, line["contract_line_id"]),
        )
    store.conn.rollback()


def test_a_database_without_the_tables_says_what_to_run(store):
    check_contract_tables_exist(store.conn)
    store.conn.execute("ALTER TABLE sunstone.vendor_contract RENAME TO moved")
    with pytest.raises(RuntimeError, match="sunstone db init"):
        check_contract_tables_exist(store.conn)
    store.conn.rollback()
