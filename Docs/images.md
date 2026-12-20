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
| `agent-eval-harness` | `runner` | Complete evaluation CLI with included scanners, model clients, and the pinned AEH runtime. |
| `aeh-trial` | `trial` | Claude Code, native AEH verifier, and stdio mock MCP executable. |

Resulting tags use `<repository>:<version>-<suffix>`. `make push-agent-eval-harness`
pushes the CLI image; `make push-aeh-trial` pushes the trial image. Push the images you need
and configure consumers with immutable digests. The local CLI selects the trial
image with `--trial-image`. For local Podman/Docker scanning, set
`--security-image` and `--quality-image` to your published evaluation image;
both flags can use the same reference. No scanner image is selected implicitly.

## rh-sre v10 runtime pins

These linux/amd64 images pair CLI 0.8.0 with AEH 1.73.0. Both rh-sre events use the same pinned values.

| Input | Image |
|---|---|
| `evaluation-image` | `quay.io/ecosystem-appeng/konflux-skill-evaluation/aeh-skill-eval:v10-runner@sha256:018633775aac7dd6899ed3bb0e76f2b0ddaedffda5a563a424f04b1ee5544d23` |
| `trial-image` | `quay.io/ecosystem-appeng/konflux-skill-evaluation/aeh-skill-eval:v10-trial@sha256:7b8c07fcb9c642cffe6364e151d732c8c0307b3069a1ab1540c743831a6d303a` |

## Telco v5.2 runtime pins

Both `rh-telco` PipelineRuns on `ai-sandbox` use the following references at commit `9aaa69898020dadbc1a0c7dda5f2c2375b85f74b`. Each row identifies the repository, tag and immutable manifest digest. [Pull request invocation](https://github.com/openshift-kni/ai-sandbox/blob/9aaa69898020dadbc1a0c7dda5f2c2375b85f74b/.tekton/rh-telco-pull_request.yaml) · [Push invocation](https://github.com/openshift-kni/ai-sandbox/blob/9aaa69898020dadbc1a0c7dda5f2c2375b85f74b/.tekton/rh-telco-push.yaml)

| Pipeline parameter | Image reference |
|---|---|
| `evaluation-image` | `quay.io/ecosystem-appeng/agent-eval-harness:v5.2-runner@sha256:5f02a073a08fed87a7293d418d2f066686937d25a92beed8bc63d5ca156be584` |
| `trial-image` | `quay.io/ecosystem-appeng/agent-eval-harness:v5.2-trial@sha256:a7c77f9ee17ba5ab0424308bc531b79804c81e99c189ac3c0b72902232804b65` |

`v5.2` identifies the published images. These pins identify the Telco rollout referenced above. Build a new runner to pick up later CLI changes. Run `abeval --version` inside the pinned runner to inspect the installed CLI. Both images use AEH `v1.57.1` with the packaged judge backport. The runner orchestrates Harbor trials and the final comparison. The trial image executes the agent and per-case verifier. [Package metadata](../pyproject.toml) · [Telco model and tier settings](konflux-integration-guide.md)

When rolling out a replacement, give the team maintaining the source PipelineRuns both full image references. Coordinate approval of the corresponding evaluator and trial digests with the managed policy owners. [Managed producer contract](https://gitlab.cee.redhat.com/ai5-marketplace/plugin-pipeline/-/blob/per-plugin-componnent/docs/CONSUMER-CONTRACT.md)

## Historical releases

Release `v1.0.6-runner` contains CLI `0.5.1` with the consolidated HTML report.
It uses the existing `v1.0.2-trial` image.

Release `v1.0.5-runner` added explicit score breakdowns and absolute treatment reward gates.
It uses the existing `v1.0.2-trial` image.

## Dependency ownership

The evaluation image exports its scanner, runner, model and tracing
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

The CLI 0.8.0 Containerfiles and local installer pin [AEH v1.73.0](https://github.com/fullsend-ai/agent-eval-harness/releases/tag/v1.73.0)
at `56c620bae0abe89a19833abb73ad053b8a5e5797`. Build and pin a matching
runner and trial image before enabling inherited profiles in CI. The published
v5.2 digests above predate this support.

Both images and the local installer apply the same
[judge compatibility patch](../abevalflow/execution/aeh-v1.73.0-judge.patch).
It renders shared case inputs and annotations for both comparison orders,
normalizes tool and response traces, preserves RITS effort and judge budgets,
and records truncated tool verdicts as judge errors. It also carries per-case
verifier rewards and judge errors into the AEH summary so the CLI can use the
native scores. Revalidate the patch when changing the base revision. The local installer includes the patch checksum in its cache
key. Each image retains the complete AEH checkout, including its templates,
skills, and license, and installs it editable.

The mock server uses commit `f68734ac68e504f4856c7a1d25e01919b95b3bb7`.
`MOCK_SHA` requires a full commit SHA. Claude Code is pinned through
`CLAUDE_CODE_VERSION` in the trial Containerfile.

MCP servers are declared through native Harbor task configuration.
Workload Secrets use SDK variable names. Certificate verification is enabled
by default. The trial image includes the opt-in Python TLS compatibility
hook. See [TLS configuration](../README.md#local-orchestration-with-remote-trials).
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
