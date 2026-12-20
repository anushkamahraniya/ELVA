"""Thin wrapper around the OpenAI API."""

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
    """OpenAI client. Also works with OpenAI-compatible providers (Groq, Google Gemini, Ollama ...) by setting ``base_url``; providers/models without strict JSON-schema support fall back to JSON mode."""

    def __init__(self, api_key: str | None, model: str, timeout_seconds: float = 60.0, base_url: str | None = None):
        if not api_key:
            raise LLMNotConfiguredError(
                "OPENAI_API_KEY is not set. Add it to your .env file or Streamlit secrets to use the AI features."
            )
        self.model = model
        self.base_url = base_url or None
        self.provider = "OpenAI" if not self.base_url else self.base_url.split("//")[-1].split("/")[0]
        self._client = openai.OpenAI(api_key=api_key, base_url=self.base_url, timeout=timeout_seconds, max_retries=2)
        self._use_json_schema = True

    def _create(self, system: str, user: str, schema_name: str, schema: dict[str, Any]):
        if self._use_json_schema:
            response_format: dict[str, Any] = {
                "type": "json_schema",
                "json_schema": {"name": schema_name, "strict": True, "schema": schema},
            }
        else:  # JSON mode: valid JSON guaranteed, schema described in the prompt and checked afterwards
            response_format = {"type": "json_object"}
            system = (f"{system}\n\nRespond with a single JSON object only, matching this JSON schema exactly "
                      f"(all keys required):\n{json.dumps(schema)}")
        return self._client.chat.completions.create(
            model=self.model,
            messages=[{"role": "system", "content": system}, {"role": "user", "content": user}],
            response_format=response_format,
            max_tokens=2000,  # stops runaway generations (local models can loop on whitespace)
        )

    def complete_json(self, system: str, user: str, schema_name: str, schema: dict[str, Any]) -> dict[str, Any]:
        name = self.provider
        try:
            try:
                response = self._create(system, user, schema_name, schema)
            except openai.BadRequestError as error:
                message = str(getattr(error, "message", error)).lower()
                if not (self._use_json_schema and ("response_format" in message or "json_schema" in message
                                                   or "schema" in message)):
                    raise
                self._use_json_schema = False  # model lacks strict structured outputs: use JSON mode from now on
                response = self._create(system, user, schema_name, schema)
        except openai.AuthenticationError as error:
            raise LLMError(f"{name} rejected the API key. Check OPENAI_API_KEY.") from error
        except openai.PermissionDeniedError as error:
            raise LLMError(f"Your {name} key has no access to model '{self.model}'.") from error
        except openai.NotFoundError as error:
            replacement = self._pick_available_model()
            if replacement and replacement != self.model:
                self.model = replacement  # configured model was retired: switch to one the key can use
                return self.complete_json(system, user, schema_name, schema)
            raise LLMError(f"Model '{self.model}' was not found on {name}. Pick another model in Settings.") from error
        except openai.RateLimitError as error:
            raise LLMError(f"{name} rate limit or quota exceeded. Wait a moment and try again.") from error
        except openai.BadRequestError as error:
            raise LLMError(f"{name} rejected the request: {getattr(error, 'message', error)}") from error
        except openai.APITimeoutError as error:
            raise LLMError(f"The {name} request timed out. Please try again.") from error
        except openai.APIConnectionError as error:
            raise LLMError(f"Could not reach {name}. Check your internet connection and OPENAI_BASE_URL.") from error
        except openai.APIStatusError as error:
            raise LLMError(f"{name} API error ({error.status_code}). Please try again.") from error

        choice = response.choices[0]
        refusal = getattr(choice.message, "refusal", None)
        if refusal:
            raise LLMError(f"The model declined the request: {refusal}")
        if choice.finish_reason == "length":
            raise LLMError("The model response was cut off (too long). Try a more specific question.")
        content = (choice.message.content or "").strip()
        if content.startswith("```"):  # some models wrap JSON in a code fence
            content = content.strip("`").removeprefix("json").strip()
        try:
            data = json.loads(content)
        except json.JSONDecodeError as error:
            raise LLMError("The model returned an invalid JSON response. Try again or pick another model.") from error
        missing = [key for key in schema.get("required", []) if key not in data] if isinstance(data, dict) else ["*"]
        if missing:
            raise LLMError(f"The model's answer was missing fields ({', '.join(missing)}). Try again or pick another model.")
        return data

    def _pick_available_model(self) -> str | None:
        """Best chat model the key can use: a large Llama first, then other capable open models."""
        try:
            models = self.list_models()
        except LLMError:
            return None
        skip = ("whisper", "guard", "tts", "embed", "vision", "audio", "playai", "orpheus", "prompt")
        chat = [m for m in models if not any(word in m.lower() for word in skip)]
        preferences = [("llama", "70b"), ("llama", "maverick"), ("llama", "scout"), ("gpt-oss", "120b"),
                       ("llama",), ("qwen",), ("gpt-oss",), ("",)]
        for words in preferences:
            for model in chat:
                if all(word in model.lower() for word in words):
                    return model
        return None

    def list_models(self) -> list[str]:
        try:
            return sorted(m.id for m in self._client.models.list())
        except openai.OpenAIError as error:
            raise LLMError(f"Could not list models: {error}") from error
