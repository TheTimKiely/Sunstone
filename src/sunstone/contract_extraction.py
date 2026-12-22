"""Extract a vendor contract's commercial facts with the Claude API, and accept them only when
they obey the contract ontology (contract_ontology.py) and every quote is in the contract.

`sunstone contract extract <files>` runs it. The steps:

1. Read the contract packet: one file per document, such as an order form and a price list.
   A text or Markdown file is one page; a PDF's text is read page by page (needs pypdf), so
   every quote can name its page.
2. Send the documents to the Claude API with the JSON Schema of ContractExtraction. Structured
   outputs make the reply that shape (structured_answers.py).
3. Check the reply: first the ontology's rules, then that every quote is on the page of the
   document it names.
4. Send any problem back to the model, up to MAXIMUM_ATTEMPTS times. An extraction that still
   breaks a rule is refused, never returned.
5. Return a ContractExtractionRecord: the accepted facts, and where they came from (each file's
   size and SHA-256 checksum, the model, the attempts and the tokens).

A quote being in the contract shows the words exist, not that they were read correctly: a "5%"
can be a cap, a fixed rise or an exception. The record is for a person to review, with each
fact's words beside it.

Scanned PDFs (pictures of pages, with no text layer) give no text; they need OCR first.
"""

from __future__ import annotations

import hashlib
import logging
import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from pydantic import BaseModel

from sunstone.contract_ontology import FOCUS_VERSION, ONTOLOGY_VERSION, ContractExtraction
from sunstone.logging_setup import human_size
from sunstone.structured_answers import (
    DEFAULT_MODEL,
    AnswerAttempt,
    StructuredAnswerClient,
    ask_for_structured_answer,
)

logger = logging.getLogger(__name__)

# A long packet gives a long extraction. The Python SDK refuses a request it expects to take
# over ten minutes unless it is streamed, which rules out much over 21,000 output tokens.
MAXIMUM_EXTRACTION_TOKENS = 16_000
TEXT_SUFFIXES = (".md", ".txt")

SYSTEM_PROMPT = """\
You extract commercial facts from a vendor contract packet for a FinOps review: the contract \
period, how the vendor bills, and the price of each service. Each document is in a <document> \
tag and each page in a <page> tag.

1. Take every value as written. Do not calculate, convert currencies or units, or fill in \
terms that contracts usually have. Sunstone does the arithmetic afterwards.
2. Every fact quotes the exact words it comes from, with the document's file name and the \
page number. Copy each quote character for character.
3. When the documents do not state a term, report it in terms_not_found. Never guess.
4. Keep a price's basis as written: an amount for one unit ("$9 per device per month") is a \
unit_price; an amount for a whole quantity ("$5,400 per year for 50 devices") is a \
total_price, with its quantity."""

# The examples above and in the field descriptions (contract_ontology.py) come from no contract in
# evals/contract_extraction, so that no model can copy a reviewed answer from its instructions.

# Characters that PDF text, Markdown and typed quotes often write differently, mapped to one
# spelling.
SAME_CHARACTER = str.maketrans(
    {
        "\u2018": "'",  # left single quotation mark
        "\u2019": "'",  # right single quotation mark (and apostrophe)
        "\u201c": '"',  # left double quotation mark
        "\u201d": '"',  # right double quotation mark
        "\u2013": "-",  # en dash
        "\u2014": "-",  # em dash
        "\u00a0": " ",  # no-break space
        "|": " ",  # a Markdown table's column separator; PDF text has none
    }
)
WHITESPACE = re.compile(r"\s+")
# The same characters as patterns: what a page may have where a quote has the one spelling.
SAME_CHARACTER_PATTERNS = {
    "'": "['\u2018\u2019]",
    '"': '["\u201c\u201d]',
    "-": "[-\u2013\u2014]",
}


@dataclass(frozen=True)
class ContractDocumentText:
    """One document of the contract packet, as read from its file."""

    document_file: str  # the file name, which is how the model and the quotes refer to it
    path: Path
    pages: tuple[str, ...]
    size_bytes: int
    sha256: str


