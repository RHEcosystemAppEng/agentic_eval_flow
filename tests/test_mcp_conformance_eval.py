"""Tests for MCP conformance evaluation (deterministic contract/conformance).

Unit tests use synthetic JSON-RPC responses and a fake client, so they need no
running server and are CI-safe. The integration test runs the real probe against
a live MCP server and is skipped unless MCP_TEST_SERVER_URL is set (e.g. a local
generic-mock-mcp-server).
"""

from __future__ import annotations

import json
import os
from unittest.mock import Mock

import pytest

from abevalflow.gates.base import GateMode
from abevalflow.mcp.checks import conformance_eval_checks as conformance_probe
from abevalflow.mcp.gates import CONFORMANCE_EVAL_CHECKS, ConformanceEvalGate, run_conformance_eval
from abevalflow.mcp.helpers import write_check_result
from abevalflow.mcp.mcp_client import MCPClient, MCPConnectionError, RpcResponse, _parse_sse_messages, _select_response
from abevalflow.mcp.types import STATUS_FAIL, STATUS_NOT_EVALUATED, STATUS_PASS, CheckOutcome
from abevalflow.schemas import GatePolicy
from scripts.mcp.probes import conformance_eval_compass_probe as compass_fetch
from scripts.mcp.runners import conformance_eval_gate as run_conformance_eval_gates

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _rpc(message, *, status=200, content_type="application/json", headers=None):
    return RpcResponse(
        status_code=status,
        headers=headers or {},
        content_type=content_type,
        message=message,
        raw_text=json.dumps(message) if message is not None else "",
    )


class FakeClient:
    """Routes .post()/.list_tools() to canned RpcResponses by JSON-RPC method."""

    def __init__(self, by_method):
        self._by_method = by_method

    def post(self, body, **_kw):
        method = body.get("method") if isinstance(body, dict) else None
        resp = self._by_method.get(method)
        if resp is None:
            return _rpc({"jsonrpc": "2.0", "id": body.get("id"), "error": {"code": -32601, "message": "not found"}})
        return resp

    def list_tools(self, request_id=2, cursor=None):
        return self._by_method["tools/list"]


# ---------------------------------------------------------------------------
# mcp_client
# ---------------------------------------------------------------------------


def test_parse_sse_extracts_json_rpc():
    body = 'event: message\ndata: {"jsonrpc": "2.0", "id": 1, "result": {}}\n\n'
    messages = _parse_sse_messages(body)
    assert messages == [{"jsonrpc": "2.0", "id": 1, "result": {}}]
    assert _select_response(messages, 1) == {"jsonrpc": "2.0", "id": 1, "result": {}}


def test_parse_sse_returns_empty_without_data():
    assert _parse_sse_messages("event: ping\n\n") == []
    assert _select_response([], 1) is None


def test_select_response_skips_interleaved_notification():
    # A notification (no id) is streamed before the id-matched response; the
    # matching frame must be chosen, not the first.
    body = (
        'data: {"jsonrpc": "2.0", "method": "notifications/progress"}\n\n'
        'data: {"jsonrpc": "2.0", "id": 7, "result": {"ok": true}}\n\n'
    )
    messages = _parse_sse_messages(body)
    assert _select_response(messages, 7) == {"jsonrpc": "2.0", "id": 7, "result": {"ok": True}}


def test_select_response_falls_back_to_first_when_no_match():
    messages = [{"jsonrpc": "2.0", "method": "notifications/progress"}]
    assert _select_response(messages, 99) == messages[0]
    assert _select_response(messages, None) == messages[0]


def test_select_response_matches_string_id_against_int_request():
    # A server that echoes the id as "2" still matches an int request id 2,
    # rather than falling through to an interleaved notification frame.
    messages = [
        {"jsonrpc": "2.0", "method": "notifications/progress"},
        {"jsonrpc": "2.0", "id": "2", "result": {"tools": []}},
    ]
    assert _select_response(messages, 2) == {"jsonrpc": "2.0", "id": "2", "result": {"tools": []}}


