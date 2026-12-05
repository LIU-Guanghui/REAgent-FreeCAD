"""Minimal FreeCAD GUI workbench registering Target, Source, and Stop host bridges."""

from __future__ import annotations

from typing import Any

import FreeCAD as App
import FreeCADGui as Gui


class _RoleController:
    """Hold the active bridge and GUI dependencies across FreeCAD exec() callbacks."""

    def __init__(self, app: Any, gui: Any) -> None:
        self._app = app
        self._gui = gui
        self._bridge: Any = None
        self._role_label: Any = None
        self._panel: Any = None
        self._bridge_stopping = False

    def selected_role(self) -> str | None:
        """Return the currently bound role, if any."""
        return self._bridge.role if self._bridge is not None else None

    def select_role(self, role: str | None = None) -> None:
        """Bind this window from a role command or the startup environment."""
        import os

        interactive = role is not None
        if not interactive:
            role = os.environ.get("REAGENT_BOOTSTRAP_ROLE")
            if role not in ("source", "target"):
                return
            self._gui.activateWorkbench("REAgentWorkbench")

        from PySide import QtCore, QtWidgets

        from REAgent.host.dispatch import QtMainThreadDispatcher
        from REAgent.host.server import BridgeServer
        from REAgent.protocol import HOST

        window = self._gui.getMainWindow()
        current = self.selected_role()
        if current is not None and current != role:
            msg = f"Cannot bind as {role}: already bound as {current}"
            if interactive:
                QtWidgets.QMessageBox.warning(window, "REAgent", msg)
            else:
                self._app.Console.PrintError(f"[REAgent] {msg}\n")
            return

        if current is None:
            bridge = BridgeServer(
                role,
                dispatcher=QtMainThreadDispatcher(QtCore),
                app=self._app,
                gui=self._gui,
                on_stop=self.stop,
            )
            try:
                msg = bridge.start()
            except OSError as exc:
                if interactive:
                    QtWidgets.QMessageBox.critical(window, "REAgent", f"Cannot bind {role.title()}:\n{exc}")
                else:
                    self._app.Console.PrintError(f"[REAgent] Cannot bind {role}: {exc}\n")
                return
            self._bridge = bridge
            self._app.Console.PrintMessage(f"[REAgent] {msg}\n")

        if self._role_label is None:
            self._role_label = QtWidgets.QLabel(window)
            window.statusBar().addPermanentWidget(self._role_label)

        color = "#2563eb" if role == "source" else "#059669"
        self._role_label.setText(f"REAgent: {role.upper()} · {HOST}:{self._bridge.port}")
        self._role_label.setStyleSheet(f"font-weight: bold; color: {color};")
        self._role_label.show()

        if role == "target" and os.environ.get("REAGENT_CLI_MANAGED") != "1":
            if self._panel is None:
                from REAgent.gui.panel import TargetPanel

                self._panel = TargetPanel(window)
            self._panel.show()
            self._panel.raise_()

    def _close_unmodified_temp_docs(self, opened_docs: tuple[Any, ...]) -> None:
        for doc in opened_docs:
            name = next((name for name, live in self._app.listDocuments().items() if live is doc), None)
            if name is None or doc.FileName:
                continue
            if any(not title.startswith("[REAgent:") for title in (*doc.UndoNames, *doc.RedoNames)):
                continue
            self._app.closeDocument(name)

    def stop(
        self, quit_app: bool = False, opened_docs: tuple[Any, ...] = (), *, close_target: bool = False,
    ) -> None:
        """Stop the bridge after the panel finishes closing or detaching its session."""
        if self._bridge_stopping:
            return
        self._bridge_stopping = True
        window = self._gui.getMainWindow()

        def complete() -> None:
            self._bridge_stopping = False
            if quit_app:
                self._close_unmodified_temp_docs(opened_docs)
            panel, self._panel = self._panel, None
            if panel is not None:
                window.removeDockWidget(panel)
                panel.hide()
                panel.deleteLater()
            self._bridge.stop()
            self._bridge = None
            self._role_label.hide()
            self._app.Console.PrintMessage("[REAgent] Bridge stopped.\n")
            if quit_app:
                window.close()

        if self._panel is not None:
            self._panel.request_shutdown(complete, close_target=close_target)
        else:
            complete()


class _RoleCommand:
    def __init__(self, controller: _RoleController, role: str) -> None:
        self._controller = controller
        self._role = role

    def GetResources(self) -> dict[str, str]:
        label = self._role.title()
        return {"MenuText": label, "ToolTip": f"Bind this FreeCAD window as REAgent {label}"}

    def IsActive(self) -> bool:
        return self._controller.selected_role() is None

    def Activated(self) -> None:
        self._controller.select_role(self._role)


class _StopCommand:
    def __init__(self, controller: _RoleController) -> None:
        self._controller = controller

    def GetResources(self) -> dict[str, str]:
        return {"MenuText": "Stop", "ToolTip": "Stop the active REAgent bridge"}

    def IsActive(self) -> bool:
        return self._controller.selected_role() is not None and not self._controller._bridge_stopping

    def Activated(self) -> None:
        self._controller.stop(close_target=True)


class REAgentWorkbench(Gui.Workbench):
    """Minimal FreeCAD workbench exposing Target, Source, and Stop commands."""

    MenuText = "REAgent"
    ToolTip = "REAgent CAD reconstruction host"

    def Initialize(self) -> None:
        commands = ["REAgentTarget", "REAgentSource", "REAgentStop"]
        self.appendToolbar("REAgent", commands)
        self.appendMenu("REAgent", commands)

    def GetClassName(self) -> str:
        return "Gui::PythonWorkbench"


_controller = _RoleController(App, Gui)
Gui.addCommand("REAgentTarget", _RoleCommand(_controller, "target"))
Gui.addCommand("REAgentSource", _RoleCommand(_controller, "source"))
Gui.addCommand("REAgentStop", _StopCommand(_controller))
Gui.addWorkbench(REAgentWorkbench())
_controller.select_role()
