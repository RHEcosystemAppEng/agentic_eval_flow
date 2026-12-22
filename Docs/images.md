# Image builds and releases

The [Konflux builds](#ci) on `skill-evaluator` supply the two **evaluation** images used by rh-sre.
The runner image contains the evaluator and [Agent Eval Harness (AEH) v1.73.0](https://github.com/fullsend-ai/agent-eval-harness/tree/v1.73.0). The trial image supplies the environment where the agent works on a case.

For packaging, evidence verification, catalog reads and optional Compass publication, use the [plugin tools image](https://github.com/RHEcosystemAppEng/konflux-ai5-evaluation/blob/d557aa69710c0bfe1775566d5333ab481355f8b3/docs/onboarding.md#choose-the-plugin-tools-image). Changing that image leaves the runner and trial images unchanged.
Start with [the consumer pins](#read-the-consumer-pins) to reproduce a run.
The Make targets below are for local builds and manual publication.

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

## Read the consumer pins

From the GitHub plugin checkout, use Mike Farah's `yq` v4 to read the
[PR](https://github.com/RHEcosystemAppEng/agentic-plugins/blob/9fe17c24c1dfd4063ea8dad32af22f0a02d540b8/.tekton/rh-sre-pull-request.yaml) and [push](https://github.com/RHEcosystemAppEng/agentic-plugins/blob/9fe17c24c1dfd4063ea8dad32af22f0a02d540b8/.tekton/rh-sre-push.yaml)
parameters. Each line prints a role and its immutable pullspec.

```sh
for file in .tekton/rh-sre-pull-request.yaml .tekton/rh-sre-push.yaml; do
  echo "$file"
  yq -er '.spec.params[] | select(.name == "evaluation-image" or .name == "trial-image") |
    [.name, .value] | @tsv' "$file"
done
```

| Pipeline parameter | Konflux Component | Used where |
|---|---|---|
| `evaluation-image` | `skill-evaluator` | CLI, scanners, reviews, Harbor orchestration and evidence packaging on Konflux |
| `trial-image` | `claude-code-trial-environment` | Claude Code, fixtures and verifier on the workload cluster |

For a rollout, collect each successful push build's `IMAGE_URL`, `IMAGE_DIGEST`
and source revision. Confirm that the runner and trial agree on AEH and its patch.
Check registry access from each cluster. Coordinate the new digests with the
[policy maintainers](https://gitlab.cee.redhat.com/ai5-marketplace/plugin-pipeline/-/blob/per-plugin-componnent/docs/MAINTAINING.md) and update both PipelineRuns.
Validate a submission with the candidate runner and run a pairwise smoke test
before relying on a new combination. Compare the build's resolved images with
the approved digests when troubleshooting.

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
CLI 0.8 supplies an internal quality adapter to preserve the report and security-rule
contract after upstream removed its submission command. Quality scanner images
must contain this adapter; see [scanner upgrade compatibility](scanner-upgrade.md).

The CLI 0.8.0 Containerfiles and local installer pin [AEH v1.73.0](https://github.com/fullsend-ai/agent-eval-harness/releases/tag/v1.73.0)
at `56c620bae0abe89a19833abb73ad053b8a5e5797`. Build and pin a matching
runner and trial image before enabling inherited profiles in CI.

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

Konflux watches `skill-evaluator` for the two Components.

| Component | Pull request | Push | Build input |
|---|---|---|---|
| Runner | [PR](../.tekton/skill-evaluator-pull-request.yaml) | [Push](../.tekton/skill-evaluator-push.yaml) | [Runner Containerfile](../containers/agent-eval-harness/Containerfile) |
| Trial | [PR](../.tekton/claude-code-trial-environment-pull-request.yaml) | [Push](../.tekton/claude-code-trial-environment-push.yaml) | [Trial Containerfile](../containers/aeh-trial/Containerfile) |

The trial definitions filter changes to `containers/aeh-trial/` or the
corresponding PipelineRun file. A change only to the shared judge patch can
therefore trigger the runner alone. Check the trial build explicitly when a
shared dependency changes. The separate [GitHub image workflow](../.github/workflows/images.yml)
runs for pull requests, pushes to `main` and manual dispatch.
