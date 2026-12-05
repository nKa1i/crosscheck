"""
Provider-agnostic LLM client for CrossCheck.

Supports seamless switching via `.env` (or per-request overrides) across:
  - `gemini`        : Google AI Studio via the official `google-genai` Interactions API
  - `groq`          : GroqCloud (OpenAI-compatible)
  - `deepseek`      : DeepSeek API (OpenAI-compatible)
  - `openrouter`    : OpenRouter (OpenAI-compatible)
  - `openai_compat` : Any custom OpenAI-compatible API (Qwen/DashScope, etc.)
  - `local`         : Local LM Studio / Ollama OpenAI-compatible server
"""
from __future__ import annotations

import json
import os
import time
from dataclasses import dataclass
from typing import Any, Optional

from dotenv import load_dotenv

from app.services.post_process import _repair_json

load_dotenv()

PROVIDER_DEFAULTS: dict[str, dict[str, str]] = {
    "gemini": {
        "model": "gemini-4-hydrogen",
        "base_url": "",
        "env_key": "GEMINI_API_KEY",
        "label": "Google Gemini API",
        "region": "global",
    },
    "deepseek": {
        "model": "deepseek-chat",
        "base_url": "https://api.deepseek.com/v1",
        "env_key": "DEEPSEEK_API_KEY",
        "label": "DeepSeek API",
        "region": "china",
    },
    "qwen": {
        "model": "qwen-plus",
        "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
        "env_key": "DASHSCOPE_API_KEY",
        "label": "Alibaba Qwen (DashScope)",
        "region": "china",
    },
    "zhipu": {
        "model": "glm-4-flash",
        "base_url": "https://open.bigmodel.cn/api/paas/v4",
        "env_key": "ZHIPU_API_KEY",
        "label": "Zhipu GLM (BigModel)",
        "region": "china",
    },
    "siliconflow": {
        "model": "Qwen/Qwen2.5-72B-Instruct",
        "base_url": "https://api.siliconflow.cn/v1",
        "env_key": "SILICONFLOW_API_KEY",
        "label": "SiliconFlow (硅基流动)",
        "region": "china",
    },
    "groq": {
        "model": "llama-3.3-70b-versatile",
        "base_url": "https://api.groq.com/openai/v1",
        "env_key": "GROQ_API_KEY",
        "label": "GroqCloud",
        "region": "global",
    },
    "openrouter": {
        "model": "qwen/qwen-2.5-72b-instruct:free",
        "base_url": "https://openrouter.ai/api/v1",
        "env_key": "OPENROUTER_API_KEY",
        "label": "OpenRouter",
        "region": "global",
    },
    "openai_compat": {
        "model": "gpt-4o-mini",
        "base_url": "https://api.openai.com/v1",
        "env_key": "OPENAI_API_KEY",
        "label": "OpenAI-Compatible API",
        "region": "global",
    },
    "local": {
        "model": "",
        "base_url": "http://localhost:1234/v1",
        "env_key": "",
        "label": "Local Server (LM Studio / Ollama)",
        "region": "local",
    },
}


@dataclass
class LLMConfig:
    provider: str = "gemini"
    model: str = "gemini-4-hydrogen"
    api_key: str = ""
    base_url: str = ""

    @property
    def is_configured(self) -> bool:
        if self.provider == "local":
            return bool(self.base_url)
        return bool(self.api_key)

    def public_dict(self) -> dict[str, Any]:
        """Safe status dictionary — never exposes API keys."""
        meta = PROVIDER_DEFAULTS.get(self.provider, {})
        return {
            "provider": self.provider,
            "provider_label": meta.get("label", self.provider),
            "model": self.model or "(auto-detect)",
            "configured": self.is_configured,
            "supported_providers": [
                {
                    "id": pid,
                    "label": info["label"],
                    "default_model": info["model"],
                    "base_url": info["base_url"],
                    "region": info.get("region", "global"),
                }
                for pid, info in PROVIDER_DEFAULTS.items()
            ],
        }


