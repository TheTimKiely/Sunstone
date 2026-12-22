"""The company's contracts in PostgreSQL: add the files, have a model read them, correct what it
found, and approve it (sql/018_contracts.sql).

How the figures are kept honest:

- Only approved facts count. Approving writes contract_facts and contract_price in one transaction,
  and nothing else writes contract_price.
- An approved version never changes. A change or an amendment makes a new draft, and the approved
  version stays in force until that draft is approved. It is then kept as replaced.
- A contract line keeps its ID from version to version. It is found by its name. For a name not
  seen before, a person says whether it is a new line (LinesToConfirmError).
- The model reads the stored text, so the line number of every quote stays right.

How a price is traced: contract_price.price_position leads to its quotes in contract_facts.facts.
approval_event_id and draft_event_id name the provenance events, whose inputs lead to the calls to
the model. contract_document.ingestion_batch_id leads to the file's SHA-256.

Logs and events hold file names, sizes, checksums and counts, never the contract's text or prices.
"""

from __future__ import annotations

import hashlib
import logging
import time
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, date, datetime
from enum import StrEnum
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from sunstone import db
from sunstone.config import Settings
from sunstone.contract_extraction import (
    ContractDocumentText,
    ContractExtractionRecord,
    extract_from_documents,
    read_contract_packet,
)
from sunstone.contract_fact_rules import RulesBrokenError, check_facts, rules_an_edit_breaks
from sunstone.contract_ontology import FOCUS_VERSION, ONTOLOGY_VERSION
from sunstone.contract_prices import DatedPrice, dated_prices, line_key, price_date_problems
from sunstone.logging_setup import human_size
from sunstone.provenance import (
    CONTRACT_SOURCE_SYSTEM,
    ProvenanceEvent,
    ProvenanceRun,
    record_file_load,
)
from sunstone.recorded_model_calls import RecordedModelClient
from sunstone.structured_answers import AnswerRefusedError, StructuredAnswerClient

logger = logging.getLogger(__name__)

MIGRATION = "018_contracts.sql"
# Raise this when the way a contract's file becomes text changes.
TRANSFORMATION_VERSION = "contract-document-v1"
CONTRACTS_FOLDER = "contracts"  # in the install's data/raw/


class ContractActionRefusedError(Exception):
    """This cannot be done to the contract now. The message says why, for the person asking."""


class ContractChangedError(Exception):
    """The contract changed since it was read, so nothing was saved."""


class UnusableFileError(ValueError):
    """A file that cannot be read as a contract, with the reason. Nothing was saved."""


@dataclass(frozen=True)
class ContractLine:
    contract_line_id: UUID
    line_name: str


class LinesToConfirmError(Exception):
    """The draft prices services under names this contract has not used before. A person says
    whether each is a new line or one of the existing ones."""

    def __init__(self, new_names: Sequence[str], lines: Sequence[ContractLine]) -> None:
        super().__init__(f"{len(new_names)} service name(s) are new to this contract")
        self.new_names = tuple(new_names)
        self.lines = tuple(lines)


@dataclass(frozen=True)
class ContractFile:
    """A file as it was dropped on the page."""

    name: str
    content: bytes

    @property
    def sha256(self) -> str:
        return hashlib.sha256(self.content).hexdigest()


@dataclass(frozen=True)
class AddedContract:
    contract_id: UUID
    is_new: bool  # False: the same files were added before, as this contract


class ContractStatus(StrEnum):
    NOT_READ = "Not read yet"
    NEEDS_CHECK = "Needs your check"
    APPROVED = "Approved"
    CHANGES_WAITING = "Approved with changes waiting"


@dataclass(frozen=True)
class ContractSummary:
    """One contract as the list shows it. The vendor and last day are the approved ones, or the
    draft's when nothing is approved."""

    contract_id: UUID
    document_files: tuple[str, ...]
    status: ContractStatus
    vendor: str | None
    last_day: date | None
    approved_by: str | None
    approved_at: datetime | None


@dataclass(frozen=True)
class FactsVersion:
    version: int
    status: str
    documents_read: int
    facts: dict[str, Any]
    revision: int
    model: str | None
    extracted_at: datetime | None
    draft_event_id: UUID | None
    approved_by: str | None
    approved_at: datetime | None
    approval_event_id: UUID | None


