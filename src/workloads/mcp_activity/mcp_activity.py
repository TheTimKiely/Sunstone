"""MCP activity: what Claude asked Sunstone's HTTP MCP server, question by question.

Reads the server's own log (logs/sunstone_mcp_http.log, or logs/sunstone_mcp_http.clef when
[logging] format in src/sunstone/config/mcp_server.toml is "json") and groups its calls into
the questions they answer (sunstone.mcp_call_history.questions_asked). A tool call names its
question when the model passes it; calls without one are grouped by Claude window and time.
What each call returned comes from the results file beside the log
(logs/sunstone_mcp_http.results.jsonl, sunstone.mcp_call_results).

Run it under dekit (the activity task), or:
    streamlit run src/workloads/mcp_activity/mcp_activity.py --server.port=8506

It only reads log files, so it needs no database and keeps working while the server
restarts. Times are shown in this computer's local time; the log itself is in UTC.

Text sizes and colours are in .streamlit/config.toml, next to this file.
"""

from __future__ import annotations

import json
import logging
import re
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import altair as alt
import pandas as pd
import streamlit as st

from sunstone import tracing
from sunstone.config import Settings, title_for_install
from sunstone.logging_setup import (
    MCP_HTTP_CLEF_FILE_NAME,
    MCP_HTTP_LOG_FILE_NAME,
    MCP_SERVER_SETTINGS_PATH,
    configure_logging,
    human_size,
    mcp_server_keeps_results,
    mcp_server_log_format,
)
from sunstone.mcp_call_history import (
    NO_END_LINE,
    AskedQuestion,
    McpCall,
    log_files,
    mcp_calls,
    questions_asked,
    read_log_lines,
    reads_of,
    short_result_ids,
)
from sunstone.mcp_call_results import MCP_HTTP_RESULTS_FILE_NAME, KeptResult, kept_results

logger = logging.getLogger("mcp_activity")

APP_TITLE = "MCP activity"
REFRESH_SECONDS = 5
QUESTIONS_SHOWN = 50
QUESTION_SHOWN_IN_LIST = 200  # characters
NO_QUESTION_TEXT = "No question given"
TOOLS_NAMED = 2  # under a row with no question
ALL_WINDOWS = "All Claude windows"
# Calls that ended well share one colour (the dashboard's first series colour); a failed
# call is red and also says so in words, so the colour never carries the meaning alone.
OUTCOME_COLOURS = {"ok": "#2a78d6", "failed": "#dc3c3d", NO_END_LINE: "#8a8984"}
OUTCOME_WORDS = {"ok": "ok", "failed": "✕ failed", NO_END_LINE: "no end line yet"}
SHORTEST_BAR_SECONDS = 0.05  # so a very quick call still shows
TIMELINE_ROW_PIXELS = 40
TIMELINE_TEXT = {
    "labelFontSize": 16,
    "titleFontSize": 16,
    "labelColor": "#111",
    "titleColor": "#111",
}
# What the theme cannot set: narrower page margins, and the question list as full-width rows
# with the chosen one filled in. The list stays on screen while a long question scrolls, and
# scrolls on its own when it is taller than the window.
PAGE_STYLE = """<style>
.stMainBlockContainer { padding-left: 2rem; padding-right: 2rem; }
[data-testid="stColumn"]:has(.st-key-question) {
    position: sticky; top: 3.75rem; align-self: flex-start;
}
.st-key-question [role="radiogroup"] {
    max-height: calc(100vh - 15rem); overflow: hidden auto;
    border: 1px solid #b9bec6; border-radius: 0.5rem;
}
.st-key-question [role="radiogroup"] > div {
    position: relative; box-sizing: border-box; width: 100%; padding: 0.6rem 0.75rem;
    border-bottom: 1px solid #d5d9df; border-left: 6px solid transparent;
}
.st-key-question [role="radiogroup"] > div:hover { background: #f1f4f8; }
.st-key-question [role="radiogroup"] > div:has(input:checked) {
    background: #dfebfa; border-left-color: #2a78d6;
}
/* A click anywhere in the row chooses it, the line under the question included. */
.st-key-question label:has(input)::after { content: ""; position: absolute; inset: 0; }
.st-key-question label p { font-size: 1rem; line-height: 1.45; }
.st-key-question label p > strong { font-size: 1.15rem; }
.st-key-question [data-testid="stRadioCaption"] * {
    color: #111111; opacity: 1; font-size: 0.95rem; line-height: 1.45;
}
.st-key-question [data-testid="stRadioCaption"] .stMarkdownColoredText * { color: inherit; }
</style>"""
NOT_RECORDED = (
    "Not recorded: the server kept no result for this call. It was made before results were "
    "kept, or its result has rotated out of the results file."
)
NOT_KEPT = (
    "Not recorded: the server does not keep results, as `[logging] keep_results = false` in "
    f"`{MCP_SERVER_SETTINGS_PATH}`."
)
# Characters Markdown or Streamlit would act on, such as the $ signs in "$5 or $10". A colon
# only counts before a letter (:red[...]), so times stay as they are.
_MARKDOWN_CHARACTERS = re.compile(r"([\\`*_\[\]$~<>]|:(?=[A-Za-z]))")


