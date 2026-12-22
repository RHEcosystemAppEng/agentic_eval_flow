# Integrate the evaluator with a Konflux Component

Use `skill-evaluator` for the CLI and [its two images](images.md#ci).
The [shared catalog](https://github.com/RHEcosystemAppEng/konflux-ai5-evaluation/blob/main/README.md) maintains the reusable Pipeline and Tasks.
The consuming [GitHub PR](https://github.com/RHEcosystemAppEng/agentic-plugins/blob/9fe17c24c1dfd4063ea8dad32af22f0a02d540b8/.tekton/rh-sre-pull-request.yaml) and
[push](https://github.com/RHEcosystemAppEng/agentic-plugins/blob/9fe17c24c1dfd4063ea8dad32af22f0a02d540b8/.tekton/rh-sre-push.yaml) definitions select exact digests.

## Model settings in the rh-sre push

| Work | Configuration | Credential location |
|---|---|---|
| Skill and submission reviews | `skill-review: 'true'`, `submission-review: 'on'` and `llm-model: rits/zai-org/glm-5-3` | Konflux review Secret |
| Agent | `models.skill` in the [control](https://github.com/RHEcosystemAppEng/agentic-plugins/blob/9fe17c24c1dfd4063ea8dad32af22f0a02d540b8/submissions/rh-sre/cve-validation/eval-control.yaml), inherited by [treatment](https://github.com/RHEcosystemAppEng/agentic-plugins/blob/9fe17c24c1dfd4063ea8dad32af22f0a02d540b8/submissions/rh-sre/cve-validation/eval-treatment.yaml) | Trial namespace provider Secret |
| Scoring and comparison | `models.judge` and per-judge settings in the profiles | Provider credentials in the execution environment for each judge |

The push leaves both agent and judge overrides unset. The profiles use GLM 5.3
with medium effort. The control loads the mock plugin. The treatment replaces
that directory with the full rh-sre plugin. Use the [pairwise walkthrough](https://github.com/RHEcosystemAppEng/agentic-plugins/blob/konflux-p02/docs/tier-2-pairwise.md)
to change one submission. See [model syntax](submission-formats.md#models-and-effort)
for the different agent and judge prefixes.

The PR runs Tier 1. For a matching push to `main`, the pinned
[selector](https://github.com/RHEcosystemAppEng/konflux-ai5-evaluation/blob/286a9d8f2b490841da9f75e8f3a2d4b19e7e5bde/task/check-pr-label/check-pr-label.yaml) resolves `auto` using the merged PR's `evaluate`
label. The pinned 0.4.2 Task returns `tiers` in plugin mode. Its separate
generic mode returns `has-label`. To select plugin mode, the build maps
Pipeline `git-url` to Task `source-url`.
[Check the consumer pin](https://github.com/RHEcosystemAppEng/agentic-plugins/blob/konflux-p02/docs/evaluation-pipelines.md#check-the-selector-bundle)
before upgrading. The CLI still receives only resolved tiers.

## From a prepared package to signed evidence

| Input from `plugin-component-build` | Used by `aeh-skill-eval` |
|---|---|
| `prepare-plugin.results.SCRIPT_ARTIFACT` | The Task restores the prepared source and reads `.konflux/package/manifest.json` there. |
| `prepare-plugin.results.SCRIPT_OUTPUT_ARRAY[*]` | Task parameter `changed-skills` carries **every packaged** `<plugin>/<skill>` ID, in order, into `abeval batch --skill-ids`. Path changes only select which Component builds. |
| `clone-repository.results.commit` and `select-evaluation-tiers.results.tiers` | `submission-revision` binds the batch to the clone. The Pipeline resolves `auto` before the CLI sees `1` or `1,2`. |
| `build-image-index.results.IMAGE_URL` and `IMAGE_DIGEST` | The Task passes both to packaging, attachment and result emission. `evaluation-image` runs the CLI. Pipeline `trial-image` becomes Task `aeh-image` for Tier 2. |

The Task uses a new `runs/<TaskRun>/` directory on the shared workspace. `abeval batch` creates `batch.json`, per-skill `runs/<index>/run.json` and reports. The following commands show the two CLI boundaries around the Task's OCI attachment. Use the Task-provided batch directory, restored source, built image, clone revision and resolved runtime settings. In this Bash example, `SKILL_IDS` is the ordered array supplied by preparation.

```bash
abeval batch-package --batch-dir "$ABEVAL_OUTPUT" \
  --component-manifest "$ABEVAL_SOURCE/.konflux/package/manifest.json" \
  --image-url "$IMAGE_URL" --image-digest "$IMAGE_DIGEST"

# The intervening Task step attaches reports.tar.gz and writes oci-attachment.json.
abeval batch-results --batch-dir "$ABEVAL_OUTPUT" --revision "$ABEVAL_REVISION" \
  --tiers "$EVALUATION_TIERS" --results-dir /tekton/results \
  --image-url "$IMAGE_URL" --image-digest "$IMAGE_DIGEST" \
  --artifact-file "$ABEVAL_OUTPUT/oci-attachment.json" --skill-ids "${SKILL_IDS[@]}"
```

`batch-package` checks source revision and inventory against the manifest and includes `component-evaluation.json` in `reports.tar.gz`. The Konflux step attaches the archive to the built image using artifact type `application/vnd.agentic-eval.batch-reports.v1` and returns the referrer digest. `batch-results` writes `summary.json` and bounded Task results. `PLUGIN_EVALUATION` includes the component identity, evidence hash and per-skill score projection. `skill-reports-ARTIFACT_OUTPUTS` identifies the archive. A report hash, a referrer digest and the built image digest each identify a different object. [Signed score formats and result limits](component-score-evidence.md)

Inspect `TEST_OUTPUT_TIER_A`, `TEST_OUTPUT_TIER_B`, `TEST_OUTPUT_PUBLICATION`, `TEST_OUTPUT` and `IMAGES_PROCESSED` on the TaskRun. The evaluator writes the same Tier 1 aggregate to Task `TEST_OUTPUT` and `TEST_OUTPUT_TIER_A`. Pipeline `TEST_OUTPUT` forwards the latter. The detailed reports retain individual findings. Unrequested Tier 2 is `SKIPPED`. The downstream verifier checks the archive, package and compact results before EC reads the signed provenance. See [CLI exit codes and batch commands](cli.md#existing-runs-and-exit-codes).

The [report walkthrough](https://github.com/RHEcosystemAppEng/agentic-plugins/blob/konflux-p02/docs/evaluation-pipelines.md#retrieve-the-reports)
shows how to recover one skill's evidence. The build reads Compass context.
Writing facts requires a separate [publication PipelineRun](https://github.com/RHEcosystemAppEng/konflux-ai5-evaluation/blob/main/pipelines/compass-publication/compass-publication.yaml) in a
configured scenario. It checks the signed build statement (attestation), retrieves the matching report and submits each skill’s facts to Compass. The GitHub rh-sre example leaves this disabled. [Check whether publication ran](https://github.com/RHEcosystemAppEng/agentic-plugins/blob/konflux-p02/docs/evaluation-pipelines.md#how-do-my-facts-reach-compass).

## Run a skill independently

With an installed CLI, start at the plugin source root and substitute a packaged skill ID in the plan and run commands.

```sh
abeval plan --source . --skill-id rh-sre/system-context --tiers 1
abeval run --source . --skill-id rh-sre/system-context --tiers 1
```

For Tier 2 use the pinned AEH installation, a workload kubeconfig, pullable trial image, workload credentials and the skill's submission. Use `abeval doctor` with the intended tiers and runtime settings before starting trials. [Model, credential and workload inputs](cli.md)

## Separate container phases

For integrations that invoke individual phases in separate containers, use a
shared run directory:

```sh
abeval init ./pack/skills/my-skill --source . --tiers 1,2 \
  --trial-image "$ABEVAL_TRIAL_IMAGE" --revision "$ABEVAL_REVISION" \
  --run-id "$PIPELINE_RUN_ID" --output /workspace/evaluation
abeval phase prepare --run-dir /workspace/evaluation
abeval phase structure --run-dir /workspace/evaluation
abeval phase security --run-dir /workspace/evaluation
abeval phase quality --run-dir /workspace/evaluation
abeval phase submission --run-dir /workspace/evaluation
abeval phase submission-review --if-selected --run-dir /workspace/evaluation
abeval phase evaluate --run-dir /workspace/evaluation
abeval phase report --run-dir /workspace/evaluation
```

Run only phases selected by `abeval plan`; for example, omit `submission-review`
when metadata disables it. All containers must mount the source and run directory
at their recorded absolute paths and supply the credentials needed by their
phase. Each phase container needs the application installed. Each phase records
evidence once.

Use `onError: continue` where needed to preserve reporting after
a failed check. The CLI retains dependency skips and failures in `run.json`;
its exit code describes the whole run, including earlier failed phases.

## Ownership and troubleshooting

* A missing skill or mismatched revision at packaging calls for comparing the prepared inventory and clone SHA with `batch.json`. Use a fresh output directory for another run.
* For a publication error, check the Task's `attach-oci-reports` and `emit-results` steps. `TEST_OUTPUT_PUBLICATION` covers the OCI receipt. Without a requested attachment it is `SKIPPED`.
* A missing score calls for checking the score contract, requested tiers, scanner availability and per-skill reports. Preserve unavailable values. The framework keeps the full evidence even when a market only requires a subset of checks.

Framework maintainers build the evaluator and trial images. Catalog maintainers test the Tekton Tasks and publish Task bundles. Source repository owners consume the approved digests in their PipelineRuns. The managed team maintains producer approvals, EC policies and releases. [Runtime image runbook](images.md) · [Shared Task catalog](https://github.com/RHEcosystemAppEng/konflux-ai5-evaluation/blob/main/README.md) · [Tenant runbook](https://gitlab.cee.redhat.com/ai5-marketplace/plugin-pipeline/-/blob/per-plugin-componnent/RUNBOOK.md)

## Migrating to CLI 0.8

With `plugin-component-build` 2.0.0 and `aeh-skill-eval` 4.0.0, include this
entry in `spec.params` for **both** consumer PipelineRuns.

```yaml
- name: persist
  value: ''
```

The Pipeline defaults to `postgres`. The Task forwards `--persist` to
`batch` and `batch-results`. CLI 0.8 accepts the empty value for compatibility
and rejects nonempty destinations. OCI attachment still uses the image URL
and digest. The evaluator needs no database, S3 or Compass publishing credentials.

A downstream database consumer should verify signed provenance, image subject,
source revision and evidence digest before using the compact scores or the
bound archive. Database ingestion is outside this workflow.