@dataclass(frozen=True)
class StoredContract:
    contract_id: UUID
    documents: tuple[ContractDocumentText, ...]  # in the order they were added
    approved: FactsVersion | None
    draft: FactsVersion | None

    @property
    def documents_not_read(self) -> tuple[ContractDocumentText, ...]:
        """Files that neither the draft nor the approved facts cover."""
        latest = self.draft or self.approved
        return self.documents[latest.documents_read if latest else 0 :]


def check_contract_tables_exist(conn: Any) -> None:
    """Raise, saying what to do, when this database has no tables for contracts."""
    (table,) = conn.execute("SELECT to_regclass('sunstone.vendor_contract')").fetchone()
    if table is None:
        raise RuntimeError(
            f"This database has no tables for contracts ({MIGRATION} is not applied). Run "
            "`sunstone db init` for this install, then restart the dashboard."
        )


# --- reading what is stored -----------------------------------------------------------------

LIST_CONTRACTS_SQL = """
SELECT
    c.contract_id,
    documents.document_files,
    approved.version IS NOT NULL AS is_approved,
    draft.version IS NOT NULL AS has_draft,
    approved.documents_read AS documents_approved,
    coalesce(approved.facts, draft.facts) ->> 'service_provider_name' AS vendor,
    (coalesce(approved.facts, draft.facts) #>> '{contract_period,last_day}')::date AS last_day,
    approved.approved_by,
    approved.approved_at
FROM sunstone.vendor_contract AS c
JOIN (
    SELECT contract_id, array_agg(document_file ORDER BY position) AS document_files
    FROM sunstone.contract_document
    GROUP BY contract_id
) AS documents USING (contract_id)
LEFT JOIN sunstone.contract_facts AS approved
    ON approved.contract_id = c.contract_id AND approved.status = 'approved'
LEFT JOIN sunstone.contract_facts AS draft
    ON draft.contract_id = c.contract_id AND draft.status = 'draft'
ORDER BY last_day NULLS LAST, c.added_at, c.contract_id
"""


def list_contracts(conn: Any) -> list[ContractSummary]:
    """Every contract, the soonest to end first."""
    summaries = []
    for row in _rows(conn, LIST_CONTRACTS_SQL):
        if not row["is_approved"]:
            status = ContractStatus.NEEDS_CHECK if row["has_draft"] else ContractStatus.NOT_READ
        elif row["has_draft"] or len(row["document_files"]) > row["documents_approved"]:
            status = ContractStatus.CHANGES_WAITING
        else:
            status = ContractStatus.APPROVED
        summaries.append(
            ContractSummary(
                contract_id=row["contract_id"],
                document_files=tuple(row["document_files"]),
                status=status,
                vendor=row["vendor"],
                last_day=row["last_day"],
                approved_by=row["approved_by"],
                approved_at=row["approved_at"],
            )
        )
    logger.info("Read %d contract(s) from sunstone.vendor_contract.", len(summaries))
    return summaries


def read_stored_contract(conn: Any, contract_id: UUID) -> StoredContract:
    """A contract's text, its approved facts and its draft."""
    documents = _rows(
        conn,
        "SELECT d.document_file, d.page_texts, b.source_sha256, "
        "(b.source_metadata ->> 'size_bytes')::bigint AS size_bytes "
        "FROM sunstone.contract_document AS d "
        "JOIN sunstone.ingestion_batch AS b USING (ingestion_batch_id) "
        "WHERE d.contract_id = %s ORDER BY d.position",
        contract_id,
    )
    if not documents:
        raise ContractActionRefusedError("This contract is no longer there. It was removed.")
    versions = {
        row["status"]: FactsVersion(**row)
        for row in _rows(
            conn,
            "SELECT version, status, documents_read, facts, revision, model, extracted_at, "
            "draft_event_id, approved_by, approved_at, approval_event_id "
            "FROM sunstone.contract_facts "
            "WHERE contract_id = %s AND status IN ('draft', 'approved')",
            contract_id,
        )
    }
    return StoredContract(
        contract_id=contract_id,
        documents=tuple(
            ContractDocumentText(
                document_file=row["document_file"],
                # Relative to data/raw/: the stored text is read, not the file.
                path=Path(CONTRACTS_FOLDER, str(contract_id), row["document_file"]),
                pages=tuple(row["page_texts"]),
                size_bytes=row["size_bytes"],
                sha256=row["source_sha256"],
            )
            for row in documents
        ),
        approved=versions.get("approved"),
        draft=versions.get("draft"),
    )


