# Application architecture

`abevalflow` is a Python application with a CLI boundary. Business operations are
importable services; shell launchers do not contain application logic.

| Package | Responsibility |
|---|---|
| `cli` | Arguments, terminal output, and exit codes |
| `config` | Submission loading, environment aliases, explicit overrides, packaged policies |
| `workflow` | Plans, dependencies, isolated workspaces, execution, finalization |
| `validation` | Submission checks and scanner execution |
| `review` | Configured skill and submission review services |
| `execution` | Pinned AEH installation, Harbor commands, trial environment, retries and artifacts |
| `results` | Versioned run evidence, normalized AEH results, atomic JSON writes |
| `gates`, `aeh_scoring` | Convert workflow outcomes to gates and apply shared evaluation policy |
| `skill_facts` | Project recorded results into portable measurements for component evidence |
| `certification`, `scorecard` | Gate aggregation and certification decisions |
| `reporting` | HTML, SVG, Markdown, scorecards and certification JSON |
| `harbor_extensions` | Application-owned Harbor task inputs and MCP fixture preparation |
| `observability` | Optional OpenTelemetry tracing. Review reports retain per-review token usage. |

## Workflow contracts

`RuntimeConfig` resolves one invocation, with credentials excluded from its
serialized representation. `RunResult` records the source revision, evaluator
version, configuration, steps and artifacts. Each `StepResult`
separates execution status from policy verdict and includes artifact references.

`build_plan` is side-effect free. `Operations` supplies the implementations.
`execute_step` applies prerequisites and records outcomes. Combined runs and
container phases call the same operations. Source preparation uses a private
copy. Profile resolution and task generation leave authored inputs untouched.

Downstream systems consume verified build evidence. The CLI’s `batch-package` and `batch-results` commands produce the archive and Tekton results. The consuming Task attaches the archive with registry credentials. [Konflux integration](konflux-integration-guide.md)

## Dependency boundaries

The packaged `abevalflow/config/certification_profiles.yaml` selects the default
skill checks. An explicit `certification_policy` can override checks and
thresholds. Omitted levels in a custom policy retain the legacy check sets
in `certification.py`, which include additional security checks. A level
requires a nonempty set of passing checks and all lower levels.

The default Certified level requires `enterprise_behavioral_testing`.
The workflow currently has no historical behavioral test evidence for this
check, so it remains unmet. The treatment reward and pairwise uplift are
separate measurements. Their publication does not require this level.

The primary Cisco and harness-eval scanners are pinned base dependencies.
The runner image also installs Skillsaw and SkillSpector in a separate
environment. [Local scanner setup](cli.md#tier-1-scanners) covers both. Default local execution resolves their entrypoints from the CLI's Python
environment; it also works with isolated tool installs that expose only `abeval`.
Explicit command overrides and Podman/Docker execution are optional alternatives.

The CLI uses one metadata loader. `SubmissionMetadata.evaluation_files` selects
the files used for validation, review and execution. The review receives the
selected skill from the staged source. An advisory review retains the model
recommendation. A blocking submission review compares its score to the
quality threshold (default 0.6). The saved step is the source for the gate.

The installed CLI calls package services; services do not import CLI modules. Argument parsing remains under `cli`. Environment resolution is concentrated in `config`; the remote runner
receives an explicit child environment. Review services receive explicit client
configuration and share the completion/token-accounting service. Pure scoring and policy functions operate without network access.

AEH runs in an external, complete source installation. The runtime installer
pins the upstream revision, applies the [judge compatibility patch](images.md#dependency-ownership) and installs it in an isolated environment.
The runner invokes upstream commands in subprocesses using that environment's
Python interpreter. No AEH implementation is included in the application wheel.

AEH resolves YAML profiles, generates tasks, scores each arm, compares both
output orders, checks regression thresholds and renders its HTML report.
The evaluator records native exits in the evaluation step's `details.aeh_exits`.
A comparison execution error makes the evaluation unavailable. The scorecard identifies this as an evaluation error. The gate records
`scoring_unavailable` so the required numeric placeholder cannot become a measurement. AEH's regression
threshold result is advisory. The catalog gate retains its configured threshold,
all-tie handling, error denominator and optional minimum treatment reward.

AEH passes standard plugin skills to Harbor. The adapter sets Harbor's
`environment.skills_dir` under the writable trial work directory so an arbitrary
OpenShift UID can receive skills without creating `/runtime`. MCP-only controls
receive no skills. The adapter stages skills only for legacy direct paths. It reads server names from the pack, creates an empty
MCP-only control directory when needed and supplies Harbor with
`environment.mcp_servers` declarations, schemas and per-case fixtures.
Annotations stay in the verifier. The agent starts each mock server as its own stdio
subprocess. Each trial and control/treatment arm receives separate files and
process state. Only fixture-backed servers are registered; other pack servers
are excluded. Generated verifier scripts are retained byte-for-byte.
AEH's native Kubernetes environment owns pod lifecycle and transfers. Runner and
trial images use the same AEH revision. Model Secrets use native SDK variable
names, and certificate trust uses normal SDK/OS configuration.

The compatibility patch preserves AEH's verifier rewards in
`summary.yaml` under `case_rewards`. The CLI checks completeness and reports
those values directly. Older summaries without that field use the legacy
judge calculation. Paired uplift requires the same complete set of scored
cases as the submission. The CLI retains AEH's saved outputs and adds the
final assistant response when available.

## Validation

Tests cover submission contracts, scoring, certification, scanner protocol,
configuration precedence, source isolation, workflow progression, remote-cluster
configuration, evidence packaging, and CLI behavior. Live model and workload
cluster runs require deployment credentials and are separate from the default
unit/integration fixture suite. `make test` enforces coverage, lint, and format
checks. Wheel installation must also work outside the source checkout with only
the selected optional dependencies.

Native upstream task generation and Harbor schema validation can be exercised
without model access:

```sh
abeval runtime install --directory /tmp/aeh-runtime
ABEVAL_TEST_AEH_ROOT=/tmp/aeh-runtime/source uv run --extra dev pytest tests/test_native_aeh.py -q
```

After building the trial image, set `ABEVAL_TEST_TRIAL_IMAGE` to its local tag
to include actual stdio tool calls and deterministic AEH verification inside
network-isolated containers. These tests exercise two cases in both control and
treatment, including fresh mock-server processes and Harbor's Claude MCP
registration command. They require Podman but no model credentials or cluster.
