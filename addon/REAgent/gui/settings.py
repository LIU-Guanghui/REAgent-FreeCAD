"""Edit named model profiles and their endpoint-bound credentials."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from typing import Any

from REAgent.client.profiles import (
    REASONING_EFFORTS,
    AgentConfig,
    ModelClient,
    ModelProfile,
    ProviderPreset,
    build_profile_client,
    dump_profiles,
    normalized_binding,
    provider_choices,
    read_models_file,
    read_profiles,
    resolve_provider,
    save_profile_key,
    write_models_file,
)
from REAgent.errors import ConfigError, REAgentError
from REAgent.gui import QtCore, QtWidgets

KeyMap = dict[str, tuple[tuple[str, str], str]]


def read_settings_profiles(config_path: Path) -> tuple[dict[str, ModelProfile], str]:
    profiles, selected = read_profiles(read_models_file(config_path))
    for profile in profiles.values():
        if profile.reasoning_effort not in REASONING_EFFORTS:
            raise ConfigError(
                "invalid_profile",
                f"Profile '{profile.name}' has invalid reasoning_effort {profile.reasoning_effort!r}. "
                f"Choose one of: {', '.join(REASONING_EFFORTS)}.",
            )
    return profiles, selected


class SettingsDialog(QtWidgets.QDialog):
    def __init__(self, parent: Any, *, config_path: Path, active_keys: KeyMap | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Model settings")
        self.setMinimumWidth(500)
        self._config_path = config_path
        self.saved: tuple[ModelProfile, tuple[ModelClient, AgentConfig], KeyMap]

        self._read_error = ""
        try:
            self._profiles, selected = read_settings_profiles(config_path)
        except (OSError, UnicodeError, REAgentError) as exc:
            self._profiles, selected = {}, ""
            self._read_error = f"Cannot read configuration: {exc}"
        self._active_keys = {name: key for name, key in (active_keys or {}).items() if name in self._profiles}

        layout = QtWidgets.QVBoxLayout(self)
        self._form = QtWidgets.QFormLayout()
        layout.addLayout(self._form)

        prof_row = QtWidgets.QHBoxLayout()
        self._profile_box = QtWidgets.QComboBox()
        prof_row.addWidget(self._profile_box, 1)
        for text, slot in (
            ("New", self._new_profile),
            ("Rename", self._rename_profile),
            ("Delete", self._delete_profile),
        ):
            btn = QtWidgets.QPushButton(text)
            btn.clicked.connect(slot)
            prof_row.addWidget(btn)
        self._form.addRow("Profile", prof_row)

        self._provider = QtWidgets.QComboBox()
        for preset in provider_choices():
            self._provider.addItem(preset.name, preset)
        self._form.addRow("Provider", self._provider)

        self._api_key = QtWidgets.QLineEdit()
        self._api_key.setEchoMode(QtWidgets.QLineEdit.Password)
        self._form.addRow("API key", self._api_key)

        self._base_url = QtWidgets.QLineEdit()
        self._form.addRow("Base URL", self._base_url)

        self._protocol = QtWidgets.QComboBox()
        self._protocol.addItems(["openai", "anthropic"])
        self._form.addRow("Protocol", self._protocol)

        self._model = QtWidgets.QLineEdit()
        self._model.setPlaceholderText("Enter model ID")
        self._form.addRow("Model", self._model)

        self._effort = QtWidgets.QComboBox()
        self._effort.addItems(list(REASONING_EFFORTS))
        self._form.addRow("Reasoning effort", self._effort)

        self._context_window = QtWidgets.QLineEdit()
        self._form.addRow("Context capacity (tokens)", self._context_window)

        self._error_label = QtWidgets.QLabel()
        self._error_label.setWordWrap(True)
        self._error_label.setStyleSheet("color: #b42318;")
        layout.addWidget(self._error_label)

        config_label = QtWidgets.QLabel(f"Config: {config_path}")
        config_label.setTextInteractionFlags(QtCore.Qt.TextSelectableByMouse)
        config_label.setWordWrap(True)
        config_label.setStyleSheet("color: #57606a;")
        layout.addWidget(config_label)

        buttons = QtWidgets.QDialogButtonBox(QtWidgets.QDialogButtonBox.Save | QtWidgets.QDialogButtonBox.Cancel)
        buttons.button(QtWidgets.QDialogButtonBox.Save).setEnabled(not self._read_error)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

        self._profile_box.currentIndexChanged.connect(self._load_current_into_form)
        self._provider.currentIndexChanged.connect(self._on_provider_changed)
        if selected:
            self._refresh_profile_box(selected)
            self._load_current_into_form()
        else:
            self._new_profile()

    def _refresh_profile_box(self, selected: str) -> None:
        with QtCore.QSignalBlocker(self._profile_box):
            self._profile_box.clear()
            self._profile_box.addItems(list(self._profiles))
            self._profile_box.setCurrentText(selected)

    def _set_endpoint_fields(self, preset: ProviderPreset, base_url: str, protocol: str) -> None:
        custom = preset.provider_id == "custom"
        self._form.setRowVisible(self._protocol, custom)
        self._protocol.setCurrentText(protocol)
        self._base_url.setText(base_url)
        self._api_key.clear()
        self._api_key.setPlaceholderText("Optional for custom endpoint" if custom else "Enter API key")

    def _load_current_into_form(self) -> None:
        profile = self._profiles[self._profile_box.currentText()]
        preset = resolve_provider(profile.provider)
        with QtCore.QSignalBlocker(self._provider):
            self._provider.setCurrentText(preset.name)
        self._set_endpoint_fields(preset, profile.base_url, profile.protocol)
        self._model.setText(profile.model)
        self._effort.setCurrentText(profile.reasoning_effort)
        self._context_window.setText(str(profile.context_window))
        self._error_label.setText(self._read_error)

    def _on_provider_changed(self) -> None:
        preset = self._provider.currentData()
        self._set_endpoint_fields(preset, preset.default_base_url, preset.protocol)
        self._model.clear()

    def _new_profile(self) -> None:
        preset = self._provider.currentData()
        name = "New Profile"
        number = 2
        while name in self._profiles:
            name = f"New Profile {number}"
            number += 1
        self._profiles[name] = ModelProfile(
            name=name, provider=preset.provider_id, model="", base_url=preset.default_base_url, protocol=preset.protocol,
        )
        self._refresh_profile_box(name)
        self._load_current_into_form()

    def _rename_profile(self) -> None:
        old_name = self._profile_box.currentText()
        text, ok = QtWidgets.QInputDialog.getText(self, "Rename Profile", "Profile name", text=old_name)
        name = text.strip()
        if not ok or not name or name == old_name:
            return
        if name in self._profiles:
            self._error_label.setText(self._read_error or f"Profile '{name}' already exists.")
            return
        profile = self._profiles.pop(old_name)
        self._profiles[name] = replace(profile, name=name)
        cached = self._active_keys.pop(old_name, None)
        if cached is not None and cached[0] == normalized_binding(
            profile.provider, base_url=profile.base_url, protocol=profile.protocol,
        ):
            self._active_keys[name] = cached
        self._refresh_profile_box(name)

    def _delete_profile(self) -> None:
        if len(self._profiles) == 1:
            self._error_label.setText(self._read_error or "At least one profile is required.")
            return
        name = self._profile_box.currentText()
        self._profiles.pop(name)
        self._active_keys.pop(name, None)
        self._refresh_profile_box(next(iter(self._profiles)))
        self._load_current_into_form()

    def _form_profile(self, profile: ModelProfile) -> ModelProfile:
        model = self._model.text().strip()
        if not model:
            raise ConfigError("invalid_profile", f"Profile '{profile.name}' requires a model")
        capacity = self._context_window.text().strip()
        try:
            context_window = int(capacity) if capacity else AgentConfig().context_window
        except ValueError:
            context_window = 0
        if context_window <= 0:
            raise ConfigError("invalid_profile", "Context capacity must be a positive integer")

        preset = self._provider.currentData()
        return replace(
            profile,
            provider=preset.provider_id,
            protocol=self._protocol.currentText() if preset.provider_id == "custom" else preset.protocol,
            base_url=self._base_url.text().strip(),
            model=model,
            context_window=context_window,
            reasoning_effort=self._effort.currentText(),
        )

    def accept(self) -> None:
        if self._read_error:
            return
        name = self._profile_box.currentText()
        original = self._profiles[name]
        try:
            draft = self._form_profile(original)
            binding = normalized_binding(draft.provider, base_url=draft.base_url, protocol=draft.protocol)
            if (original.encrypted_key or original.extra_headers) and binding != normalized_binding(
                original.provider, base_url=original.base_url, protocol=original.protocol,
            ):
                draft = replace(draft, encrypted_key="", extra_headers=None)

            key = self._api_key.text().strip()
            cached = self._active_keys.get(name)
            if not key and not draft.encrypted_key and cached is not None and cached[0] == binding:
                key = cached[1]
            profile, active_key = save_profile_key(draft, key)
            client = build_profile_client(profile, api_key=active_key)
            profiles = {n: p for n, p in self._profiles.items() if n == name or p.model}
            profiles[name] = profile
            write_models_file(dump_profiles(profiles, name), self._config_path)
        except (OSError, REAgentError) as exc:
            self._error_label.setText(str(exc))
            return

        if active_key:
            self._active_keys[name] = (binding, active_key)
        else:
            self._active_keys.pop(name, None)
        self.saved = profile, client, self._active_keys
        super().accept()
