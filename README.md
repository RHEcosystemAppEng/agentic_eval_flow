# ABEvalFlow

ABEvalFlow evaluates a deployed A2A agent against a JSON dataset. It sends each
turn over A2A, scores the responses with a LiteLLM or Anthropic-compatible
judge, and saves scores, rationales, and trace references in MLflow.

## Install

Use Python 3.12 or newer. From this checkout, build the wheel and install it
into a virtual environment.

```sh
uv build --wheel
uv venv /tmp/abeval-eval
uv pip install --python /tmp/abeval-eval/bin/python dist/abevalflow-0.1.0-py3-none-any.whl
/tmp/abeval-eval/bin/abeval evaluate --help
```

The installed command accepts an explicit dataset, agent endpoint, judge
endpoint and model, and MLflow tracking configuration. For Lightspeed, pass
the checked-in `google-lightspeed-agent/evals/dataset.json` for the eight stock
cases or use the [legacy conversation](examples/lightspeed/legacy-dataset.json).

[Run a Lightspeed evaluation](Docs/lightspeed-evaluation.md) for the complete
invocation, dataset fields, MLflow results, and inputs for a future Konflux task.

## Develop

```sh
uv run --locked --extra dev pytest
uv run --locked --extra dev ruff check abevalflow tests
```