@st.cache_resource
def start_logging() -> None:
    """Log to the console (INFO) and logs/sunstone.log (DEBUG), once per server process."""
    configure_logging(Settings.from_env().log_dir)


def local(moment: datetime) -> datetime:
    return moment.astimezone()


def zone_label() -> str:
    """This computer's offset from UTC now, such as UTC-08:00."""
    offset = datetime.now().astimezone().strftime("%z")
    return f"UTC{offset[:3]}:{offset[3:]}"


def log_signature(log_dir: Path, log_format: str) -> tuple[tuple[str, int, int], ...]:
    """Each log file's path, time last changed and size: the log is read again only when
    this changes."""
    file_name = MCP_HTTP_CLEF_FILE_NAME if log_format == "json" else MCP_HTTP_LOG_FILE_NAME
    return files_signature(log_files(log_dir, file_name))


def results_signature(log_dir: Path) -> tuple[tuple[str, int, int], ...]:
    """The same for the results file: what calls returned is read again when this changes."""
    return files_signature(log_files(log_dir, MCP_HTTP_RESULTS_FILE_NAME))


def files_signature(paths: list[Path]) -> tuple[tuple[str, int, int], ...]:
    return tuple((str(path), path.stat().st_mtime_ns, path.stat().st_size) for path in paths)


@st.cache_data(show_spinner=False, max_entries=2)
def load_questions(
    log_dir: str, log_format: str, signature: tuple[tuple[str, int, int], ...]
) -> list[AskedQuestion]:
    """The questions in the log, oldest first. signature is part of the cache key only."""
    return questions_asked(mcp_calls(read_log_lines(Path(log_dir), log_format)))


# A resource, not data: the results file can reach tens of MB, and cached data is copied on
# every refresh. Nothing changes the dictionary it gives.
@st.cache_resource(show_spinner=False, max_entries=2)
def load_results(
    log_dir: str, signature: tuple[tuple[str, int, int], ...]
) -> dict[str, KeptResult]:
    """What each call returned, by request ID. signature is part of the cache key only."""
    return kept_results(Path(log_dir))


def window_label(session_id: str | None, client: str | None) -> str:
    """A Claude window: the client, and the start of its MCP session's ID."""
    session = f"window {session_id[:8]}" if session_id else "no session"
    return f"{client or 'unnamed client'}, {session}"


def plain(text: str) -> str:
    """Text from the log, escaped so that Markdown shows it as written."""
    return _MARKDOWN_CHARACTERS.sub(r"\\\1", text)


def day_and_time(moment: datetime) -> str:
    """A local day and time, such as Today 5:29:26 PM or Tue, Dec 15, 3:37:18 PM."""
    moment = local(moment)
    today = datetime.now().astimezone().date()
    if moment.date() == today:
        day = "Today"
    elif moment.date() == today - timedelta(days=1):
        day = "Yesterday"
    else:
        year = "" if moment.year == today.year else f" {moment.year},"
        day = f"{moment:%a, %b} {moment.day},{year}"
    return f"{day} {clock(moment)}"


def clock(moment: datetime) -> str:
    """A local time of day, such as 5:29:26 PM."""
    return f"{local(moment):%I:%M:%S %p}".lstrip("0")


def calls_made(question: AskedQuestion) -> str:
    return f"{len(question.calls)} call{'s' if len(question.calls) != 1 else ''}"


def tools_used(question: AskedQuestion) -> str:
    names = list(dict.fromkeys(call.name for call in question.calls))
    more = f" and {len(names) - TOOLS_NAMED} more" if len(names) > TOOLS_NAMED else ""
    return f"{', '.join(names[:TOOLS_NAMED])}{more}"