# --- adding files ---------------------------------------------------------------------------


def add_contract(
    conn: Any, files: Sequence[ContractFile], raw_data_dir: Path, provenance_run: ProvenanceRun
) -> AddedContract:
    """Save the files as a new contract, not read yet. When one contract already has all of them,
    that contract is returned instead. Raises UnusableFileError, with nothing saved, when a file
    has no text to read."""
    started = time.monotonic()
    with _transaction(conn):
        # Held to the end, so the same files dropped twice at once still make one contract.
        conn.execute("LOCK TABLE sunstone.vendor_contract IN SHARE ROW EXCLUSIVE MODE")
        same = conn.execute(
            "SELECT d.contract_id FROM sunstone.contract_document AS d "
            "JOIN sunstone.ingestion_batch AS b USING (ingestion_batch_id) "
            "WHERE b.source_sha256 = ANY(%s) GROUP BY d.contract_id "
            "HAVING count(DISTINCT b.source_sha256) = %s ORDER BY d.contract_id LIMIT 1",
            ([file.sha256 for file in files], len({file.sha256 for file in files})),
        ).fetchone()
        if same:
            logger.info("These %d file(s) are already stored as contract %s.", len(files), *same)
            return AddedContract(same[0], is_new=False)
        contract_id = uuid4()
        conn.execute(
            "INSERT INTO sunstone.vendor_contract (contract_id) VALUES (%s)", (contract_id,)
        )
        with _files_saved(contract_id, files, raw_data_dir) as documents:
            _store_documents(conn, contract_id, documents, documents_before=0)
            conn.commit()
    _record_loads(contract_id, documents, provenance_run, time.monotonic() - started)
    return AddedContract(contract_id, is_new=True)


def add_amendment(
    conn: Any,
    contract_id: UUID,
    files: Sequence[ContractFile],
    raw_data_dir: Path,
    provenance_run: ProvenanceRun,
) -> None:
    """Add files to a contract. The approved facts stay in force until a model has read the whole
    contract again and a person has approved the result."""
    started = time.monotonic()
    with _transaction(conn):
        _lock(conn, contract_id)
        stored = read_stored_contract(conn, contract_id).documents
        for file in files:
            if file.sha256 in {document.sha256 for document in stored}:
                raise ContractActionRefusedError(f"{file.name} is already in this contract.")
            if file.name.casefold() in {each.document_file.casefold() for each in stored}:
                raise ContractActionRefusedError(
                    f"This contract already has a different file named {file.name}. Rename one: "
                    "quotes name the file they come from."
                )
        with _files_saved(contract_id, files, raw_data_dir) as documents:
            _store_documents(conn, contract_id, documents, documents_before=len(stored))
            conn.commit()
    _record_loads(contract_id, documents, provenance_run, time.monotonic() - started)


@contextmanager
def _files_saved(
    contract_id: UUID, files: Sequence[ContractFile], raw_data_dir: Path
) -> Iterator[list[ContractDocumentText]]:
    """Save the files in the contract's folder and read their text. They are taken away again
    when a file cannot be used, or when the caller fails."""
    if not files:
        raise UnusableFileError("Choose at least one file.")
    names = [file.name.casefold() for file in files]
    for file in files:
        if Path(file.name).name != file.name or not file.name.strip(". "):
            raise UnusableFileError(f"{file.name!r} is not a file name.")
        if names.count(file.name.casefold()) > 1:
            raise UnusableFileError(
                f"Two files are named {file.name}. Rename one: quotes name the file they come from."
            )
    folder = raw_data_dir / CONTRACTS_FOLDER / str(contract_id)
    folder.mkdir(parents=True, exist_ok=True)
    try:
        for file in files:
            (folder / file.name).write_bytes(file.content)
        yield [_read_file(folder / file.name) for file in files]
    except BaseException:
        _delete_files(folder, [file.name for file in files])
        raise


def _read_file(path: Path) -> ContractDocumentText:
    from pypdf.errors import PyPdfError  # the optional "pdf" dependency

    try:
        (document,) = read_contract_packet([path])
    except UnicodeDecodeError as error:
        raise UnusableFileError(f"{path.name} is not a text file saved as UTF-8.") from error
    except PyPdfError as error:
        raise UnusableFileError(f"{path.name} is not a PDF that can be read: {error}") from error
    except ValueError as error:
        raise UnusableFileError(str(error).replace(str(path), path.name)) from error
    return document


