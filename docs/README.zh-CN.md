# REAgentFreeCAD

[English](../README.md) | 简体中文

**让 Agent 从 STP、STL、工程图、图片或文字需求中重建可编辑的 FreeCAD 零件。**

**REAgent** 是运行在 FreeCAD 内的 AI 助手：由可编辑的 **Target** 窗口承担主控与参数化建模；在需要对照外部模型或工程图时，可同时打开独立的只读 **Source** 窗口。

## 功能特性

- **/stp2cad：** 将含单个实体的 STP 文件重建为参数化模型。
- **/stl2cad：** 将含单个实体的 STL 网格重建为参数化模型。
- **/drawing2cad：** 根据标注完整的 DXF 工程图建模。
- **/image2cad：** 从照片、截图或手绘等参考图片重建零件。
- **/text2cad：** 按文字描述中的形状、尺寸和特征要求建模。

下图展示 Target 窗口中的参数化特征树以及多视角对照效果。

<p align="center">
  <a href="result.png"><img src="result.png" alt="Target 窗口中的参数化重建零件与原生特征树" width="1024"></a><br>
</p>

<p align="center">
  <a href="comparison.png"><img src="comparison.png" alt="Image 窗口中 Source 与 Target 的正视、俯视、右视和等轴测视图对照" width="1024"></a><br>
</p>

## 安装与配置

需要 **FreeCAD 1.1 或更新版本**，使用 FreeCAD 自带的 Python（3.10+）和 Qt 环境。

关闭 FreeCAD，将仓库中的 `addon/REAgent/` 文件夹复制到 FreeCAD 安装目录的 `Mod` 文件夹。

以下以 `C:\Program Files\FreeCAD 1.1` 为例，请按实际安装路径调整。在仓库根目录执行 PowerShell 命令；写入 `Program Files` 可能需要管理员权限：

```powershell
Copy-Item -LiteralPath '.\addon\REAgent' -Destination 'C:\Program Files\FreeCAD 1.1\Mod' -Recurse -Force
```

安装后应存在 `<FreeCAD 安装目录>/Mod/REAgent/InitGui.py`。

## 快速开始

1. **绑定窗口：** 启动 FreeCAD 并切换到 **REAgent** 工作台。若执行 `/text2cad`、`/image2cad` 或普通对话，只需打开一个 FreeCAD 进程并点击 **Target** 。若执行 `/stp2cad`、`/stl2cad` 或 `/drawing2cad`，请再打开第二个独立 FreeCAD 进程并点击 **Source** 。
2. **配置模型：** 在 **Target** 面板打开 **Settings**，选择服务商（如 **Anthropic**、**OpenAI**、**DeepSeek**、**Gemini** 等），填写 **Model** 与 **API key** 并保存。配置统一保存在 `~/.reagent/models.json` 中。重建任务所用模型服务须支持流式响应、工具调用与图像输入。
3. **开始对话：** 在 **Target** 面板点击 **New chat** 即可直接对话。
4. **重建任务：** 输入 `/` 选择命令（`/stp2cad`、`/stl2cad`、`/drawing2cad`、`/image2cad`、`/text2cad`），在弹窗中选择输入文件、输出目录和补充说明后点击 **Start**。
5. **观察与调整：** 在对话区实时查看进度；通过 **Image** 查看最新单视角/四视角/左右拼图，通过 **Journal** 查阅日志；需要中断当前轮次时点击 **Pause**，也可继续发送普通消息调整模型。
6. **保存与结束：** 在 Target 窗口核对原生特征树和可编辑参数，点击 **Save** 保存 `.FCStd` 模型文件；完成后点击 **End chat** 释放会话绑定。

## CLI 调用示例

**REAgent** 提供 10 条命令行子命令（`python -m REAgent`）：`launch`、`stop`、`status`、`open`、`task`、`run`、`verify`、`save`、`close`、`call`。

先按上文在 `~/.reagent/models.json` 保存模型配置，再运行下列 Python 脚本（按实际位置调整 `freecad_dir`）。示例拉起隔离的 Target FreeCAD 实例、开启会话、用 `text2cad` 建立 10 mm 实心立方体、保存 `.FCStd`，随后释放绑定并退出 CLI 托管实例：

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

## 许可证

[MIT License](../LICENSE)，完整 Addon 内附有同一份[许可证](../addon/REAgent/LICENSE)。
