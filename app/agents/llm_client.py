"""Provider-agnostic LLM adapter supporting free OpenAI-compatible APIs and Anthropic."""
import json
import re
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

import httpx

from app.core.config import Settings, settings

PROVIDER_DEFAULTS: Dict[str, Dict[str, str]] = {
    "groq": {
        "base_url": "https://api.groq.com/openai/v1",
        "model": "openai/gpt-oss-120b",
    },
    "gemini": {
        "base_url": "https://generativelanguage.googleapis.com/v1beta/openai",
        "model": "gemini-2.5-flash",
    },
    "openrouter": {
        "base_url": "https://openrouter.ai/api/v1",
        "model": "meta-llama/llama-3.3-70b-instruct:free",
    },
}


@dataclass
class LLMToolCall:
    """Normalized tool invocation emitted by any LLM provider."""

    id: str
    name: str
    arguments: Dict[str, Any]


@dataclass
class LLMResponse:
    """Normalized response from one LLM turn."""

    text: str = ""
    tool_calls: List[LLMToolCall] = field(default_factory=list)
    input_tokens: int = 0
    output_tokens: int = 0


class BaseLLMClient(ABC):
    """Common interface so the agent loop is independent of any single LLM vendor."""

    @abstractmethod
    def chat(
        self,
        system_prompt: str,
        messages: List[Dict[str, Any]],
        tools: List[Dict[str, Any]],
    ) -> LLMResponse:
        """Send conversation history + tool schemas and return normalized response."""


class OpenAICompatibleClient(BaseLLMClient):
    """Adapter for Groq, Google Gemini OpenAI endpoint, OpenRouter, or local Ollama."""

    def __init__(self, api_key: str, base_url: str, model: str, timeout: float = 60.0):
        self.api_key = api_key.strip()
        self.base_url = base_url.strip().rstrip("/")
        self.model = model.strip()
        self.timeout = timeout

    @staticmethod
    def _to_openai_tools(tools: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        return [
            {
                "type": "function",
                "function": {
                    "name": tool["name"],
                    "description": tool["description"],
                    "parameters": tool["input_schema"],
                },
            }
            for tool in tools
        ]

    @staticmethod
    def _to_openai_messages(
        system_prompt: str, messages: List[Dict[str, Any]]
    ) -> List[Dict[str, Any]]:
        formatted: List[Dict[str, Any]] = [{"role": "system", "content": system_prompt}]
        for msg in messages:
            role = msg["role"]
            if role == "user":
                formatted.append({"role": "user", "content": msg["content"]})
            elif role == "assistant":
                entry: Dict[str, Any] = {
                    "role": "assistant",
                    "content": msg.get("text") or "",
                }
                tool_calls = msg.get("tool_calls") or []
                if tool_calls:
                    entry["tool_calls"] = [
                        {
                            "id": tc.id,
                            "type": "function",
                            "function": {
                                "name": tc.name,
                                "arguments": json.dumps(tc.arguments),
                            },
                        }
                        for tc in tool_calls
                    ]
                formatted.append(entry)
            elif role == "tool_results":
                for res in msg["results"]:
                    formatted.append(
                        {
                            "role": "tool",
                            "tool_call_id": res["tool_call_id"],
                            "content": res["content"],
                        }
                    )
        return formatted

    @staticmethod
    def _parse_retry_wait(resp: httpx.Response, default: float) -> float:
        retry_after = resp.headers.get("retry-after")
        if retry_after:
            try:
                return min(max(float(retry_after) + 1.0, 1.0), 45.0)
            except ValueError:
                pass
        match = re.search(r"try again in ([0-9]+(?:\.[0-9]+)?)s", resp.text, re.IGNORECASE)
        if match:
            return min(max(float(match.group(1)) + 1.0, 1.0), 45.0)
        return min(default, 45.0)

    def chat(
        self,
        system_prompt: str,
        messages: List[Dict[str, Any]],
        tools: List[Dict[str, Any]],
    ) -> LLMResponse:
        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }
        payload = {
            "model": self.model,
            "messages": self._to_openai_messages(system_prompt, messages),
            "tools": self._to_openai_tools(tools),
            "tool_choice": "auto",
            "temperature": 0.0,
        }

        data: Dict[str, Any] = {}
        with httpx.Client(timeout=self.timeout) as client:
            max_retries = 3
            for attempt in range(max_retries + 1):
                resp = client.post(
                    f"{self.base_url}/chat/completions", headers=headers, json=payload
                )
                if resp.status_code == 429 and attempt < max_retries:
                    wait_seconds = self._parse_retry_wait(resp, default=15.0 * (attempt + 1))
                    print(f"[Rate Limit 429] Waiting {wait_seconds:.1f}s before retry {attempt + 1}/{max_retries}...")
                    time.sleep(wait_seconds)
                    continue
                if resp.status_code >= 400:
                    raise RuntimeError(f"LLM API error {resp.status_code}: {resp.text}")
                data = resp.json()
                break

        choice = data["choices"][0]["message"]
        text = choice.get("content") or ""
        parsed_calls: List[LLMToolCall] = []

        for tc in choice.get("tool_calls") or []:
            fn = tc.get("function", {})
            raw_args = fn.get("arguments", "{}")
            try:
                args = json.loads(raw_args) if isinstance(raw_args, str) else dict(raw_args)
            except json.JSONDecodeError as e:
                args = {"_raw_arguments": str(raw_args), "_json_error": str(e)}
            parsed_calls.append(
                LLMToolCall(
                    id=str(tc.get("id", f"call_{len(parsed_calls)}")),
                    name=str(fn.get("name", "")),
                    arguments=args if isinstance(args, dict) else {},
                )
            )

        usage = data.get("usage") or {}
        return LLMResponse(
            text=text,
            tool_calls=parsed_calls,
            input_tokens=int(usage.get("prompt_tokens", 0) or 0),
            output_tokens=int(usage.get("completion_tokens", 0) or 0),
        )


