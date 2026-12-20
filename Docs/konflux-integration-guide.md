# Integrate the evaluator with a Konflux Component

A Component build evaluates the whole plugin at the trusted clone's revision. The calling Pipeline selects the plugin, tiers, credentials and image digest. The CLI executes the batch, binds the results to the package and reports execution outcomes. Managed Enterprise Contract (EC) applies market requirements later.

The Telco reference is `ai-sandbox` commit `9aaa69898020dadbc1a0c7dda5f2c2375b85f74b`. Read `spec.pipelineRef.params` for the build Pipeline bundle, then `spec.params` for the Task bundles, images and runtime settings. For a past run, use its resolved digests. [Telco pull request](https://github.com/openshift-kni/ai-sandbox/blob/9aaa69898020dadbc1a0c7dda5f2c2375b85f74b/.tekton/rh-telco-pull_request.yaml) · [Telco push](https://github.com/openshift-kni/ai-sandbox/blob/9aaa69898020dadbc1a0c7dda5f2c2375b85f74b/.tekton/rh-telco-push.yaml) · [v5.2 runtime pins](images.md#telco-v52-runtime-pins)

## Model settings in the Telco push

At the reference commit the push sets `tiers: auto` and looks up the merged PR
on `https://github.com/openshift-kni/ai-sandbox` against branch `main`. The
`evaluate` label selects Tier 2, and the pull request invocation runs Tier 1.
The push configures GLM 5.3 for advisory reviews. The two submission files
configure DeepSeek V4.1 Flash at low effort for trial execution, per-case rubric
judges, and final pairwise judging. This setup leaves the Pipeline's trial and
judge model overrides empty so the submission settings take effect.
[Push parameters](https://github.com/openshift-kni/ai-sandbox/blob/9aaa69898020dadbc1a0c7dda5f2c2375b85f74b/.tekton/rh-telco-push.yaml) ·
[Control and treatment files](https://github.com/openshift-kni/ai-sandbox/tree/9aaa69898020dadbc1a0c7dda5f2c2375b85f74b/agentic-plugins/submissions/rh-telco/rds-policy-update) ·
[Submission settings](submission-formats.md)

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

A separate post-build Konflux scenario can verify the signed evidence and publish
the resulting facts to Compass. [Reference publication scenario](https://gitlab.cee.redhat.com/ai5-marketplace/agentic-plugins/-/blob/per-plugin-componnent/konflux/rh-sre-compass-publication.yaml)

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

Framework maintainers build the evaluator and trial images. Catalog maintainers test the Tekton Tasks and publish Task bundles. Source repository owners consume the approved digests in their PipelineRuns. The managed team maintains producer approvals, EC policies and releases. [Runtime image runbook](images.md) · [Shared Task catalog](https://github.com/RHEcosystemAppEng/konflux-ai5-evaluation/blob/per-plugin-componnent/README.md) · [Tenant runbook](https://gitlab.cee.redhat.com/ai5-marketplace/plugin-pipeline/-/blob/per-plugin-componnent/RUNBOOK.md)

## Migrating to CLI 0.8

The rh-sre v10 runner accepts the empty storage option passed by Task 4 on `batch` and `batch-results`. Nonempty destinations are rejected. Evaluation Task 5 and component Pipeline 3 remove that option.
Remove legacy storage params from consumers when switching bundles. On older bundles
whose push default enables a destination, keep the empty `persist` override until then.
The evaluator needs no database or object-store credentials. A future database
consumer should verify the image subject, source revision and evidence digest,
then use the compact scores or fetch the bound OCI reports for case-level detail.
