"""Endpoint-bound Windows DPAPI key protection and API key resolution."""

from __future__ import annotations

import base64
import ctypes
from ctypes import wintypes
import os
from typing import Mapping
from urllib.parse import urlsplit

from REAgent.errors import ConfigError
from REAgent.model.providers import resolve_endpoint

_CRYPTPROTECT_UI_FORBIDDEN = 1


class _DataBlob(ctypes.Structure):
    _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_ubyte))]


def _entropy_bytes(protocol: str, endpoint_url: str) -> bytes:
    _preset, clean_proto, norm = resolve_endpoint("custom", base_url=endpoint_url, protocol=protocol)
    return f"REAgent API key\0{clean_proto}|{norm}".encode("utf-8")


def _dpapi_crypt(value: bytes, entropy: bytes, *, decrypt: bool) -> bytes:
    if os.name != "nt":
        raise ConfigError("credential_error", "DPAPI encrypted key storage requires Windows")
    try:
        crypt32 = ctypes.WinDLL("crypt32")
        kernel32 = ctypes.WinDLL("kernel32")
    except OSError as exc:
        raise ConfigError("credential_error", f"Windows DPAPI library unavailable: {exc}") from None

    fn = crypt32.CryptUnprotectData if decrypt else crypt32.CryptProtectData
    fn.argtypes = [
        ctypes.POINTER(_DataBlob),
        ctypes.c_void_p,
        ctypes.POINTER(_DataBlob),
        ctypes.c_void_p,
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.POINTER(_DataBlob),
    ]
    fn.restype = wintypes.BOOL
    kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    kernel32.LocalFree.restype = ctypes.c_void_p

    src_buf = ctypes.create_string_buffer(value)
    ent_buf = ctypes.create_string_buffer(entropy)
    in_blob = _DataBlob(len(value), ctypes.cast(src_buf, ctypes.POINTER(ctypes.c_ubyte)))
    ent_blob = _DataBlob(len(entropy), ctypes.cast(ent_buf, ctypes.POINTER(ctypes.c_ubyte)))
    out_blob = _DataBlob()
    try:
        ok = fn(ctypes.byref(in_blob), None, ctypes.byref(ent_blob), None, None, _CRYPTPROTECT_UI_FORBIDDEN, ctypes.byref(out_blob))
        if not ok:
            raise ConfigError("credential_error", "API key could not be protected or decrypted for this user and endpoint")
        return ctypes.string_at(out_blob.pbData, out_blob.cbData)
    finally:
        ctypes.memset(src_buf, 0, len(src_buf))
        if out_blob.pbData:
            ctypes.memset(out_blob.pbData, 0, out_blob.cbData)
            kernel32.LocalFree(out_blob.pbData)


def protect_key(plaintext: str, *, protocol: str, endpoint_url: str) -> str:
    """Encrypt an API key bound to current Windows user and normalized (protocol, endpoint_url)."""
    if not plaintext:
        raise ConfigError("credential_error", "API key must be non-empty")
    raw = _dpapi_crypt(plaintext.encode("utf-8"), _entropy_bytes(protocol, endpoint_url), decrypt=False)
    return base64.b64encode(raw).decode("ascii")


def open_key(ciphertext: str, *, protocol: str, endpoint_url: str) -> str:
    """Decrypt a DPAPI-protected API key verifying normalized (protocol, endpoint_url) binding."""
    if not isinstance(ciphertext, str) or not ciphertext:
        raise ConfigError("credential_error", "Encrypted API key must be a non-empty base64 string")
    try:
        raw = base64.b64decode(ciphertext, validate=True)
        plain = _dpapi_crypt(raw, _entropy_bytes(protocol, endpoint_url), decrypt=True)
        return plain.decode("utf-8")
    except ValueError as exc:
        raise ConfigError("credential_error", f"Malformed encrypted API key: {exc}") from None


def resolve_api_key(
    provider: str,
    *,
    protocol: str | None = None,
    endpoint_url: str | None = None,
    api_key: str = "",
    encrypted_key: str = "",
    env: Mapping[str, str] | None = None,
) -> str:
    """Resolve API key from explicit value, bound DPAPI ciphertext, or same-origin environment variable."""
    preset, proto, norm_endpoint = resolve_endpoint(provider, base_url=endpoint_url, protocol=protocol)
    if api_key:
        return api_key
    if encrypted_key:
        return open_key(encrypted_key, protocol=proto, endpoint_url=norm_endpoint)

    if preset.env_var:
        current = urlsplit(norm_endpoint)
        default = urlsplit(preset.default_base_url)
        if (current.scheme, current.netloc) == (default.scheme, default.netloc):
            env_map = os.environ if env is None else env
            if from_env := env_map.get(preset.env_var):
                return from_env

    if preset.provider_id == "custom":
        return ""
    raise ConfigError(
        "missing_api_key",
        f"Missing API key for provider '{preset.provider_id}'; provide api_key, encrypted_key, or set {preset.env_var}",
        details={"provider": preset.provider_id, "env_var": preset.env_var},
    )