def _store_documents(
    conn: Any,
    contract_id: UUID,
    documents: Sequence[ContractDocumentText],
    documents_before: int,
) -> None:
    for position, document in enumerate(documents, start=documents_before + 1):
        batch_id = uuid4()
        conn.execute(
            "INSERT INTO sunstone.ingestion_batch (ingestion_batch_id, domain, source_filename, "
            "source_sha256, record_count, transformation_version, source_system, "
            "source_snapshot_key, source_metadata) "
            "VALUES (%s, 'contract', %s, %s, %s, %s, %s, %s, %s)",
            (
                batch_id,
                document.document_file,
                document.sha256,
                len(document.pages),
                TRANSFORMATION_VERSION,
                CONTRACT_SOURCE_SYSTEM,
                str(contract_id),
                Jsonb({"size_bytes": document.size_bytes}),
            ),
        )
        conn.execute(
            "INSERT INTO sunstone.contract_document "
            "(contract_id, document_file, position, page_texts, ingestion_batch_id) "
            "VALUES (%s, %s, %s, %s, %s)",
            (
                contract_id,
                document.document_file,
                position,
                # PostgreSQL text cannot hold the NUL characters some PDFs give.
                [page.replace("\x00", "") for page in document.pages],
                batch_id,
            ),
        )


def _record_loads(
    contract_id: UUID,
    documents: Sequence[ContractDocumentText],
    provenance_run: ProvenanceRun,
    seconds: float,
) -> None:
    """One file_load event per file. Called after the commit, so an event always means a row.
    seconds is how long storing all of them took."""
    for document in documents:
        record_file_load(
            provenance_run,
            source_path=document.path,
            destination_table="sunstone.contract_document",
            source_system=CONTRACT_SOURCE_SYSTEM,
            snapshot_key=str(contract_id),
            dataset="contract",
            focus_version=None,
            billing_period=None,
            row_count=1,
            duration_seconds=seconds,
        )
        logger.info(
            "Stored %s in sunstone.contract_document (1 row, %d page(s), %s).",
            document.path,
            len(document.pages),
            human_size(document.size_bytes),
        )


# --- reading with a model -------------------------------------------------------------------


def read_with_model(
    settings: Settings,
    contract_id: UUID,
    client: StructuredAnswerClient,
    provider: str,
    provenance_run: ProvenanceRun,
) -> None:
    """Have a model read all of the contract's files, and save what it found as the draft. It
    replaces the draft there is, corrections included.

    Raises what the model's client raises when there is no accepted answer, and
    ContractChangedError when the contract changed while the model was reading. Nothing is saved
    in either case. No connection is held while the model reads, which can take minutes.
    """
    with db.connection(settings) as conn:
        contract = read_stored_contract(conn, contract_id)
    what_is_read = {
        "SourceSystem": CONTRACT_SOURCE_SYSTEM,
        "Purpose": "read a contract",
        "ContractId": str(contract_id),
        "ContractSha256": {each.document_file: each.sha256 for each in contract.documents},
    }
    recorded = RecordedModelClient(
        client, provenance_run, provider=provider, source_system=CONTRACT_SOURCE_SYSTEM
    )
    recorded.what_it_is_asked = what_is_read
    started = time.monotonic()

    def record_event(error: Exception | None = None) -> ProvenanceEvent:
        return provenance_run.record_event(
            event_type="transformation",
            provider="sunstone",
            source="sunstone.contract_document",
            destination="sunstone.contract_facts",
            status="failure" if error else "success",
            error_message=_reason(error) if error else None,
            request_parameters=what_is_read | {"Model": client.model},
            row_count=None if error else 1,
            duration_seconds=time.monotonic() - started,
            inputs=recorded.take_event_ids(),
        )

    try:
        record = extract_from_documents(
            contract.documents, answer_client=recorded, log_problems=False
        )
        with db.connection(settings) as conn, _transaction(conn):
            _lock(conn, contract_id)
            if _state(read_stored_contract(conn, contract_id)) != _state(contract):
                raise ContractChangedError(
                    "The contract changed while the model was reading it, so this reading was not "
                    "saved."
                )
            _save_reading(conn, contract, record, record_event())
    except Exception as error:
        record_event(error)
        raise
    logger.info(
        "Saved %s's reading of contract %s as a draft in sunstone.contract_facts (1 row, %d "
        "fact(s)).",
        record.model,
        contract_id,
        len(list(record.extraction.facts())),
    )