def test_post_raw_string_does_not_read_id_as_mapping():
    client = MCPClient.__new__(MCPClient)
    client.endpoint_url = "http://mcp.test/mcp"
    client.protocol_version = "2025-06-18"
    client.negotiated_version = None
    client.session_id = None
    client._client = Mock()
    response = Mock()
    response.status_code = 200
    response.headers = {"content-type": "application/json"}
    response.text = '{"jsonrpc":"2.0","id":7,"result":{}}'
    client._client.post.return_value = response

    raw_body = '{"jsonrpc":"2.0","id":7,"method":"tools/list"}'
    result = client.post(raw_body, raw=True)

    assert result.message == {"jsonrpc": "2.0", "id": 7, "result": {}}
    assert client._client.post.call_args.kwargs["content"] == raw_body


def test_list_all_tools_follows_pagination():
    from abevalflow.mcp.mcp_client import MCPClient

    pages = {
        None: {"tools": [{"name": "a"}], "nextCursor": "c1"},
        "c1": {"tools": [{"name": "b"}], "nextCursor": "c2"},
        "c2": {"tools": [{"name": "c"}]},  # no nextCursor -> last page
    }
    client = MCPClient.__new__(MCPClient)  # skip __init__ (no real socket)

    def fake_list_tools(*, request_id=2, cursor=None):
        return _rpc({"jsonrpc": "2.0", "id": request_id, "result": pages[cursor]})

    client.list_tools = fake_list_tools
    names = [t["name"] for t in client.list_all_tools()]
    assert names == ["a", "b", "c"]


def test_list_all_tools_breaks_on_repeating_cursor():
    from abevalflow.mcp.mcp_client import MCPClient

    client = MCPClient.__new__(MCPClient)

    def fake_list_tools(*, request_id=2, cursor=None):
        # Always returns the same cursor -> would loop forever without dedup.
        return _rpc({"jsonrpc": "2.0", "id": request_id, "result": {"tools": [{"name": "x"}], "nextCursor": "same"}})

    client.list_tools = fake_list_tools
    tools = client.list_all_tools(max_pages=100)
    # Two pages consumed (initial None cursor, then "same"), then dedup breaks it.
    assert len(tools) == 2


# ---------------------------------------------------------------------------
# Probe checks (synthetic responses)
# ---------------------------------------------------------------------------


def _init_ok():
    return _rpc(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "result": {"protocolVersion": "2025-06-18", "capabilities": {}, "serverInfo": {"name": "x"}},
        }
    )


def test_http_support_pass_and_fail():
    assert conformance_probe.check_http_support(None, _init_ok()).status == STATUS_PASS
    bad = _rpc(None, status=500, content_type="text/plain")
    out = conformance_probe.check_http_support(None, bad)
    assert out.status == STATUS_FAIL
    assert len(out.findings) == 2  # bad status + unparseable body


def test_protocol_compliance_pass():
    client = FakeClient(
        {
            "no/such/method": _rpc({"jsonrpc": "2.0", "id": 90, "error": {"code": -32601, "message": "nope"}}),
            "tools/list": _rpc({"jsonrpc": "2.0", "id": 91, "error": {"code": -32600, "message": "bad"}}),
        }
    )
    out = conformance_probe.check_protocol_compliance(client, _init_ok())
    assert out.status == STATUS_PASS, out.findings


def test_protocol_compliance_flags_missing_result_and_bad_id():
    init = _rpc({"jsonrpc": "2.0", "id": 999, "result": {"capabilities": {}}})  # wrong id, missing fields
    client = FakeClient(
        {
            "no/such/method": _rpc({"jsonrpc": "2.0", "id": 90, "error": {"code": -32601}}),
            "tools/list": _rpc({"jsonrpc": "2.0", "id": 91, "error": {"code": -32600}}),
        }
    )
    out = conformance_probe.check_protocol_compliance(client, init)
    assert out.status == STATUS_FAIL
    rule_ids = {f["rule_id"] for f in out.findings}
    assert "id-echo" in rule_ids
    assert "init-result" in rule_ids


