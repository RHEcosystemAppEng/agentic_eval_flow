# Signed Component skill scores

Component evidence schema `2.0` records all skill facts in the OCI report.
`build_scorecard_facts` builds the records from the run evidence without a
database or Compass connection. PR builds also produce score evidence.
The compact result projects six distinct values for the eight policy checks below.

| Check ID | Source | Value type |
|---|---|---|
| `valid-skill-structure` | Dedicated structure validation | Boolean |
| `basic-security-validation` | `security_scan_score_100` | 0–100 |
| `content-quality-review` | `quality_scan_score_100` | 0–100 |
| `advanced-security-validation` | Same security score | 0–100 |
| `instruction-quality` | Same quality scan score | 0–100 |
| `enterprise-behavioral-evaluation` | `behavior_score_100` | 0–100 |
| `skillsaw-security-validation` | `skillsaw_finding_count` | Nonnegative integer |
| `skillspector-security-validation` | `skillspector_risk_score_100` | 0–100 risk score |

Numeric values round half up to one decimal place.
Behavior is 100 times the mean treatment reward, including in pairwise mode.
There is currently one security scan score and one quality scan score. Advanced
security and instruction quality apply their own thresholds to those sources.

Each `component-evaluation.json` evaluation has a `skill_facts` map containing
the full observations: `value`, `available`, `source`, `value_type`, check/schema
identity, run ID, source revision and evaluation time. Warning/failure verdicts
and existing behavioral metrics remain in the evidence. Scores are observations;
the managed market profile decides the passing thresholds.

Missing numeric evidence is `null, available: false`; a measured zero is
`0.0, available: true`. Structure remains Boolean and reports unavailable as
`false, available: false`. Scores from another run or revision are rejected.
An unrequested or unavailable behavior score is not taken from an older run.

## What the publisher needs

The evaluator writes 22 observations per skill. The post-build integration
scenario verifies the attestation and report digest, then adds registration
and ownership, declared dependencies and signed build provenance. Only that
scenario needs publishing credentials. [Follow a fact into Compass](https://github.com/RHEcosystemAppEng/agentic-plugins/blob/konflux-p02/docs/evaluation-pipelines.md#how-do-my-facts-reach-compass) to check the publisher’s result for a specific push.

Run both tiers and enable skill review to collect the model-based observations.
`pairwise-performance-uplift` is 100 times the treatment pass rate minus
100 times the control pass rate, in percentage points. The full report carries
this measurement. Single mode, missing scores, duplicate or mismatched cases
and incomplete coverage of the validated dataset leave it unavailable.
Skillsaw records whether it found issues and the finding count. SkillSpector
records risk only for a complete static scan. Each scanner has its own status.

### Why a win can give zero uplift

A case passes for uplift when its arm earns positive reward. With one treatment
win and one tie the [CLI preference rate](submission-formats.md#evaluation-policy)
is 50%. If both arms pass the same number of cases, uplift is **0 percentage
points**. A required Boolean check can zero the reward even when the judge
prefers the report. With six matched cases, moving from four passes to six
adds **33.3 percentage points**. Check the per-case rewards and errors before
interpreting either number. [Worked examples](https://github.com/RHEcosystemAppEng/agentic-plugins/blob/konflux-p02/docs/tier-2-pairwise.md#interpret-the-scores)

## Chains result and full archive

`TEST_OUTPUT` retains the standard Konflux execution result. The existing
declared `PLUGIN_EVALUATION` result contains the Component identity, source and
payload digests, full evidence hash, and this compact score projection:

```json
{
  "schema_version": "2.0",
  "score_contract": "compass-skill-values/v2",
  "score_columns": [
    "valid-skill-structure",
    "security_scan_score_100",
    "quality_scan_score_100",
    "behavior_score_100",
    "skillsaw_finding_count",
    "skillspector_risk_score_100"
  ],
  "skill_scores": {
    "rh-sre/cve-impact": [true, 90.0, 86.0, 85.0, 0, 42]
  }
}
```

The result still includes its existing identity/hash fields; the example above
shows only the score fields. Shared source scores are represented once instead
of duplicating values for the basic/advanced and content/instruction aliases.
`null` in a compact row denotes unavailable evidence. Full fact records,
including exact availability and provenance, stay in the hash-bound report.

Chains captures this declared task result in the existing build provenance
using the platform's configured
[SLSA provenance format](https://tekton.dev/docs/chains/slsa-provenance/).
The build verifier checks the report hash and package identity and compares the
inline values with the detailed observations before signing. Conforma verifies
provenance and uses the inline values for market decisions. The Compass publisher
also verifies the report before using the detailed observations. [Scorecard observation mapping](compass-skill-facts-validation.md)

The producer uses compact JSON and checks a portable
[task-result size budget](https://tekton.dev/docs/installation/additional-configs/#enabling-larger-results-using-sidecar-logs).
Oversized score maps fail explicitly; scores are never truncated or omitted.
The 13-skill real-report replay produced a 1,372-byte score result and 2,471 bytes
across result files. That replay is a test fixture, not new signed evidence.

## Market policy

Profiles use `required_skill_checks` with inclusive `minimum` values or an exact
Boolean `equals: true`. For the two new scanner measurements, profiles can use
an inclusive `maximum`. The existing profiles require their existing checks.
The internal profile requires structure, security >= 60 and
quality >= 60. Disabled Tier 2 markets additionally require advanced security
>= 90, instruction quality >= 70 and behavior >= 50.

Warnings are retained for review. A completed scanner with warnings can satisfy
a required score threshold. Scanner hard failures, execution errors, missing
observations, invalid types and wrong identities remain blocking. Required
behavior also needs completed execution, enough trials and zero trial errors;
its treatment score is authoritative over an authored/pairwise gate verdict.

Image/source/payload binding, complete skill coverage, provenance trust,
market opt-in, ownership, lifecycle, freshness and external SoundChecks remain
separate requirements. Only `redhat-only` readiness is active for this POC.

The four-value `compass-skill-values/v1` format remains valid for existing policy
checks. A policy that requires either new measurement needs a fresh build with
`v2` evidence and an available value for that measurement.
