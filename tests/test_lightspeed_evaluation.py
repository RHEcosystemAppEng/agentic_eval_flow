"""Regression tests for request correlation and conversation scoring."""

import hashlib
import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from mlflow.entities import SpanType
from mlflow.exceptions import MlflowException
from mlflow.protos.databricks_pb2 import RESOURCE_DOES_NOT_EXIST
from mlflow.store.entities.paged_list import PagedList

from abevalflow.evaluation.dataset import Case, ConversationExpectations, load_dataset
from abevalflow.evaluation.http import Reply, send_message
from abevalflow.evaluation.judge import LiteLLMJudge
from abevalflow.evaluation.runner import invoke_case, run_evaluation
from abevalflow.evaluation.scoring import score_dimensions
from abevalflow.evaluation.traces import find_agent_trace, score_tools


def _reply(context_id="shared-context"):
    return Reply("A valid text response", "request", "message", context_id, "task", "unique", 1_000_001, 2_000_002)


def _trace(trace_id, started_ns, context_id="shared-context", tools=()):
    tool_spans = [SimpleNamespace(name=f"execute_tool {tool}", attributes={"gen_ai.tool.name": tool}) for tool in tools]
    return SimpleNamespace(
        info=SimpleNamespace(trace_id=trace_id, experiment_id="1", trace_metadata={"mlflow.trace.session": context_id}),
        data=SimpleNamespace(spans=[SimpleNamespace(parent_id=None, start_time_ns=started_ns, attributes={})]),
        search_spans=Mock(return_value=tool_spans),
    )


def test_run_id_file_survives_failure_after_mlflow_run_creation(tmp_path):
    client = Mock()
    client.get_experiment_by_name.side_effect = [
        SimpleNamespace(name="agent", experiment_id="agent-exp"),
        SimpleNamespace(name="eval", experiment_id="eval-exp"),
    ]
    client.create_run.return_value.info.run_id = "mlflow-run-id"
    client.log_param.side_effect = MlflowException("tracking unavailable")
    judge = Mock(provider="litellm", model="judge", max_tokens=4096)
    run_id_file = tmp_path / "mlflow-run-id"

    with pytest.raises(MlflowException):
        run_evaluation(client, "eval", "agent", None, Mock(), judge, [], "hash", 0, (), run_id_file=run_id_file)

    assert run_id_file.read_text() == "mlflow-run-id"
    client.set_terminated.assert_called_once_with("mlflow-run-id", status="FAILED")


def test_explicit_dataset_selection_preserves_flat_case_fields_and_hashes_the_full_file(tmp_path):
    stock_case = {
        "id": "stock",
        "question": "Which options apply?",
        "question_type": "multiple_select",
        "options": ["A", "B"],
        "expected_response": ["A"],
        "expected_behavior": ["Identify A"],
        "expected_tools": [],
        "scenario_intent": "meta_knowledge",
    }
    content = json.dumps([stock_case, {"id": "conversation", "turns": [{"question": "Next?"}]}]).encode()
    path = tmp_path / "dataset.json"
    path.write_bytes(content)

    cases, digest = load_dataset(path, "stock")

    assert digest == hashlib.sha256(content).hexdigest()
    assert [case.model_dump(exclude_unset=True) for case in cases] == [stock_case]
    assert cases[0].ordered_turns[0].expected_tools == []


def test_same_conversation_uses_only_the_current_request_window():
    client = Mock()
    client.get_trace.side_effect = MlflowException("not found", error_code=RESOURCE_DOES_NOT_EXIST)
    client.search_traces.return_value = PagedList(
        [
            _trace("older", 1_000_000, tools=["stale__tool"]),
            _trace("different-context", 1_000_002, context_id="other-context"),
            _trace("current", 1_000_003, tools=["current__tool"]),
        ],
        token=None,
    )

    match = find_agent_trace(client, "1", _reply(), wait=0)

    assert match.trace_id == "current"
    assert match.match == "a2a_context_and_request_window"
    assert client.search_traces.call_args.kwargs["locations"] == ["1"]
    assert client.get_trace.call_args.args == ("tr-unique",)
    assert score_tools(["current__tool"], match).value == "yes"


def test_ambiguous_context_is_unknown_even_when_no_tools_are_expected():
    client = Mock()
    client.get_trace.return_value = None
    client.search_traces.return_value = PagedList([_trace("one", 1_000_002), _trace("two", 1_000_003)], token=None)

    score = score_tools([], find_agent_trace(client, "1", _reply(), wait=0))

    assert score.value == "unknown"
    assert "Multiple agent traces" in score.rationale


def test_unique_traceparent_takes_precedence_over_context():
    client = Mock()
    client.get_trace.return_value = _trace("tr-unique", 1_000_002, tools=["exact__tool"])

    match = find_agent_trace(client, "1", _reply(None), wait=0)

    assert match.match == "traceparent"
    assert match.tools == {"exact__tool"}
    client.search_traces.assert_not_called()
    client.get_trace.return_value.search_spans.assert_called_once_with(span_type=SpanType.TOOL)


