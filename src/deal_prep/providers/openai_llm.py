"""OpenAI LLM adapter: structured Pydantic output via `chat.completions.parse` (strict JSON schema)."""

from __future__ import annotations

from typing import Any

from pydantic import ValidationError

from deal_prep.providers.interfaces import LLMResponse, ProviderError, T

REQUEST_TIMEOUT_SECONDS = 120.0


class OpenAILLMProvider:
    """Satisfies `LLMProvider`. Pass `client` to inject a fake in tests."""

    def __init__(
        self,
        api_key: str | None = None,
        model: str = "gpt-6.2-sol",
        client: Any | None = None,
    ) -> None:
        if client is None:
            from openai import OpenAI

            client = OpenAI(api_key=api_key, timeout=REQUEST_TIMEOUT_SECONDS, max_retries=2)
        self._client = client
        self.model = model

    def generate_structured(
        self, system_prompt: str, user_prompt: str, schema: type[T]
    ) -> LLMResponse[T]:
        try:
            completion = self._client.chat.completions.parse(
                model=self.model,
                messages=[
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": user_prompt},
                ],
                response_format=schema,
            )
        except ValidationError as exc:
            raise ProviderError(
                f"OpenAI output did not match the {schema.__name__} schema "
                f"({exc.error_count()} error(s))"
            ) from exc
        except Exception as exc:
            raise ProviderError(f"OpenAI completion request failed ({type(exc).__name__})") from exc

        if not completion.choices:
            raise ProviderError("OpenAI returned no choices")
        message = completion.choices[0].message
        if getattr(message, "refusal", None):
            raise ProviderError("OpenAI refused to generate the brief")
        parsed = getattr(message, "parsed", None)
        if parsed is None:
            raise ProviderError("OpenAI returned no structured output")
        data = parsed if isinstance(parsed, schema) else schema.model_validate(parsed)

        usage = getattr(completion, "usage", None)
        return LLMResponse(
            data=data,
            model=getattr(completion, "model", None) or self.model,
            prompt_tokens=int(getattr(usage, "prompt_tokens", 0) or 0),
            completion_tokens=int(getattr(usage, "completion_tokens", 0) or 0),
        )
