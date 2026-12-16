"""Run a selected dataset and publish case evidence to MLflow."""

import json
from collections import Counter
from dataclasses import asdict, dataclass
from pathlib import Path

import mlflow
from mlflow import MlflowClient
from mlflow.exceptions import MlflowException

from .dataset import Case, Turn
from .http import EvaluationError, JsonEndpoint, Reply, redact, send_message
from .judge import AnthropicJudge, Judge, Score
from .scoring import llm_scores, score_dimensions, score_response
from .traces import AgentTrace, find_agent_trace, score_tools


@dataclass
class EvaluatedTurn:
    turn: Turn
    context_sent: str | None
    reply: Reply


@dataclass
class Conversation:
    case: Case
    turns: list[EvaluatedTurn]
    error: str | None = None


def invoke_case(agent: JsonEndpoint, case: Case, secrets: tuple[str, ...]) -> Conversation:
    conversation = Conversation(case, [])
    turns = case.ordered_turns
    context_id = None
    for number, turn in enumerate(turns, 1):
        try:
            reply = send_message(agent, turn.question, context_id)
            conversation.turns.append(EvaluatedTurn(turn, context_id, reply))
            if number < len(turns) and not reply.context_id:
                raise EvaluationError("A2A did not return a contextId for the next turn")
            if context_id is not None and reply.context_id != context_id:
                raise EvaluationError("A2A did not preserve the conversation contextId")
            context_id = reply.context_id
            print(f"  Turn {number}/{len(turns)} received ({len(reply.text)} characters)", flush=True)
        except EvaluationError as error:
            conversation.error = redact(f"Turn {number}: {error}", secrets)
            print(f"  {conversation.error}", flush=True)
            break
    return conversation


def score_case(
    conversation: Conversation,
    judge: Judge,
    client: MlflowClient,
    trace_experiment_id: str,
    trace_wait: float,
    secrets: tuple[str, ...],
) -> dict:
    turns = []
    transcript = []
    traces = []
    for number, item in enumerate(conversation.turns, 1):
        reply = item.reply
        question, response = redact([item.turn.question, reply.text], secrets)
        transcript.append({"turn": number, "question": question, "response": response})
        trace = find_agent_trace(client, trace_experiment_id, reply, trace_wait)
        traces.append(trace)
        scores = score_response(judge, item.turn, question, response)
        scores["tool_call_correctness"] = score_tools(item.turn.expected_tools, trace)
        turns.append(
            {
                **transcript[-1],
                "response_source": reply.response_source,
                "context_id_sent": item.context_sent,
                "context_id_received": reply.context_id,
                "request_id": reply.request_id,
                "message_id": reply.message_id,
                "task_id": reply.task_id,
                "traceparent_id": reply.trace_id,
                "request_started_ns": reply.started_ns,
                "request_ended_ns": reply.ended_ns,
                "agent_trace_id": trace.trace_id,
                "agent_trace_match": trace.match,
                "agent_trace_issue": trace.reason,
                "tools_called": sorted(trace.tools) if trace.trace_id else None,
                "scores": {name: asdict(score) for name, score in scores.items()},
            }
        )
    scores: dict[str, Score] = {}
    expected = conversation.case.conversation_expectations
    if expected and not conversation.error:
        if expected.expected_behavior or expected.expected_response is not None:
            questions = "\n".join(item["question"] for item in transcript)
            scores.update(llm_scores(judge, expected, questions, json.dumps(transcript, ensure_ascii=False)))
        scores.update(score_dimensions(judge, expected, transcript))
        if expected.expected_tools is not None:
            issue = next((trace for trace in traces if trace.reason), None)
            combined = issue or AgentTrace(tools=set().union(*(trace.tools for trace in traces)))
            scores["tool_call_correctness"] = score_tools(expected.expected_tools, combined)
    return redact(
        {
            "case_id": conversation.case.id,
            "case": conversation.case.model_dump(exclude_unset=True),
            "infrastructure_error": conversation.error,
            "turns": turns,
            "conversation_scores": {name: asdict(score) for name, score in scores.items()},
        },
        secrets,
    )


def _score_groups(record: dict):
    for turn in record["turns"]:
        yield f"turn.{turn['turn']}", turn["scores"]
    yield "conversation", record["conversation_scores"]


def publish_case(client: MlflowClient, run_id: str, experiment_id: str, record: dict) -> str:
    case_id = record["case_id"]
    client.log_dict(run_id, record, f"cases/{case_id}.json")
    root = client.start_trace(
        f"evaluate {case_id}",
        inputs={"case_id": case_id, "questions": [turn["question"] for turn in record["turns"]]},
        experiment_id=experiment_id,
        run_id=run_id,
    )
    client.end_trace(
        root.trace_id,
        outputs={
            "turns": [
                {key: turn[key] for key in ("turn", "response", "context_id_received", "agent_trace_id")}
                for turn in record["turns"]
            ],
            "infrastructure_error": record["infrastructure_error"],
        },
        status="ERROR" if record["infrastructure_error"] else "OK",
    )
    for group, scores in _score_groups(record):
        for name, score in scores.items():
            value = score["value"]
            if value is not None:
                feedback_name = name if group == "turn.1" and len(record["turns"]) == 1 else f"{group}.{name}"
                mlflow.log_feedback(
                    trace_id=root.trace_id, name=feedback_name, value=value, rationale=score["rationale"]
                )
            if score["status"] == "scored" and value in ("yes", "no", "partial"):
                value = {"yes": 1.0, "no": 0.0, "partial": 0.5}[value]
            if score["status"] == "scored" and isinstance(value, int | float):
                metric = f"case.{case_id}.{group}.{name}"
                client.log_metric(run_id, metric, value)
    return root.trace_id