def test_protocol_compliance_disconnect_keeps_collected_findings():
    # A mid-probe disconnect must not erase conformance violations already found: a
    # bad init (findings collected) plus a client that drops the next request must
    # FAIL with those findings, not downgrade to not_evaluated.
    from abevalflow.mcp.mcp_client import MCPConnectionError

    class DroppingClient:
        def post(self, *_a, **_kw):
            raise MCPConnectionError("connection reset")

    bad_init = _rpc({"jsonrpc": "2.0", "id": 999, "result": {}})  # wrong id + missing fields
    out = conformance_probe.check_protocol_compliance(DroppingClient(), bad_init)
    assert out.status == STATUS_FAIL
    assert out.findings  # init findings preserved through the disconnect


def test_schema_conformance_pass_and_fail():
    good = _rpc({"result": {"tools": [{"name": "a", "inputSchema": {"type": "object", "properties": {}}}]}})
    assert conformance_probe.check_schema_conformance(None, good).status == STATUS_PASS

    bad = _rpc({"result": {"tools": [{"name": "b"}]}})  # no inputSchema
    out = conformance_probe.check_schema_conformance(None, bad)
    assert out.status == STATUS_FAIL

    empty = _rpc({"result": {"tools": []}})
    assert conformance_probe.check_schema_conformance(None, empty).status == STATUS_NOT_EVALUATED


def test_schema_conformance_fails_on_broken_tools_list():
    # A tools/list that errors or is malformed is a real conformance failure, not an
    # absence of tools: it must FAIL (not not_evaluated) so a broken endpoint cannot
    # slip through schema validation.
    errored = _rpc({"jsonrpc": "2.0", "id": 2, "error": {"code": -32603, "message": "boom"}})
    out = conformance_probe.check_schema_conformance(None, errored)
    assert out.status == STATUS_FAIL
    assert out.findings[0]["rule_id"] == "tools-list-malformed"

    malformed = _rpc({"jsonrpc": "2.0", "id": 2, "result": {"tools": "not-a-list"}})
    assert conformance_probe.check_schema_conformance(None, malformed).status == STATUS_FAIL


# ---------------------------------------------------------------------------
# openapi-conformance
# ---------------------------------------------------------------------------


class _OpenApiClient:
    """Fake MCP client exposing endpoint_url + get() for OpenAPI probing.

    ``routes`` maps a URL to (status, content_type, text); missing URLs raise
    MCPConnectionError (simulating an unreachable/404-at-connect path).
    """

    def __init__(self, endpoint_url, routes):
        self.endpoint_url = endpoint_url
        self._routes = routes

    def get(self, url, *, extra_headers=None):
        from abevalflow.mcp.mcp_client import MCPConnectionError

        if url not in self._routes:
            raise MCPConnectionError(f"no route for {url}")
        return self._routes[url]


_VALID_OPENAPI = json.dumps({"openapi": "3.0.3", "info": {"title": "t", "version": "1"}, "paths": {}})


def test_openapi_pass_from_well_known_path():
    client = _OpenApiClient(
        "http://srv:8080/mcp",
        {"http://srv:8080/openapi.json": (200, "application/json", _VALID_OPENAPI)},
    )
    out = conformance_probe.check_openapi_conformance(client, None)
    assert out.status == STATUS_PASS


def test_openapi_pass_from_explicit_url():
    client = _OpenApiClient(
        "http://srv:8080/mcp", {"http://host/custom.json": (200, "application/json", _VALID_OPENAPI)}
    )
    out = conformance_probe.check_openapi_conformance(client, None, openapi_url="http://host/custom.json")
    assert out.status == STATUS_PASS


def test_openapi_pass_from_mcp_native_contract():
    # No REST contract, but tools/list returns tools with inputSchema -> MCP-native
    # equivalent satisfies "OpenAPI (or equivalent)" per the ADR.
    client = _OpenApiClient("http://srv:8080/mcp", {})  # all well-known paths unreachable
    tools = _rpc({"result": {"tools": [{"name": "a", "inputSchema": {"type": "object"}}]}})
    out = conformance_probe.check_openapi_conformance(client, tools)
    assert out.status == STATUS_PASS
    assert "MCP-native equivalent" in out.reason


