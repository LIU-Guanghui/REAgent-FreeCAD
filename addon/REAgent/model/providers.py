"""Provider presets and factory wiring model configs to OpenAI or Anthropic adapters."""

from __future__ import annotations

from dataclasses import dataclass, replace
import re
from typing import Any
from urllib.parse import urlsplit, urlunsplit

from REAgent.errors import ConfigError
from REAgent.model.anthropic import AnthropicClient
from REAgent.model.contracts import ModelClient, ModelConfig
from REAgent.model.openai import OpenAIClient

_BAD_URL_CHARS = re.compile(r"[\s\x00-\x1f\x7f\\]")


@dataclass(frozen=True)
class ProviderPreset:
    """Built-in provider metadata routing to one of two wire protocols."""

    name: str
    protocol: str
    default_base_url: str
    env_var: str = ""

    @property
    def provider_id(self) -> str:
        return self.name.lower()


PROVIDERS = {
    preset.provider_id: preset
    for preset in (
        ProviderPreset("Anthropic", "anthropic", "https://api.anthropic.com/v1", "ANTHROPIC_API_KEY"),
        ProviderPreset("OpenAI", "openai", "https://api.openai.com/v1", "OPENAI_API_KEY"),
        ProviderPreset("Gemini", "openai", "https://generativelanguage.googleapis.com/v1beta/openai", "GEMINI_API_KEY"),
        ProviderPreset("DeepSeek", "openai", "https://api.deepseek.com/v1", "DEEPSEEK_API_KEY"),
        ProviderPreset("Grok", "openai", "https://api.x.ai/v1", "XAI_API_KEY"),
        ProviderPreset("Muse", "openai", "https://api.meta.ai/v1", "META_API_KEY"),
        ProviderPreset("Kimi", "openai", "https://api.moonshot.ai/v1", "MOONSHOT_API_KEY"),
        ProviderPreset("GLM", "openai", "https://api.z.ai/api/paas/v4", "ZAI_API_KEY"),
        ProviderPreset("MiniMax", "openai", "https://api.minimax.io/v1", "MINIMAX_API_KEY"),
        ProviderPreset("Qwen", "openai", "https://ap-southeast-1.maas.qwencloudapi.com/compatible-mode/v1", "DASHSCOPE_API_KEY"),
        ProviderPreset("Custom", "openai", ""),
    )
}


def resolve_provider(name: str) -> ProviderPreset:
    """Resolve a provider preset name (case-insensitive) or raise ConfigError."""

    preset = PROVIDERS.get(name.strip().lower())
    if preset is None:
        raise ConfigError(
            "unknown_provider",
            f"Unknown model provider {name!r}",
            details={"providers": sorted(PROVIDERS)},
        )
    return preset


def resolve_endpoint(
    provider: str,
    *,
    base_url: str | None = None,
    protocol: str | None = None,
) -> tuple[ProviderPreset, str, str]:
    """Resolve preset, wire protocol, and normalized endpoint URL in one place."""

    preset = resolve_provider(provider)
    proto = (str(protocol).strip().lower() if protocol is not None else "") or preset.protocol
    if preset.provider_id != "custom" and proto != preset.protocol:
        raise ConfigError(
            "protocol_mismatch",
            f"Preset provider '{preset.provider_id}' uses protocol '{preset.protocol}', got {protocol!r}; use provider='custom' to override",
        )
    if proto not in ("openai", "anthropic"):
        raise ConfigError("unsupported_protocol", f"Unsupported model protocol {proto!r}; expected 'openai' or 'anthropic'")

    raw_base = (base_url.strip() if isinstance(base_url, str) else "") or preset.default_base_url
    if not raw_base:
        raise ConfigError("missing_base_url", f"Provider '{preset.provider_id}' requires an explicit base_url")
    if _BAD_URL_CHARS.search(raw_base):
        raise ConfigError("invalid_base_url", "Base URL must be an HTTP/HTTPS URL without whitespace or control characters")

    try:
        url = urlsplit(raw_base)
        port = url.port
    except ValueError as exc:
        raise ConfigError("invalid_base_url", f"Invalid base URL authority or port: {exc}") from None

    if (
        url.scheme not in ("http", "https")
        or not url.hostname
        or port == 0
        or "@" in url.netloc
        or "?" in raw_base
        or "#" in raw_base
    ):
        raise ConfigError("invalid_base_url", "Base URL requires a valid host and no embedded credentials, query, or fragment")

    suffix = "/messages" if proto == "anthropic" else "/chat/completions"
    path = url.path.rstrip("/")
    if not path.endswith(suffix):
        path += suffix
    endpoint_url = urlunsplit((url.scheme, url.netloc.lower(), path, "", ""))
    return preset, proto, endpoint_url


def create_client(config: ModelConfig, *, opener: Any = None) -> ModelClient:
    """Instantiate an OpenAI or Anthropic adapter from a ModelConfig."""

    if not config.model.strip():
        raise ConfigError("missing_model", "ModelConfig.model must be a non-empty string")

    preset, protocol, endpoint_url = resolve_endpoint(config.provider, base_url=config.base_url, protocol=config.protocol)
    if not config.api_key and preset.provider_id != "custom":
        raise ConfigError(
            "missing_api_key",
            f"Missing API key for provider '{preset.provider_id}'",
            details={"provider": preset.provider_id},
        )

    resolved_cfg = replace(config, provider=preset.provider_id, protocol=protocol)
    if protocol == "anthropic":
        return AnthropicClient(resolved_cfg, endpoint_url=endpoint_url, opener=opener)
    return OpenAIClient(resolved_cfg, endpoint_url=endpoint_url, opener=opener)
