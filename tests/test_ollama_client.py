"""The client for a model on a local Ollama server, with a stand-in for the server."""

from __future__ import annotations

import io
import json
import urllib.error

import pytest

from sunstone.ollama_client import ModelServerError, OllamaAnswerClient, PromptTooLongError
from sunstone.structured_answers import ChatMessage, StopReason, TokenCounts

SCHEMA = {"type": "object", "description": "The amount, with no currency symbol"}


class StandInOllama:
    """Plays urllib.request.urlopen: returns the reply given for each path, or raises it."""

    def __init__(self, **replies: object) -> None:
        self.replies = replies
        self.requests: list[tuple[str, dict | None]] = []

    def __call__(self, request, timeout: float):
        path = request.full_url.rsplit("/api/", 1)[1]
        self.requests.append((path, json.loads(request.data) if request.data else None))
        reply = self.replies[path]
        if isinstance(reply, Exception):
            raise reply
        return io.BytesIO(json.dumps(reply).encode())


def client_for(server: StandInOllama) -> OllamaAnswerClient:
    return OllamaAnswerClient(
        "http://qwen.test:11434/",
        "qwen3.5:9b",
        context_tokens=32768,
        thinking=False,
        opener=server,
    )


def ask(client: OllamaAnswerClient):
    return client.ask(
        system_prompt="Extract the facts.",
        messages=[ChatMessage("user", "The contract")],
        schema=SCHEMA,
        maximum_answer_tokens=500,
    )


CHAT_REPLY = {
    "model": "qwen3.5:9b",
    "message": {"role": "assistant", "content": '{"amount": "40"}'},
    "done_reason": "stop",
    "prompt_eval_count": 870,
    "eval_count": 1539,
}


def test_the_schema_constrains_the_reply_and_is_also_written_in_the_prompt():
    server = StandInOllama(chat=CHAT_REPLY)

    reply = ask(client_for(server))

    _, body = server.requests[0]
    assert body["format"] == SCHEMA
    system = body["messages"][0]
    assert system["role"] == "system"
    assert system["content"].startswith("Extract the facts.")
    assert "The amount, with no currency symbol" in system["content"]
    assert body["messages"][1] == {"role": "user", "content": "The contract"}
    assert body["options"] == {"num_ctx": 32768, "num_predict": 500}
    assert reply.text == '{"amount": "40"}'
    assert reply.stop_reason is StopReason.FINISHED
    assert reply.raw_reply == CHAT_REPLY


def test_a_temperature_is_sent_only_when_one_is_set():
    server = StandInOllama(chat=CHAT_REPLY)
    repeatable = OllamaAnswerClient(
        "http://qwen.test:11434",
        "qwen3.5:9b",
        context_tokens=32768,
        thinking=False,
        temperature=0,
        opener=server,
    )

    ask(repeatable)

    _, body = server.requests[0]
    assert body["options"] == {"num_ctx": 32768, "num_predict": 500, "temperature": 0}


def test_tokens_the_server_does_not_report_are_unknown_not_zero():
    reply = ask(client_for(StandInOllama(chat=CHAT_REPLY)))

    assert reply.tokens == TokenCounts(input=870, cache_write=None, cache_read=None, output=1539)


def test_a_reply_that_ran_out_of_room_is_cut_off():
    reply = ask(client_for(StandInOllama(chat=CHAT_REPLY | {"done_reason": "length"})))

    assert reply.stop_reason is StopReason.CUT_OFF


def http_error(status: int, body: str) -> urllib.error.HTTPError:
    return urllib.error.HTTPError(
        "http://qwen.test", status, "error", {}, io.BytesIO(body.encode())
    )


def test_the_server_must_refuse_a_prompt_that_does_not_fit_rather_than_cut_it():
    too_long = http_error(400, '{"error":"{\\"type\\":\\"exceed_context_size_error\\"}"}')
    server = StandInOllama(chat=too_long)

    with pytest.raises(PromptTooLongError, match="32768"):
        ask(client_for(server))

    _, body = server.requests[0]
    assert body["truncate"] is False
    assert body["shift"] is False


@pytest.mark.parametrize(
    "failure", [http_error(500, "out of memory"), urllib.error.URLError("refused"), TimeoutError()]
)
def test_any_other_failure_is_a_server_error_that_keeps_its_cause(failure: Exception):
    with pytest.raises(ModelServerError, match="qwen.test") as raised:
        ask(client_for(StandInOllama(chat=failure)))

    assert raised.value.__cause__ is failure


def test_preparing_identifies_the_exact_model_and_loads_it():
    details = {"quantization_level": "Q4_K_M", "parameter_size": "9.7B"}
    server = StandInOllama(
        version={"version": "0.33.2"},
        tags={"models": [{"name": "qwen3.5:9b", "digest": "6488c96f", "details": details}]},
        generate={"done": True},
    )

    identity = client_for(server).prepare()

    assert identity["digest"] == "6488c96f"
    assert identity["quantization"] == "Q4_K_M"
    assert identity["server_version"] == "0.33.2"
    assert server.requests[-1] == (
        "generate",
        {"model": "qwen3.5:9b", "options": {"num_ctx": 32768}, "stream": False},
    )


def test_preparing_names_the_models_there_are_when_the_configured_one_is_missing():
    server = StandInOllama(
        version={"version": "0.33.2"}, tags={"models": [{"name": "llama3.1:8b"}]}
    )

    with pytest.raises(ValueError, match="llama3.1:8b"):
        client_for(server).prepare()


def test_the_models_installed_are_listed_without_those_that_cannot_write_an_answer():
    server = StandInOllama(
        tags={
            "models": [
                {"name": "qwen3.5:9b", "capabilities": ["completion", "tools"]},
                {"name": "embeddings:1b", "capabilities": ["embedding"]},
                {"name": "from-an-older-server:8b"},
            ]
        }
    )

    assert client_for(server).installed_models() == ["from-an-older-server:8b", "qwen3.5:9b"]