def question_row(question: AskedQuestion) -> str:
    """A question's row in the list, as Markdown: when it was asked and its question ID, then
    its words.

    Only what stays the same while its calls come in. The browser sends the chosen row's
    text back on each refresh, so a row that changed would lose its place; what changes
    goes in question_caption."""
    text = question.question
    if text is None:
        words = NO_QUESTION_TEXT
    elif len(text) > QUESTION_SHOWN_IN_LIST:
        words = f"**{plain(text[: QUESTION_SHOWN_IN_LIST - 3])}...**"
    else:
        words = f"**{plain(text)}**"
    # The ID the log, Seq and Jaeger carry for the question, to search them with.
    badge = f" :blue-badge[question {question.question_id}]" if question.question_id else ""
    return f":blue[**{day_and_time(question.started_at)}**]{badge}  \n{words}"


def question_caption(question: AskedQuestion) -> str:
    """The line under a question's row: its calls so far. Calls with no question are told
    apart by the tools they used."""
    facts = [calls_made(question), f"{question.seconds:.2f} s"]
    if question.question is None:
        facts.insert(0, plain(tools_used(question)))
    if question.failed_calls:
        facts.append(f":red[**✕ {question.failed_calls} failed**]")
    return " · ".join(facts)


def question_rows(by_key: dict[str, AskedQuestion]) -> dict[str, str]:
    """Each question's row, no two the same: Streamlit finds the row that was clicked by its
    text, so of several identical rows it would always open the last."""
    rows: dict[str, str] = {}
    for key, question in by_key.items():
        row = question_row(question)
        rows[key] = f"{row} (request {key})" if row in rows.values() else row
    return rows


def call_label(number: int, call: McpCall) -> str:
    return f"{number}. {call.kind} {call.name}: {OUTCOME_WORDS.get(call.outcome, call.outcome)}"


def timeline(question: AskedQuestion) -> alt.Chart:
    """One bar per call, from when it started to when it ended, in seconds after the
    question's first call."""
    rows = [
        {
            "Call": call_label(number, call),
            "Start": (call.started_at - question.started_at).total_seconds(),
            "End": (call.started_at - question.started_at).total_seconds()
            + max(call.seconds or 0.0, SHORTEST_BAR_SECONDS),
            "Seconds": call.seconds,
            "Outcome": call.outcome,
            "Request": call.request_id,
        }
        for number, call in enumerate(question.calls, start=1)
    ]
    outcomes = list(dict.fromkeys(row["Outcome"] for row in rows))
    return (
        alt.Chart(pd.DataFrame(rows))
        .mark_bar(cornerRadius=4)
        .encode(
            x=alt.X("Start:Q", title="Seconds after the first call"),
            x2="End:Q",
            y=alt.Y(
                "Call:N",
                sort=None,
                title=None,
                axis=alt.Axis(labelLimit=520),
                scale=alt.Scale(paddingInner=0.45, paddingOuter=0.3),
            ),
            color=alt.Color(
                "Outcome:N",
                scale=alt.Scale(
                    domain=outcomes, range=[OUTCOME_COLOURS[outcome] for outcome in outcomes]
                ),
                legend=alt.Legend(orient="bottom", title=None) if len(outcomes) > 1 else None,
            ),
            tooltip=[
                alt.Tooltip("Call:N"),
                alt.Tooltip("Seconds:Q", format=".2f", title="Seconds taken"),
                alt.Tooltip("Start:Q", format=".0f", title="Started after (s)"),
                alt.Tooltip("Request:N", title="Request ID"),
            ],
        )
        # A fixed height per call: the chart grows with the calls, and labels never overlap.
        .properties(height=alt.Step(TIMELINE_ROW_PIXELS))
        .configure_axis(**TIMELINE_TEXT)
        .configure_legend(labelFontSize=16, labelColor="#111")
    )


def json_object(text: str) -> dict[str, Any] | None:
    """The text as a JSON object, or None when it is not one (a prompt's or a document's text)."""
    try:
        value = json.loads(text)
    except json.JSONDecodeError:
        return None
    return value if isinstance(value, dict) else None


