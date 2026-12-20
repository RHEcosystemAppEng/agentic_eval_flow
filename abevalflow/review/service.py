"""Configured LLM reviews for skills and AEH submissions."""

from __future__ import annotations

from abevalflow.config.runtime import RuntimeConfig
from abevalflow.llm_client import LLMResult, chat_completion_with_usage
from abevalflow.review.submission import parse_review_response, review_submission

REVIEW_MAX_TOKENS = 16384


class ReviewService:
    """Use an explicitly configured client for advisory review and token accounting."""

    def __init__(self, config: RuntimeConfig):
        from openai import DefaultHttpxClient, OpenAI

        if not (config.llm_base_url and config.llm_model and config.llm_api_key):
            raise ValueError("Review requires LLM base URL, model, and API key")
        self.client = OpenAI(
            base_url=config.llm_base_url,
            api_key=config.llm_api_key.get_secret_value(),
            timeout=240,
            max_retries=1,
            http_client=DefaultHttpxClient(verify=not config.insecure_ssl),
        )
        self.model = config.llm_model
        self.metadata = config.metadata

    def complete(self, *, messages, temperature=None) -> LLMResult:
        result = chat_completion_with_usage(
            client=self.client,
            model=self.model,
            messages=messages,
            temperature=temperature,
            max_tokens=REVIEW_MAX_TOKENS,
        )
        if result.finish_reason == "length":
            raise ValueError(f"LLM review reached its {REVIEW_MAX_TOKENS}-token completion limit")
        return result

    def review_submission(self, submission, skill):
        return review_submission(submission, skill=skill, complete=self.complete, metadata=self.metadata)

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
        )
        assessment = parse_review_response(result.content)
        if assessment.get("recommendation") not in {"pass", "warn", "fail"}:
            raise ValueError("Review did not return a valid assessment")
        assessment["token_usage"] = {
            "prompt_tokens": result.prompt_tokens,
            "completion_tokens": result.completion_tokens,
            "model": result.model,
        }
        return assessment
