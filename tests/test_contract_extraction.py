"""`sunstone contract extract` with a stand-in for the Claude API: what the model is sent, how a
quote that is not in the contract is sent back, and when an extraction is refused. The reviewed
answer for the sample order form stands in for the model's reply."""

from __future__ import annotations

import copy
import hashlib
import json
from pathlib import Path

import pytest

pytest.importorskip("anthropic")
from stand_in_claude import StandInClaudeClient  # noqa: E402
from typer.testing import CliRunner  # noqa: E402

from sunstone import cli  # noqa: E402
from sunstone.config import REPO_ROOT  # noqa: E402
from sunstone.contract_extraction import (  # noqa: E402
    extract_contract,
    quotes_not_in_the_documents,
    read_contract_packet,
    read_pages,
)
from sunstone.contract_ontology import FOCUS_VERSION, ContractExtraction  # noqa: E402
from sunstone.structured_answers import MAXIMUM_ATTEMPTS, AnswerRefusedError  # noqa: E402

SAMPLE_PACKET = REPO_ROOT / "evals" / "contract_extraction" / "CASE-001-seat-pricing"
SAMPLE_FILES = [SAMPLE_PACKET / "order_form.md"]
EXPECTED = json.loads((SAMPLE_PACKET / "expected_extraction.json").read_text(encoding="utf-8"))


def with_quote(
    answer: dict,
    fact_list: str,
    index: int,
    quote: str,
    document_file: str = "order_form.md",
) -> dict:
    """The answer with one fact's first quote replaced, on page 1 of document_file."""
    changed = copy.deepcopy(answer)
    evidence = changed[fact_list][index]["evidence"][0]
    evidence.update(quote=quote, page=1, document_file=document_file)
    return changed


def test_the_sample_order_form_is_sent_page_by_page_and_the_reviewed_answer_accepted():
    claude = StandInClaudeClient([EXPECTED])

    record = extract_contract(SAMPLE_FILES, claude_client=claude)

    assert record.attempts == 1
    assert record.focus_version == FOCUS_VERSION
    assert record.extraction == ContractExtraction.model_validate(EXPECTED)
    order_form = record.source_files[0]
    assert order_form.document_file == "order_form.md"
    assert order_form.sha256 == hashlib.sha256(SAMPLE_FILES[0].read_bytes()).hexdigest()
    request = claude.requests[0]
    assert request["output_config"]["format"]["type"] == "json_schema"
    packet = request["messages"][0]["content"][0]
    assert packet["cache_control"] == {"type": "ephemeral"}  # cheaper correction round trips
    assert '<document file="order_form.md">\n<page number="1">' in packet["text"]
    assert "$40.00 per user per month" in packet["text"]


def test_a_quote_that_is_not_in_the_contract_is_sent_back_and_the_fix_accepted():
    paraphrased = with_quote(EXPECTED, "price_terms", 0, "Standard seats cost $40.00 for 8 users")
    claude = StandInClaudeClient([paraphrased, EXPECTED])

    record = extract_contract(SAMPLE_FILES, claude_client=claude)

    assert record.attempts == 2
    correction = claude.requests[1]["messages"][-1]["content"]
    assert (
        "price_terms[0] (AI Assistant Seats - Standard): the quote 'Standard seats cost $40.00 "
        "for 8 users' is not on page 1 of order_form.md" in correction
    )


def test_an_extraction_that_keeps_breaking_a_rule_is_refused():
    without_period = copy.deepcopy(EXPECTED)
    without_period["contract_period"] = None  # and not reported in terms_not_found
    claude = StandInClaudeClient([without_period])

    with pytest.raises(AnswerRefusedError, match="report contract_period in terms_not_found"):
        extract_contract(SAMPLE_FILES, claude_client=claude)

    assert len(claude.requests) == MAXIMUM_ATTEMPTS


def test_quotes_match_however_spacing_dashes_and_table_separators_are_written():
    documents = read_contract_packet(SAMPLE_FILES)
    # The order form breaks this sentence over two lines.
    on_one_line = with_quote(
        EXPECTED,
        "price_terms",
        6,
        "the list prices for the Large model are $3.50 per 1M input tokens and $17.50 per 1M "
        "output tokens.",
    )
    # The order form writes a hyphen; PDF text often has an en dash instead.
    with_a_dash = with_quote(
        EXPECTED,
        "price_terms",
        1,
        "| AI Assistant Seats – Developer | 2 users | $60.00 per user per month |",
    )
    # The order form writes this as a Markdown table row; PDF text has no column separators.
    without_separators = with_quote(
        EXPECTED,
        "price_terms",
        0,
        "AI Assistant Seats - Standard 8 users $40.00 per user per month Monthly in advance",
    )

    for answer in (on_one_line, with_a_dash, without_separators):
        extraction = ContractExtraction.model_validate(answer)
        assert quotes_not_in_the_documents(extraction, documents) == []


