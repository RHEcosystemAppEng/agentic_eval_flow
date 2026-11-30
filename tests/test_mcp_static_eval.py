"""Tests for MCP static evaluation gates using normalized scan results."""

from __future__ import annotations

import json
from pathlib import Path

from abevalflow.mcp.gates import SecretsGate, run_static_eval
from abevalflow.schemas import GateMode, GatePolicy

BLOCK = GatePolicy(default_mode=GateMode.BLOCK)


def _write(reports_dir: Path, filename: str, findings: list[dict]) -> None:
    (reports_dir / filename).write_text(json.dumps({"findings": findings}))


def test_secrets_gate_fails_on_high_in_block_mode(tmp_path):
    _write(tmp_path, "secrets-scan.json", [{"severity": "high", "message": "leak", "rule_id": "r"}])
    result = SecretsGate().evaluate(tmp_path, BLOCK)
    assert result.passed is False


def test_secrets_gate_passes_when_clean(tmp_path):
    _write(tmp_path, "secrets-scan.json", [])
    result = SecretsGate().evaluate(tmp_path, BLOCK)
    assert result.passed is True
    assert result.score == 1.0


def test_run_static_eval_all_clean_passes(tmp_path):
    _write(tmp_path, "secrets-scan.json", [])
    _write(tmp_path, "no-user-code-scan.json", [])
    _write(tmp_path, "license-scan.json", [])
    results = run_static_eval(tmp_path, BLOCK)
    assert len(results) == 3
    assert all(r.passed for r in results)
    assert {r.policy_key for r in results} == {"mcp-secrets", "mcp-no-user-code", "mcp-license"}


def test_run_static_eval_one_dirty_fails_that_gate(tmp_path):
    _write(tmp_path, "secrets-scan.json", [])
    _write(tmp_path, "no-user-code-scan.json", [{"severity": "high", "message": "eval", "rule_id": "x"}])
    _write(tmp_path, "license-scan.json", [])
    results = {r.policy_key: r for r in run_static_eval(tmp_path, BLOCK)}
    assert results["mcp-secrets"].passed is True
    assert results["mcp-no-user-code"].passed is False
    assert results["mcp-license"].passed is True
