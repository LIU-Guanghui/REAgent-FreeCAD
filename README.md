# REAgentFreeCAD

English | [简体中文](docs/README.zh-CN.md)

**Reconstruct editable FreeCAD parts with an agent from STP, STL, engineering drawings, images, or text.**

**REAgent** is an AI assistant running inside FreeCAD. It controls reconstruction from the editable **Target** window and optionally inspects an external reference model in a separate read-only **Source** window.

## Features

- **/stp2cad** Reconstruct an STP file containing a single solid as a parametric model.
- **/stl2cad** Reconstruct an STL mesh representing a single solid as a parametric model.
- **/drawing2cad** Build a model from a fully dimensioned DXF engineering drawing.
- **/image2cad** Reconstruct a part from reference images such as photos, screenshots, or hand-drawn sketches.
- **/text2cad** Build a model from a text description of the required shape, dimensions, and features.

The images below illustrate a reconstructed parametric feature tree in Target and multi-view visual comparisons.

<p align="center">
  <a href="docs/result.png"><img src="docs/result.png" alt="Reconstructed parametric part and native feature tree in the Target window" width="1024"></a><br>
</p>

<p align="center">
  <a href="docs/comparison.png"><img src="docs/comparison.png" alt="Front, top, right and isometric views comparing Source and Target in the Image window" width="1024"></a><br>
</p>

## Installation and configuration

Requires **FreeCAD 1.1 or later** and uses its bundled Python (3.10+) and Qt environment.

Close FreeCAD, then copy the repository's `addon/REAgent/` folder into the `Mod` folder in your FreeCAD installation directory.

The following example uses `C:\Program Files\FreeCAD 1.1`; adjust it to your installation path. Run the PowerShell command from the repository root. Writing to `Program Files` may require administrator privileges:

```powershell
Copy-Item -LiteralPath '.\addon\REAgent' -Destination 'C:\Program Files\FreeCAD 1.1\Mod' -Recurse -Force
```

After installation, `<FreeCAD installation directory>/Mod/REAgent/InitGui.py` should exist.

## Quick start

1. **Bind the window(s):** Launch FreeCAD and switch to the **REAgent** workbench. For `/text2cad`, `/image2cad`, or general chat, open one FreeCAD process and click **Target**. For `/stp2cad`, `/stl2cad`, or `/drawing2cad`, also open a second separate FreeCAD process and click **Source**.
2. **Configure the model:** In the **Target** panel, open **Settings**, select a provider (such as **Anthropic**, **OpenAI**, **DeepSeek**, **Gemini**, etc.), enter **Model** and **API key**, and save. Profiles are stored in `~/.reagent/models.json`. Services used for reconstruction should support streaming, tool calling, and image input.
3. **Start chatting:** In the **Target** panel, click **New chat** to converse directly.
4. **Start a reconstruction task:** Type `/` to choose a command (`/stp2cad`, `/stl2cad`, `/drawing2cad`, `/image2cad`, `/text2cad`), select the input file, output folder, and instructions in the dialog, and click **Start**.
5. **Observe and adjust:** Follow progress in the transcript, click **Image** to inspect the latest single, four-view, or side-by-side comparison renders, and click **Journal** to inspect the log. Click **Pause** to interrupt a turn, or send regular messages to refine the model.
6. **Save and finish:** Inspect the native feature tree and editable parameters in the Target window, click **Save** to save the `.FCStd` file, and click **End chat** when finished to release the session binding.

## CLI example

**REAgent** provides a 10-command CLI (`python -m REAgent`): `launch`, `stop`, `status`, `open`, `task`, `run`, `verify`, `save`, `close`, and `call`.

After saving a model profile in `~/.reagent/models.json`, run the script below (adjust `freecad_dir` if needed). It launches an isolated Target FreeCAD instance, opens a session, creates a 10 mm cube via `text2cad`, saves it as `.FCStd`, releases the binding, and closes the CLI-managed instance:

```python
import json
import os
import subprocess
import tempfile
from pathlib import Path

freecad_dir = Path(r"C:\Program Files\FreeCAD 1.1")
cli_command = [str(freecad_dir / "bin" / "python.exe"), "-m", "REAgent"]
cli_env = {**os.environ, "PYTHONPATH": str(freecad_dir / "Mod")}

def run_cli(*args):
    output = subprocess.check_output([*cli_command, *args], env=cli_env)
    payload = json.loads(output)
    if not payload.get("ok"):
        raise RuntimeError(payload.get("error"))
    return payload["result"]

session_dir = Path(tempfile.mkdtemp(prefix="reagent-box-"))
run_cli("launch", "--role", "target", "--freecad-exe", str(freecad_dir / "bin" / "FreeCAD.exe"))
try:
    run_cli("open", "--session-dir", str(session_dir))
    run_cli(
        "task", "text2cad",
        "--session-dir", str(session_dir),
        "--prompt", "Create a solid 10 mm x 10 mm x 10 mm box at the origin.",
        "--run",
    )
    print(run_cli("verify")["status"])
    saved = run_cli("save")
    print(saved["path"])
finally:
    run_cli("close")
    run_cli("stop", "--role", "target", "--quit")
```

## License

[MIT License](LICENSE). The complete Addon includes the same [license](addon/REAgent/LICENSE).