def test_adk_merged_span_is_ignored_when_individual_tool_calls_are_available():
    client = Mock()
    client.get_trace.return_value = _trace("tr-unique", 1_000_002, tools=["(merged tools)", "expected__tool"])

    match = find_agent_trace(client, "1", _reply(None), wait=0)

    assert match.tools == {"expected__tool"}
    assert score_tools(["expected__tool"], match).value == "yes"


def test_adk_merged_span_alone_leaves_tool_correctness_unknown():
    client = Mock()
    client.get_trace.return_value = _trace("tr-unique", 1_000_002, tools=["(merged tools)"])

    match = find_agent_trace(client, "1", _reply(None), wait=0)

    assert match.trace_id == "tr-unique"
    assert score_tools([], match).value == "unknown"
    assert "without individual tool spans" in match.reason


def test_messages_use_new_request_and_message_ids_and_keep_returned_context():
    api = Mock()

    def respond(body, headers):
        assert body["method"] == "message/send"
        assert headers["traceparent"].startswith("00-")
        return {
            "jsonrpc": "2.0",
            "id": body["id"],
            "result": {
                "contextId": "assigned-by-agent",
                "parts": [
                    {"kind": "text", "text": "hidden", "metadata": {"adk_thought": True}},
                    {"kind": "text", "text": "/*FINAL_ANSWER*/A valid answer"},
                ],
            },
        }

    api.post.side_effect = respond
    case = Case.model_validate({"id": "case", "turns": [{"question": "One?"}, {"question": "Two?"}]})

    result = invoke_case(api, case, ())

    assert result.error is None
    assert [item.reply.text for item in result.turns] == ["A valid answer", "A valid answer"]
    first, second = [call.args[0] for call in api.post.call_args_list]
    first_message, second_message = [body["params"]["message"] for body in (first, second)]
    assert "contextId" not in first_message
    assert second_message["contextId"] == "assigned-by-agent"
    assert first_message["messageId"] != second_message["messageId"]
    assert first["id"] != second["id"]


@pytest.mark.parametrize("current_in_history", [True, False])
def test_completed_task_uses_only_visible_history_anchored_to_current_message(current_in_history):
    api = Mock()

    def respond(body, _headers):
        current = body["params"]["message"]
        history = [
            {"role": "user", "messageId": "older", "parts": current["parts"]},
            {"role": "agent", "parts": [{"kind": "text", "text": "An older reply"}]},
        ]
        if current_in_history:
            history += [
                current,
                {"role": "user", "parts": [{"kind": "data", "data": {"tool": "result"}}]},
                {"role": "agent", "taskId": "task", "parts": [{"kind": "text", "text": "Current answer"}]},
                {
                    "role": "agent",
                    "parts": [{"kind": "text", "text": "Thinking", "metadata": {"adk_thought": True}}],
                },
            ]
        return {
            "jsonrpc": "2.0",
            "id": body["id"],
            "result": {
                "id": "task",
                "contextId": "shared-context",
                "status": {"state": "completed"},
                "artifacts": [{"parts": [{"kind": "text", "text": "Thinking", "metadata": {"adk_thought": True}}]}],
                "history": history,
            },
        }

    api.post.side_effect = respond
    reply = send_message(api, "Which current answer?", "shared-context")
    assert reply.text == ("Current answer" if current_in_history else "")
    assert reply.response_source == ("task_history" if current_in_history else None)


def test_dimensions_use_full_transcript_and_compute_the_weighted_total():
    expectation = ConversationExpectations.model_validate(
        {
            "dimensions": [
                {"name": "earlier", "weight": 0.3, "rubric": "Score the first turn"},
                {"name": "later", "weight": 0.7, "rubric": "Score the second turn"},
            ]
        }
    )
    judge = Mock()
    judge.evaluate_json.return_value = {
        "earlier": {"score": 1.0, "rationale": "Good first turn"},
        "later": {"score": 0.5, "rationale": "Partial second turn"},
        "overall_score": 0.1,
    }
    transcript = [
        {"question": "Earlier prompt", "response": "Earlier answer"},
        {"question": "Last prompt", "response": "Last answer"},
    ]

    scores = score_dimensions(judge, expectation, transcript)

    assert scores["overall_score"].value == 0.65
    assert "Earlier answer" in judge.evaluate_json.call_args.args[0]
    assert "Last answer" in judge.evaluate_json.call_args.args[0]

    judge.evaluate_json.return_value.pop("later")
    scores = score_dimensions(judge, expectation, transcript)
    assert scores["overall_score"].status == "infrastructure_error"
    assert scores["overall_score"].value is None


def test_judge_uses_json_mode_and_retries_one_malformed_completion():
    api = Mock()
    api.post.side_effect = [
        {"choices": [{"finish_reason": "stop", "message": {"content": '{"ready":'}}]},
        {"choices": [{"finish_reason": "stop", "message": {"content": '{"ready": true}'}}]},
    ]

    LiteLLMJudge("gemini-2.5-flash", 4096, api).preflight()

    assert api.post.call_count == 2
    for call in api.post.call_args_list:
        assert call.args[0]["response_format"] == {"type": "json_object"}
