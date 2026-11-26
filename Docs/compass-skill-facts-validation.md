# Compass AI Skill Scorecard evidence

The evaluator publishes additional observations from the Tier 1 validators and
scanners, optional LLM skill review, and Tier 2 AEH reports. The existing Compass
checks still apply 60/100 and 90/100 to the same Cisco score for basic and
advanced security. `skillmd-security-scan` is a separate score from `harness-eval`.
It is available for a Compass rule to consume after the rule owner agrees on
the scanner and threshold. The signed Component score contract includes the four
existing values, the Skillsaw finding count, and the SkillSpector risk score.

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

Each fact includes its source and run identity. Missing evidence publishes
`available: false`. Scanner-derived facts that depend on the `harness-eval`
rules require a completed, unsuppressed scan that reports those rules as run.

The existing `foundational`, `trusted`, and `certified` facts also carry
individual certification results in `data.checks`, including submission
metadata schema validation and evaluation asset presence when selected in the
certification profile. Catalog fields and package provenance have their own
validation paths.

## Read a failed evaluation task

The `evaluate` log identifies the skill, run, phase, status, verdict, and
artifact names. Tier 1 scan entries show exit codes or finding counts and rule
IDs. Tier 2 entries include the measured score and threshold, failed cases or
checks, judge errors, and the AEH arm when execution fails. Publication entries
identify the destination and failed Compass fact references. `summary.json`
keeps per-skill failure reasons. `runs/*/run.json` and `reports/` contain the
corresponding evidence and per-case detail.

## Original six-check alignment (2026-11-05)

The evaluator now publishes six explicit facts for Compass Stage's existing
`ai-skill-quality` track. The track keeps its check IDs; its check rules read
`$.value` and require `$.available == true`. Numeric thresholds use inclusive
comparisons on a 0–100 scale.

| Check / fact reference suffix | Source | cve-impact replay | Compass requirement | Result |
|---|---|---|---|---|
| `valid-skill-structure` | Dedicated structure validation | `true` | `true` | Passed |
| `basic-security-validation` | `security_scan_score_100` | 90.0 | >= 60 | Passed |
| `content-quality-review` | `quality_scan_score_100` | 86.0 | >= 60 | Passed |
| `advanced-security-validation` | `security_scan_score_100` | 90.0 | >= 90 | Passed |
| `instruction-quality` | `quality_scan_score_100` | 86.0 | >= 70 | Passed |
| `enterprise-behavioral-evaluation` | `behavior_score_100` | 85.0 | >= 50 | Passed |

Fact references use the submission's configured prefix; this deployment uses
`ai5-marketplace:default/`. The replay entity was
`airesource:ai5-marketplace/cve-impact`.

## What changed

The former structure rule read `skill-structure-validation` at `$.valid`, while
the evaluator published `valid-skill-structure` at `$.passed`. Advanced security
read the obsolete `security_skillmd-scanner` fact. Content quality read the LLM
submission review rather than the quality scan in the database scorecard.
Instruction quality checked the scanner's boolean gate verdict. Behavior read
the evaluation gate score, which can have a different meaning in pairwise runs.

The updated rules consume dedicated fact identities and explicit scalar values.
Basic and advanced security share a source score with different thresholds.
Content and instruction quality share the quality scan score; there is no
separate instruction scoring evaluator today. Behavior reads the treatment mean
reward used by the database's `behavior_score_100`, rather than the pairwise win
rate. Numeric scores use the database view's one-decimal rounding convention.

Every fact records its source, availability, evaluation run, source revision,
and evaluation time. `available` is an evidence flag, not a pass/fail verdict:
a measured score of 40 is available even when below a threshold. Missing numeric
evidence publishes `value: null, available: false` to replace stale values.
Structure always publishes a boolean; unavailable structure evidence has
`value: false, available: false`.

All fact requests now set `cache: true`. The live experiment confirmed that an
uncached HTTP 200 submission did not leave facts available for a later explicit
check execution. Cached submissions resolved correctly.

Existing gate facts (`passed` and 0–1 `score`), certification level facts, and the
certification summary continue to be published. The six track rules now use the
explicit skill facts. Per-fact publication outcomes are saved in
`scorecard.json` under `skill_fact_push_results`.

## Verification

This was a replay of real database evidence, not a new evaluation. The source
was the latest `cve-impact` scorecard for run
`rh-sre-on-push-6d9k8-evaluate-skill-b1564a9c19fb1fc7`, completed on
2026-11-04 at 15:25:31 UTC. The database was only read. Its pairwise win rate was
50.0, while `behavior_score_100` was 85.0; Compass correctly resolved 85.0.

The new fact builder generated the replay payload from that run's saved check
and score data. The payload was marked `publication_mode: database-replay` and
retained the original run, revision, and evaluation time. All six check rules
were updated in Compass Stage. Their subsequent execution and saved `/results`
responses both showed all six passing, with each `resolvedFactValue` matching
the table above.

Regression coverage compares HTTP fact payloads with the persisted
`latest_skill_scorecards` view, distinguishes behavior from pairwise scores,
checks unavailable evidence and publication failures, and ensures the checked-in
Compass rules reference the emitted fact identities and fields.

## Next real evaluation

The shared score builder also feeds the new
[signed Component score evidence](component-score-evidence.md). Compass and
attestation values now come from the same in-process observations; PR builds
produce the evidence even when fact publication is disabled.

The source changes are local and uncommitted. Rebuild the evaluator runner image
from these changes and update its pinned digest before the next real pipeline
evaluation. The six live Compass check rules are shared: other skills need a
publication from the updated evaluator before their new facts can be resolved.

The rule definitions are in
[compass-skill-checks.yaml](examples/compass-skill-checks.yaml). The full payload
and publication contract is documented in [persistence.md](persistence.md#compass-facts).
