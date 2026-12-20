"""Thin wrapper around the OpenAI API.

All model calls go through :class:`OpenAILLM.complete_json`, which uses
Structured Outputs (``response_format`` with a strict JSON schema) so replies
are always parseable. Any object with the same method signature can be used
instead (the tests use a scripted fake), which keeps the SQL engine
independent from the provider.
"""

from __future__ import annotations

import json
from typing import Any, Protocol

import openai


class LLMError(Exception):
    """A user-presentable LLM failure."""


class LLMNotConfiguredError(LLMError):
    pass


class LLMClient(Protocol):
    model: str

    def complete_json(self, system: str, user: str, schema_name: str, schema: dict[str, Any]) -> dict[str, Any]:
        ...


class OpenAILLM:
    def __init__(self, api_key: str | None, model: str, timeout_seconds: float = 60.0):
        if not api_key:
            raise LLMNotConfiguredError(
                "OPENAI_API_KEY is not set. Add it to your .env file or Streamlit secrets to use the AI features."
            )
        self.model = model
        self._client = openai.OpenAI(api_key=api_key, timeout=timeout_seconds, max_retries=2)

    def complete_json(self, system: str, user: str, schema_name: str, schema: dict[str, Any]) -> dict[str, Any]:
        try:
            response = self._client.chat.completions.create(
                model=self.model,
                messages=[{"role": "system", "content": system}, {"role": "user", "content": user}],
                response_format={
                    "type": "json_schema",
                    "json_schema": {"name": schema_name, "strict": True, "schema": schema},
                },
            )
        except openai.AuthenticationError as error:
            raise LLMError("OpenAI rejected the API key. Check OPENAI_API_KEY.") from error
        except openai.PermissionDeniedError as error:
            raise LLMError(f"Your OpenAI key has no access to model '{self.model}'.") from error
        except openai.NotFoundError as error:
            raise LLMError(f"Model '{self.model}' was not found. Pick another model in Settings.") from error
        except openai.RateLimitError as error:
            raise LLMError("OpenAI rate limit or quota exceeded. Wait a moment or check your billing.") from error
        except openai.BadRequestError as error:
            raise LLMError(f"OpenAI rejected the request: {getattr(error, 'message', error)}") from error
        except openai.APITimeoutError as error:
            raise LLMError("The OpenAI request timed out. Please try again.") from error
        except openai.APIConnectionError as error:
            raise LLMError("Could not reach the OpenAI API. Check your internet connection.") from error
        except openai.APIStatusError as error:
            raise LLMError(f"OpenAI API error ({error.status_code}). Please try again.") from error

        choice = response.choices[0]
        refusal = getattr(choice.message, "refusal", None)
        if refusal:
            raise LLMError(f"The model declined the request: {refusal}")
        if choice.finish_reason == "length":
            raise LLMError("The model response was cut off (too long). Try a more specific question.")
        try:
            return json.loads(choice.message.content or "")
        except json.JSONDecodeError as error:
            raise LLMError("The model returned an invalid JSON response.") from error

    def list_models(self) -> list[str]:
        try:
            return sorted(m.id for m in self._client.models.list())
        except openai.OpenAIError as error:
            raise LLMError(f"Could not list models: {error}") from error
