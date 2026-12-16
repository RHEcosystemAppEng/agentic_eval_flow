"""Installed command for evaluating a deployed A2A agent."""

import argparse
import logging
import math
import os
import re
import sys
from contextlib import ExitStack
from importlib.metadata import version
from pathlib import Path
from urllib.parse import urlsplit


def _positive_seconds(value: str) -> float:
    return _seconds(value, allow_zero=False)


def _seconds(value: str, *, allow_zero: bool = True) -> float:
    try:
        seconds = float(value)
    except ValueError:
        raise argparse.ArgumentTypeError("Provide a timeout in seconds") from None
    if not math.isfinite(seconds) or seconds < 0 or (seconds == 0 and not allow_zero):
        raise argparse.ArgumentTypeError(
            "Provide a finite nonnegative timeout" if allow_zero else "Provide a positive timeout"
        )
    return seconds


def _positive_int(value: str) -> int:
    try:
        number = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError("Provide a positive integer") from None
    if number <= 0:
        raise argparse.ArgumentTypeError("Provide a positive integer")
    return number


def parser() -> argparse.ArgumentParser:
    command = argparse.ArgumentParser(prog="abeval", description="Evaluate a deployed A2A agent.")
    command.add_argument("--version", action="version", version=f"%(prog)s {version('abevalflow')}")
    subcommands = command.add_subparsers(dest="command", required=True)
    evaluate = subcommands.add_parser("evaluate", help="Run a Lightspeed dataset and save results to MLflow")
    evaluate.add_argument("--dataset", required=True, type=Path, help="Path to a local JSON dataset")
    evaluate.add_argument("--case-id", help="Run one case ID from the dataset")
    evaluate.add_argument("--agent-url", default=os.getenv("EVAL_AGENT_URL"), help="A2A JSON-RPC endpoint")
    evaluate.add_argument("--token-file", type=Path, help="Read the short-lived bearer token from this file")
    evaluate.add_argument("--mlflow-uri", default=os.getenv("MLFLOW_TRACKING_URI"), help="MLflow tracking server")
    evaluate.add_argument("--experiment", default="lightspeed-agent-eval", help="Evaluation experiment name")
    evaluate.add_argument("--run-id-file", type=Path, help="Write the MLflow run ID when the run is created")
    agent_trace = evaluate.add_mutually_exclusive_group()
    agent_trace.add_argument("--agent-experiment", default="lightspeed-agent", help="Agent trace experiment name")
    agent_trace.add_argument("--agent-experiment-id", help="Agent trace experiment ID")
    evaluate.add_argument(
        "--judge-provider", choices=("litellm", "anthropic"), help="Judge API (defaults to LiteLLM or the model prefix)"
    )
    evaluate.add_argument(
        "--judge-model",
        default=os.getenv("MLFLOW_GENAI_JUDGE_DEFAULT_MODEL"),
        help="Model alias, for example gemini-2.5-flash or anthropic:/rits/zai-org/glm-5-3",
    )
    evaluate.add_argument(
        "--judge-url", help="Judge base URL (defaults to OPENAI_BASE_URL or ANTHROPIC_BASE_URL for the selected API)"
    )
    evaluate.add_argument(
        "--judge-reasoning-effort",
        choices=("low", "medium", "high", "max"),
        help="Reasoning effort for an Anthropic-compatible RITS model",
    )
    evaluate.add_argument(
        "--judge-stream",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="Stream Anthropic judge responses (default: enabled)",
    )
    evaluate.add_argument(
        "--judge-max-tokens",
        type=_positive_int,
        help="Judge output token budget (default: 4096 for LiteLLM, 16384 for Anthropic)",
    )
    evaluate.add_argument("--timeout", type=_positive_seconds, default=180, help="Agent and judge timeout in seconds")
    evaluate.add_argument(
        "--trace-wait", type=_seconds, default=20, help="Seconds to wait per turn for agent trace export"
    )
    return command


def _judge_model(args: argparse.Namespace) -> tuple[str, str]:
    from abevalflow.evaluation.http import EvaluationError

    model = args.judge_model or ""
    prefix, separator, alias = model.partition(":/")
    prefixes = {"openai": "litellm", "anthropic": "anthropic"}
    inferred = prefixes.get(prefix) if separator else None
    if inferred:
        if args.judge_provider and args.judge_provider != inferred:
            raise EvaluationError("The judge model prefix conflicts with --judge-provider")
        model = alias
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:/-]{0,159}", model):
        raise EvaluationError("Set --judge-model or MLFLOW_GENAI_JUDGE_DEFAULT_MODEL to the configured model alias")
    return args.judge_provider or inferred or "litellm", model