def test_openapi_fail_when_neither_rest_nor_mcp():
    # No REST contract AND no usable MCP tools/list -> no contract at all.
    client = _OpenApiClient("http://srv:8080/mcp", {})
    empty_tools = _rpc({"result": {"tools": []}})
    out = conformance_probe.check_openapi_conformance(client, empty_tools)
    assert out.status == STATUS_FAIL
    assert out.findings[0]["rule_id"] == "openapi-missing"


def test_openapi_fail_when_absent_and_no_tools_resp():
    # No REST contract AND tools_resp is None -> FAIL.
    client = _OpenApiClient("http://srv:8080/mcp", {})
    out = conformance_probe.check_openapi_conformance(client, None)
    assert out.status == STATUS_FAIL
    assert out.findings[0]["rule_id"] == "openapi-missing"


def test_openapi_skips_unparseable_well_known_path():
    # An unparseable doc at a well-known path is skipped (could be a reverse-proxy page);
    # with no other candidates and no tools_resp, falls through to openapi-missing.
    client = _OpenApiClient(
        "http://srv:8080/mcp", {"http://srv:8080/openapi.json": (200, "application/json", "{ not json")}
    )
    out = conformance_probe.check_openapi_conformance(client, None)
    assert out.status == STATUS_FAIL
    assert out.findings[0]["rule_id"] == "openapi-missing"


def test_openapi_explicit_url_fails_when_unparseable():
    # An explicit --openapi-url that is unparseable is a real FAIL (the operator pointed at it).
    client = _OpenApiClient("http://srv:8080/mcp", {"http://host/api.json": (200, "application/json", "{ not json")})
    out = conformance_probe.check_openapi_conformance(client, None, openapi_url="http://host/api.json")
    assert out.status == STATUS_FAIL
    assert out.findings[0]["rule_id"] == "openapi-unparseable"


def test_openapi_skips_non_openapi3_well_known_path():
    # A Swagger 2.0 doc at a well-known path is skipped; falls through to missing.
    doc = json.dumps({"swagger": "2.0", "info": {}, "paths": {}})
    client = _OpenApiClient("http://srv:8080/mcp", {"http://srv:8080/openapi.json": (200, "application/json", doc)})
    out = conformance_probe.check_openapi_conformance(client, None)
    assert out.status == STATUS_FAIL
    assert out.findings[0]["rule_id"] == "openapi-missing"


def test_openapi_explicit_url_fails_when_not_openapi3():
    doc = json.dumps({"swagger": "2.0", "info": {}, "paths": {}})
    client = _OpenApiClient("http://srv:8080/mcp", {"http://host/api.json": (200, "application/json", doc)})
    out = conformance_probe.check_openapi_conformance(client, None, openapi_url="http://host/api.json")
    assert out.status == STATUS_FAIL
    assert out.findings[0]["rule_id"] == "openapi-invalid"


def test_schema_conformance_output_schema_when_present():
    # Valid input + valid output -> pass.
    both = _rpc(
        {"result": {"tools": [{"name": "a", "inputSchema": {"type": "object"}, "outputSchema": {"type": "object"}}]}}
    )
    assert conformance_probe.check_schema_conformance(None, both).status == STATUS_PASS

    # Present-but-malformed output schema -> fail (optional, but must be well-formed when declared).
    bad_out = _rpc({"result": {"tools": [{"name": "b", "inputSchema": {"type": "object"}, "outputSchema": "nope"}]}})
    out = conformance_probe.check_schema_conformance(None, bad_out)
    assert out.status == STATUS_FAIL
    assert out.findings[0]["rule_id"] == "output-schema-shape"

    # No output schema at all -> not a violation (optional in the MCP spec).
    no_out = _rpc({"result": {"tools": [{"name": "c", "inputSchema": {"type": "object"}}]}})
    assert conformance_probe.check_schema_conformance(None, no_out).status == STATUS_PASS


