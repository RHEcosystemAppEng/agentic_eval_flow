# Run a Lightspeed evaluation

Install the [ABEvalFlow wheel](../README.md#install), then run `abeval evaluate`
from any directory. The dataset is the only input file required apart from
the optional bearer token file.

## Configure the services

| Input | CLI option | Environment or default |
| --- | --- | --- |
| Dataset JSON path | `--dataset` | Required |
| One case from the dataset | `--case-id` | All cases by default |
| A2A JSON-RPC URL | `--agent-url` | `EVAL_AGENT_URL` |
| Short-lived A2A bearer token | `--token-file` | `EVAL_AGENT_TOKEN`. A token file takes precedence. |
| MLflow tracking URL | `--mlflow-uri` | `MLFLOW_TRACKING_URI` |
| Experiment for evaluation results | `--experiment` | `lightspeed-agent-eval` |
| Write the evaluation run ID to a file | `--run-id-file` | Written when MLflow creates the run |
| Experiment containing the agent's traces | `--agent-experiment` or `--agent-experiment-id` | `lightspeed-agent` |
| Judge API | `--judge-provider` | `litellm` by default. The `anthropic:/` model prefix selects Anthropic Messages. |
| Judge base URL | `--judge-url` | `OPENAI_BASE_URL` for LiteLLM, `ANTHROPIC_BASE_URL` for Anthropic Messages |
| Judge model alias | `--judge-model` | `MLFLOW_GENAI_JUDGE_DEFAULT_MODEL` |
| RITS reasoning effort | `--judge-reasoning-effort` | `low`, `medium`, `high`, or `max` on models that support it |
| Anthropic Messages streaming | `--judge-stream` or `--no-judge-stream` | On by default |
| Judge output token budget | `--judge-max-tokens` | 4,096 for LiteLLM, 16,384 for Anthropic Messages |
| Agent and judge HTTP timeout in seconds | `--timeout` | 180 |
| Wait for agent trace export in seconds | `--trace-wait` | 20 |

Set `OPENAI_API_KEY` for LiteLLM and use a base URL ending in `/v1`.
For Anthropic Messages, use the gateway root and set `ANTHROPIC_API_KEY`
or `ANTHROPIC_AUTH_TOKEN`. The API key takes precedence when both are set.
For a tracking endpoint that requires authentication, use `MLFLOW_TRACKING_TOKEN` or the
`MLFLOW_TRACKING_USERNAME` and `MLFLOW_TRACKING_PASSWORD` environment
variables. Set `REQUESTS_CA_BUNDLE` for HTTPS endpoints with a private CA,
including the Anthropic-compatible judge gateway.

Obtain a fresh A2A bearer token with the existing
`google-lightspeed-agent/scripts/get_ui_token.py` helper. It takes `UI_URL`,
`RH_SSO_USERNAME`, and `RH_SSO_PASSWORD` from the environment. For Stage, the
test username and password come from the Konflux
`ai5-marketplace-tenant/rh-sso-credentials` Secret. When writing the token to
a file, use `umask 077` and redirect stdout to `/dev/null` because the helper
also prints the token.

## Run on Stage

Use the ai5-devel OpenShift context and start each port-forward in its own
terminal. The LiteLLM service serves `gemini-2.5-flash` using its existing
Vertex credentials. The Stage agent exports traces to MLflow experiment
`lightspeed-agent`, ID `1`.

```sh
oc -n lightspeed-agent-mlflow port-forward svc/lightspeed-agent 18080:8000
oc -n lightspeed-agent-mlflow port-forward svc/lightspeed-agent-mlflow 15000:5000
oc -n lite-llm port-forward svc/litellm 14000:4000
```

Set `STOCK_DATASET` to the absolute path of
`google-lightspeed-agent/evals/dataset.json` and `A2A_TOKEN_FILE` to the
private token file. The evaluation and agent trace experiment must differ.

```sh
abeval evaluate \
  --dataset "$STOCK_DATASET" --case-id V-009 \
  --agent-url http://127.0.0.1:18080 --token-file "$A2A_TOKEN_FILE" \
  --mlflow-uri http://127.0.0.1:15000 --experiment lightspeed-agent-eval \
  --agent-experiment lightspeed-agent \
  --judge-url http://127.0.0.1:14000/v1 --judge-model gemini-2.5-flash \
  --timeout 180
```

Omit `--case-id` to run all eight stock cases. Pass
[legacy-dataset.json](../examples/lightspeed/legacy-dataset.json) as
`--dataset` to run the four-turn Advisor, RHEL advisory, scope, and recall
conversation. The configured judge must pass a preflight request before
the CLI sends any questions.

### Use RITS GLM or DeepSeek as the judge

Supply the Anthropic Messages gateway and its credential. The
`anthropic:/` prefix in the example selects the API and leaves
`rits/zai-org/glm-5-3` as the model name sent to the gateway.

```sh
abeval evaluate \
  --dataset "$STOCK_DATASET" --case-id V-009 \
  --agent-url "$EVAL_AGENT_URL" --token-file "$A2A_TOKEN_FILE" \
  --mlflow-uri "$MLFLOW_TRACKING_URI" \
  --judge-url "$ANTHROPIC_BASE_URL" \
  --judge-model anthropic:/rits/zai-org/glm-5-3 \
  --judge-reasoning-effort medium --judge-stream --judge-max-tokens 16384
```

For DeepSeek, use `anthropic:/rits/deepseek-ai/DeepSeek-V4.1-Flash-1017`.
Use `--judge-provider anthropic` if supplying the model name without the
prefix. The evaluator collects the streamed structured verdict before
scoring the result. It saves verdicts and rationales in MLflow.

## Define a dataset

Supply an ordered JSON array with a unique `id` per case. The checked-in
Lightspeed dataset uses flat cases with `question` and the fields below.
For a conversation, use `turns` instead of `question`. Each turn has a
`question` and accepts the same fields.

| Field | Meaning |
| --- | --- |
| `question_type` | `binary`, `single_select`, `multiple_select`, `substring_match`, `exact_match`, `ordered_list`, or `free_form` (default) |
| `options` | Optional choices from the source dataset |
| `expected_response` | Reference answer as a string or list of strings |
| `expected_behavior` | Guidelines to assess, as a list of strings |
| `expected_tools` | Exact tool names to expect. An empty list expects zero calls. An omitted field leaves this scorer inapplicable. |

Optional `conversation_expectations` applies `expected_response` and
`expected_behavior` to the full transcript, and `expected_tools` to the
union of calls across turns. It also accepts `dimensions`, a list of
`name`, `weight`, and `rubric` objects. Weights must total one. The judge
receives the full ordered transcript and returns each dimension score.
The CLI computes the weighted total.

Each turn uses a separate A2A `message/send` with a unique request ID and
message ID. The CLI passes the returned `contextId` to the next turn.
When a completed task has no visible text in its result, the evaluator
can recover agent text from the task history after the current user
message. The case artifact records the response source.

## Read the results

The CLI prints the MLflow run ID and scorer coverage. Open the evaluation
experiment for per-case traces with feedback, numeric run metrics, and
these artifacts.

| Artifact | Contents |
| --- | --- |
| `dataset.json` | SHA-256 of the supplied dataset and selected case IDs in execution order |
| `cases/<id>.json` | Dataset case, transcript, A2A identifiers, agent trace IDs, observed tools, scores, and rationales |
| `summary.json` | Coverage, evaluation trace IDs, agent trace IDs, and diagnostic reasons |

The stock scorers are `ResponseReceived`, `AnswerCorrectness`, `Correctness`,
`RelevanceToQuery`, `ExpectationsGuidelines`, `SafetyGuidelines`,
`ErrorHandlingGuidelines`, and `ToolCallCorrectness`. The GitHub deterministic
grader records a placeholder of 1 for free-form answers and uses the LLM
correctness scorer for the verdict.

Tool scoring reads exported TOOL spans. It first looks up the request's
unique W3C trace ID. On Stage, it matches the A2A context to the exported
agent session and requires the trace root to have started within that
turn's request window. This fallback uses synchronized client and server
clocks. Missing or ambiguous matches receive `unknown` with a reason.

Exit code 0 means evaluation completed and the results are in MLflow,
including any low scores or `unknown` trace matches. Exit code 1 indicates
a configuration or infrastructure failure. Invalid command syntax exits
with code 2.

## Inputs for a future Konflux task

Install a pinned ABEvalFlow wheel. Pass the dataset from the evaluated
revision, deployed A2A URL, token file produced by the token step, MLflow
tracking URL and both experiment selectors, judge API, URL and model, and
timeout. For Anthropic-compatible RITS models, pass any effort, streaming,
and output budget overrides. Supply the provider credential and optional
tracking credentials from the task's secrets. The run ID identifies the
saved evaluation results.