class SourceFile(BaseModel):
    """A file the extraction was made from, so a changed file can be told from the original."""

    document_file: str
    path: str
    page_count: int
    size_bytes: int
    sha256: str


class ContractExtractionRecord(BaseModel):
    """An accepted extraction, and where it came from: the files read, the model asked, how
    many attempts it took, and the tokens the Claude API charged for."""

    ontology_version: str
    focus_version: str
    extracted_at_utc: datetime
    model: str
    attempts: int
    input_tokens: int
    cache_write_input_tokens: int
    cache_read_input_tokens: int
    output_tokens: int
    source_files: list[SourceFile]
    extraction: ContractExtraction


def read_contract_packet(paths: Sequence[Path]) -> list[ContractDocumentText]:
    """Read each document's pages. File names must differ, because quotes name the file."""
    names = [path.name for path in paths]
    repeated = sorted({name for name in names if names.count(name) > 1})
    if repeated:
        raise ValueError(
            f"Two documents have the same file name ({', '.join(repeated)}); quotes name the "
            "file, so rename one."
        )
    documents = []
    for path in paths:
        data = path.read_bytes()
        pages = tuple(read_pages(path))
        document = ContractDocumentText(
            document_file=path.name,
            path=path,
            pages=pages,
            size_bytes=len(data),
            sha256=hashlib.sha256(data).hexdigest(),
        )
        logger.info(
            "Read the contract document %s (%d page(s), %s of text, from a %s file; SHA-256 %s).",
            path,
            len(pages),
            human_size(sum(len(page.encode("utf-8")) for page in pages)),
            human_size(len(data)),
            document.sha256[:12],
        )
        if not any(page.strip() for page in pages):
            raise ValueError(
                f"{path} has no text. A scanned PDF needs OCR (text recognition) first."
            )
        documents.append(document)
    return documents


def read_pages(path: Path) -> list[str]:
    """A document's text, one string per page. A text or Markdown file is a single page."""
    suffix = path.suffix.lower()
    if suffix in TEXT_SUFFIXES:
        return [path.read_text(encoding="utf-8-sig")]  # accepts a Windows byte order mark
    if suffix == ".pdf":
        from pypdf import PdfReader  # the optional "pdf" dependency, needed only for PDFs

        return [page.extract_text() or "" for page in PdfReader(path).pages]
    raise ValueError(
        f"{path}: contract documents must be PDF, Markdown or text files, not {suffix or 'none'}"
    )


def contract_packet_message(documents: Sequence[ContractDocumentText]) -> str:
    """The documents as the model reads them: each in a <document> tag, each page numbered."""
    parts = [f"The contract packet has {len(documents)} document(s)."]
    for document in documents:
        parts.append(f'<document file="{document.document_file}">')
        for number, page in enumerate(document.pages, start=1):
            parts.append(f'<page number="{number}">\n{page.strip()}\n</page>')
        parts.append("</document>")
    return "\n".join(parts)


def comparable(text: str) -> str:
    """Text with its quotation marks, dashes, table separators and spacing made uniform, so a
    quote matches its page however the PDF's text broke the lines."""
    return WHITESPACE.sub(" ", text.translate(SAME_CHARACTER)).strip()


def find_quote(page: str, quote: str) -> tuple[int, int] | None:
    """Where a quote starts and ends in its page's text, or None. It is found wherever
    comparable() makes the two equal, however the page breaks the line."""
    words = comparable(quote).split()
    if not words:
        return None
    pattern = r"[\s|]+".join(
        "".join(SAME_CHARACTER_PATTERNS.get(letter, re.escape(letter)) for letter in word)
        for word in words
    )
    found = re.search(pattern, page)
    return found.span() if found else None


def lines_of_quote(page: str, quote: str) -> tuple[int, int] | None:
    """The first and last line of the page's text that a quote is on, counted from 1, or None."""
    place = find_quote(page, quote)
    if place is None:
        return None
    start, end = place
    return page.count("\n", 0, start) + 1, page.count("\n", 0, end) + 1


