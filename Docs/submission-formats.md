# AEH submissions

Plugin authors can start with the pairwise walkthrough linked from the owner guide. This reference explains the YAML fields, judges and fixtures that `abeval` consumes. The framework also includes a standalone submission to inspect alongside the catalog example. [Plugin owner guide](https://gitlab.cee.redhat.com/ai5-marketplace/agentic-plugins/-/blob/per-plugin-componnent/docs/native-plugin-publication.md) · [Standalone example](../submissions/aeh-pairwise-example/)

Catalog skills live under `<pack>/skills/<skill>/SKILL.md`. An optional AEH
submission lives at `submissions/<pack>/<skill>/` and contains:

```text
metadata.yaml
eval.yaml                         # single mode
eval-control.yaml                 # pairwise mode
eval-treatment.yaml               # pairwise mode
cases/<case-id>/input.yaml
cases/<case-id>/annotations.yaml   # optional ground truth
tool_handlers.yaml                # required when inputs.tools is configured
```

Minimal metadata:

```yaml
name: my-skill
eval_engine: aeh
aeh_mode: single
```

Optional `plugin_name` records the owning plugin. It must match the plugin in
`<plugin>/skills/<skill>` when evaluating a catalog path; standalone skills can
supply it through metadata or `--plugin-name`.

`aeh_mode: pairwise` selects separate control and treatment configs. Override
their filenames with `aeh_control_config` and `aeh_treatment_config`.
`abevalflow/schemas.py` defines supported metadata, including gate policy,
certification policy, resource limits, and advisory-review
settings. Unknown fields are rejected. `security_scan` remains accepted for
existing catalog metadata; the shared task always runs deterministic Tier A
scans. The operational policy checks the declared `cpus`, `memory_mb` and
`agent_timeout_sec`. These metadata declarations do not set Harbor resources.
Use `execution.agent_timeout` and `execution.verifier_timeout` in the evaluation
YAML to set positive integer deadlines in seconds. The unused
`security_scan_use_llm` input has been removed. `experiment.n_trials` remains accepted
for existing catalog metadata; AEH's own configuration controls execution.

Each eval config declares `models.skill` (or a model string), judges, and the
case dataset. `runner.plugin_dirs` entries resolve relative to the submission
directory and contain the relevant `SKILL.md` files. If `skill` is declared,
it must match metadata's `name` so report paths agree across steps.

## Evaluation policy

With no `gate_policy` section, an evaluation failure blocks the CLI run and
reviews remain advisory. An explicit policy uses its `default_mode` (default
`warn`) for unspecified categories. Set `gates.evaluation.mode` to `block`
to require a passing evaluation. The default threshold is 0.5. Single mode
uses mean treatment reward. Pairwise mode uses treatment wins divided by
wins, losses, ties and comparison errors. A complete all-tie result passes.
`minimum_reward` can additionally require an absolute treatment score.

The submission review uses the selected skill, evaluation files and up to
three cases. For a blocking `quality` policy, the numeric review threshold
defaults to 0.6 and takes precedence over the model's recommendation.
The scorecard's combination rule is separate from the CLI exit code and
the [Tekton gate](cli.md#sequential-batch-commands).

## Share settings between arms

CLI 0.8.0 uses [AEH 1.73 profiles](https://github.com/fullsend-ai/agent-eval-harness/blob/v1.73.0/website/reference/config/extends.md).
This version has no native `evals.json` loader for these submissions.
Run `abeval runtime install` once before
validating an inherited profile. Flat YAML still validates offline. Place the
base and its profiles in the same submission directory. The CLI resolves
profiles with AEH and writes only to the staged workspace.

Keep the dataset, model, output path, per-case judges and reward weights in
`eval-control.yaml`. A treatment can add just the skill and comparison judge.

```yaml
extends: eval-control.yaml
execution: {skill: my-skill}
runner:
  plugin_dirs: !replace [../../../my-plugin]
judges:
  - name: pairwise
    type: llm
    prompt: |
      Compare A and B for {{ inputs }} using {{ annotations }}.
      Return JSON with reasoning and preferred (A, B or tie).
```

AEH merges named judges. Use `!replace` to drop the control's MCP-only
directory when loading the treatment. With no explicit mode, either arm
filename selects pairwise validation. An incomplete pair fails validation.
For a standalone run, use `eval.yaml` alone or set `aeh_mode: single` explicitly.
The `--aeh-mode single` or `--aeh-mode pairwise` flag takes precedence over
metadata for that invocation. Validation, review and execution use the selected
files. Single runs have a treatment score and no uplift.

## Models and effort

The runner reads the
control and treatment independently. The trial uses `runner.effort` for the
agent. Each prompt judge can override its model with `model` and set its own
`reasoning_effort`, including the treatment's final `pairwise` judge.

```yaml
runner:
  type: claude-code
  effort: medium
models:
  skill: anthropic/rits/deepseek-ai/DeepSeek-V4.1-Flash-1017
  judge: anthropic:/rits/deepseek-ai/DeepSeek-V4.1-Flash-1017
judges:
  - name: accuracy
    type: llm
    reasoning_effort: medium
    score_range: [0, 1]
    prompt: "Grade the output against {{ annotations }}. Output: {{ outputs }}"
```

For Anthropic-compatible RITS models, the runner sends the effort to the gateway
with both trial and judge requests. Prompt judges accept `low`, `medium`,
`high` or `max` when supported by the selected model. Deterministic checks
have no model or effort. Leave the pipeline's model overrides empty to use
the arm settings. Advisory reviews use the separate review client.

For pairwise evaluation, the treatment config must declare output paths and a
pairwise LLM judge. When case annotations exist, its prompt must reference
`{{ annotations }}` so comparisons use the documented ground truth. Declare
numeric judge `score_range` explicitly; aggregation uses each judge's range
when normalizing scores. Pairwise A/B/tie verdicts remain categorical.

## Writing judges and deterministic checks

An AEH judge with `type: check` is an inline **Python** snippet. It receives an
`outputs` mapping containing captured artifacts and tool calls, plus an
`arguments` mapping for any judge-specific configuration. Return a two-item
tuple: `(passed: bool, explanation: str)`. Keep checks focused on observable
contracts such as required report sections, exact tool arguments, call counts,
and approval boundaries. Use `type: llm` when correctness needs interpretation
of prose or evidence rather than an exact mechanical rule.

For example, this check verifies a report file and stable headings:

```yaml
judges:
  - name: report_completeness
    type: check
    check: |
      files = outputs.get("files") or {}
      report = files.get("output/result.md", "")
      required = ["## Findings", "## Evidence", "## Limitations"]
      missing = [heading for heading in required if heading not in report]
      return not missing, "missing headings: " + (", ".join(missing) if missing else "none")
```

Use the same headings in the case prompt, check, and any output template.
Annotations are grader-only ground truth; use them to describe expected tool
calls, evidence, and outcomes. The agent should receive the task in
`input.yaml`, not the answer key. Tool fixtures live under that case's
`mock-mcps/<server>/fixture.json`; declare the expected call sequence in the
annotations and check actual calls against it when order or arguments matter.

For numeric LLM judges, state the score anchors in the prompt and set
`feedback_type: float` with `score_range: [0, 1]`. Without a `reward` section,
AEH applies Boolean gates and averages normalized numeric judges. Its default
numeric range is `[1, 5]`, so declare the range explicitly for unit scores.
For a weighted reward, AEH divides the weighted sum of applicable judge values
by their total weight. A judge explicitly skipped by its `if` condition contributes no weight.
A missing or errored weighted judge leaves the score unavailable. With
`reward.gate: true` (the default for a configured reward), any false Boolean
judge can zero a scored case. To require every case to satisfy a workflow
check, set its `min_pass_rate` to `1.0` under `thresholds`. The final
pairwise judge compares the two arms after their individual cases have been scored.

The Telco treatment defines two mutually exclusive weighted rubrics, each with
weight `1.0`, and a final judge named `pairwise`. The runtime settings and
model overrides used with those files are documented in the integration guide.
[Telco treatment](https://github.com/nemerna/ai-sandbox/blob/e40de6604ff565614c183d2e968da3c7c737693d/agentic-plugins/submissions/rh-telco/rds-policy-update/eval-treatment.yaml) · [Telco model settings](konflux-integration-guide.md#model-settings-in-the-telco-push)

From the plugin source root containing both the pack and its `submissions/` directory, validate the authored files. This example uses the `rh-sre/system-context` submission in the consumer blueprint. [Example files](https://gitlab.cee.redhat.com/ai5-marketplace/agentic-plugins/-/tree/per-plugin-componnent/submissions/rh-sre/system-context)

```sh
abeval validate submission submissions/rh-sre/system-context
```

## MCP fixtures

Put shared schemas at
`submissions/<pack>/mcp-servers/<server>/schema.json` and per-case fixtures at
`cases/<case-id>/mock-mcps/<server>/fixture.json`. Fixtures use
`{"sequence": [...]}`. The pack's `mcps.json` supplies server names.

The MCP preparation service resolves matching servers to the trial image's
`/opt/mock-mcp/src/server.py` executable and declares them through Harbor's native
`environment.mcp_servers` task input. The selected agent registers and launches
the executable as a stdio server. Preparation stages each schema and case fixture
in that trial's private workspace. Pairwise control configs can use a
generated `<pack>-mcp-only` sibling to expose the same tools without a skill. Missing fixtures for a server used by other cases
receive an empty sequence, retaining the mock server's existing schema fallback.
Evaluation trials register only fixture-backed stdio mock servers. Other servers
from the pack are excluded from both control and treatment. A submission without
MCP fixtures registers no MCP servers. Real commands, URLs and authentication
fields stay out of the generated mock declarations.

Annotations and referenced ground-truth files are staged under `tests/cases/`
for the verifier and are not copied into the agent workspace. Verifier scripts
remain the upstream-generated files.

When `inputs.tools` is configured, each entry needs a nonempty `match` and the
submission needs `tool_handlers.yaml`. `permissions.allow` and
`permissions.deny`, when present, are lists.

From the framework checkout, validate its standalone pairwise example with the [installed CLI](cli.md):

```sh
abeval validate submission submissions/aeh-pairwise-example
```