def answer_tables(answer: dict[str, Any]) -> list[tuple[str, list[dict[str, Any]]]]:
    """The lists of records in a Sunstone answer, such as summarize_spend's rows, by name."""
    body = answer.get("answer")
    if not isinstance(body, dict):
        return []
    return [
        (key, value)
        for key, value in body.items()
        if isinstance(value, list) and value and all(isinstance(row, dict) for row in value)
    ]


def table_cell(value: Any) -> Any:
    """A value for a table cell: text escaped for Markdown, lists and objects as JSON."""
    if value is None:
        return ""
    if isinstance(value, str):
        return plain(value)
    if isinstance(value, (dict, list)):
        return plain(json.dumps(value, ensure_ascii=False))
    return value


def show_returned(kept: KeptResult | None, keeping: bool) -> None:
    """What a call sent back to the client, from the results file: for a Sunstone answer, its
    source line, its lists of records as tables, then all of it as JSON."""
    st.markdown("**What it returned**")
    if kept is None:
        st.markdown(NOT_RECORDED if keeping else NOT_KEPT)
        return
    st.markdown(f"Exactly what the client received ({human_size(kept.size_bytes)}):")
    for text in kept.texts:
        answer = json_object(text)
        if answer is None:
            st.code(text, language=None, wrap_lines=True)
            continue
        if isinstance(answer.get("source"), str):
            st.markdown(plain(answer["source"]))
        for key, rows in answer_tables(answer):
            st.markdown(f"`answer.{key}`")
            st.table(
                pd.DataFrame(
                    [{name: table_cell(value) for name, value in row.items()} for row in rows]
                ),
                hide_index=True,
            )
        st.json(answer, expanded=1)


def show_call(
    number: int,
    call: McpCall,
    viewer_url: str,
    expanded: bool,
    kept: KeptResult | None,
    keeping: bool,
) -> None:
    outcome = OUTCOME_WORDS.get(call.outcome, call.outcome)
    seconds = "" if call.seconds is None else f" in {call.seconds:.2f} s"
    with st.expander(f"{number}. {call.kind} {call.name}: {outcome}{seconds}", expanded=expanded):
        st.markdown(
            f"Started :blue[**{clock(call.started_at)}**] · request `{call.request_id}`  \n"
            f"**Inputs:** {plain(call.inputs) or '(none)'}",
            help=f"`sunstone mcp calls {call.request_id}` shows this call in the terminal.",
        )
        if call.error:
            st.error(call.error, icon=":material/error:")
        if call.outcome == "ok":  # a failed call sent back its error, shown above
            show_returned(kept, keeping)
        for result_id in call.result_ids:
            st.code(result_id, language=None, wrap_lines=True)
        if call.trace_id:
            st.link_button(
                "Open its trace in Jaeger",
                tracing.trace_link(viewer_url, call.trace_id),
                icon=":material/timeline:",
            )
        else:
            st.markdown(
                "No trace for this call in the log: the JSON log records one when tracing is on."
            )
        reads = reads_of(call)
        if reads:
            st.markdown("**What it read**")
            st.table(
                pd.DataFrame(
                    {
                        "Table or data": [plain(read.source) for read in reads],
                        "Rows": ["" if read.rows is None else f"{read.rows:,}" for read in reads],
                        "Size": [read.size or "" for read in reads],
                        "From": [
                            "the server's cache" if read.from_cache else "PostgreSQL"
                            for read in reads
                        ],
                    }
                ),
                hide_index=True,
            )
        # A table, not a dataframe: its cells wrap, so no message is cut off.
        st.markdown("**Its log lines**")
        messages = [short_result_ids(line.message).partition("\n") for line in call.lines]
        st.table(
            pd.DataFrame(
                {
                    "Time": [clock(line.time) for line in call.lines],
                    "Level": [line.level for line in call.lines],
                    "Module": [plain(line.source.rsplit(".", 2)[-2]) for line in call.lines],
                    "Message": [plain(first) for first, _, _ in messages],
                }
            ),
            hide_index=True,
        )
        for _, _, further_lines in messages:
            if further_lines:  # a traceback, whose line breaks and indents a table would lose
                st.code(further_lines, language=None, wrap_lines=True)