def _judge_credentials(provider: str, configured_url: str | None) -> tuple[str, str, str]:
    from abevalflow.evaluation.http import EvaluationError, endpoint

    if provider == "anthropic":
        url_env = "ANTHROPIC_BASE_URL"
        key = os.getenv("ANTHROPIC_API_KEY", "").strip()
        auth_token = "" if key else os.getenv("ANTHROPIC_AUTH_TOKEN", "").strip()
        key_env = "ANTHROPIC_API_KEY or ANTHROPIC_AUTH_TOKEN"
    else:
        url_env = "OPENAI_BASE_URL"
        key = os.getenv("OPENAI_API_KEY", "").strip()
        auth_token = ""
        key_env = "OPENAI_API_KEY"

    configured_url = configured_url or os.getenv(url_env)
    if not configured_url:
        raise EvaluationError(f"Set --judge-url or {url_env} to the configured judge endpoint")
    url = endpoint(configured_url, "Judge").rstrip("/")
    if provider == "litellm" and (
        urlsplit(url).hostname.rstrip(".") == "api.openai.com" or not urlsplit(url).path.endswith("/v1")
    ):
        raise EvaluationError("The LiteLLM base URL must point to the configured proxy and end in /v1")
    credential = key or auth_token
    if not credential or any(char.isspace() for char in credential) or not credential.isascii():
        raise EvaluationError(f"Set {key_env} to the configured judge credential")
    return url, key, auth_token


def _evaluate(args: argparse.Namespace) -> int:
    # Keep third-party diagnostics with request bodies, URLs or headers out of the CLI output.
    logging.getLogger("mlflow").setLevel(logging.CRITICAL)
    logging.getLogger("anthropic").setLevel(logging.CRITICAL)
    os.environ["MLFLOW_ENABLE_ASYNC_TRACE_LOGGING"] = "false"
    os.environ.setdefault("MLFLOW_DISABLE_AGENT_HINT", "1")
    os.environ.setdefault("MLFLOW_HTTP_REQUEST_TIMEOUT", "30")
    import mlflow
    import requests
    from mlflow.exceptions import MlflowException

    from abevalflow.evaluation.dataset import load_dataset
    from abevalflow.evaluation.http import EvaluationError, JsonEndpoint, endpoint
    from abevalflow.evaluation.judge import AnthropicJudge, LiteLLMJudge, anthropic_client
    from abevalflow.evaluation.runner import run_evaluation

    try:
        if args.token_file:
            try:
                token = args.token_file.read_text(encoding="utf-8").strip()
            except (OSError, UnicodeError):
                raise EvaluationError("Could not read the A2A bearer token file") from None
        else:
            token = os.getenv("EVAL_AGENT_TOKEN", "").strip()
        if not re.fullmatch(r"[A-Za-z0-9._~+/-]+=*", token):
            raise EvaluationError("Set EVAL_AGENT_TOKEN or supply a valid bearer token file")

        if not args.agent_url:
            raise EvaluationError("Set --agent-url or EVAL_AGENT_URL")
        if not args.mlflow_uri:
            raise EvaluationError("Set --mlflow-uri or MLFLOW_TRACKING_URI")
        agent_url = endpoint(args.agent_url, "A2A")
        mlflow_uri = endpoint(args.mlflow_uri, "MLflow").rstrip("/")
        provider, model = _judge_model(args)
        if provider != "anthropic" and (args.judge_reasoning_effort or args.judge_stream is not None):
            raise EvaluationError("Judge reasoning effort and streaming require --judge-provider anthropic")
        if args.judge_reasoning_effort and not model.startswith("rits/"):
            raise EvaluationError("Judge reasoning effort requires an Anthropic-compatible rits/ model")
        judge_url, key, auth_token = _judge_credentials(provider, args.judge_url)

        cases, dataset_hash = load_dataset(args.dataset, args.case_id)
        mlflow.set_tracking_uri(mlflow_uri)
        client = mlflow.MlflowClient(tracking_uri=mlflow_uri)
        secrets = (
            token,
            key,
            auth_token,
            os.getenv("MLFLOW_TRACKING_TOKEN", ""),
            os.getenv("MLFLOW_TRACKING_PASSWORD", ""),
        )
        with ExitStack() as stack:
            agent_session = stack.enter_context(requests.Session())
            agent_session.headers["Authorization"] = f"Bearer {token}"
            agent = JsonEndpoint(agent_url, "A2A", args.timeout, agent_session)
            if provider == "anthropic":
                judge_client = stack.enter_context(anthropic_client(judge_url, key, auth_token, args.timeout))
                judge = AnthropicJudge(
                    model,
                    args.judge_max_tokens or 16384,
                    judge_client,
                    reasoning_effort=args.judge_reasoning_effort,
                    stream=args.judge_stream is not False,
                )
            else:
                judge_session = stack.enter_context(requests.Session())
                judge_session.headers["Authorization"] = f"Bearer {key}"
                judge = LiteLLMJudge(
                    model,
                    args.judge_max_tokens or 4096,
                    JsonEndpoint(f"{judge_url}/chat/completions", "LiteLLM judge", args.timeout, judge_session),
                )
            return run_evaluation(
                client,
                args.experiment,
                args.agent_experiment,
                args.agent_experiment_id,
                agent,
                judge,
                cases,
                dataset_hash,
                args.trace_wait,
                secrets,
                run_id_file=args.run_id_file,
            )
    except EvaluationError as error:
        print(f"Evaluation error: {error}", file=sys.stderr)
    except MlflowException as error:
        print(f"MLflow operation failed ({error.error_code})", file=sys.stderr)
    except (OSError, requests.RequestException) as error:
        print(f"Evaluation infrastructure failed ({type(error).__name__})", file=sys.stderr)
    except KeyboardInterrupt:
        return 130
    return 1


def main(argv: list[str] | None = None) -> int:
    args = parser().parse_args(argv)
    return _evaluate(args)


if __name__ == "__main__":
    raise SystemExit(main())