def _state(contract: StoredContract) -> tuple[Any, ...]:
    """What must not change while a model reads."""
    return (
        [document.sha256 for document in contract.documents],
        contract.approved and contract.approved.version,
        contract.draft and contract.draft.revision,
    )


def _save_reading(
    conn: Any, contract: StoredContract, record: ContractExtractionRecord, event: ProvenanceEvent
) -> None:
    facts = Jsonb(record.extraction.model_dump(mode="json", exclude_computed_fields=True))
    if contract.draft:
        version, revision = contract.draft.version, contract.draft.revision + 1
        conn.execute(
            "DELETE FROM sunstone.contract_facts WHERE contract_id = %s AND status = 'draft'",
            (contract.contract_id,),
        )
    else:
        version, revision = _next_version(contract), 1
    conn.execute(
        "INSERT INTO sunstone.contract_facts (contract_id, version, status, documents_read, facts, "
        "ontology_version, focus_version, revision, model, model_facts, extracted_at, "
        "draft_event_id) VALUES (%s, %s, 'draft', %s, %s, %s, %s, %s, %s, %s, %s, %s)",
        (
            contract.contract_id,
            version,
            len(contract.documents),
            facts,
            record.ontology_version,
            record.focus_version,
            revision,
            record.model,
            facts,
            record.extracted_at_utc,
            event.event_id,
        ),
    )


def _next_version(contract: StoredContract) -> int:
    return contract.approved.version + 1 if contract.approved else 1


def _reason(error: Exception) -> str:
    """Why a reading failed, without the contract's words, which these two kinds can quote."""
    if isinstance(error, AnswerRefusedError):
        return "AnswerRefusedError: the model's answer still broke rules after every attempt"
    if isinstance(error, psycopg.Error):
        return type(error).__name__
    return f"{type(error).__name__}: {error}"


# --- correcting and approving ---------------------------------------------------------------


def save_edit(conn: Any, contract_id: UUID, revision: int, facts: dict[str, Any]) -> int:
    """Save the draft's facts after an edit, and return the new revision.

    revision is the one the edit was made to: ContractChangedError when the draft has changed
    since. Raises RulesBrokenError when the edit breaks a rule the facts did not break before.
    """
    with _transaction(conn):
        contract, draft = _draft_to_change(conn, contract_id, revision)
        documents = contract.documents[: draft.documents_read]
        before, _ = check_facts(draft.facts, documents)
        after, _ = check_facts(facts, documents)
        if added := rules_an_edit_breaks(before, after):
            raise RulesBrokenError(added)
        conn.execute(
            "UPDATE sunstone.contract_facts SET facts = %s, revision = revision + 1, "
            "ontology_version = %s, focus_version = %s "
            "WHERE contract_id = %s AND status = 'draft'",
            (Jsonb(facts), ONTOLOGY_VERSION, FOCUS_VERSION, contract_id),
        )
    logger.info("Saved an edit to the draft of contract %s (1 row).", contract_id)
    return revision + 1