def show_question(
    question: AskedQuestion,
    viewer_url: str,
    results: dict[str, KeptResult],
    keeping: bool,
) -> None:
    st.subheader(plain(question.question or NO_QUESTION_TEXT), anchor=False)
    asked = local(question.started_at)
    facts = [
        f":blue[**{day_and_time(asked)}**]",
        f"**{calls_made(question)}**",
        f"**{question.seconds:.2f} s**",
    ]
    if question.failed_calls:
        facts.append(f":red[**✕ {question.failed_calls} failed**]")
    st.markdown(f"#### {' · '.join(facts)}")
    details = [f"{asked:%A, %B} {asked.day}, {asked.year} ({zone_label()})"]
    windows = [
        window_label(session, question.clients[0] if question.clients else None)
        for session in question.sessions
    ]
    details += [plain(window) for window in windows[:2]]
    if len(windows) > 2:
        details.append(f"and {len(windows) - 2} more sessions")
    if question.question_id:
        details.append(f"question {question.question_id}")
    st.markdown(" · ".join(details))
    if len(question.calls) > 1:  # one bar would only repeat the seconds above
        st.altair_chart(
            timeline(question), width="stretch", alt="When each call started and how long it took"
        )
    for number, call in enumerate(question.calls, start=1):
        show_call(
            number,
            call,
            viewer_url,
            expanded=len(question.calls) <= 2,
            kept=results.get(call.request_id),
            keeping=keeping,
        )


def show_activity(log_dir: Path, log_format: str, viewer_url: str, keeping: bool) -> None:
    try:
        questions = load_questions(str(log_dir), log_format, log_signature(log_dir, log_format))
        results = load_results(str(log_dir), results_signature(log_dir))
    except FileNotFoundError as err:
        st.info(str(err), icon=":material/hourglass_empty:")
        return
    if not questions:
        st.info("The log has no calls yet. Ask Claude a question that uses Sunstone.")
        return

    windows = {
        window_label(each.session_id, each.client): each.session_id
        for question in questions
        for each in question.calls
    }
    left, right = st.columns([2, 3], gap="medium")
    with left:
        chosen_window = st.selectbox(
            "Claude window", [ALL_WINDOWS, *sorted(windows)], key="window"
        )
    if chosen_window != ALL_WINDOWS:
        questions = [
            question
            for question in questions
            if windows[chosen_window] in question.sessions
            or (windows[chosen_window] is None and not question.sessions)
        ]
    newest_first = list(reversed(questions))[:QUESTIONS_SHOWN]
    by_key = {question.calls[0].request_id: question for question in newest_first}

    rows = question_rows(by_key)
    with left:
        st.markdown(f"**Questions, newest first** (times in {zone_label()})")
        chosen = st.radio(
            "Question",
            list(by_key),
            format_func=lambda key: rows[key],
            captions=[question_caption(question) for question in by_key.values()],
            key="question",
            label_visibility="collapsed",
            width="stretch",
        )
        if len(questions) > QUESTIONS_SHOWN:
            st.markdown(f"The {QUESTIONS_SHOWN} most recent of {len(questions)} questions.")
    with right:
        show_question(by_key[chosen or next(iter(by_key))], viewer_url, results, keeping)


start_logging()
settings = Settings.from_env()
title = title_for_install(APP_TITLE, settings.install_name)
st.set_page_config(page_title=title, page_icon=":material/forum:", layout="wide")
st.html(PAGE_STYLE)

log_format = mcp_server_log_format()
viewer_url = tracing.trace_viewer_url()
keeping = mcp_server_keeps_results()
with st.container(horizontal=True, vertical_alignment="center"):
    st.title(title, anchor=False)
    refresh = st.toggle(f"Refresh every {REFRESH_SECONDS} seconds", value=True)
    with st.popover("About this page", icon=":material/info:"):
        file_name = MCP_HTTP_CLEF_FILE_NAME if log_format == "json" else MCP_HTTP_LOG_FILE_NAME
        st.markdown(
            "Every call Claude made to Sunstone's MCP server, grouped by the question it was "
            "for. Calls without a question are grouped by Claude window and time."
        )
        st.markdown(f"**Log file** ({log_format} format)")
        st.code(str(settings.log_dir / file_name), language=None, wrap_lines=True)
        st.markdown(f"**Traces open in** {viewer_url}")
        if keeping:
            st.markdown("**What calls returned** is kept in")
            st.code(
                str(settings.log_dir / MCP_HTTP_RESULTS_FILE_NAME), language=None, wrap_lines=True
            )
        else:
            st.markdown(NOT_KEPT)

st.fragment(run_every=REFRESH_SECONDS if refresh else None)(show_activity)(
    settings.log_dir, log_format, viewer_url, keeping
)
