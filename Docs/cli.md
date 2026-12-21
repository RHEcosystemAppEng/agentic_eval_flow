# CLI and environment reference

Start with [installation](../README.md#install). Run the examples from your skill
catalog root. Tier 1 runs entirely locally with the included structure, security,
and quality checks. No images, cluster, or model credentials are needed unless
you enable optional capabilities. Tier 2 uses [Agent Eval Harness (AEH)](https://github.com/fullsend-ai/agent-eval-harness) to run and grade test cases on Kubernetes.

```sh
# Full Tier 1 with the scanners included in the CLI installation.
abeval run ./pack/skills/my-skill --source . --tiers 1

# Inspect configuration before running both tiers.
abeval plan ./pack/skills/my-skill --source . --tiers 1,2
abeval doctor ./pack/skills/my-skill --source . --tiers 1,2
```

Tier 2 also needs an [AEH runtime](../README.md#external-aeh-runtime), a pullable
trial image, cluster access, and a workload model Secret. See
[local orchestration with remote trials](../README.md#local-orchestration-with-remote-trials)
for setup and [submission formats](submission-formats.md) for cases, judges,
models, thresholds, and MCP fixtures.

## Commands

| Command | Purpose and command-specific options |
|---|---|
| `run [skill]` | Execute selected tiers and write reports. |
| `batch --skill-ids ...` | Evaluate an ordered catalog inventory and retain a run for each skill. |
| `batch-package` | Package batch evidence in `reports.tar.gz`, optionally binding it to a Component manifest and image. |
| `batch-results` | Check the batch against the requested inputs, then emit Tekton results and the gate status. |
| `plan [skill]` | Show resolved non-secret configuration and operations; no execution. |
| `doctor [skill]` | Check dependencies and cluster permissions; `--offline` skips cluster access. No models or trial pods are started. |
| `init [skill]` | Create a run manifest for separate container phases. |
| `validate skill PATH` / `validate submission PATH` | Validate without model calls; `--output FILE` optionally saves JSON. |
| `runtime install` | Install pinned AEH; `--directory DIR` chooses a new location, `--python PATH` chooses Python >=3.12. Defaults: user cache and the CLI's interpreter. |
| `runtime check` | Check an installation; accepts `--aeh-root` and `--aeh-python` or their environment variables below. |
| `phase NAME --run-dir DIR` | Execute one selected phase once; `--if-selected` skips a phase absent from the saved plan. Names: `prepare`, `structure`, `security`, `quality`, `skill-review`, `submission`, `submission-review`, `evaluate`, `report`. |
| `report --run-dir DIR` | Regenerate reports from saved evidence. |

Global options are optional: `--help` / `-h`, `--version`, and `--verbose`
(before the command). Every command also accepts `--help`.
Command-specific options such as `--run-dir`,
`--offline`, `runtime install --directory`, and `validate --output` have no
`ABEVAL_` environment equivalent.

### Command-specific arguments

| Command | Argument / flag | Required? |
|---|---|---|
| `batch` | `--skill-ids` | Required. An empty inventory is allowed. |
| `batch-package`, `batch-results` | `--batch-dir` | Required. Use the directory containing `batch.json`. |
| `batch-package` | `--component-manifest` | Supply the trusted manifest with `--image-url` and `--image-digest` to include `component-evaluation.json`. |
| `batch-results` | `--skill-ids`, `--revision`, `--tiers`, `--results-dir` | Required. Match the original batch inventory, revision and tiers. |
| `batch-results` | `--fail-on-non-success` | The gate defaults to `true`. Use `false` for report-only consumers. |
| `batch-results` | `--image-url`, `--image-digest`, `--artifact-file` | For attached evidence, supply the same image URL, its `sha256:…` digest and the attachment receipt JSON with `uri` and `digest`. |
| `validate submission` | `--aeh-mode` | Optional. Choose `single` or `pairwise`. |
| `doctor` | `--offline` | Optional; skip cluster checks. |
| `validate` | `skill` / `submission`, `PATH` | Required. |
| `validate` | `--output` | Optional. |
| `runtime install` | `--directory`, `--python` | Optional. |
| `runtime check` | `--aeh-root`, `--aeh-python` | Optional; installation is auto-discovered. |
| `phase` | `NAME`, `--run-dir` | Required. |
| `phase` | `--if-selected` | Optional. |
| `report` | `--run-dir` | Required. |

## Configuration rules

The tables below apply to `run`, `plan`, `doctor`, `init` and `batch`. Batch uses its own skill selection. Explicit flags
win over `ABEVAL_*` variables, followed by the listed aliases in order, then the
default. Empty environment values are treated as unset. There is no automatic
`.env` loading by the CLI; supply variables in its process environment.

Boolean flags use `--name` / `--no-name`; their environment values accept
`true/false`, `1/0`, `yes/no`, or `on/off`. For example,
`--no-skill-review` overrides `ABEVAL_SKILL_REVIEW=true`.
Credentials alone do not enable optional reviews.

**Required?** describes whether you must supply a setting. A required setting
can come from its flag or environment variable. “When …” means required only for
that capability. Defaults and submission discovery make most flags optional.

### Run selection

| Flag / argument | Environment variable | Default / meaning | Required? |
|---|---|---|---|
| `skill` (positional) | `ABEVAL_SKILL` | Current directory; must contain `SKILL.md`. | Optional. |
| `--skill-id` | `ABEVAL_SKILL_ID` | Alternative to a skill path: `<pack>/<skill>` resolves under `--source/<pack>/skills/<skill>`. | Optional. |
| `--source` | `ABEVAL_SOURCE` | With a skill path, the nearest enclosing Git root or the skill directory. With catalog IDs, the current directory. Must contain the skill and submission. | Optional. |
| `--submission` | `ABEVAL_SUBMISSION` | Discover `submissions/<pack>/<skill>` for `<pack>/skills/<skill>`; otherwise supply a path. | When Tier 2 cannot discover the submission. |
| `--aeh-mode` | — | `pairwise` compares both arms for uplift. `single` runs `eval.yaml` only. | Optional override for submission validation and Tier 2 workflows. Defaults to submission metadata, then filenames. |
| `--tiers` | `ABEVAL_TIERS` | `1`; choices: `1`, `2`, `1,2` (sequential). | Optional. |
| `--output` | `ABEVAL_OUTPUT` | `.abeval/runs/<run-id>` under the current directory; must be a new directory outside the skill and submission. | Optional. |
| `--run-id` | `ABEVAL_RUN_ID` | Generated UTC timestamp plus random suffix; explicit IDs use letters, digits, `.`, `_`, `-`, start with a letter/digit, and are at most 101 characters. | Optional. |
| `--revision` | `ABEVAL_REVISION` | `unknown`; source revision recorded in reports. | Use the full commit SHA for CI evidence. |
| `--plugin-name` | `ABEVAL_PLUGIN_NAME` | Inferred from the catalog path or submission `plugin_name`. | Optional override. |
| `--built-image-ref` | `ABEVAL_BUILT_IMAGE_REF` | Evaluated content image as `repository@sha256:<digest>`; separate from the trial image. | When a built content image is available. |
| `--[no-]continue-on-tier1-failure` | `ABEVAL_CONTINUE_ON_TIER1_FAILURE` | `false`; continue to Tier 2 while retaining Tier 1 failures. | Optional. |
| `--command-timeout` | `ABEVAL_COMMAND_TIMEOUT` | `7200` seconds per external command; positive integer. | Optional. |

### Tier 1 scanners

| Flag | Environment variable | Default / meaning | Required? |
|---|---|---|---|
| `--scanner-runtime` | `ABEVAL_SCANNER_RUNTIME` | `local`; choices: `local`, `podman`, `docker`. | Optional. |
| `--security-command` | `ABEVAL_SECURITY_COMMAND` | Included `skill-scanner`; override with an executable path/name. | Optional. |
| `--quality-command` | `ABEVAL_QUALITY_COMMAND` | Included `harness-eval` through the CLI's compatibility adapter; custom executable overrides keep the legacy submission-scan interface. | Optional. |
| `--security-image` | `ABEVAL_SECURITY_IMAGE` | No default; image containing `skill-scanner`. | When Tier 1 uses Podman/Docker. |
| `--quality-image` | `ABEVAL_QUALITY_IMAGE` | No default; runner image containing the evaluation CLI and its pinned `harness-eval`. | When Tier 1 uses Podman/Docker. |

Local execution is the default and uses the scanners installed alongside
`abeval`, including with `uv tool install`; scanner commands do not need to be
exposed on your shell's PATH. Command overrides select custom executables.
The security step also invokes `skillsaw` and `skillspector` on the orchestrator's
`PATH`, including when the main scanners run in containers. The runner image
includes them. To collect the same evidence locally, install them separately.

```sh
uv tool install 'skillsaw==0.23.0'
uv tool install 'skillspector==2.13.7'
```

A missing executable or incomplete scan leaves its observation unavailable.
`doctor` checks the primary scanners. Check the optional scanner status in
`run.json` under the security step's `details.advanced_scans`.

See [scanner upgrade compatibility](scanner-upgrade.md) for the 8.0.1 rule mapping
and the retained quality/security report contract.

<details>
<summary>Optional Podman/Docker scanning</summary>

For container-isolated Tier 1 scanning, use the runner selected by the plugin's
PipelineRuns. From the [rh-sre checkout](https://github.com/RHEcosystemAppEng/agentic-plugins/blob/konflux-p02/docs/native-plugin-publication.md)
with Mike Farah's `yq` v4, Podman and registry access, run the following.
See [runtime pins](images.md#read-the-consumer-pins) for the release checks.

```sh
RUNNER_IMAGE=$(yq -er '.spec.params[] | select(.name == "evaluation-image") | .value' .tekton/rh-sre-push.yaml)
abeval run --source . --skill-id rh-sre/cve-validation --tiers 1 --scanner-runtime podman \
  --security-image "$RUNNER_IMAGE" --quality-image "$RUNNER_IMAGE"
```

</details>

### Models and reviews

| Flag | Environment variable | Default / meaning | Required? |
|---|---|---|---|
| `--[no-]skill-review` | `ABEVAL_SKILL_REVIEW` | `false`; add advisory LLM review of `SKILL.md`. | Optional. |
| `--submission-review` | `ABEVAL_SUBMISSION_REVIEW` | `auto`; choices: `auto`, `on`, `off`. Auto honors `metadata.yaml`'s `skip_quality_review` in Tier 2. A blocking quality policy requires review. | Optional. |
| `--llm-base-url` | `ABEVAL_LLM_BASE_URL` | Review API URL; required when a review is selected. | When a review is enabled. |
| `--llm-model` | `ABEVAL_LLM_MODEL` | Review model; required when a review is selected. | When a review is enabled. |
| `--llm-api-key` | `ABEVAL_LLM_API_KEY` | Review credential; required when a review is selected. | When a review is enabled. |
| `--model` | `ABEVAL_MODEL` | Use the submission's `models.skill` unless overridden. | Optional. |
| `--judge-model` | `ABEVAL_JUDGE_MODEL` | Use the submission's `models.judge` unless overridden. | Optional. |
| `--agent-base-url` | `ABEVAL_AGENT_BASE_URL` | Agent endpoint passed to AEH; otherwise provider configuration applies. | Optional. |
| `--agent-api-key` | `ABEVAL_AGENT_API_KEY` | Local orchestration credential passed to AEH; does not create a workload Secret. | Optional. |
| `--judge-base-url` | `ABEVAL_JUDGE_BASE_URL` | Suite-level judge endpoint, including pairwise comparison. | Optional. |
| `--judge-api-key` | `ABEVAL_JUDGE_API_KEY` | Local suite-level judge credential. | Optional. |
| `--[no-]insecure-ssl` | `ABEVAL_INSECURE_SSL` | `false`; opt in to the legacy TLS bypass for evaluation HTTP clients. Kubernetes API TLS stays verified. | Optional. |

Review, trial execution, and evaluation judging are separate model operations.
Tier 2 agents and judges need their provider credentials; the endpoint/key flags
are optional overrides of provider configuration and workload Secret settings.
Pairwise submission reviews include the resolved control configuration and a
unified diff for treatment when shorter than the full treatment YAML. Both
trial arms still run with their complete resolved configurations. The reviewer
samples the first three cases in name order. AEH executes the entire dataset.

Both advisory reviews allow up to 16,384 completion tokens per request. The
client uses a 240-second timeout and retries transient API errors once.
A truncated response is recorded as an error without resending the prompt.

For an OpenAI-compatible gateway, review and suite-level judge URLs normally end
in `/v1`; Claude's Anthropic-compatible agent URL normally uses the gateway root.
Use environment variables for credentials so they do not appear in command history.

### Tier 2 workload and AEH

| Flag | Environment variable | Default / meaning | Required? |
|---|---|---|---|
| `--kubeconfig` | `ABEVAL_KUBECONFIG` | Explicit workload kubeconfig; otherwise in-cluster credentials or the default kubeconfig. | Optional. |
| `--kube-context` | `ABEVAL_KUBE_CONTEXT` | Selected kubeconfig's current context unless overridden; does not change the user's config. | Optional. |
| `--namespace` | `ABEVAL_NAMESPACE` | Kubeconfig context namespace or in-cluster namespace, then `default`. | Optional. |
| `--credentials-secret` | `ABEVAL_CREDENTIALS_SECRET` | `llm-credentials`; an existing Secret in the workload namespace. | Optional. |
| `--trial-image` | `ABEVAL_TRIAL_IMAGE` | No default; supply a cluster-pullable trial image, preferably pinned by digest. | When Tier 2 is selected. |
| `--n-concurrent` | `ABEVAL_N_CONCURRENT` | `1`; maximum AEH trial cases running concurrently. Must be at least `1`; cluster capacity should match the requested concurrency. | Optional. |
| `--aeh-root` | `ABEVAL_AEH_ROOT` | Complete AEH source installation; discover an installed source distribution or the managed cache. | Optional. |
| `--aeh-python` | `ABEVAL_AEH_PYTHON` | Installation's sibling `.venv/bin/python` if present, otherwise the CLI's interpreter. | Optional. |
| `--score-script` | `ABEVAL_SCORE_SCRIPT` | External AEH installation's `score.py`; override for pairwise aggregation. | Optional. |

The workload backend is Kubernetes. Older launchers can still pass
`--backend kubernetes` or `ABEVAL_BACKEND=kubernetes`.
`doctor --offline` checks the selected AEH interpreter, the local Kubernetes
client, and required configuration. It skips cluster calls.

The workload Secret uses native SDK names, such as `ANTHROPIC_API_KEY` and
`OPENAI_API_KEY`, plus endpoint settings as needed. Local credentials are not
copied into it. Mock server configuration comes from submission fixtures;
only fixture-backed MCP servers are registered in trials.

<details>
<summary>Existing environment aliases</summary>

These aliases apply to workflow commands when the corresponding flag and
`ABEVAL_*` variable are unset. Where multiple aliases are listed, the first set
value wins.

| Setting | Aliases (in precedence order) |
|---|---|
| `ABEVAL_REVISION` | `SUBMISSION_REVISION` |
| `ABEVAL_KUBECONFIG` | `KUBECONFIG` |
| `ABEVAL_NAMESPACE` | `AGENT_EVAL_K8S_NAMESPACE` |
| `ABEVAL_CREDENTIALS_SECRET` | `AGENT_EVAL_K8S_CREDENTIALS_SECRET` |
| `ABEVAL_TRIAL_IMAGE` | `AEH_IMAGE` |
| `ABEVAL_SCORE_SCRIPT` | `AEH_SCORE_PY` |
| `ABEVAL_LLM_BASE_URL` | `LLM_BASE_URL`, `LLM_API_BASE` |
| `ABEVAL_LLM_MODEL` | `LLM_MODEL` |
| `ABEVAL_LLM_API_KEY` | `LLM_API_KEY` |
| `ABEVAL_AGENT_BASE_URL` | `ANTHROPIC_BASE_URL` |
| `ABEVAL_AGENT_API_KEY` | `ANTHROPIC_API_KEY`, `OPENAI_API_KEY` |
| `ABEVAL_JUDGE_BASE_URL` | `OPENAI_BASE_URL` |
| `ABEVAL_JUDGE_API_KEY` | `OPENAI_API_KEY` |
| `ABEVAL_INSECURE_SSL` | `AEH_INSECURE_SSL` |
</details>

<details>
<summary>Environment-only settings and upstream configuration</summary>

| Variable | Purpose |
|---|---|
| `XDG_CACHE_HOME` | Parent of the managed AEH cache; defaults to `~/.cache`. |
| `OTEL_EXPORTER_OTLP_ENDPOINT` | Enable OTLP/gRPC tracing for `run`, `batch`, `phase` and `report`; install the `observability` extra. |
| `OTEL_SERVICE_NAME` | Trace service name; default `abevalflow`. |
| `AGENT_EVAL_K8S_SERVICE_ACCOUNT` | Native AEH trial service account; useful for image-pull credentials. No CLI flag. |
| `SSL_CERT_FILE` | Trusted CA bundle for Python clients; must exist in each process/container using it. |
| `NODE_EXTRA_CA_CERTS` | Additional CA bundle for the trial's Node/Claude process. |

Other AEH/provider settings belong to the installed upstream runtime. The CLI
passes the orchestrator environment to AEH; this does not copy all host variables
into trial pods. Supply pod credentials and CA paths through the workload Secret
and image/task inputs. The CLI sets `AGENT_EVAL_RUNS_DIR` for report collection
and `AGENT_EVAL_K8S_KEEP_RUN=0` for trial cleanup; these are not user overrides.
Kubernetes service discovery variables are supplied by Kubernetes automatically.

</details>

## Existing runs and exit codes

`phase` and `report` load the configuration saved in `--run-dir` and refresh
model credentials from the current environment. Use the version that created
the run. CLI 0.8 removes the publication command and storage options.

JSON results go to stdout and diagnostics go to stderr. The exit status covers
the entire run, including failures from earlier phases.

| Code | Meaning |
|---|---|
| `0` | Success. |
| `1` | Blocking policy findings. |
| `2` | Invalid invocation or configuration. |
| `3` | Required runtime failure. |
| `130` | Interrupted execution. Partial evidence is retained. |

## Sequential batch commands

`abeval batch` accepts the same runtime, tier and review flags as
`abeval run`, plus required `--skill-ids` followed by zero or more unique catalog
IDs. Do not combine it with a positional skill, `--skill-id`, or `--submission`.
Each skill discovers its own submission and calls the existing workflow once.
`--timeout-retries` / `ABEVAL_TIMEOUT_RETRIES` selects 0–5 additional AEH arm
attempts after a command or native trial timeout (default 1). Other failures are
not retried. `--command-timeout` remains the per-external-command deadline.
Retry evidence is retained; scans/reviews/reporting are not repeated.
Unconfirmed workload cleanup stops the batch rather than starting more trials.

```sh
REVISION=$(git rev-parse HEAD)
abeval batch --source . --tiers 1,2 \
  --trial-image "$ABEVAL_TRIAL_IMAGE" --revision "$REVISION" \
  --output /workspace/batch --skill-ids rh-sre/cve-validation rh-sre/cve-impact
abeval batch-package --batch-dir /workspace/batch
abeval batch-results --batch-dir /workspace/batch --revision "$REVISION" \
  --tiers 1,2 --results-dir /workspace/results \
  --skill-ids rh-sre/cve-validation rh-sre/cve-impact
```

CLI 0.8 accepts `--persist ''` on `batch` and `batch-results` for compatibility
with Task 4. Omit it in new local commands. Nonempty destinations fail.
For Component evidence, pass the [manifest and image arguments](konflux-integration-guide.md#from-a-prepared-package-to-signed-evidence).
Konflux attaches the archive between packaging and result emission. The result
includes a compact score projection and the digest of the detailed report.
When configured, the separate publication scenario verifies the attestation before reading
the detailed observations, including uplift. See [Component scores](component-score-evidence.md).

`batch-package` archives batch.json plus every available skill's run.json and
reports. `batch-results` validates revision, selection, completed child evidence
and tiers, writes `summary.json`, and emits standard
Konflux result files. It gates Tier 1 and requested OCI attachment; Tier 2 remains
informational. Missing or malformed selected evidence is ERROR. Large per-skill
outcomes stay in the summary, not Tekton result arrays. Registry attachment is
performed by Konflux and supplied as an attachment receipt. Report-only consumers
may select `--fail-on-non-success false`; the default is true.

Batch exit codes are 0 (all workflows passed), 1 (completed policy failure),
2 (invalid batch options), 3 (runtime/item failure), or 130 (interruption).
The shared task finalizes evidence after nonzero batch exit and applies its
separate Tier 1/OCI attachment gates. Configuration errors are isolated per skill.
