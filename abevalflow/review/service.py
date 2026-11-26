"""Configured LLM reviews for skills and AEH submissions."""

from __future__ import annotations

import json
from dataclasses import replace

from abevalflow.config.runtime import RuntimeConfig
from abevalflow.llm_client import LLMResult, chat_completion_with_usage
from abevalflow.review.submission import review_submission

REVIEW_RETRY_TOKENS = 16384


class ReviewService:
    """Use an explicitly configured client for advisory review and token accounting."""

    def __init__(self, config: RuntimeConfig):
        from openai import DefaultHttpxClient, OpenAI

        if not (config.llm_base_url and config.llm_model and config.llm_api_key):
            raise ValueError("Review requires LLM base URL, model, and API key")
        self.client = OpenAI(
            base_url=config.llm_base_url,
            api_key=config.llm_api_key.get_secret_value(),
            timeout=120,
            max_retries=2,
            http_client=DefaultHttpxClient(verify=not config.insecure_ssl),
        )
        self.model = config.llm_model

    def complete(self, *, max_tokens=4096, **kwargs) -> LLMResult:
        request = {
            "client": self.client,
            "model": self.model,
            "temperature": kwargs.pop("temperature", None),
            **kwargs,
        }
        first = chat_completion_with_usage(max_tokens=max_tokens, **request)
        if first.finish_reason != "length":
            return first
        if max_tokens >= REVIEW_RETRY_TOKENS:
            raise ValueError(f"LLM review reached its {max_tokens}-token completion limit")

        retry = chat_completion_with_usage(max_tokens=REVIEW_RETRY_TOKENS, **request)
        if retry.finish_reason == "length":
            raise ValueError(f"LLM review reached its {REVIEW_RETRY_TOKENS}-token completion limit")
        return replace(
            retry,
            prompt_tokens=first.prompt_tokens + retry.prompt_tokens,
            completion_tokens=first.completion_tokens + retry.completion_tokens,
            total_tokens=first.total_tokens + retry.total_tokens,
        )

    def review_submission(self, submission):
        return review_submission(submission, complete=self.complete)

    def review_skill(self, skill):
        result = self.complete(
            messages=[
                {
                    "role": "system",
                    "content": "Review the skill for clarity, completeness, and operational usefulness. "
                    "Return JSON with overall_score (0 to 1), recommendation (pass, warn, fail), "
                    "summary, and dimensions.",
                },
                {"role": "user", "content": (skill / "SKILL.md").read_text()},
            ],
            max_tokens=4096,
        )
        assessment = json.loads(result.content)
        if not isinstance(assessment, dict) or assessment.get("recommendation") not in {"pass", "warn", "fail"}:
            raise ValueError("Review did not return a valid assessment")
        assessment["token_usage"] = {
            "prompt_tokens": result.prompt_tokens,
            "completion_tokens": result.completion_tokens,
            "model": result.model,
        }
        return assessment
