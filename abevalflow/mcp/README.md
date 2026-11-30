# `abevalflow/mcp/` — MCP evaluation pipeline logic

This package provides MCP checks, the protocol client, and gates for static and
conformance evaluation. Konflux owns the [static](https://github.com/RHEcosystemAppEng/konflux-ai5-evaluation/tree/main/task/mcp-static-eval)
and [conformance](https://github.com/RHEcosystemAppEng/konflux-ai5-evaluation/tree/main/task/mcp-conformance-eval)
Tasks that call the library.

## Structure (organized by role and evaluation type)

| Directory | Role | What it does |
|-----------|------|-------------|
| `gates/` | **Decide** pass/fail | Read result JSON, count findings, apply policy, produce `GateResult`. One gate per check type. |
| `checks/` | **Define** check logic | The conformance check functions (what to probe, how to evaluate) and Compass fact/result mapping. |

### `gates/` — all pass/fail gates

| File | Evaluation Type | What it does |
|------|-----------------|-------------|
| `static_eval_secrets_gate.py` | Static | `SecretsGate` — reads `secrets-scan.json`, counts HIGH findings |
| `static_eval_no_user_code_gate.py` | Static | `NoUserCodeGate` — reads `no-user-code-scan.json`, counts HIGH findings |
| `static_eval_license_gate.py` | Static | `LicenseGate` — reads `license-scan.json`, checks against allow-list |
| `conformance_eval_gate.py` | Conformance | `ConformanceEvalGate` — reads any `<check>-check.json`, maps three-state to `GateResult` |
| `__init__.py` | All | Orchestrators: `run_static_eval()`, `run_conformance_eval()`, gate lists |

### `checks/` — conformance probes and Compass mapping

| File | Evaluation Type | What it does |
|------|-----------------|-------------|
| `conformance_eval_checks.py` | Conformance | 6 `check_*` functions + `probe_all()` — conformance checks against a running MCP server |
| `conformance_eval_compass_checks.py` | Compass | Maps Compass facts or check results to `CheckOutcome` values |

### Root modules

| File | What it does |
|------|-------------|
| `types.py` | Core types: `CheckOutcome`, `STATUS_PASS/FAIL/NOT_EVALUATED` |
| `helpers.py` | `make_finding()`, `normalize_severity()`, `write_check_result()` |
| `mcp_client.py` | `MCPClient` — JSON-RPC 2.0 over Streamable HTTP, purpose-built for conformance probing |

## Phase inputs and results

The Konflux static scanners write `secrets-scan.json`, `no-user-code-scan.json`,
and `license-scan.json`. The static gates evaluate those findings.

The Konflux conformance probe calls `probe_all()` and writes a result file for
each check. The conformance gates read the six direct checks in `LIVE_CHECKS`.
A separate Konflux probe uses the Compass mapping helpers for tool-name rules
and OAuth catalog matching.

## Three-state model (Conformance Evaluation)

The library gate evaluates three check states:

| State | Meaning | Effect on verdict | Effect on grade |
|---|---|---|---|
| `pass` | Server is conformant | Does not block | Score 1.0 |
| `fail` | Server violates requirement | **Blocks** (in block mode) | Score weighted by severity |
| `not_evaluated` | Check could not produce a signal | Does not block | **Excluded** from grade |

A server is never penalized for something it was never tested for.

## Adding a new conformance check

1. **Add the check function** in `checks/conformance_eval_checks.py` — takes the
   client and/or a response, returns a `CheckOutcome`.
2. **Wire it** in `probe_all()` (same file).
3. **Add the check name** to `CONFORMANCE_EVAL_CHECKS` in `gates/__init__.py`.
4. The gate picks it up automatically — it reads any `<check>-check.json` file.
   No gate code changes needed.

## Testing

All code in this package is testable with JSON fixtures — no running server,
no external tools. Tests are in `tests/test_mcp_static_eval.py` and
`tests/test_mcp_conformance_eval.py`.
