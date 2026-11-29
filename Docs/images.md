# Image builds and releases

## Build and verify a runtime

From the framework root, use Python 3.12–3.14, uv, Make and Podman with a linux/amd64 builder. Set `IMAGE_REPOSITORY` to the registry repository you can publish to and `VERSION` to the chosen tag prefix. Use the same assignments for build and push.

```sh
uv sync --locked --extra dev --extra observability
make test
make agent-eval-harness IMAGE_REPOSITORY="$IMAGE_REPOSITORY" VERSION="$VERSION"
podman run --rm "${IMAGE_REPOSITORY}:${VERSION}-runner" abeval --version
```

Expect the test, coverage and Ruff checks to pass and the container to print the package version. If the trial changes too, run `make images` with the same assignments. A trial-only change uses `make aeh-trial`. Check the AEH revision and backport in both Containerfiles before carrying forward an older trial.

After review, authenticate to the registry and push the changed runtime. With skopeo, resolve the published tag and give the catalog and policy maintainers the source revision and full tag-and-digest reference.

```sh
make push-agent-eval-harness IMAGE_REPOSITORY="$IMAGE_REPOSITORY" VERSION="$VERSION"
skopeo inspect --format '{{.Digest}}' "docker://${IMAGE_REPOSITORY}:${VERSION}-runner"
```

For the trial, use `make push-aeh-trial` with the same assignments and inspect the `-trial` tag. The two runtimes may come from different builds. Record both resolved references. The [Makefile](../Makefile) also accepts `CONTAINER_ENGINE` and `PLATFORM` overrides.

| Build target | Tag suffix | Contents |
|---|---|---|
| `agent-eval-harness` | `runner` | Complete evaluation CLI with included scanners, storage/model clients, and the pinned AEH runtime. |
| `aeh-trial` | `trial` | Claude Code, native AEH verifier, and stdio mock MCP executable. |

Resulting tags use `<repository>:<version>-<suffix>`. `make push-agent-eval-harness`
pushes the CLI image; `make push-aeh-trial` pushes the trial image. Push the images you need
and configure consumers with immutable digests. The local CLI selects the trial
image with `--trial-image`. For local Podman/Docker scanning, set
`--security-image` and `--quality-image` to your published evaluation image;
both flags can use the same reference. No scanner image is selected implicitly.

## Telco v5.1 runtime pins

Both `rh-telco` PipelineRuns on `ai-sandbox` branch `fix/rh-telco-v5.1-streaming-digest` use the following references at commit `e40de6604ff565614c183d2e968da3c7c737693d`. Each row identifies the repository, tag and immutable manifest digest. [Pull request invocation](https://github.com/nemerna/ai-sandbox/blob/e40de6604ff565614c183d2e968da3c7c737693d/.tekton/rh-telco-pull_request.yaml) · [Push invocation](https://github.com/nemerna/ai-sandbox/blob/e40de6604ff565614c183d2e968da3c7c737693d/.tekton/rh-telco-push.yaml)

| Pipeline parameter | Image reference |
|---|---|
| `evaluation-image` | `quay.io/ecosystem-appeng/agent-eval-harness:v5.1-runner@sha256:2ad555cf14f959f160f74b69ea6450c51b161c656814f447025f308d8600e9e5` |
| `trial-image` | `quay.io/ecosystem-appeng/agent-eval-harness:v5.1-trial@sha256:63f467d1d63ad827abe2dd19da59c5af6e4a2af8e9235be6b154bb92dddf2249` |

`v5.1` is the image release tag prefix. The Python distribution `abevalflow` in the runner's release source is version `0.7.1`. Run `abeval --version` inside the pinned runner to inspect the installed CLI. Both images use AEH `v1.57.1` with the packaged judge backport. The runner orchestrates Harbor trials and the final comparison. The trial image executes the agent and per-case verifier. [Package metadata](../pyproject.toml) · [Telco model and tier settings](konflux-integration-guide.md)

When rolling out a replacement, give the team maintaining the source PipelineRuns both full image references. Coordinate approval of the corresponding evaluator and trial digests with the managed policy owners. [Managed producer contract](https://gitlab.cee.redhat.com/ai5-marketplace/plugin-pipeline/-/blob/per-plugin-componnent/docs/CONSUMER-CONTRACT.md)

## Historical releases

Release `v1.0.6-runner` contains CLI `0.5.1` with the consolidated HTML report.
It uses the existing `v1.0.2-trial` image.

Release `v1.0.5-runner` adds explicit score breakdowns, absolute treatment reward
gates, and Compass publishing through the existing opt-in TLS verification bypass.
It uses the existing `v1.0.2-trial` image.

Release `v1.0.4-runner` contains CLI `0.5.0`, including PostgreSQL evidence schema
v2, plugin summaries, aspect-level scores with component drill-down, and uploaded
report references. It retains Harbor `0.25.0`, sequential batches, and explicit
TLS configuration. Use it with the existing `v1.0.2-trial`, which includes the
opt-in Python TLS hook for upstream judges. PostgreSQL publication requires a
fresh schema v2 database; see
[persistence](persistence.md). Skill loading, fixtures, and evaluation definitions
are unchanged.

## Dependency ownership

The evaluation image exports its scanner, runner, model, storage, and tracing
dependencies from `uv.lock`, installs those exact versions, then installs the CLI.
Harbor and the Kubernetes client orchestrate trials. Local installs and the
evaluation image use the same scanner packages.
The trial image contains upstream AEH's verifier/scoring code, Claude Code, and
the mock MCP server. Harbor transfers cases and skills into trial pods.

Cisco Skill Scanner `2.3.1` and harness-eval `8.0.1` are pinned application
dependencies. Both are installed unchanged. Cisco natively supports the standard
space-separated `allowed-tools` declaration. Scanner regression tests exercise
declared and undeclared tools through a complete local Tier 1 run.
CLI 0.7.1 supplies an internal quality adapter to preserve the report and security-rule
contract after upstream removed its submission command. Quality scanner images
must contain this adapter; see [scanner upgrade compatibility](scanner-upgrade.md).

Both AEH images install the complete AEH release `v1.57.1`, pinned to commit
`8a15a8b687b5561903827805eaae8b438bde9954`. Both images and the local
runtime installer apply the same
[judge backport](../abevalflow/execution/aeh-v1.57.1-judge.patch). The backport
normalizes Harbor traces, supports a per-judge completion budget, and records
truncated tool verdicts as judge errors. Revalidate the patch when changing the
base revision. The local installer includes the patch checksum in its cache
key. Each image retains the complete AEH checkout, including its templates,
skills, and license, and installs it editable.

The mock server uses commit `f68734ac68e504f4856c7a1d25e01919b95b3bb7`.
`MOCK_SHA` requires a full commit SHA. Claude Code is pinned through
`CLAUDE_CODE_VERSION` in the trial Containerfile.

MCP servers are declared through native Harbor task configuration. No loader,
subprocess, or HTTP-client monkeypatches are installed. Workload Secrets must
use SDK variable names, and internal endpoints must have trusted certificates.
See [THIRD_PARTY_NOTICES.md](../THIRD_PARTY_NOTICES.md).

All runtime images use an unprivileged user and writable group-0 directories
for OpenShift arbitrary UIDs. Task dependencies are installed during the build;
steps do not install Python packages during evaluation.

## CI

GitHub CI runs the Python checks and builds both Containerfiles. The existing
Konflux `.tekton/agent-eval-harness-{push,pull-request}.yaml` definitions build
the orchestrator component using the package's AEH pin. The trial component
uses its Containerfile with the same repository-root build context. Component
registrations and registry credentials belong to the deployment environment.
