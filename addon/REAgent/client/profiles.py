"""Named model profiles, endpoint-bound keys, and CLI model configuration."""

from __future__ import annotations

from dataclasses import dataclass, replace
import json
import os
from pathlib import Path
from typing import Any, Mapping

from REAgent.agent.contracts import AgentConfig
from REAgent.client.credentials import open_key, protect_key, resolve_api_key
from REAgent.errors import ConfigError
from REAgent.model.contracts import ModelClient, ModelConfig
from REAgent.model.providers import PROVIDERS, ProviderPreset, create_client, resolve_endpoint, resolve_provider

REASONING_EFFORTS: tuple[str, ...] = ("default", "low", "medium", "high", "max")
_AGENT_DEFAULTS = AgentConfig()


def default_models_path(env: Mapping[str, str] | None = None) -> Path:
    """Return the default models.json path, overridable via REAGENT_CONFIG."""
    env_map = os.environ if env is None else env
    override = env_map.get("REAGENT_CONFIG", "").strip()
    return Path(override).expanduser() if override else Path.home() / ".reagent" / "models.json"


def read_models_file(path: Path) -> str:
    """Read models.json or return empty text before first use."""
    try:
        return path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return ""


def write_models_file(value: str, path: Path) -> None:
    """Write models.json to the selected path."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(value, encoding="utf-8")


@dataclass(slots=True)
class ModelProfile:
    """Editable named model profile persisted in models.json."""

    name: str
    provider: str
    model: str
    base_url: str = ""
    protocol: str = ""
    encrypted_key: str = ""
    context_window: int = _AGENT_DEFAULTS.context_window
    max_tokens: int | None = None
    max_steps: int = _AGENT_DEFAULTS.max_steps
    reasoning_effort: str = "default"
    temperature: float | None = None
    timeout: float | None = None
    enable_cache: bool | None = None
    extra_headers: dict[str, str] | None = None

    def to_dict(self) -> dict[str, Any]:
        """Serialize a profile for human-editable models.json."""
        payload = {
            "name": self.name,
            "provider": self.provider,
            "model": self.model,
            "base_url": self.base_url,
            "context_window": self.context_window,
            "reasoning_effort": self.reasoning_effort,
        }
        if self.provider == "custom" and self.protocol:
            payload["protocol"] = self.protocol
        if self.encrypted_key:
            payload["encrypted_key"] = self.encrypted_key
        if self.max_steps != _AGENT_DEFAULTS.max_steps:
            payload["max_steps"] = self.max_steps
        for field in ("max_tokens", "temperature", "timeout", "enable_cache"):
            value = getattr(self, field)
            if value is not None:
                payload[field] = value
        if self.extra_headers:
            payload["extra_headers"] = self.extra_headers
        return payload

    @classmethod
    def from_dict(cls, raw: Any) -> ModelProfile:
        """Validate and parse a named profile entry."""
        if not isinstance(raw, dict):
            raise ConfigError("invalid_profile", "Model profile entry must be a JSON object")
        name = str(raw.get("name") or "").strip()
        provider = str(raw.get("provider") or "").strip()
        model = str(raw.get("model") or "").strip()
        if not name:
            raise ConfigError("invalid_profile", "Profile name must be non-empty")
        if not provider or not model:
            raise ConfigError("invalid_profile", f"Profile '{name}' requires non-empty provider and model")
        base_url = str(raw.get("base_url") or "").strip()
        preset, protocol, _ = resolve_endpoint(provider, base_url=base_url, protocol=raw.get("protocol"))
        return cls(
            name=name,
            provider=preset.provider_id,
            model=model,
            base_url=base_url or preset.default_base_url,
            protocol=protocol,
            encrypted_key=str(raw.get("encrypted_key") or "").strip(),
            **_parse_options(raw),
        )


def _parse_options(raw: dict[str, Any]) -> dict[str, Any]:
    ctx, tokens, steps = (raw.get(key) for key in ("context_window", "max_tokens", "max_steps"))
    try:
        context_window = _AGENT_DEFAULTS.context_window if ctx is None or not str(ctx).strip() else int(ctx)
        max_tokens = int(tokens) if tokens is not None and str(tokens).strip() else None
        max_steps = _AGENT_DEFAULTS.max_steps if steps is None or not str(steps).strip() else int(steps)
        temperature = float(raw["temperature"]) if raw.get("temperature") is not None else None
        timeout = float(raw["timeout"]) if raw.get("timeout") is not None else None
    except (TypeError, ValueError) as exc:
        raise ConfigError("invalid_model_config", f"Invalid numeric model option: {exc}") from None
    if context_window <= 0 or max_steps <= 0 or (max_tokens is not None and max_tokens <= 0):
        raise ConfigError("invalid_model_config", "context_window, max_tokens, and max_steps must be positive integers")
    cache = raw.get("enable_cache")
    if cache is not None and not isinstance(cache, bool):
        raise ConfigError("invalid_model_config", "Model config 'enable_cache' must be a boolean")
    headers = raw.get("extra_headers")
    if headers is not None and not isinstance(headers, dict):
        raise ConfigError("invalid_model_config", "Model config 'extra_headers' must be a JSON object")
    return {
        "context_window": context_window,
        "max_tokens": max_tokens,
        "max_steps": max_steps,
        "reasoning_effort": str(raw.get("reasoning_effort") or "").strip() or "default",
        "temperature": temperature,
        "timeout": timeout,
        "enable_cache": cache,
        "extra_headers": {str(k): str(v) for k, v in headers.items()} if headers else None,
    }


def provider_choices() -> list[ProviderPreset]:
    """Return provider presets in dropdown order."""
    return list(PROVIDERS.values())


def normalized_binding(provider: str, *, base_url: str = "", protocol: str = "") -> tuple[str, str]:
    """Return the canonical protocol and endpoint URL."""
    _, proto, endpoint = resolve_endpoint(provider, base_url=base_url, protocol=protocol)
    return proto, endpoint


def same_endpoint_binding(
    left_provider: str,
    left_base_url: str,
    left_protocol: str,
    right_provider: str,
    right_base_url: str,
    right_protocol: str,
) -> bool:
    """Compare two real endpoint bindings."""
    try:
        return normalized_binding(left_provider, base_url=left_base_url, protocol=left_protocol) == normalized_binding(
            right_provider, base_url=right_base_url, protocol=right_protocol
        )
    except ConfigError:
        return False


def _parse_profiles(data: Any) -> tuple[dict[str, ModelProfile], str]:
    if not isinstance(data, dict):
        raise ConfigError("invalid_profiles", "Stored model profiles must decode to a JSON object")
    items = data.get("profiles", [])
    if not isinstance(items, list):
        raise ConfigError("invalid_profiles", "Stored model profiles must be a list")
    profiles: dict[str, ModelProfile] = {}
    for row in items:
        profile = ModelProfile.from_dict(row)
        if profile.name in profiles:
            raise ConfigError("invalid_profiles", f"Duplicate profile name {profile.name!r}")
        profiles[profile.name] = profile
    selected = str(data.get("selected") or "")
    return profiles, selected if selected in profiles else next(iter(profiles), "")


def read_profiles(raw: str) -> tuple[dict[str, ModelProfile], str]:
    """Parse the named profiles and selected profile from models.json text."""
    try:
        data = json.loads(raw) if raw.strip() else {}
    except json.JSONDecodeError as exc:
        raise ConfigError("invalid_profiles", f"Stored model profiles JSON is invalid: {exc}") from None
    return _parse_profiles(data)


def dump_profiles(profiles: Mapping[str, ModelProfile], selected: str) -> str:
    """Serialize the profiles collection and selected profile."""
    payload = {"selected": selected, "profiles": [profile.to_dict() for profile in profiles.values()]}
    return json.dumps(payload, ensure_ascii=False, indent=2) + "\n"


def save_profile_key(
    profile: ModelProfile,
    api_key: str = "",
    *,
    previous: ModelProfile | None = None,
) -> tuple[ModelProfile, str]:
    """Save a new key or keep ciphertext bound to the current endpoint."""
    preset, proto, endpoint = resolve_endpoint(profile.provider, base_url=profile.base_url, protocol=profile.protocol)
    key = api_key.strip()
    encrypted = ""
    if key:
        if any(not 33 <= ord(ch) <= 126 for ch in key):
            raise ConfigError("credential_error", "API key must contain ASCII characters without spaces or control characters")
        if os.name == "nt":
            encrypted = protect_key(key, protocol=proto, endpoint_url=endpoint)
    else:
        original = previous if previous is not None and previous.encrypted_key else profile
        if original.encrypted_key and (
            original is profile or normalized_binding(
                original.provider, base_url=original.base_url, protocol=original.protocol,
            ) == (proto, endpoint)
        ):
            encrypted = original.encrypted_key
            key = open_key(encrypted, protocol=proto, endpoint_url=endpoint)

    return replace(
        profile,
        provider=preset.provider_id,
        protocol=proto,
        base_url=profile.base_url.strip() or preset.default_base_url,
        encrypted_key=encrypted,
    ), key


def build_profile_client(
    profile: ModelProfile,
    *,
    api_key: str = "",
    env: Mapping[str, str] | None = None,
) -> tuple[ModelClient, AgentConfig]:
    """Build the model client and agent configuration from a parsed profile."""
    key = resolve_api_key(
        profile.provider,
        protocol=profile.protocol,
        endpoint_url=profile.base_url,
        api_key=api_key,
        encrypted_key=profile.encrypted_key,
        env=env,
    )
    model_cfg = ModelConfig(
        provider=profile.provider,
        model=profile.model,
        api_key=key,
        base_url=profile.base_url,
        protocol=profile.protocol,
        max_tokens=profile.max_tokens,
        temperature=profile.temperature,
        reasoning_effort=profile.reasoning_effort,
        timeout=profile.timeout if profile.timeout is not None else 120.0,
        enable_cache=profile.enable_cache if profile.enable_cache is not None else True,
        extra_headers=profile.extra_headers or {},
    )
    return create_client(model_cfg), AgentConfig(max_steps=profile.max_steps, context_window=profile.context_window)


def _read_cli_config(path: Path, *, required: bool) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        if not required:
            return {}
        raise ConfigError("invalid_model_config", f"Model config file was not found: {path}") from exc
    except (OSError, ValueError) as exc:
        raise ConfigError("invalid_model_config", f"Failed to read {path}: {exc}") from None
    if not isinstance(data, dict):
        raise ConfigError("invalid_model_config", f"Model config must decode to a JSON object: {path}")
    return data


def load_model_client(
    *,
    config_path: str | Path | None = None,
    profile_name: str | None = None,
    provider: str | None = None,
    model: str | None = None,
    base_url: str | None = None,
    protocol: str | None = None,
    api_key: str = "",
    max_steps: int | None = None,
    env: Mapping[str, str] | None = None,
) -> tuple[ModelClient, AgentConfig]:
    """Load a named profile or an explicit single-model file, then apply CLI overrides."""
    path = None
    data: dict[str, Any] = {}
    if config_path is not None:
        path = Path(config_path).expanduser()
        data = _read_cli_config(path, required=True)
    elif profile_name is not None or (provider is None and model is None):
        path = default_models_path(env)
        data = _read_cli_config(path, required=profile_name is not None)

    named = "profiles" in data
    if named:
        profiles, selected = _parse_profiles(data)
        if not profiles:
            raise ConfigError("missing_model_config", f"No profiles found in {path}")
        chosen = profile_name if profile_name is not None else selected
        if chosen not in profiles:
            raise ConfigError("unknown_profile", f"Profile {chosen!r} not found in {path}")
        original = profiles[chosen]
        stored_key = ""
    else:
        if profile_name is not None:
            raise ConfigError("unknown_profile", f"Profile {profile_name!r} not found in {path}")
        if config_path is None and data:
            raise ConfigError("invalid_model_config", "Use --model to select a single-model configuration file")
        original = ModelProfile(
            name="",
            provider=str(data.get("provider") or "").strip(),
            model=str(data.get("model") or "").strip(),
            base_url=str(data.get("base_url") or "").strip(),
            protocol=str(data.get("protocol") or "").strip(),
            encrypted_key=str(data.get("encrypted_key") or "").strip(),
        )
        stored_key = str(data.get("api_key") or "").strip()

    final_provider = provider.strip() if provider is not None else original.provider
    final_model = model.strip() if model is not None else original.model
    if not final_provider or not final_model:
        raise ConfigError("missing_model_config", "Model configuration requires provider and model")
    final_base = base_url.strip() if base_url is not None else original.base_url
    final_protocol = original.protocol
    if protocol is not None:
        final_protocol = protocol
    elif provider is not None and named and original.provider != "custom":
        final_protocol = ""
    if max_steps is not None and max_steps <= 0:
        raise ConfigError("invalid_model_config", "max_steps must be a positive integer")
    keep_binding = (named and provider is None and base_url is None and protocol is None) or (
        bool(original.provider) and same_endpoint_binding(
            original.provider, original.base_url, original.protocol, final_provider, final_base, final_protocol,
        )
    )
    if named:
        options = {
            "max_steps": original.max_steps if max_steps is None else max_steps,
            "extra_headers": original.extra_headers if keep_binding else None,
        }
    else:
        options = _parse_options({
            **data,
            "max_steps": data.get("max_steps") if max_steps is None else max_steps,
            "extra_headers": data.get("extra_headers") if keep_binding else None,
        })
    profile = replace(
        original,
        provider=final_provider,
        model=final_model,
        base_url=final_base,
        protocol=final_protocol,
        encrypted_key=original.encrypted_key if keep_binding else "",
        **options,
    )
    return build_profile_client(profile, api_key=api_key.strip() or (stored_key if keep_binding else ""), env=env)
