# Agentic Eval Flow

`abevalflow` validates skills and runs [Agent Eval Harness (AEH)](https://github.com/fullsend-ai/agent-eval-harness) evaluations.
AEH runs and grades cases. [Harbor](https://harborframework.com/docs) manages the temporary trial environments on Kubernetes or OpenShift. Install the `abeval` CLI locally or in a container.
The same application services power single-skill runs, sequential batches, and independent container phases.

Use [`skill-evaluator`](https://github.com/RHEcosystemAppEng/agentic_eval_flow/tree/skill-evaluator)
for the maintained evaluator and its Konflux image builds. Target that branch
when opening a PR. The [rh-sre example](https://github.com/RHEcosystemAppEng/agentic-plugins/blob/konflux-p02/docs/README.md) connects this CLI
to a GitHub plugin, the shared Tekton catalog and the managed policy checks.

## Start here

| What you need | Where to start |
|---|---|
| Author a Tier 2 pairwise submission | Start with the [pairwise tutorial](https://github.com/RHEcosystemAppEng/agentic-plugins/blob/konflux-p02/docs/tier-2-pairwise.md). Look up YAML fields and judges in [submission formats](Docs/submission-formats.md). |
| Try the CLI or interpret a run | [Install below](#install), then use the [CLI reference](Docs/cli.md) |
| Change an evaluator or trial runtime | [Build and verify images](Docs/images.md) |
| Integrate results into a Tekton build | [Batch and report contract](Docs/konflux-integration-guide.md) and [shared Task catalog](https://github.com/RHEcosystemAppEng/konflux-ai5-evaluation/blob/3b7140f39caf02e6b9bfe1e4c39ba11c1ca78e64/README.md) |

## Install

Use Python 3.12–3.14 and uv from the repository root.

```sh
uv tool install .
abeval --version
```

For reviews, trials and tracing, use this installation instead.

```sh
uv tool install '.[llm,runner,observability]'
```

| Extra | Capability |
|---|---|
| `llm` | Advisory skill and submission reviews |
| `runner` | Pinned Harbor, Kubernetes client, and evaluation model clients |
| `observability` | OpenTelemetry OTLP tracing |
| `all` | All runtime capabilities |
| `dev` | Tests, coverage, and lint |

The base installation includes the core Tier 1 checks for structure validation, Cisco security
scanning, and harness-eval quality/security scanning. Run it locally without
images, a cluster, model credentials, or separate scanner installations. The
trial agent runtime and AEH installation are needed only for Tier 2.

For the two additional security observations, the runner image supplies
Skillsaw and SkillSpector. Local installations need both executables on
`PATH` for those measurements. [Scanner setup](Docs/cli.md#tier-1-scanners)

## External AEH runtime

Tier 2 uses [AEH v1.73.0](https://github.com/fullsend-ai/agent-eval-harness/tree/v1.73.0) with the [judge compatibility patch](Docs/images.md#dependency-ownership) applied by the runtime installer and images.
Install it once in an isolated environment:

```sh
abeval runtime install
abeval runtime check
```

The installer needs Git, network access, and a Python >=3.12 interpreter with
venv/pip support. It pins AEH to commit
`56c620bae0abe89a19833abb73ad053b8a5e5797` and Harbor to `0.25.0`. The default
installation lives under `$XDG_CACHE_HOME/abeval/aeh/<commit>-<patch-hash>` (or
`~/.cache/abeval/aeh/<commit>-<patch-hash>`). Dependency resolution follows upstream's declared
requirements with the supported Harbor pin. Existing directories are never
replaced; failed installations are removed so installation can be retried.

For a different installation directory:

```sh
abeval runtime install --directory /path/to/aeh-runtime --python /path/to/python3.12
export ABEVAL_AEH_ROOT=/path/to/aeh-runtime/source
export ABEVAL_AEH_PYTHON=/path/to/aeh-runtime/.venv/bin/python
abeval runtime check
```

An existing complete upstream source installation can also be selected with
`--aeh-root` and `--aeh-python` on workflow commands. Python paths retain their
virtual-environment identity. The runtime must include upstream's `skills/` and
templates; a wheel-only AEH installation is insufficient for this release.
The application calls upstream task generation, execution, scoring, and report
commands from that installation. Runner/trial images install the complete
source distribution during their build. An opt-in TLS compatibility hook for
isolated upstream Python processes is described below.

## Sequential catalog evaluation

Single-skill execution remains `abeval run --skill-id <pack>/<skill> --source .`.
To evaluate an explicit list in order, use:

```sh
abeval batch --source . --tiers 1,2 \
  --revision "$(git rev-parse HEAD)" --trial-image "$ABEVAL_TRIAL_IMAGE" \
  --output /workspace/batch --timeout-retries 1 \
  --skill-ids rh-sre/cve-validation rh-sre/cve-impact
```

Each skill uses the existing workflow, including its complete configured plugin
skills tree, mock MCP fixtures, control/treatment configuration and report generation. The next skill starts after the current workflow finishes.
Separate CLI or pipeline invocations may run concurrently.

`--timeout-retries` (or `ABEVAL_TIMEOUT_RETRIES`) allows 0–5 additional attempts,
default 1, for a timed-out AEH execution arm. Both command deadlines and native
Harbor trial timeouts qualify. Verdict failures and other runtime failures do not.
A completed control arm is retained when treatment times out. An arm retry leaves
completed scans and reviews intact. Reporting runs once. The local process
group is stopped and only pods named by this invocation's persisted Harbor trial
configs are deleted, with UID preconditions; deletion must finish before retry.
If cleanup cannot be confirmed, no later skill is started.

The batch directory contains atomic `batch.json` progress and isolated
`runs/<index>/run.json` and `reports/` evidence. Interrupted batches remain
incomplete. Timeout attempt histories and partial outputs are retained under the
skill's reports. Do not configure whole-batch Tekton retries: completed skills
would run again. An intentional rerun uses a new output directory and an explicit
list of skills.
Batch output must be outside the source root or under its excluded `.abeval/`.
An empty `--skill-ids` list succeeds without evaluating any skill.

## Two tiers

**Tier 1** validates structure and runs deterministic quality and security scans.
`--skill-review` additionally requests an advisory LLM review of `SKILL.md`.

**Tier 2** validates an AEH submission, reviews its cases and judges unless
`skip_quality_review: true`, runs single or pairwise evaluation through Harbor,
and aggregates results. Submission review is separate from agent execution and
from the judges configured in evaluation YAML.

For uplift, run both arms. The CLI uses the mode in `metadata.yaml`. If that
field is absent, either arm filename selects pairwise mode and both files
are required. A submission with only `eval.yaml` runs in single mode.
When a submission provides both options, try a single run without editing it.

```sh
# From the catalog root with the AEH runtime installed
abeval validate submission submissions/rh-sre/system-context --aeh-mode single
abeval plan --source . --skill-id rh-sre/system-context --tiers 2 --aeh-mode single
```

Single mode uses the models and judges in `eval.yaml` and produces no uplift.
Use the same flag on `run` or `batch` to execute the selected mode.

```sh
abeval validate skill ./pack/skills/my-skill
abeval validate submission ./submissions/pack/my-skill

# Run all Tier 1 checks locally with the included scanners.
abeval run ./pack/skills/my-skill --tiers 1

# Execute static checks followed by live evaluation.
abeval run ./pack/skills/my-skill --tiers 1,2 \
  --submission ./submissions/pack/my-skill --trial-image quay.io/example/trial@sha256:... \
  --n-concurrent 4
```

`--n-concurrent` sets the maximum number of AEH trial cases run at once
(default: `1`); `ABEVAL_N_CONCURRENT` can set the same value. The workload
cluster must have capacity for the requested number of trial pods.

Tier 1 is the default. Available credentials never enable model calls by themselves.
A blocking Tier 1 failure skips Tier 2 while preserving
reports. `--continue-on-tier1-failure` requests evaluation despite those findings
and retains the failed Tier 1 verdict. Required scanner failures are runtime
errors, not clean scans. Submission-review findings are advisory unless the
submission's quality gate is blocking.

For the checked-in example:

```sh
abeval run submissions/aeh-pairwise-example/skills/aeh-pairwise-example \
  --source . --tiers 1
```

## Configuration

For the complete, grouped list of flags, environment variables, defaults, aliases,
requirements, and command-specific options, see the [CLI reference](Docs/cli.md).
Podman/Docker scanning remains an [optional mode](Docs/cli.md#tier-1-scanners).

Workflow commands (`run`, `batch`, `plan`, `doctor`, `init`) accept `ABEVAL_*` variables
alongside flags. Flags take precedence. Evaluation definitions, cases, and judges
remain in submission files. The CLI discovers `submissions/<pack>/<skill>` for
the standard `<pack>/skills/<skill>` layout; use `--submission` for other layouts.

```sh
export ABEVAL_TIERS=1,2
export ABEVAL_NAMESPACE=agentic-plugins-evaluation
export ABEVAL_TRIAL_IMAGE=quay.io/example/trial@sha256:...
abeval plan ./pack/skills/my-skill
```

`plan` shows the selected operations, non-secret effective configuration, and
configuration origins. It does not stage source, contact services, or run models.
`doctor` checks the requested dependencies and workload-cluster permissions;
`doctor --offline` checks only local prerequisites. Readiness checks do not
invoke models or create trial pods.

`--submission-review auto` honors `skip_quality_review`; `on` and `off` are explicit
overrides. Disabling review conflicts with a blocking submission quality policy.
`aeh_mode`, control/treatment config paths, model definitions, gate thresholds,
and certification policies retain their submission-defined meanings.

## Local orchestration with remote trials

The CLI runs on your laptop. Trial pods run on the workload cluster and model calls consume quota.
For rh-sre, follow the [live walkthrough](https://github.com/RHEcosystemAppEng/agentic-plugins/blob/konflux-p02/docs/native-plugin-publication.md#live-trials).
For another plugin, install the [runtime](#external-aeh-runtime) and work from the catalog root.
Replace the sample ID, workload settings, endpoints and image with values approved for your plugin.
Load local credentials through your approved secret manager. Use the [environment reference](Docs/cli.md)
for provider-specific settings.

```sh
SKILL_ID=pack/my-skill
export ABEVAL_KUBECONFIG=/path/to/workload.kubeconfig
export ABEVAL_NAMESPACE=agentic-plugins-evaluation
export ABEVAL_CREDENTIALS_SECRET=example-provider-credentials
export ABEVAL_TRIAL_IMAGE=quay.io/example/trial@sha256:...
export ABEVAL_LLM_BASE_URL=https://gateway.example/v1
export ABEVAL_LLM_MODEL=review-model
export ABEVAL_AGENT_BASE_URL=https://gateway.example
export ABEVAL_JUDGE_BASE_URL=https://gateway.example/v1
abeval doctor --source . --skill-id "$SKILL_ID" --tiers 1,2
```

After preflight succeeds, start the trials. If you came from the plugin guide,
return to its preflight step to include the review flags and output directory.

```sh
abeval run --source . --skill-id "$SKILL_ID" --tiers 1,2
```

An explicit kubeconfig overrides in-cluster credential discovery. `--kube-context`
selects a context without editing the user's kubeconfig. Without an explicit
namespace, the kubeconfig context or in-cluster namespace is used, then `default`.
The account needs pod creation, inspection, deletion, log access, and exec access.
The remote namespace must contain the configured workload credentials Secret.
Local API credentials do not automatically populate remote Secrets.

The workload cluster must pull the trial image and reach the model/tool endpoints.
The local orchestrator must reach the Kubernetes API and any review or suite-level
judge endpoints. AEH's native Kubernetes environment manages trial pods; the trial
image supplies writable group-0 workspace and verifier directories.

The workload Secret must use native SDK variable names, including
`ANTHROPIC_API_KEY` for Claude and the corresponding judge provider's key.
A Secret containing only `api-key` must be migrated. Configure internal CA trust
through standard SDK/OS settings, including `SSL_CERT_FILE` and
`NODE_EXTRA_CA_CERTS` in the trial environment when needed.

Verification is enabled by default. For the internal evaluation environment,
`--insecure-ssl` / `ABEVAL_INSECURE_SSL=true` restores the previous TLS bypass
for agent calls, Python judges and reviews. The legacy
`AEH_INSECURE_SSL=1` alias is supported. Native task startup environment carries
the Node and Python settings into the pod; an opt-in Python startup hook handles
upstream AEH HTTP clients in isolated subprocesses and the trial image. It does
not alter the Kubernetes client's verified urllib3 transport.

## Reports and attested evidence

A run creates an isolated source copy and saves evidence under
`.abeval/runs/<run-id>/` by default. `--output` selects a new directory. Existing
run directories are not overwritten, and concurrent writers are rejected.
Reports remain available after failures.

| Artifact | Contents |
|---|---|
| `run.json` | Versioned configuration, source identity, step outcomes and artifact paths |
| `reports/scorecard.json`, `scorecard.md` | Gate results and policy recommendation |
| `reports/certification.json` | Certification levels and checks |
| `reports/report.html` | Skill-level report with 0–100 category scores, scanner findings, and case details |
| `reports/score-overview.svg`, `reports/evidence.html` | Score graphic and browsable report evidence index |
| `reports/report.json`, `report.md` | Machine-readable and Markdown AEH results when evaluation ran |
| Scanner JSON/SARIF and logs | Static evidence, including failed scans |
| `reports/skill-review.json` | Advisory SKILL.md review when requested |
| `reports/skillsaw.json`, `reports/skillspector.json` | Raw scanner output. Check completion in `run.json` before interpreting it. |
| `reports/_ai_review.json` | Submission review and usage metrics when requested |

To regenerate a report from the recorded evidence, run
`abeval report --run-dir ".abeval/runs/$RUN_ID"` with the same CLI version.

Konflux attaches the reports to the built image. Tekton results carry the compact
skill scores and evidence digest into the build attestation. When installed, a separate Compass
scenario verifies this evidence before publishing facts. A future PostgreSQL importer can consume the
same handoff and retrieve detailed reports from OCI. CLI 0.8 removes direct
publication, storage credentials and the storage extra. Start a new run when
upgrading from 0.7, and finish existing runs with their original CLI.
[Konflux evidence handoff](Docs/konflux-integration-guide.md#from-a-prepared-package-to-signed-evidence)

The CLI writes structured JSON to stdout and execution diagnostics to stderr.

The CLI returns `0` for success, `1` for blocking findings, `2` for invalid
configuration, `3` for required runtime failures, and `130` for interruption. Advisory findings
remain visible in reports without failing the command.

## Container phases

Initialize a run once, then invoke its declared phases from individual images:

```sh
abeval init ./pack/skills/my-skill --tiers 1 --output /workspace/run
abeval phase prepare --run-dir /workspace/run
abeval phase structure --run-dir /workspace/run
abeval phase security --run-dir /workspace/run
abeval phase quality --run-dir /workspace/run
abeval phase report --run-dir /workspace/run
```

All phase containers must mount the run and authored source at the manifest's
absolute paths. Runtime credentials are read from the current environment.
A phase with existing evidence is not rerun implicitly. The installed `abeval` command is the application entry point.

## Development

```sh
uv sync --locked --extra dev --extra observability
make test
uv build
```

See the [CLI reference](Docs/cli.md), [architecture](Docs/architecture.md), [submission formats](Docs/submission-formats.md),
[image builds](Docs/images.md), and
[Konflux integration](Docs/konflux-integration-guide.md).