def quotes_not_in_the_documents(
    extraction: ContractExtraction, documents: Sequence[ContractDocumentText]
) -> list[str]:
    """Problems with where the extraction's words come from: a quote that is not on the page
    it names, or that names a document that was not sent."""
    pages_by_file = {
        document.document_file: [comparable(page) for page in document.pages]
        for document in documents
    }
    problems = []
    for label, evidence in extraction.evidence_quotes():
        pages = pages_by_file.get(evidence.document_file)
        if pages is None:
            problems.append(
                f"{label} quotes {evidence.document_file!r}, which was not sent; the documents "
                f"are {', '.join(sorted(pages_by_file))}"
            )
            continue
        quote = comparable(evidence.quote)
        if evidence.page <= len(pages) and quote in pages[evidence.page - 1]:
            continue
        pages_with_quote = [number for number, page in enumerate(pages, 1) if quote in page]
        where_it_is = (
            f"it is on page {pages_with_quote[0]}"
            if pages_with_quote
            else "copy the words exactly as they are written"
        )
        problems.append(
            f"{label}: the quote {evidence.quote!r} is not on page {evidence.page} of "
            f"{evidence.document_file}; {where_it_is}"
        )
    return problems


def extract_contract(
    paths: Sequence[Path],
    claude_client: Any | None = None,
    model: str = DEFAULT_MODEL,
    answer_client: StructuredAnswerClient | None = None,
    on_attempt: Callable[[AnswerAttempt], None] | None = None,
) -> ContractExtractionRecord:
    """Extract a contract packet's commercial facts, or raise AnswerRefusedError.

    claude_client is an anthropic.Anthropic client; tests pass a stand-in. answer_client asks
    another model instead, and on_attempt is called after each reply
    (structured_answers.ask_for_structured_answer).
    """
    return extract_from_documents(
        read_contract_packet(paths),
        claude_client=claude_client,
        model=model,
        answer_client=answer_client,
        on_attempt=on_attempt,
    )


def extract_from_documents(
    documents: Sequence[ContractDocumentText],
    claude_client: Any | None = None,
    model: str = DEFAULT_MODEL,
    answer_client: StructuredAnswerClient | None = None,
    on_attempt: Callable[[AnswerAttempt], None] | None = None,
    log_problems: bool = True,
) -> ContractExtractionRecord:
    """extract_contract, for documents already read. log_problems=False keeps the broken rules
    of a refused answer out of the log, because they can quote the contract."""
    reply = ask_for_structured_answer(
        ContractExtraction,
        system_prompt=SYSTEM_PROMPT,
        request_text=contract_packet_message(documents),
        request_name=f"the contract packet ({len(documents)} document(s))",
        answer_name="contract extraction",
        check_answer=lambda extraction: quotes_not_in_the_documents(extraction, documents),
        maximum_answer_tokens=MAXIMUM_EXTRACTION_TOKENS,
        claude_client=claude_client,
        model=model,
        answer_client=answer_client,
        on_attempt=on_attempt,
        log_problems=log_problems,
    )
    extraction = reply.answer
    logger.info(
        "The contract extraction for %s has %s, %d billing term(s), %d price term(s) and %d "
        "term(s) not found.",
        extraction.service_provider_name,
        "a contract period" if extraction.contract_period else "no contract period",
        len(extraction.billing_terms),
        len(extraction.price_terms),
        len(extraction.terms_not_found),
    )
    return ContractExtractionRecord(
        ontology_version=ONTOLOGY_VERSION,
        focus_version=FOCUS_VERSION,
        extracted_at_utc=datetime.now(UTC),
        model=reply.model,
        attempts=reply.attempts,
        input_tokens=reply.input_tokens,
        cache_write_input_tokens=reply.cache_write_input_tokens,
        cache_read_input_tokens=reply.cache_read_input_tokens,
        output_tokens=reply.output_tokens,
        source_files=[
            SourceFile(
                document_file=document.document_file,
                path=str(document.path),
                page_count=len(document.pages),
                size_bytes=document.size_bytes,
                sha256=document.sha256,
            )
            for document in documents
        ],
        extraction=extraction,
    )