@dataclass
class LLMResponse:
    data: dict[str, Any]
    raw_text: str
    tokens: int
    provider: str
    model: str


def _detect_server_default_provider() -> str:
    env_prov = (os.environ.get("LLM_PROVIDER") or "").strip().lower()
    if env_prov:
        return env_prov if env_prov in PROVIDER_DEFAULTS else "openai_compat"
    if os.environ.get("GEMINI_API_KEY"):
        return "gemini"
    if os.environ.get("GROQ_API_KEY"):
        return "groq"
    if os.environ.get("DEEPSEEK_API_KEY"):
        return "deepseek"
    if os.environ.get("DASHSCOPE_API_KEY"):
        return "qwen"
    if os.environ.get("ZHIPU_API_KEY"):
        return "zhipu"
    if os.environ.get("SILICONFLOW_API_KEY"):
        return "siliconflow"
    if os.environ.get("OPENROUTER_API_KEY"):
        return "openrouter"
    return "gemini"


def resolve_llm_config(
    provider_override: Optional[str] = None,
    model_override: Optional[str] = None,
    api_key_override: Optional[str] = None,
    base_url_override: Optional[str] = None,
) -> LLMConfig:
    """Build an LLMConfig from explicit overrides + environment variables without leaking server keys across providers."""
    server_default_provider = _detect_server_default_provider()
    has_provider_override = bool((provider_override or "").strip())
    has_base_url_override = bool((base_url_override or "").strip())

    raw_provider = (provider_override or "").strip().lower() if has_provider_override else server_default_provider
    if raw_provider not in PROVIDER_DEFAULTS:
        raw_provider = "openai_compat"

    defaults = PROVIDER_DEFAULTS[raw_provider]
    switched_provider = raw_provider != server_default_provider

    if switched_provider:
        model = (
            (model_override or "").strip()
            or (os.environ.get("GROQ_MODEL") if raw_provider == "groq" else "")
            or (os.environ.get("LM_STUDIO_MODEL") if raw_provider == "local" else "")
            or defaults["model"]
        )
    else:
        model = (
            (model_override or "").strip()
            or (os.environ.get("LLM_MODEL") or "").strip()
            or (os.environ.get("GROQ_MODEL") if raw_provider == "groq" else "")
            or (os.environ.get("LM_STUDIO_MODEL") if raw_provider == "local" else "")
            or defaults["model"]
        )

    provider_env_key = defaults["env_key"]
    if switched_provider or has_base_url_override:
        # Never inherit generic LLM_API_KEY when overriding provider or custom base URL (prevents key exfiltration)
        api_key = (
            (api_key_override or "").strip()
            or (os.environ.get(provider_env_key, "").strip() if provider_env_key and not has_base_url_override else "")
        )
    else:
        api_key = (
            (api_key_override or "").strip()
            or (os.environ.get("LLM_API_KEY") or "").strip()
            or (os.environ.get(provider_env_key, "").strip() if provider_env_key else "")
        )

    if raw_provider == "local" and not api_key:
        api_key = "local-no-key"

    if raw_provider == "local":
        host = os.environ.get("LM_STUDIO_HOST", "localhost")
        default_local_url = f"http://{host}:1234/v1"
        base_url = (base_url_override or "").strip() or (os.environ.get("LLM_BASE_URL") or "").strip() or default_local_url
    elif switched_provider:
        base_url = (base_url_override or "").strip() or defaults["base_url"]
    else:
        base_url = (base_url_override or "").strip() or (os.environ.get("LLM_BASE_URL") or "").strip() or defaults["base_url"]

    return LLMConfig(
        provider=raw_provider,
        model=model,
        api_key=api_key,
        base_url=base_url,
    )


