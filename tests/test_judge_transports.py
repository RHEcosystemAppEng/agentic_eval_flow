"""Verify the Anthropic SDK wire format and the CLI's judge provider selection."""

import json

import httpx
import pytest

from abevalflow.cli.main import _judge_credentials, _judge_model, parser
from abevalflow.evaluation.http import EvaluationError
from abevalflow.evaluation.judge import VERDICT_TOOL, AnthropicJudge, anthropic_client


def test_model_prefix_selects_anthropic_endpoint_and_credentials(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_BASE_URL", "https://rits.example.test")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "rits-key")
    monkeypatch.setenv("OPENAI_BASE_URL", "https://proxy.example.test/v1")
    monkeypatch.setenv("OPENAI_API_KEY", "litellm-key")
    common = ["evaluate", "--dataset", "cases.json"]
    cli = parser()
    args = cli.parse_args([*common, "--judge-model", "anthropic:/rits/zai-org/glm-5-3"])
    assert _judge_model(args) == ("anthropic", "rits/zai-org/glm-5-3")
    assert _judge_credentials("anthropic", args.judge_url) == ("https://rits.example.test", "rits-key", "")

    args = cli.parse_args([*common, "--judge-model", "openai:/gemini-2.5-flash"])
    assert _judge_model(args) == ("litellm", "gemini-2.5-flash")
    assert _judge_credentials("litellm", args.judge_url) == ("https://proxy.example.test/v1", "litellm-key", "")

    args = cli.parse_args([*common, "--judge-model", "anthropic:/rits/glm", "--judge-provider", "litellm"])
    with pytest.raises(EvaluationError, match="conflicts"):
        _judge_model(args)


def _message(model: str, content: list, stop_reason: str | None) -> dict:
    return {
        "id": "msg_test",
        "type": "message",
        "role": "assistant",
        "model": model,
        "content": content,
        "stop_reason": stop_reason,
        "stop_sequence": None,
        "usage": {"input_tokens": 10, "output_tokens": 1},
    }


@pytest.mark.parametrize("model", ["rits/zai-org/glm-5-3", "rits/deepseek-ai/DeepSeek-V4.1-Flash-1017"])
def test_streamed_rits_judge_sends_effort_and_reads_structured_verdict(model, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_AUTH_TOKEN", "unused-token")

    def respond(request):
        assert request.url.path == "/v1/messages"
        assert request.headers["x-api-key"] == "rits-key"
        assert "authorization" not in request.headers
        body = json.loads(request.content)
        assert body["model"] == model
        assert body["stream"] is True
        assert body["reasoning_effort"] == "high"
        assert body["max_tokens"] == 16384
        assert body["tools"][0]["input_schema"]["required"] == ["result", "rationale"]
        events = [
            {"type": "message_start", "message": _message(model, [], None)},
            {
                "type": "content_block_start",
                "index": 0,
                "content_block": {"type": "thinking", "thinking": "Private reasoning", "signature": ""},
            },
            {"type": "content_block_stop", "index": 0},
            {
                "type": "content_block_start",
                "index": 1,
                "content_block": {"type": "tool_use", "id": "tool_test", "name": VERDICT_TOOL, "input": {}},
            },
            {
                "type": "content_block_delta",
                "index": 1,
                "delta": {"type": "input_json_delta", "partial_json": '{"result":"yes",'},
            },
            {
                "type": "content_block_delta",
                "index": 1,
                "delta": {"type": "input_json_delta", "partial_json": '"rationale":"supported"}'},
            },
            {"type": "content_block_stop", "index": 1},
            {
                "type": "message_delta",
                "delta": {"stop_reason": "tool_use", "stop_sequence": None},
                "usage": {"output_tokens": 7},
            },
            {"type": "message_stop"},
        ]
        stream = "".join(f"event: {event['type']}\ndata: {json.dumps(event)}\n\n" for event in events)
        return httpx.Response(200, headers={"Content-Type": "text/event-stream"}, text=stream)

    monkeypatch.setattr(
        "abevalflow.evaluation.judge.DefaultHttpxClient",
        lambda **kwargs: httpx.Client(transport=httpx.MockTransport(respond), **kwargs),
    )
    with anthropic_client("https://rits.example.test/v1", "rits-key", "", 12) as client:
        score = AnthropicJudge(model, 16384, client, reasoning_effort="high").rate("Rate this example.")

    assert (score.status, score.value, score.rationale) == ("scored", "yes", "supported")


def test_non_streaming_rits_judge_uses_auto_when_forced_tool_choice_is_unsupported(monkeypatch):
    model = "rits/zai-org/glm-5-3"
    tool_choices = []

    def respond(request):
        assert request.headers["authorization"] == "Bearer rits-token"
        assert "x-api-key" not in request.headers
        body = json.loads(request.content)
        assert not body.get("stream")
        assert body["reasoning_effort"] == "low"
        tool_choices.append(body["tool_choice"]["type"])
        if body["tool_choice"]["type"] == "tool":
            return httpx.Response(400, json={"error": {"message": "tool_choice only supports auto"}})
        return httpx.Response(
            200,
            json=_message(model, [{"type": "text", "text": '{"ready": true}'}], "end_turn"),
        )

    monkeypatch.setattr(
        "abevalflow.evaluation.judge.DefaultHttpxClient",
        lambda **kwargs: httpx.Client(transport=httpx.MockTransport(respond), **kwargs),
    )
    with anthropic_client("https://rits.example.test", "", "rits-token", 12) as client:
        AnthropicJudge(model, 4096, client, reasoning_effort="low", stream=False).preflight()

    assert tool_choices == ["tool", "auto"]


def test_midstream_timeout_is_reported_as_a_judge_infrastructure_error(monkeypatch):
    class InterruptedStream(httpx.SyncByteStream):
        def __iter__(self):
            yield b'event: ping\ndata: {"type":"ping"}\n\n'
            raise httpx.ReadTimeout("Private upstream transport details")

    def respond(_request):
        return httpx.Response(200, headers={"Content-Type": "text/event-stream"}, stream=InterruptedStream())

    monkeypatch.setattr(
        "abevalflow.evaluation.judge.DefaultHttpxClient",
        lambda **kwargs: httpx.Client(transport=httpx.MockTransport(respond), **kwargs),
    )
    with anthropic_client("https://rits.example.test", "rits-key", "", 12) as client:
        score = AnthropicJudge("rits/deepseek-ai/DeepSeek-V4.1-Flash-1017", 16384, client).rate("Rate this response.")

    assert score.status == "infrastructure_error"
    assert score.value is None
    assert score.rationale == "Anthropic judge request timed out"