def _evaluation_experiment(client: MlflowClient, name: str) -> str:
    experiment = client.get_experiment_by_name(name)
    if experiment:
        return experiment.experiment_id
    try:
        return client.create_experiment(name)
    except MlflowException as error:
        if error.error_code == "RESOURCE_ALREADY_EXISTS":
            experiment = client.get_experiment_by_name(name)
            if experiment:
                return experiment.experiment_id
        raise


def run_evaluation(
    client: MlflowClient,
    experiment_name: str,
    agent_experiment_name: str,
    agent_experiment_id: str | None,
    agent: JsonEndpoint,
    judge: Judge,
    cases: list[Case],
    dataset_hash: str,
    trace_wait: float,
    secrets: tuple[str, ...],
    *,
    run_id_file: Path | None = None,
) -> int:
    trace_experiment = (
        client.get_experiment(agent_experiment_id)
        if agent_experiment_id is not None
        else client.get_experiment_by_name(agent_experiment_name)
    )
    if not trace_experiment:
        raise EvaluationError("The configured MLflow agent trace experiment does not exist")
    if experiment_name == trace_experiment.name:
        raise EvaluationError("The evaluation and agent trace experiments must be different")
    experiment_id = _evaluation_experiment(client, experiment_name)
    judge.preflight()
    print(f"Judge preflight passed ({judge.provider})", flush=True)
    run_id = client.create_run(experiment_id, run_name="Lightspeed A2A evaluation").info.run_id
    print(f"MLflow run ID {run_id}", flush=True)
    status = "FAILED"
    try:
        if run_id_file is not None:
            run_id_file.write_text(run_id, encoding="utf-8")
        summary = {
            "run_id": run_id,
            "dataset_sha256": dataset_hash,
            "case_ids": [case.id for case in cases],
            "agent_experiment_id": trace_experiment.experiment_id,
            "judge_model": judge.model,
            "judge_provider": judge.provider,
            "judge_max_tokens": judge.max_tokens,
            "cases": {},
        }
        if isinstance(judge, AnthropicJudge):
            summary["judge_stream"] = judge.stream
            if judge.reasoning_effort is not None:
                summary["judge_reasoning_effort"] = judge.reasoning_effort
        summary = redact(summary, secrets)
        for name, value in summary.items():
            if name.startswith("judge_") or name in ("dataset_sha256", "agent_experiment_id"):
                client.log_param(run_id, name, value)
        case_ids = json.dumps(summary["case_ids"], separators=(",", ":"))
        if len(case_ids) <= 6000:
            client.set_tag(run_id, "selected_case_ids", case_ids)
        client.log_dict(run_id, {k: v for k, v in summary.items() if k != "cases"}, "dataset.json")

        # Collect the A2A responses together so judge latency does not consume the token lifetime.
        conversations = []
        for number, case in enumerate(cases, 1):
            print(f"[{number}/{len(cases)}] Sending {summary['case_ids'][number - 1]}", flush=True)
            conversations.append(invoke_case(agent, case, secrets))

        totals: Counter[str] = Counter()
        for conversation in conversations:
            record = score_case(conversation, judge, client, trace_experiment.experiment_id, trace_wait, secrets)
            evaluation_trace_id = publish_case(client, run_id, experiment_id, record)
            coverage: Counter[str] = Counter()
            issues = []
            if record["infrastructure_error"]:
                issues.append(record["infrastructure_error"])
            for group, scores in _score_groups(record):
                for name, score in scores.items():
                    coverage[score["status"]] += 1
                    if score["status"] in ("unknown", "infrastructure_error"):
                        issues.append(f"{group}.{name}: {score['rationale']}")
            case_id = record["case_id"]
            summary["cases"][case_id] = {
                "evaluation_trace_id": evaluation_trace_id,
                "agent_trace_ids": [item["agent_trace_id"] for item in record["turns"]],
                "coverage": dict(coverage),
                "issues": issues,
            }
            totals.update(coverage)
            totals["request_errors"] += bool(record["infrastructure_error"])
            print(f"  {case_id} {dict(coverage)}", flush=True)
            for issue in issues:
                print(f"    {issue}", flush=True)

        summary["coverage"] = dict(totals)
        client.log_dict(run_id, summary, "summary.json")
        for name, count in totals.items():
            client.log_metric(run_id, f"coverage.{name}", count)
        status = "FAILED" if totals["infrastructure_error"] or totals["request_errors"] else "FINISHED"
        print(f"MLflow run {run_id} {status} | {len(cases)} cases | {dict(totals)}", flush=True)
    finally:
        client.set_terminated(run_id, status=status)
    return 0 if status == "FINISHED" else 1