def test_a_quote_on_another_page_or_in_a_document_not_sent_is_a_problem(tmp_path: Path):
    pytest.importorskip("pypdf")
    pdf = tmp_path / "order_form.pdf"
    pdf.write_bytes(pdf_with_pages(["Order Form No.: OF-7", "Payment is due net 30."]))
    answer_about_a_pdf = json.loads(
        json.dumps(EXPECTED).replace("order_form.md", "order_form.pdf")
    )
    answer = with_quote(
        answer_about_a_pdf,
        "billing_terms",
        0,
        "Payment is due net 30.",
        document_file="order_form.pdf",
    )
    answer["price_terms"][0]["evidence"][0]["document_file"] = "master_agreement.pdf"
    extraction = ContractExtraction.model_validate(answer)

    problems = quotes_not_in_the_documents(extraction, read_contract_packet([pdf]))

    assert (
        "billing_terms[0]: the quote 'Payment is due net 30.' is not on page 1 of "
        "order_form.pdf; it is on page 2" in problems
    )
    assert any("'master_agreement.pdf', which was not sent" in problem for problem in problems)


def test_a_pdf_is_read_one_page_at_a_time(tmp_path: Path):
    pytest.importorskip("pypdf")
    pdf = tmp_path / "order_form.pdf"
    pdf.write_bytes(pdf_with_pages(["Order Form No.: OF-7", "Invoices are due net 45."]))

    pages = read_pages(pdf)

    assert [page.strip() for page in pages] == ["Order Form No.: OF-7", "Invoices are due net 45."]


def test_documents_need_different_file_names_and_a_supported_format(tmp_path: Path):
    (tmp_path / "a").mkdir()
    (tmp_path / "a" / "order_form.md").write_text("Order Form", encoding="utf-8")
    (tmp_path / "order_form.md").write_text("Order Form", encoding="utf-8")
    (tmp_path / "order_form.docx").write_bytes(b"PK")

    with pytest.raises(ValueError, match="same file name"):
        read_contract_packet([tmp_path / "order_form.md", tmp_path / "a" / "order_form.md"])
    with pytest.raises(ValueError, match="PDF, Markdown or text files, not .docx"):
        read_contract_packet([tmp_path / "order_form.docx"])


def test_the_command_prints_the_record_and_saves_it(tmp_path: Path, monkeypatch):
    claude = StandInClaudeClient([EXPECTED])
    real_extract = extract_contract
    monkeypatch.setattr(
        "sunstone.contract_extraction.extract_contract",
        lambda paths, model: real_extract(paths, claude_client=claude, model=model),
    )
    output = tmp_path / "contracts" / "example_ai_vendor.json"

    result = CliRunner().invoke(
        cli.app,
        ["contract", "extract", *map(str, SAMPLE_FILES), "--output", str(output)],
    )

    assert result.exit_code == 0, result.output
    saved = json.loads(output.read_text(encoding="utf-8"))
    assert saved["extraction"]["service_provider_name"] == "Example AI Vendor, Inc."
    assert saved["extraction"]["price_terms"][0]["unit_price"] == "40.00"


def pdf_with_pages(page_texts: list[str]) -> bytes:
    """A minimal PDF with one page per text, each line drawn in Helvetica, so PDF reading can
    be tested without a PDF library that writes."""
    objects = [b"<< /Type /Catalog /Pages 2 0 R >>", b""]  # the page tree is filled in below
    page_ids = []
    font_id = 3
    objects.append(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")
    for text in page_texts:
        lines = [
            f"({line.replace('(', '[').replace(')', ']')}) Tj 0 -16 Td"
            for line in text.split("\n")
        ]
        stream = f"BT /F1 12 Tf 72 720 Td {' '.join(lines)} ET".encode("latin-1")
        objects.append(b"<< /Length %d >>\nstream\n%s\nendstream" % (len(stream), stream))
        content_id = len(objects)
        objects.append(
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents %d 0 R "
            b"/Resources << /Font << /F1 %d 0 R >> >> >>" % (content_id, font_id)
        )
        page_ids.append(len(objects))
    kids = b" ".join(b"%d 0 R" % page_id for page_id in page_ids)
    objects[1] = b"<< /Type /Pages /Kids [%s] /Count %d >>" % (kids, len(page_ids))

    pdf = bytearray(b"%PDF-1.4\n")
    offsets = []
    for number, body in enumerate(objects, start=1):
        offsets.append(len(pdf))
        pdf += b"%d 0 obj\n%s\nendobj\n" % (number, body)
    xref_offset = len(pdf)
    pdf += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1)
    pdf += b"".join(b"%010d 00000 n \n" % offset for offset in offsets)
    pdf += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (
        len(objects) + 1,
        xref_offset,
    )
    return bytes(pdf)
