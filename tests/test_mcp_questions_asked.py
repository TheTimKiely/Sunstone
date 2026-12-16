"""Calls grouped into the questions they answer, for the MCP activity viewer.

The rule: calls with the same question ID belong to one question, as long as each starts
within five minutes of the one before it. Calls with no question given are grouped the same
way within their MCP session. Expected groups are worked out by hand from the times below.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from sunstone.mcp_call_history import DataRead, LogLine, McpCall, questions_asked, reads_of

SPEND = "a1a1a1a1"
FRESHNESS = "b2b2b2b2"


def at(minute: int, second: int = 0) -> datetime:
    return datetime(2026, 12, 16, 15, minute, second, tzinfo=UTC)


def call(
    request_id: str,
    started_at: datetime,
    question_id: str | None = None,
    session_id: str | None = "window-1",
    seconds: float | None = 0.5,
    outcome: str = "ok",
) -> McpCall:
    return McpCall(
        request_id=request_id,
        started_at=started_at,
        kind="Tool",
        name="summarize_spend",
        outcome=outcome,
        seconds=seconds,
        session_id=session_id,
        question_id=question_id,
        question=None if question_id is None else f"question {question_id}",
    )


def request_ids(questions) -> list[list[str]]:
    return [[each.request_id for each in question.calls] for question in questions]


def test_calls_for_one_question_are_one_group_with_its_time_from_first_start_to_last_end():
    questions = questions_asked(
        [
            call("r1", at(29, 48), SPEND, seconds=0.79),
            call("r2", at(29, 49), SPEND, seconds=0.22),
        ]
    )

    (question,) = questions
    assert request_ids(questions) == [["r1", "r2"]]
    assert question.question_id == SPEND
    assert question.question == f"question {SPEND}"
    assert question.started_at == at(29, 48)
    # The second call ends at 15:29:49.22, 1.22 seconds after the first started.
    assert question.seconds == 1.22
    assert question.failed_calls == 0


def test_two_windows_asking_at_once_give_two_questions_whatever_the_order_of_calls():
    questions = questions_asked(
        [
            call("a1", at(10, 0), SPEND, session_id="window-1"),
            call("b1", at(10, 2), FRESHNESS, session_id="window-2"),
            call("a2", at(10, 4), SPEND, session_id="window-1"),
            call("b2", at(10, 6), FRESHNESS, session_id="window-2"),
        ]
    )

    assert request_ids(questions) == [["a1", "a2"], ["b1", "b2"]]
    assert [question.sessions for question in questions] == [["window-1"], ["window-2"]]


def test_the_same_question_asked_again_after_five_minutes_is_a_new_question():
    questions = questions_asked(
        [
            call("first", at(10)),
            call("within", at(14, 59)),  # 4 minutes 59 seconds after the call before it
            call("again", at(20)),  # 5 minutes 1 second after the call before it
        ]
    )

    assert request_ids(questions) == [["first", "within"], ["again"]]


def test_the_same_words_in_two_windows_at_once_are_one_question_in_both_windows():
    # Newer MCP connections make every request a session of its own, so the words decide.
    questions = questions_asked(
        [
            call("x", at(10, 0), SPEND, session_id="request-1"),
            call("y", at(10, 3), SPEND, session_id="request-2"),
        ]
    )

    (question,) = questions
    assert question.sessions == ["request-1", "request-2"]


def test_calls_with_no_question_given_are_grouped_by_session_and_time():
    questions = questions_asked(
        [
            call("s1-a", at(10, 0)),
            call("s2-a", at(10, 10), session_id="window-2"),
            call("s1-b", at(10, 30)),
            call("s1-later", at(16, 0)),
        ]
    )

    assert request_ids(questions) == [["s1-a", "s1-b"], ["s2-a"], ["s1-later"]]
    assert all(question.question is None for question in questions)


def test_a_question_counts_its_failed_calls_and_a_call_still_running_adds_no_time():
    questions = questions_asked(
        [
            call("ok", at(10, 0), SPEND, seconds=2.0),
            call("failed", at(10, 1), SPEND, seconds=0.25, outcome="failed"),
            call("running", at(10, 5), SPEND, seconds=None, outcome="no end line"),
        ]
    )

    (question,) = questions
    assert question.failed_calls == 1
    # The last call with an end ends at 15:10:02; the running one started at 15:10:05.
    assert question.seconds == 5.0


def test_questions_come_in_the_order_they_were_first_asked():
    questions = questions_asked(
        [
            call("later", at(11), FRESHNESS),
            call("earlier", at(10), SPEND),
        ]
    )

    assert request_ids(questions) == [["earlier"], ["later"]]


def test_no_calls_give_no_questions():
    assert questions_asked([]) == []


def test_a_calls_reads_come_from_its_read_and_cache_lines_in_order():
    def line(message: str) -> LogLine:
        return LogLine(at(10), "INFO", "r1", "sunstone.data_access.x.read_frame", message)

    with_reads = call("r1", at(10))
    with_reads.lines = [
        line("Tool summarize_spend started: period='2026-11'"),
        line("Read sunstone.v_data_loads into the service: 4 rows, 312 bytes."),
        line("Reused charges from the cache (data snapshot 217376b6797d)."),
        line("Read sunstone.dim_division into the service: 1,234 rows, 12.4 KB."),
    ]

    assert reads_of(with_reads) == [
        DataRead("sunstone.v_data_loads", rows=4, size="312 bytes", from_cache=False),
        DataRead("charges", rows=None, size=None, from_cache=True),
        DataRead("sunstone.dim_division", rows=1234, size="12.4 KB", from_cache=False),
    ]


def test_the_gap_can_be_changed():
    calls = [call("one", at(10, 0), SPEND), call("two", at(10, 40), SPEND)]

    assert len(questions_asked(calls, gap=timedelta(seconds=30))) == 2
    assert len(questions_asked(calls)) == 1