def test_schema_is_object_rejects_conflicting_type_and_bad_properties():
    # Declared type conflicts with object -> not an object schema.
    assert conformance_probe._schema_is_object({"type": "array", "properties": {}}) is False
    # type object but properties is not a mapping -> malformed.
    assert conformance_probe._schema_is_object({"type": "object", "properties": []}) is False
    # No type but an object keyword present -> accepted.
    assert conformance_probe._schema_is_object({"properties": {}}) is True
    # No type and no object keyword -> not an object schema.
    assert conformance_probe._schema_is_object({"description": "x"}) is False
    # Not a dict at all.
    assert conformance_probe._schema_is_object("nope") is False
    # JSON Schema allows a type array; one that permits "object" is accepted.
    assert conformance_probe._schema_is_object({"type": ["object", "null"], "properties": {}}) is True
    # A type array that does NOT include "object" is rejected.
    assert conformance_probe._schema_is_object({"type": ["array", "null"]}) is False


def test_protocol_compliance_flags_non_object_error():
    # A bare-string "error" is a JSON-RPC violation and must not crash the probe.
    client = FakeClient(
        {
            "no/such/method": _rpc({"jsonrpc": "2.0", "id": 90, "error": "boom"}),
            "tools/list": _rpc({"jsonrpc": "2.0", "id": 91, "error": {"code": -32600}}),
        }
    )
    out = conformance_probe.check_protocol_compliance(client, _init_ok())
    assert out.status == STATUS_FAIL
    assert "error-not-object" in {f["rule_id"] for f in out.findings}


def test_tool_annotations_absent_is_not_evaluated():
    # Annotations are optional in the MCP spec: none declared -> not_evaluated.
    resp = _rpc({"result": {"tools": [{"name": "a"}, {"name": "b"}]}})
    assert conformance_probe.check_tool_annotations(None, resp).status == STATUS_NOT_EVALUATED


def test_tool_annotations_wellformed_passes():
    resp = _rpc({"result": {"tools": [{"name": "a", "annotations": {"readOnlyHint": True}}, {"name": "b"}]}})
    assert conformance_probe.check_tool_annotations(None, resp).status == STATUS_PASS


def test_tool_annotations_malformed_fails():
    resp = _rpc({"result": {"tools": [{"name": "a", "annotations": {"readOnlyHint": "yes"}}]}})
    out = conformance_probe.check_tool_annotations(None, resp)
    assert out.status == STATUS_FAIL
    assert out.findings[0]["rule_id"] == "annotation-malformed"


def test_rate_limiting_pass_on_429():
    class Burst:
        def list_tools(self, request_id=0):
            return _rpc({}, status=429 if request_id == 1005 else 200)

    assert conformance_probe.check_rate_limiting(Burst(), burst=10).status == STATUS_PASS


def test_rate_limiting_not_evaluated_without_throttle():
    class Burst:
        def list_tools(self, request_id=0):
            return _rpc({}, status=200)

    assert conformance_probe.check_rate_limiting(Burst(), burst=5).status == STATUS_NOT_EVALUATED


def test_unreachable_probe_reports_not_evaluated_for_registered_checks(monkeypatch):
    monkeypatch.setattr(
        MCPClient,
        "initialize",
        Mock(side_effect=MCPConnectionError("Server unreachable")),
    )

    outcomes = conformance_probe.probe_all("http://mcp.example.invalid/mcp")
    assert [outcome.check for outcome in outcomes] == list(CONFORMANCE_EVAL_CHECKS)
    assert all(outcome.status == STATUS_NOT_EVALUATED for outcome in outcomes)


# ---------------------------------------------------------------------------
# Compass consume
# ---------------------------------------------------------------------------


def test_map_facts_pass():
    facts = {
        "mcp:default/tools": {"allToolNamesValid": True},
        "mcp:default/security": {
            "oauth": {"enforced": True},
            "entityAuth": {"authServerMatch": True},
            "scopeMatch": {"allScopesMatch": True},
        },
    }
    by_check = {o.check: o for o in compass_fetch.map_facts(facts)}
    assert set(by_check) == {"tool-name-rules", "oauth-catalog-match"}
    assert by_check["tool-name-rules"].status == STATUS_PASS
    assert by_check["oauth-catalog-match"].status == STATUS_PASS
    assert all(o.source == "compass" for o in by_check.values())


def test_map_facts_fail_and_missing():
    facts = {"mcp:default/tools": {"allToolNamesValid": False}}
    by_check = {o.check: o for o in compass_fetch.map_facts(facts)}
    assert by_check["tool-name-rules"].status == STATUS_FAIL
    assert by_check["oauth-catalog-match"].status == STATUS_NOT_EVALUATED  # no OAuth facts


