# Compass AI Skill Scorecard evidence

The evaluator records observations from the Tier 1 validators and
scanners, optional LLM skill review, and Tier 2 AEH reports. The existing Compass
checks still apply 60/100 and 90/100 to the same Cisco score for basic and
advanced security. `skillmd-security-scan` is a separate score from `harness-eval`.
It is available for a Compass rule to consume after the rule owner agrees on
the scanner and threshold. The signed Component score contract includes the four
existing values, the Skillsaw finding count, and the SkillSpector risk score.

A fact is a recorded observation about a skill. The evaluator stores facts in the report archive. The [publication PipelineRun](https://github.com/RHEcosystemAppEng/konflux-ai5-evaluation/blob/main/pipelines/compass-publication/compass-publication.yaml) uses the signed build attestation to locate and verify the report before sending facts to Compass. See [signed Component skill scores](component-score-evidence.md) and [how to trace a fact](https://github.com/RHEcosystemAppEng/agentic-plugins/blob/konflux-p02/docs/evaluation-pipelines.md#how-do-my-facts-reach-compass).
The table identifies evidence gaps as well as available observations.

The row numbers below refer to the [AI Skill Scorecard](https://docs.google.com/spreadsheets/d/1wsvAftNIdVXqGQXNXYHgd-gcZOpvXm1nebTP7jVK0dU/edit?gid=1245265869#gid=1245265869).

| Row | Check | Evaluator evidence and remaining requirement |
|---|---|---|
| 2 | Compass registration and active owner | Compass owns the catalog and owner check. |
| 3 | Valid skill structure | Existing `valid-skill-structure`. |
| 4–7 | Credentials and entitlements, risk, dependencies, type and audience | Use the catalog schema once these fields and allowed values are agreed. `allowed-tools-declared` is a separate observation about SKILL.md frontmatter. |
| 8 | Signed build provenance | Konflux and provenance verification own this check. |
| 9 | No secrets in skill or bundled assets | `cisco-hardcoded-secret-scan` reports detections in Cisco's static scan scope. Full package coverage needs a package-level secret scan. |
| 10 | Basic security validation | Existing `basic-security-validation` from Cisco. |
| 11 | Skillsaw advanced security validation | `skillsaw-security-validation` reports the highest finding severity and counts by rule and severity. Compass sets the pass condition. |
| 12 | SkillSpector advanced security validation | `skillspector-security-validation` reports the static risk score and recommendation, the risk severity, and the highest active finding severity with counts. Suppressed findings are counted separately. Incomplete scans are unavailable. Compass sets the pass condition. |
| 13 | No guardrail-override instructions | `guardrail-override-scan` reports the existing coercive-override rule. Semantic review needs additional evidence. |
| 14 | Bundled script input and output schemas | Needs a schema and enforcement contract for shipped scripts. |
| 15 | Content quality review | Existing static `content-quality-review`. `llm-skill-content-review` exposes the optional single LLM review score. The sheet's two-model, five-repeat protocol needs its own configuration. |
| 16 | Metadata and body context budgets | `context-cost-within-budget` reports separate 100-token metadata and 5,000-token body budgets with counts and tokenizer. Air-gapped runs can report the existing `chars/4` estimate. |
| 17 | Performance uplift over a no-skill baseline | `pairwise-performance-uplift` is the pass-rate delta in percentage points when both arms score the same cases. Baseline identity, two-model repeats, and the threshold need agreement. |
| 18 | Vulnerability and malware scan of packaged executables | Needs a package scanner that covers both vulnerabilities and malware signatures. |
| 19 | Evaluation dataset standard | `aeh-case-input-validation` reports the number of `cases/` directories checked and whether each has an `input.yaml` mapping. `aeh-submission-validation` reports the overall AEH submission check. A dataset policy verdict needs the published minimum size, coverage, provenance, license and negative-case criteria. |
| 20 | License on approved list | `skill-license-declared` checks the existing Apache-2.0 requirement in SKILL.md. Bundle licensing and attribution need package evidence. |
| 21 | Hidden Unicode or obfuscation | `instruction-obfuscation-scan` covers the existing instruction rule. `cisco-hidden-unicode-scan` exposes hidden Unicode and homoglyph findings within Cisco's static scan scope. Whole-package coverage still needs evidence. |
| 22 | No writes to agent configuration, memory or hooks | `host-persistence-scan` covers the existing stealth-persistence rule. Writes outside that scope and approved exceptions need separate evidence. |
| 23 | `allowed-tools` declared | `allowed-tools-declared` checks for a space-delimited declaration or an explicit empty declaration. |
| 24 | Structure and lint | `valid-skill-structure` and `skill-markdown-lint` provide structure, frontmatter and local reference results. |
| 25–26 | Behavior and instruction quality | Existing behavior uses treatment mean reward. Existing instruction quality uses the static quality scan. Both need the sheet's repeat protocol for full coverage. |
| 27–29 | Red-team score and trigger precision and recall | Need a versioned red-team suite or labeled positive and negative prompts, observed activation, pinned models and repeats. |
| 30 | Dependency maturity | Compass or the aggregator needs current dependency verdicts. |
| 31 | Data-flow declaration | Needs a catalog schema for data and destinations. Accuracy needs review. |
| 32 | Bundled executable sandboxing | Needs attested evidence of the shipped runtime. The evaluation sandbox covers test execution. |
| 33–34 | Version pinning, deprecation and user guide | Need published versions and lifecycle or documentation references from the catalog. |
| 35 | Legal and open-source review | Owner attestation. |
| 36–38 | Change reverification, model stability and periodic audit | Require a post-release trigger, baseline, or review record. |
| 39–40 | Revocation and least privilege | Owner or reviewer attestation. |
| 41 | Trigger collision | Needs a catalog corpus and a calibrated misfire threshold. |

Each fact includes its source and run identity. Missing evidence records
`available: false`. Scanner-derived facts that depend on the `harness-eval`
rules require a completed, unsuppressed scan that reports those rules as run.

The evaluator's certification report records individual checks for
`foundational`, `trusted`, and `certified`, including submission metadata
validation and evaluation asset presence when selected in the profile. Catalog fields and package provenance have their own
validation paths.

## Read a failed evaluation task

The `evaluate` log identifies the skill, run, phase, status, verdict, and
artifact names. Tier 1 scan entries show exit codes or finding counts and rule
IDs. Tier 2 entries include the measured score and threshold, failed cases or
checks, judge errors, and the AEH arm when execution fails. `summary.json` keeps per-skill failure reasons. For a missing Compass fact, [check the separate publisher](https://github.com/RHEcosystemAppEng/agentic-plugins/blob/konflux-p02/docs/evaluation-pipelines.md#how-do-my-facts-reach-compass). Its `publish-compass` Task reports `facts_published` on success. `runs/*/run.json` and `reports/` contain the
corresponding evidence and per-case detail.
