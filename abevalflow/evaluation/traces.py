"""Correlate one exported agent trace to an A2A request before scoring tools."""

import time
from dataclasses import dataclass, field

from mlflow import MlflowClient
from mlflow.entities import SpanType
from mlflow.exceptions import MlflowException

from .http import Reply
from .judge import Score

SESSION_KEY = "mlflow.trace.session"
CONVERSATION_KEY = "gen_ai.conversation.id"
ADK_MERGED_TOOL_NAMES = {"(merged tools)", "(merged)"}


@dataclass
class AgentTrace:
    trace_id: str | None = None
    match: str | None = None
    tools: set[str] = field(default_factory=set)
    reason: str | None = None
    lookup_failed: bool = False


def _matched(trace, match: str) -> AgentTrace:
    if not trace.data or not trace.data.spans:
        return AgentTrace(reason="The matching agent trace has no exported spans")
    evidence = AgentTrace(trace.info.trace_id, match)
    saw_merged_span = False
    for span in trace.search_spans(span_type=SpanType.TOOL):
        name = span.attributes.get("gen_ai.tool.name") or span.name.removeprefix("execute_tool").strip()
        if not isinstance(name, str) or not name.strip():
            evidence.reason = "A matching tool span has no usable tool name"
            continue
        name = name.strip()
        if name in ADK_MERGED_TOOL_NAMES:
            saw_merged_span = True
            continue
        evidence.tools.add(name)
    if saw_merged_span and not evidence.tools and not evidence.reason:
        evidence.reason = "The matching trace contains a merged tool span without individual tool spans"
    return evidence


def find_agent_trace(client: MlflowClient, experiment_id: str, reply: Reply, wait: float) -> AgentTrace:
    deadline = time.monotonic() + wait
    reason = "No agent trace matched the request's traceparent or A2A context and request window"
    # Bound the search to the actual request window. Nanosecond comparisons below
    # keep adjacent requests from sharing a trace even if they start in the same ms.
    window = (
        f"trace.timestamp_ms >= {reply.started_ns // 1_000_000} AND trace.timestamp_ms <= {reply.ended_ns // 1_000_000}"
    )
    expected_trace_id = f"tr-{reply.trace_id}"
    while True:
        try:
            try:
                direct = client.get_trace(expected_trace_id, display=False)
            except MlflowException as error:
                if error.error_code != "RESOURCE_DOES_NOT_EXIST":
                    raise
                direct = None
            if direct and direct.info.experiment_id == experiment_id:
                return _matched(direct, "traceparent")
            if reply.context_id:
                candidates = client.search_traces(locations=[experiment_id], filter_string=window, max_results=100)
                if candidates.token:
                    return AgentTrace(reason="Too many traces in the request window to establish a unique match")
                matches = []
                for trace in candidates:
                    if not trace.data or not trace.data.spans:
                        continue
                    roots = [span for span in trace.data.spans if span.parent_id is None]
                    if not any(reply.started_ns <= span.start_time_ns <= reply.ended_ns for span in roots):
                        continue
                    if trace.info.trace_metadata.get(SESSION_KEY) == reply.context_id or any(
                        span.attributes.get(CONVERSATION_KEY) == reply.context_id for span in trace.data.spans
                    ):
                        matches.append(trace)
                if len(matches) > 1:
                    return AgentTrace(reason="Multiple agent traces matched the A2A context and request window")
                if len(matches) == 1:
                    return _matched(matches[0], "a2a_context_and_request_window")
        except (MlflowException, OSError) as error:
            return AgentTrace(reason=f"MLflow agent trace lookup failed ({type(error).__name__})", lookup_failed=True)
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return AgentTrace(reason=reason)
        time.sleep(min(2, remaining))


def score_tools(expected: list[str] | None, trace: AgentTrace) -> Score:
    if expected is None:
        return Score(None, "No tool expectation specified", "not_applicable")
    if trace.reason:
        return Score("unknown", trace.reason, "infrastructure_error" if trace.lookup_failed else "unknown")
    expected_tools = set(expected)
    missing = expected_tools - trace.tools
    unexpected = trace.tools - expected_tools
    if unexpected:
        return Score("no", f"Unexpected tools called: {sorted(unexpected)}. Missing expected tools: {sorted(missing)}")
    if not missing:
        return Score("yes", f"Called all expected tools: {sorted(trace.tools)}")
    if expected_tools & trace.tools:
        return Score("partial", f"Called: {sorted(trace.tools)}. Missing: {sorted(missing)}")
    return Score("no", f"No expected tools called. Missing: {sorted(missing)}")
