# 打包（V1.0.0，CPU-only）

本目录有两个 PyInstaller onedir 模板，均只走 **V1 CPU 后端**，一起发布到 GitHub Release：

| spec | 入口 | 产物 | 用途 |
|---|---|---|---|
| `noodle_stretcher_cpu.spec` | `src/noodle_stretcher/cli.py` | `dist\音乐拉面师傅_CPU\音乐拉面师傅_CPU.exe` | 桌面版（无控制台） |
| `noodle_stretcher_cli.spec` | `src/noodle_stretcher/cli_v1.py` | `dist\noodle-stretcher-cli\noodle-stretcher-cli.exe` | 独立命令行版（console，不含 PySide6） |

本轮两者均用本机已有的 PyInstaller 6.22.3（仓库外工具目录，未改共享 `.venv`）成功构建：

- 桌面版：329 文件 / 280.7 MiB；主 exe SHA256 `2a34ed8def27ab0bd9f7b0ffa093f00dfb1ae341d4215d9681921a5608d01290`。
- 命令行版：189 文件 / 205.7 MiB；主 exe SHA256 `82e51f457bcdb923857d5650225173e3bf083fc47587f03bad77e257e05ca07d`。

有 PyInstaller 的环境可重建：

```powershell
$env:PYTHONPATH = "<PyInstaller 所在目录>"
.\.venv\Scripts\python.exe -m PyInstaller --noconfirm --clean --distpath dist --workpath build packaging\noodle_stretcher_cpu.spec
.\.venv\Scripts\python.exe -m PyInstaller --noconfirm --clean --distpath dist --workpath build packaging\noodle_stretcher_cli.spec
```

生成物在 `.gitignore` 的 `dist/`、`build/`，不提交 Git。发布时上传两个目录（保留各自的
`_internal\` 整目录），并附带根目录 `LICENSE`、`THIRD_PARTY_NOTICES.md`、
`THIRD_PARTY_SOURCES.md`、`licenses/third_party/`、源码/构建信息与 Release 说明。

两个 spec 都含 `core.v1` 及 v17–v20 内部数学库、`gpu.gpu2pipe`（V1 借用的 CPU 数值函数，
不是 GPU 后端）、`export.audio`、`av`、三份核心数据文件；排除 `torch`/CUDA/GPU 子包。桌面版
另含 `noodle_stretcher.ui.studio` / PySide6；命令行版明确排除 `PySide6`、`shiboken6`、
`noodle_stretcher.ui`。V1 依赖 `numpy`/`scipy`/`soundfile`，桌面界面另需 PySide6-Essentials、av。

## 发布前冒烟状态（2026-12-27）

本轮已实跑：

- 桌面版 `--backend-v1`：standard/fast FLAC 与源码 `v1.process_wav` 参考 SHA256 相同；
  Opus/AAC 可解码；旧 `--backend-v20` 返回 2；无参数 offscreen 启动 5 秒存活。
- 命令行版 `--help`、`--version` 正常；standard/fast FLAC 与桌面版/源码参考 SHA256 相同。
- 源码测试 56 项通过；界面控件/取消行为由 10 项 offscreen QProcess 测试覆盖。打包后的
  桌面窗口内部控件与 50 s 取消未在 exe GUI 里逐项重做。

发布前仍应人工复核新 exe 的第三方许可/源码附件（通知中的版本核验来自 v0.1.0，依赖未变）。