GEMINI_FALLBACK_MODELS: list[str] = [
    "gemini-4-hydrogen",
    "gemini-3.5-flash-lite",
    "gemini-3-flash-preview",
    "gemini-3.1-flash-lite",
]


class LLMClient:
    """Unified JSON-completion client across Gemini Interactions API and OpenAI-compatible APIs."""

    def __init__(self, config: Optional[LLMConfig] = None):
        self.config = config or resolve_llm_config()
        self._gemini_client = None
        self._openai_client = None
        self._preferred_gemini_model: Optional[str] = None

    def _get_gemini_client(self):
        if self._gemini_client is None:
            if not self.config.api_key:
                raise RuntimeError(
                    "GEMINI_API_KEY / LLM_API_KEY is not configured. "
                    "Add a free key from https://aistudio.google.com/apikey to `.env`."
                )
            from google import genai
            # Use attempts=1 so transient 503/429 spikes fail over immediately to our fallback chain
            self._gemini_client = genai.Client(
                api_key=self.config.api_key,
                http_options={"timeout": 45000, "retry_options": {"attempts": 1}},
            )
        return self._gemini_client

    def _get_openai_client(self):
        if self._openai_client is None:
            if self.config.provider != "local" and not self.config.api_key:
                raise RuntimeError(
                    f"API key missing for provider '{self.config.provider}'. "
                    f"Set LLM_API_KEY in `.env`."
                )
            from openai import OpenAI
            self._openai_client = OpenAI(
                base_url=self.config.base_url,
                api_key=self.config.api_key or "local-no-key",
                timeout=45.0,
            )
        return self._openai_client

    def _resolve_model(self) -> str:
        if self.config.model:
            return self.config.model
        if self.config.provider == "local":
            try:
                models = self._get_openai_client().models.list()
                if models.data:
                    return models.data[0].id
            except Exception:
                pass
            return "local-model"
        return PROVIDER_DEFAULTS.get(self.config.provider, {}).get("model", "gemini-4-hydrogen")

    def complete_json(
        self,
        system_prompt: str,
        user_prompt: str,
        json_schema: Optional[dict[str, Any]] = None,
        schema_name: str = "crosscheck_output",
        temperature: float = 0.0,
    ) -> LLMResponse:
        """Execute a structured JSON call against the active provider with resilient parsing."""
        model = self._resolve_model()
        used_model = model
        if self.config.provider == "gemini":
            raw_text, tokens, used_model = self._call_gemini(
                model=model,
                system_prompt=system_prompt,
                user_prompt=user_prompt,
                json_schema=json_schema,
                temperature=temperature,
            )
        else:
            raw_text, tokens = self._call_openai_compat(
                model=model,
                system_prompt=system_prompt,
                user_prompt=user_prompt,
                json_schema=json_schema,
                schema_name=schema_name,
                temperature=temperature,
            )

        parsed = _repair_json(raw_text)
        if parsed is None:
            try:
                parsed = json.loads(raw_text)
            except Exception:
                parsed = {}

        return LLMResponse(
            data=parsed if isinstance(parsed, dict) else {},
            raw_text=raw_text,
            tokens=tokens,
            provider=self.config.provider,
            model=used_model,
        )

    def _gemini_candidate_models(self, primary: str) -> list[str]:
        env_fallbacks = [
            m.strip() for m in os.environ.get("LLM_FALLBACK_MODELS", "").split(",") if m.strip()
        ]
        head = [self._preferred_gemini_model] if self._preferred_gemini_model else []
        chain = head + [primary] + (env_fallbacks or GEMINI_FALLBACK_MODELS)
        deduped: list[str] = []
        for m in chain:
            if m and m not in deduped:
                deduped.append(m)
        return deduped

    def _call_gemini(
        self,
        model: str,
        system_prompt: str,
        user_prompt: str,
        json_schema: Optional[dict[str, Any]],
        temperature: float,
    ) -> tuple[str, int, str]:
        client = self._get_gemini_client()
        candidates = self._gemini_candidate_models(model)
        last_error: Optional[Exception] = None

        for round_idx in range(2):
            if round_idx > 0:
                time.sleep(2.5)
            for candidate in candidates:
                # Prefer the modern Interactions API (google-genai >= 3.x)
                if hasattr(client, "interactions"):
                    kwargs: dict[str, Any] = {
                        "model": candidate,
                        "system_instruction": system_prompt,
                        "input": user_prompt,
                        "generation_config": {"temperature": temperature, "max_output_tokens": 8192},
                        "store": False,
                        "timeout": 60.0,
                    }
                    if json_schema:
                        kwargs["response_format"] = {
                            "type": "text",
                            "mime_type": "application/json",
                            "schema": json_schema,
                        }
                    try:
                        interaction = client.interactions.create(**kwargs)
                    except Exception as exc:
                        err_str = str(exc).lower()
                        # Brief backoff on 429 rate-limit before failing over
                        if any(tok in err_str for tok in ("429", "rate limit", "quota")):
                            time.sleep(1.2)
                            last_error = exc
                            continue
                        # Transient demand / unavailable -> immediately fail over to next model
                        if any(tok in err_str for tok in ("503", "service_unavailable", "high demand", "timeout", "overloaded")):
                            last_error = exc
                            continue
                        # Otherwise likely a strict-schema rejection -> retry same model with JSON prompt
                        if "response_format" in kwargs:
                            kwargs.pop("response_format", None)
                            kwargs["system_instruction"] = (
                                system_prompt + "\n\nRespond ONLY with a valid JSON object matching the requested fields."
                            )
                            try:
                                interaction = client.interactions.create(**kwargs)
                            except Exception as exc2:
                                last_error = exc2
                                continue
                        else:
                            last_error = exc
                            continue

                    raw_text = getattr(interaction, "output_text", None) or ""
                    usage = getattr(interaction, "usage", None)
                    tokens = int(getattr(usage, "total_tokens", 0) or 0)
                    self._preferred_gemini_model = candidate
                    return raw_text, tokens, candidate

                # Fallback for older google-genai 1.x installs
                from google.genai import types

                cfg_kwargs: dict[str, Any] = {
                    "system_instruction": system_prompt,
                    "temperature": temperature,
                    "response_mime_type": "application/json",
                }
                if json_schema:
                    cfg_kwargs["response_json_schema"] = json_schema
                try:
                    resp = client.models.generate_content(
                        model=candidate,
                        contents=user_prompt,
                        config=types.GenerateContentConfig(**cfg_kwargs),
                    )
                except Exception as exc:
                    last_error = exc
                    continue
                raw_text = getattr(resp, "text", None) or ""
                usage = getattr(resp, "usage_metadata", None)
                tokens = int(getattr(usage, "total_token_count", 0) or 0)
                return raw_text, tokens, candidate

        raise RuntimeError(f"All Gemini models failed ({', '.join(candidates)}): {last_error}")

    def _call_openai_compat(
        self,
        model: str,
        system_prompt: str,
        user_prompt: str,
        json_schema: Optional[dict[str, Any]],
        schema_name: str,
        temperature: float,
    ) -> tuple[str, int]:
        client = self._get_openai_client()
        messages = [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ]

        # Attempt JSON object mode (broadly supported across Groq, DeepSeek, OpenRouter, LM Studio)
        try:
            resp = client.chat.completions.create(
                model=model,
                messages=messages,
                response_format={"type": "json_object"},
                temperature=temperature,
            )
        except Exception:
            resp = client.chat.completions.create(
                model=model,
                messages=messages,
                temperature=temperature,
            )

        raw_text = (resp.choices[0].message.content or "") if resp.choices else ""
        tokens = int(resp.usage.total_tokens) if getattr(resp, "usage", None) and resp.usage.total_tokens else 0
        return raw_text, tokens