def test_map_facts_oauth_partial_is_not_evaluated():
    # Only one OAuth subfield present -> cannot assert the conjunction -> not_evaluated,
    # never a fail (a partially-reported entity must not be blocked).
    facts = {"mcp:default/security": {"oauth": {"enforced": True}}}
    out = {o.check: o for o in compass_fetch.map_facts(facts)}["oauth-catalog-match"]
    assert out.status == STATUS_NOT_EVALUATED
    assert out.findings == []


def test_map_facts_oauth_explicit_false_fails_only_for_false():
    # An explicit False is a real violation; an absent sibling is not.
    facts = {
        "mcp:default/security": {
            "oauth": {"enforced": True},
            "entityAuth": {"authServerMatch": False},
            # scopeMatch absent
        }
    }
    out = {o.check: o for o in compass_fetch.map_facts(facts)}["oauth-catalog-match"]
    assert out.status == STATUS_FAIL
    assert {f["rule_id"] for f in out.findings} == {"oauth-server-match"}


# ---------------------------------------------------------------------------
# Compass consume — live mode (map_results)
# ---------------------------------------------------------------------------


def test_map_results_pass_and_fail():
    from abevalflow.mcp.checks.conformance_eval_compass_checks import map_results

    results = [
        {"checkId": "mcp-tool-schema-check", "state": "passed", "details": {"notes": {"data": "All names valid"}}},
        {"checkId": "mcp-oauth-scope-match", "state": "failed", "details": {"notes": {"data": "Scope mismatch"}}},
    ]
    by_check = {o.check: o for o in map_results(results)}
    assert by_check["tool-name-rules"].status == STATUS_PASS
    assert by_check["oauth-catalog-match"].status == STATUS_FAIL
    assert by_check["oauth-catalog-match"].findings[0]["rule_id"] == "oauth-catalog-match"


def test_map_results_missing_check_is_not_evaluated():
    from abevalflow.mcp.checks.conformance_eval_compass_checks import map_results

    # Empty results — entity not registered yet
    by_check = {o.check: o for o in map_results([])}
    assert by_check["tool-name-rules"].status == STATUS_NOT_EVALUATED
    assert by_check["oauth-catalog-match"].status == STATUS_NOT_EVALUATED


def test_map_results_error_state_is_not_evaluated():
    from abevalflow.mcp.checks.conformance_eval_compass_checks import map_results

    results = [
        {"checkId": "mcp-tool-schema-check", "state": "ERROR", "details": {}},
    ]
    by_check = {o.check: o for o in map_results(results)}
    assert by_check["tool-name-rules"].status == STATUS_NOT_EVALUATED


def test_missing_facts_file_degrades_to_not_evaluated(monkeypatch, tmp_path):
    monkeypatch.setattr(
        "sys.argv",
        ["compass_fetch", "--facts-file", str(tmp_path / "nope.json"), "--reports-dir", str(tmp_path)],
    )
    assert compass_fetch.main() == 0
    for check in ("tool-name-rules", "oauth-catalog-match"):
        data = json.loads((tmp_path / f"{check}-check.json").read_text())
        assert data["status"] == STATUS_NOT_EVALUATED


def test_malformed_facts_file_degrades_to_not_evaluated(monkeypatch, tmp_path):
    bad = tmp_path / "bad.json"
    bad.write_text("{ not valid json ")
    monkeypatch.setattr(
        "sys.argv",
        ["compass_fetch", "--facts-file", str(bad), "--reports-dir", str(tmp_path)],
    )
    assert compass_fetch.main() == 0
    data = json.loads((tmp_path / "tool-name-rules-check.json").read_text())
    assert data["status"] == STATUS_NOT_EVALUATED


# ---------------------------------------------------------------------------
# Gates + runner (three-state)
# ---------------------------------------------------------------------------


def _write(tmp_path, check, status, findings=None):
    write_check_result(tmp_path, CheckOutcome(check, status, "reason", findings=findings or []))