def approve(
    conn: Any,
    contract_id: UUID,
    revision: int,
    approved_by: str,
    provenance_run: ProvenanceRun,
    same_lines: Mapping[str, UUID | None] | None = None,
) -> None:
    """Make the draft the facts in force, and write its prices.

    same_lines answers LinesToConfirmError: for each new service name, the line it is, or None for
    a new line. Raises RulesBrokenError when the facts break a rule, or when a line would have two
    contracted prices on one day.
    """
    started = time.monotonic()
    if not approved_by.strip():
        raise ContractActionRefusedError("Enter your name to approve.")
    with _transaction(conn):
        contract, draft = _draft_to_change(conn, contract_id, revision)
        if contract.documents_not_read:
            raise ContractActionRefusedError(
                "A file was added that this draft does not cover. Read the contract again first."
            )
        problems, extraction = check_facts(draft.facts, contract.documents)
        if problems or extraction is None:
            raise RulesBrokenError(problems)
        prices = dated_prices(extraction)
        lines, new_lines = _lines_of(conn, contract_id, prices, same_lines or {})
        if problems := price_date_problems(prices, lines):
            raise RulesBrokenError(problems)
        event = provenance_run.record_event(
            event_type="transformation",
            provider="sunstone",
            source="sunstone.contract_facts",
            destination="sunstone.contract_price",
            status="success",
            request_parameters={
                "SourceSystem": CONTRACT_SOURCE_SYSTEM,
                "Purpose": "approve a contract",
                "ContractId": str(contract_id),
                "Version": draft.version,
            },
            row_count=len(prices),
            duration_seconds=time.monotonic() - started,
            inputs=[
                str(event_id)
                for event_id in (
                    draft.draft_event_id,
                    contract.approved and contract.approved.approval_event_id,
                )
                if event_id
            ],
        )
        conn.execute(
            "UPDATE sunstone.contract_facts SET status = 'replaced' "
            "WHERE contract_id = %s AND status = 'approved'",
            (contract_id,),
        )
        conn.execute(
            "UPDATE sunstone.contract_facts SET status = 'approved', approved_by = %s, "
            "approved_at = %s, approval_event_id = %s "
            "WHERE contract_id = %s AND status = 'draft'",
            (approved_by.strip(), datetime.now(UTC), event.event_id, contract_id),
        )
        for line in new_lines:
            conn.execute(
                "INSERT INTO sunstone.contract_line (contract_line_id, contract_id, line_name) "
                "VALUES (%s, %s, %s)",
                (line.contract_line_id, contract_id, line.line_name),
            )
        for price in prices:
            _insert_price(conn, contract_id, draft.version, lines[price.position], price)
    logger.info(
        "Approved version %d of contract %s: %d row(s) into sunstone.contract_price, %d new "
        "line(s) into sunstone.contract_line.",
        draft.version,
        contract_id,
        len(prices),
        len(new_lines),
    )


def _draft_to_change(
    conn: Any, contract_id: UUID, revision: int
) -> tuple[StoredContract, FactsVersion]:
    """The contract, locked, and its draft, which must still be at this revision."""
    _lock(conn, contract_id)
    contract = read_stored_contract(conn, contract_id)
    if contract.draft is None or contract.draft.revision != revision:
        raise ContractChangedError(
            "Someone else changed this contract after you opened it, so your change was not saved. "
            "The page now shows the newer version."
        )
    return contract, contract.draft


def _lines_of(
    conn: Any,
    contract_id: UUID,
    prices: Sequence[DatedPrice],
    same_lines: Mapping[str, UUID | None],
) -> tuple[dict[int, UUID], list[ContractLine]]:
    """Each price's contract line, by the price's position, and the lines that are new."""
    existing = [
        ContractLine(**row)
        for row in _rows(
            conn,
            "SELECT contract_line_id, line_name FROM sunstone.contract_line "
            "WHERE contract_id = %s ORDER BY line_name",
            contract_id,
        )
    ]
    line_ids = {line_key(line.line_name): line.contract_line_id for line in existing}
    # A line may have been approved under another name since. The latest name wins.
    for row in _rows(
        conn,
        "SELECT p.contract_line_id, "
        "f.facts #>> ARRAY['price_terms', p.price_position::text, 'service_name'] AS name "
        "FROM sunstone.contract_price AS p "
        "JOIN sunstone.contract_facts AS f USING (contract_id, version) "
        "WHERE p.contract_id = %s ORDER BY p.version, p.price_position",
        contract_id,
    ):
        line_ids[line_key(row["name"])] = row["contract_line_id"]
    new_names = {
        line_key(price.service_name): price.service_name
        for price in reversed(prices)  # so the first spelling is the one kept
        if line_key(price.service_name) not in line_ids
    }
    answers = {line_key(name): line_id for name, line_id in same_lines.items()}
    if existing and (unanswered := [new_names[key] for key in new_names if key not in answers]):
        raise LinesToConfirmError(sorted(unanswered), existing)
    if not set(answers.values()) - {None} <= {line.contract_line_id for line in existing}:
        raise ContractChangedError("The lines of this contract changed. Choose them again.")
    new_lines = []
    for key, name in new_names.items():
        line_id = answers.get(key)
        if line_id is None:
            line_id = uuid4()
            new_lines.append(ContractLine(line_id, name))
        line_ids[key] = line_id
    return {price.position: line_ids[line_key(price.service_name)] for price in prices}, new_lines


