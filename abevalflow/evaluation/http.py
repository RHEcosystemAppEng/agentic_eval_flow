"""HTTP transport and credential redaction for evaluation."""

import re
import time
from dataclasses import dataclass, field
from urllib.parse import urlsplit
from uuid import uuid4

import requests


class EvaluationError(Exception):
    """An evaluation infrastructure or configuration failure with a safe message."""


def endpoint(value: str, service: str) -> str:
    try:
        parsed = urlsplit(value)
        valid = (
            not any(char.isspace() for char in value)
            and parsed.scheme in ("http", "https")
            and parsed.hostname
            and parsed.username is None
            and not parsed.query
            and not parsed.fragment
        )
        parsed.port  # Validate the port if one is present.
    except ValueError:
        valid = False
    if not valid:
        raise EvaluationError(f"{service} requires an HTTP(S) URL without embedded credentials, query or fragment")
    return value


@dataclass
class JsonEndpoint:
    url: str
    service: str
    timeout: float
    session: requests.Session = field(repr=False)

    def post(self, body: dict, headers: dict | None = None) -> dict:
        try:
            response = self.session.post(
                self.url, json=body, headers=headers, timeout=self.timeout, allow_redirects=False
            )
            if not 200 <= response.status_code < 300:
                raise EvaluationError(f"{self.service} returned HTTP {response.status_code}")
            payload = response.json()
        except requests.Timeout:
            raise EvaluationError(f"{self.service} request timed out") from None
        except requests.exceptions.JSONDecodeError:
            raise EvaluationError(f"{self.service} returned invalid JSON") from None
        except requests.RequestException:
            raise EvaluationError(f"{self.service} connection failed") from None
        if not isinstance(payload, dict):
            raise EvaluationError(f"{self.service} returned an invalid response")
        return payload


def redact_text(value: str, secrets: tuple[str, ...]) -> str:
    for secret in secrets:
        if secret:
            value = value.replace(secret, "[REDACTED]")
    value = re.sub(r"(?i)(bearer[ \t]+)[A-Za-z0-9._~+/=-]{8,}", r"\1[REDACTED]", value)
    return re.sub(r"\beyJ[\w-]+\.[\w-]+\.[\w-]+\b", "[REDACTED]", value)


def redact(value, secrets: tuple[str, ...]):
    if isinstance(value, str):
        return redact_text(value, secrets)
    if isinstance(value, dict):
        return {redact_text(key, secrets): redact(item, secrets) for key, item in value.items()}
    if isinstance(value, list):
        return [redact(item, secrets) for item in value]
    return value


@dataclass
class Reply:
    text: str
    request_id: str
    message_id: str
    context_id: str | None
    task_id: str | None
    trace_id: str
    started_ns: int
    ended_ns: int
    response_source: str | None = None


def _visible_answer(items: list[dict]) -> str:
    texts = [
        part.get("text", "")
        for item in items
        if item.get("role") != "user"
        for part in item.get("parts") or []
        if (part.get("kind") or part.get("type")) == "text" and not (part.get("metadata") or {}).get("adk_thought")
    ]
    before, marker, after = "\n".join(texts).partition("/*FINAL_ANSWER*/")
    return (after if marker else before).strip()


def _current_history_answer(history: list[dict], message_id: str, task_id: str | None) -> str:
    # Parallel tool traffic can add data-only messages to the history. Require
    # the current user message ID before using any visible agent text.
    candidate = ""
    for message in reversed(history):
        role = message.get("role")
        if role == "user":
            if message.get("messageId") == message_id:
                return candidate
            if any((part.get("kind") or part.get("type")) == "text" for part in message.get("parts") or []):
                break
        elif role == "agent" and not candidate and message.get("taskId") in (None, task_id):
            candidate = _visible_answer([message])
    return ""


def send_message(api: JsonEndpoint, question: str, context_id: str | None) -> Reply:
    request_id, message_id = str(uuid4()), str(uuid4())
    trace_id, span_id = uuid4().hex, uuid4().hex[:16]
    message = {"role": "user", "parts": [{"kind": "text", "text": question}], "messageId": message_id}
    if context_id is not None:
        message["contextId"] = context_id
    started_ns = time.time_ns()
    payload = api.post(
        {
            "jsonrpc": "2.0",
            "id": request_id,
            "method": "message/send",
            "params": {"message": message, "configuration": {"blocking": True}},
        },
        {"traceparent": f"00-{trace_id}-{span_id}-01"},
    )
    ended_ns = time.time_ns()
    if payload.get("id") != request_id or payload.get("jsonrpc") != "2.0":
        raise EvaluationError("A2A returned a mismatched JSON-RPC response")
    if "error" in payload:
        error = payload["error"]
        code = error.get("code") if isinstance(error, dict) else None
        suffix = f" (code {code})" if type(code) is int else ""
        raise EvaluationError(f"A2A returned a JSON-RPC error{suffix}")
    result = payload.get("result")
    if not isinstance(result, dict):
        raise EvaluationError("A2A response is missing a result")
    try:
        status = result.get("status") or {}
        state = status.get("state")
        if state and state != "completed":
            if state not in {
                "submitted",
                "working",
                "input-required",
                "auth-required",
                "canceled",
                "failed",
                "rejected",
            }:
                state = "unrecognized"
            raise EvaluationError(f"A2A task ended in state {state}")
        status_message = status.get("message") or {}
        messages = [result, *(result.get("artifacts") or []), status_message]
        returned_context = result.get("contextId") or status_message.get("contextId")
        task_id = result.get("id") if status else result.get("taskId")
        if returned_context is not None and not isinstance(returned_context, str):
            raise ValueError
        answer = _visible_answer(messages)
        response_source = "a2a_result" if answer else None
        if not answer and state == "completed":
            answer = _current_history_answer(result.get("history") or [], message_id, task_id)
            if answer:
                response_source = "task_history"
    except (AttributeError, TypeError, ValueError):
        raise EvaluationError("A2A returned an invalid message or task") from None
    return Reply(
        answer, request_id, message_id, returned_context, task_id, trace_id, started_ns, ended_ns, response_source
    )