def test_gate_pass_fail_not_evaluated(tmp_path):
    _write(tmp_path, "http-support", STATUS_PASS)
    _write(tmp_path, "protocol-compliance", STATUS_FAIL, [{"severity": "high", "message": "m", "rule_id": "r"}])
    _write(tmp_path, "openapi-conformance", STATUS_NOT_EVALUATED)
    # remaining checks have no file -> not_evaluated, must not fail

    policy = GatePolicy(default_mode=GateMode.BLOCK)
    results = {r.get_policy_key(): r for r in run_conformance_eval(tmp_path, policy)}

    assert len(results) == len(CONFORMANCE_EVAL_CHECKS)
    assert results["http-support"].passed is True
    assert results["protocol-compliance"].passed is False  # fail in block mode
    assert results["openapi-conformance"].passed is True  # not_evaluated never penalized
    assert results["schema-conformance"].details["status"] == STATUS_NOT_EVALUATED  # missing file


def test_corrupt_result_file_blocks_only_in_block_mode(tmp_path):
    (tmp_path / "http-support-check.json").write_text("{ not valid json ")
    gate = ConformanceEvalGate("http-support")
    warn = gate.evaluate(tmp_path, GatePolicy(default_mode=GateMode.WARN))
    assert warn.details["status"] == STATUS_FAIL
    assert warn.passed is True  # warn never blocks, even on a corrupt file
    block = gate.evaluate(tmp_path, GatePolicy(default_mode=GateMode.BLOCK))
    assert block.passed is False


def test_fail_without_findings_scores_zero(tmp_path):
    # A bare fail (no findings) must not report a perfect score.
    write_check_result(tmp_path, CheckOutcome("http-support", STATUS_FAIL, "boom", findings=[]))
    res = ConformanceEvalGate("http-support").evaluate(tmp_path, GatePolicy(default_mode=GateMode.BLOCK))
    assert res.passed is False
    assert res.score == 0.0


def test_not_evaluated_does_not_fail_runner(tmp_path, monkeypatch):
    _write(tmp_path, "http-support", STATUS_PASS)
    for check in CONFORMANCE_EVAL_CHECKS:
        if check != "http-support":
            _write(tmp_path, check, STATUS_NOT_EVALUATED)
    monkeypatch.setattr(
        "sys.argv",
        [
            "run_conformance_eval_gates",
            "--results-dir",
            str(tmp_path),
            "--reports-dir",
            str(tmp_path),
            "--mode",
            "block",
        ],
    )
    assert run_conformance_eval_gates.main() == 0
    summary = json.loads((tmp_path / "conformance-eval-summary.json").read_text())
    assert summary["passed"] is True
    assert summary["counts"]["not_evaluated"] == len(CONFORMANCE_EVAL_CHECKS) - 1


def test_real_fail_exits_nonzero_in_block(tmp_path, monkeypatch):
    for check in CONFORMANCE_EVAL_CHECKS:
        _write(tmp_path, check, STATUS_PASS)
    _write(tmp_path, "protocol-compliance", STATUS_FAIL, [{"severity": "high", "message": "m", "rule_id": "r"}])
    monkeypatch.setattr(
        "sys.argv",
        [
            "run_conformance_eval_gates",
            "--results-dir",
            str(tmp_path),
            "--reports-dir",
            str(tmp_path),
            "--mode",
            "block",
        ],
    )
    assert run_conformance_eval_gates.main() == 1


# ---------------------------------------------------------------------------
# Integration (real server)
# ---------------------------------------------------------------------------

_SERVER_URL = os.environ.get("MCP_TEST_SERVER_URL")


@pytest.mark.skipif(not _SERVER_URL, reason="set MCP_TEST_SERVER_URL to a running MCP server")
def test_probe_against_live_server(tmp_path):
    # Smoke against a real server, e.g. generic-mock-mcp-server run with
    # --transport streamable-http on :8080 (endpoint http://localhost:8080/mcp).
    outcomes = conformance_probe.probe_all(_SERVER_URL, timeout=10.0)
    by_check = {o.check: o for o in outcomes}
    assert by_check["http-support"].status == STATUS_PASS
    assert by_check["protocol-compliance"].status in (STATUS_PASS, STATUS_FAIL)