def _insert_price(
    conn: Any, contract_id: UUID, version: int, line_id: UUID, price: DatedPrice
) -> None:
    conn.execute(
        "INSERT INTO sunstone.contract_price (contract_id, version, price_position, "
        "contract_line_id, price_type, price_basis, amount, billing_currency, pricing_unit, "
        "quantity, effective_from, effective_to) "
        "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
        (
            contract_id,
            version,
            price.position,
            line_id,
            price.price_type,
            price.price_basis,
            price.amount,
            price.billing_currency,
            price.pricing_unit,
            price.quantity,
            price.effective_from,
            price.effective_to,
        ),
    )


# --- changing and removing ------------------------------------------------------------------


def start_change(conn: Any, contract_id: UUID) -> None:
    """Copy the approved facts into a new draft, to be corrected by hand."""
    with _transaction(conn):
        _lock(conn, contract_id)
        contract = read_stored_contract(conn, contract_id)
        if contract.approved is None or contract.draft is not None:
            raise ContractChangedError("This contract already has a draft to change.")
        conn.execute(
            "INSERT INTO sunstone.contract_facts (contract_id, version, status, documents_read, "
            "facts, ontology_version, focus_version) "
            "SELECT contract_id, %s, 'draft', documents_read, facts, ontology_version, "
            "focus_version FROM sunstone.contract_facts "
            "WHERE contract_id = %s AND status = 'approved'",
            (_next_version(contract), contract_id),
        )
    logger.info("Started a change to contract %s: 1 row in sunstone.contract_facts.", contract_id)


def discard_changes(conn: Any, contract_id: UUID, raw_data_dir: Path) -> None:
    """Go back to the approved facts: drop the draft, and any file added since the approval."""
    with _transaction(conn):
        _lock(conn, contract_id)
        contract = read_stored_contract(conn, contract_id)
        if contract.approved is None:
            raise ContractActionRefusedError("Nothing is approved to go back to.")
        added_since = contract.documents[contract.approved.documents_read :]
        conn.execute(
            "DELETE FROM sunstone.contract_facts WHERE contract_id = %s AND status = 'draft'",
            (contract_id,),
        )
        conn.execute(
            "DELETE FROM sunstone.contract_document WHERE contract_id = %s AND position > %s",
            (contract_id, contract.approved.documents_read),
        )
    _delete_files(
        raw_data_dir / CONTRACTS_FOLDER / str(contract_id),
        [document.document_file for document in added_since],
    )
    logger.info(
        "Discarded the waiting changes of contract %s (%d file(s) removed).",
        contract_id,
        len(added_since),
    )


def remove_contract(conn: Any, contract_id: UUID, raw_data_dir: Path) -> None:
    """Remove a contract that was never approved, such as a wrong file, with its files. The
    ingestion_batch rows and provenance events stay, as the record that it was once loaded."""
    with _transaction(conn):
        _lock(conn, contract_id)
        contract = read_stored_contract(conn, contract_id)
        if contract.approved is not None:
            raise ContractActionRefusedError(
                "This contract was approved, so it can't be removed: earlier results may use it."
            )
        for table in ("contract_facts", "contract_document", "vendor_contract"):
            conn.execute(f"DELETE FROM sunstone.{table} WHERE contract_id = %s", (contract_id,))
    _delete_files(
        raw_data_dir / CONTRACTS_FOLDER / str(contract_id),
        [document.document_file for document in contract.documents],
    )
    logger.info(
        "Removed contract %s, which was never approved (%d file(s)).",
        contract_id,
        len(contract.documents),
    )


# --- shared ---------------------------------------------------------------------------------


def _delete_files(folder: Path, names: Sequence[str]) -> None:
    for name in names:
        (folder / name).unlink(missing_ok=True)
    if folder.is_dir() and not any(folder.iterdir()):
        folder.rmdir()


def _lock(conn: Any, contract_id: UUID) -> None:
    """Hold the contract until the transaction ends, so changes to it happen one at a time."""
    conn.execute(
        "SELECT 1 FROM sunstone.vendor_contract WHERE contract_id = %s FOR UPDATE", (contract_id,)
    )


@contextmanager
def _transaction(conn: Any) -> Iterator[None]:
    try:
        yield
        conn.commit()
    except BaseException:
        conn.rollback()
        raise


def _rows(conn: Any, query: str, *parameters: Any) -> list[dict[str, Any]]:
    with conn.cursor(row_factory=dict_row) as cursor:
        return cursor.execute(query, parameters).fetchall()