class AnthropicClient(BaseLLMClient):
    """Adapter for Anthropic's official Messages API."""

    def __init__(self, api_key: str, model: str):
        import anthropic

        self._client = anthropic.Anthropic(api_key=api_key)
        self.model = model

    @staticmethod
    def _to_anthropic_messages(messages: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        formatted: List[Dict[str, Any]] = []
        for msg in messages:
            role = msg["role"]
            if role == "user":
                formatted.append({"role": "user", "content": msg["content"]})
            elif role == "assistant":
                blocks: List[Dict[str, Any]] = []
                if msg.get("text"):
                    blocks.append({"type": "text", "text": msg["text"]})
                for tc in msg.get("tool_calls") or []:
                    blocks.append(
                        {
                            "type": "tool_use",
                            "id": tc.id,
                            "name": tc.name,
                            "input": tc.arguments,
                        }
                    )
                formatted.append({"role": "assistant", "content": blocks})
            elif role == "tool_results":
                formatted.append(
                    {
                        "role": "user",
                        "content": [
                            {
                                "type": "tool_result",
                                "tool_use_id": res["tool_call_id"],
                                "content": res["content"],
                                "is_error": res["is_error"],
                            }
                            for res in msg["results"]
                        ],
                    }
                )
        return formatted

    def chat(
        self,
        system_prompt: str,
        messages: List[Dict[str, Any]],
        tools: List[Dict[str, Any]],
    ) -> LLMResponse:
        response = self._client.messages.create(
            model=self.model,
            max_tokens=4096,
            system=system_prompt,
            messages=self._to_anthropic_messages(messages),  # type: ignore[arg-type]
            tools=tools,  # type: ignore[arg-type]
        )

        text_parts: List[str] = []
        tool_calls: List[LLMToolCall] = []
        for block in response.content:
            if block.type == "text":
                text_parts.append(block.text)
            elif block.type == "tool_use":
                tool_calls.append(
                    LLMToolCall(
                        id=block.id,
                        name=block.name,
                        arguments=dict(block.input) if isinstance(block.input, dict) else {},
                    )
                )

        usage = getattr(response, "usage", None)
        return LLMResponse(
            text="\n".join(text_parts),
            tool_calls=tool_calls,
            input_tokens=int(getattr(usage, "input_tokens", 0) or 0),
            output_tokens=int(getattr(usage, "output_tokens", 0) or 0),
        )


def create_llm_client(
    cfg: Optional[Settings] = None,
    role: str = "default",
) -> BaseLLMClient:
    """
    Instantiate the configured LLM adapter with optional cost-aware role routing.

    Roles: 'triage' (light/fast), 'investigator' (strong), 'fixer' (strong), or 'default'.
    """
    active = cfg or settings
    provider = active.LLM_PROVIDER.strip().lower()

    if provider == "anthropic":
        api_key = (active.LLM_API_KEY or active.ANTHROPIC_API_KEY).strip()
        if not api_key or api_key.startswith("your_"):
            raise ValueError("Missing ANTHROPIC_API_KEY / LLM_API_KEY in .env.")
        role_map = {
            "triage": active.TRIAGE_MODEL,
            "investigator": active.INVESTIGATOR_MODEL,
            "fixer": active.FIXER_MODEL,
        }
        model = (role_map.get(role) or active.LLM_MODEL or active.FIXER_MODEL).strip()
        return AnthropicClient(api_key=api_key, model=model)

    defaults = PROVIDER_DEFAULTS.get(provider, {})
    base_url = (active.LLM_BASE_URL or defaults.get("base_url", "")).strip()
    role_overrides = {
        "triage": active.LLM_TRIAGE_MODEL,
        "investigator": active.LLM_INVESTIGATOR_MODEL,
        "fixer": active.LLM_FIXER_MODEL,
    }
    model = (role_overrides.get(role) or active.LLM_MODEL or defaults.get("model", "")).strip()
    api_key = active.LLM_API_KEY.strip()

    if not base_url:
        raise ValueError(
            f"Unknown LLM_PROVIDER '{provider}' without LLM_BASE_URL. "
            "Use 'groq', 'gemini', 'openrouter', 'anthropic', or set LLM_BASE_URL."
        )
    if not model:
        raise ValueError("LLM_MODEL must be set when using a custom LLM_BASE_URL.")
    if provider != "openai_compatible" and (not api_key or api_key.startswith("your_")):
        raise ValueError(f"Missing LLM_API_KEY in .env for provider '{provider}'.")

    return OpenAICompatibleClient(
        api_key=api_key or "ollama",
        base_url=base_url,
        model=model,
    )


def list_available_models(cfg: Optional[Settings] = None) -> List[str]:
    """Query the configured OpenAI-compatible provider for models enabled on your API key."""
    client = create_llm_client(cfg)
    if not isinstance(client, OpenAICompatibleClient):
        return [settings.FIXER_MODEL]

    headers = {"Authorization": f"Bearer {client.api_key}"}
    with httpx.Client(timeout=client.timeout) as http:
        resp = http.get(f"{client.base_url}/models", headers=headers)
        if resp.status_code >= 400:
            raise RuntimeError(f"Failed to list models ({resp.status_code}): {resp.text}")
        data = resp.json()

    return sorted(m["id"] for m in data.get("data", []) if "id" in m)


if __name__ == "__main__":
    print(f"Provider: {settings.LLM_PROVIDER}")
    for model_id in list_available_models():
        print(f"  - {model_id}")
