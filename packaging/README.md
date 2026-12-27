# 打包（V1.0.0，CPU-only，单一统一 exe）

> 注（2026-12-28）：默认质量档 `standard` 已更名 `veryslow`（旧名 `standard` / `meticulous` 仍兼容）；本文是 v1.0.0 打包时的记录，下文保留当时的原名。

> 注（2026-12-28）：v1.5.0 目前仅发布源码，**未重新打包 exe**；下面的构建记录、文件名与哈希均属于 v1.0.0。

本目录只有一个 PyInstaller onedir 模板 `noodle_stretcher_cpu.spec`，入口
`src/noodle_stretcher/cli.py`，产物为 `dist\音乐拉面师傅_CPU\音乐拉面师傅_CPU.exe`。

- **无参数 / 双击**：启动 V1 桌面界面；入口会隐藏本进程独占的控制台窗口。
- **带参数**：启动 V1 命令行（`--help`、`--version`、`input output ...`）。
- 两种用法共用同一个 V1 核心与可执行文件，不再单独发布命令行 exe。

已用本机 PyInstaller 6.22.3（仓库外工具目录，未改共享 `.venv`）构建：

- 329 文件 / 280.7 MiB；先在重建后 10,906,150 B 的 exe 上加自签 Authenticode 签名
  （+1,778 B，签名后 10,907,928 B），最终 SHA256
  `74570613c911e987f819a4d9b961a7e837d2f3a7da59cd294b8dd7ef4603b9eb`。
- 采用 console 子系统以便命令行正常阻塞/输出；双击无参数时隐藏 console 窗口，从已有
  cmd/PowerShell 无参数启动则不会隐藏用户终端。GUI 启动后端时子进程继承隐藏控制台
  （并带 `NOODLE_STRETCHER_HIDDEN_CHILD=1` 兜底），实测没有新的可见控制台窗口。

重建：

```powershell
$env:PYTHONPATH = "<PyInstaller 所在目录>"
.\.venv\Scripts\python.exe -m PyInstaller --noconfirm --clean --distpath dist --workpath build packaging\noodle_stretcher_cpu.spec
```

生成物在 `.gitignore` 的 `dist/`、`build/`，不提交 Git。发布时上传
`dist\音乐拉面师傅_CPU\` 整个目录，并附根目录 `LICENSE`、`THIRD_PARTY_NOTICES.md`、
`THIRD_PARTY_SOURCES.md`、`licenses/third_party/`、源码/构建信息与 Release 说明。

**签名在构建之后、压缩之前**：当前 exe 有自签开发者签名（Subject `CN=赵水六`，不受公共
CA 信任，不消除 SmartScreen）；重建会抹掉签名，必须重新应用，步骤/公开证书/备份见
`packaging/SIGNING.md`。
不要签 `_internal` 里的第三方组件。

Spec 含 `noodle_stretcher.ui.studio`、`cli_v1`、`core.v1` 及 v17–v20 内部数学库、
`gpu.gpu2pipe`（V1 借用的 CPU 数值函数，不是 GPU 后端）、`export.audio`、`av` 与三份核心
数据文件；排除 `torch`/CUDA/GPU 子包。V1 依赖 `numpy`/`scipy`/`soundfile`，界面另需
`PySide6-Essentials`/`av`。

## 发布冒烟状态（2026-12-27）

已实跑：

- 无参数（以独立新控制台模拟双击）只出现主窗口，无可见 `ConsoleWindowClass`。
- `--help` 正常（含 OPUS 输入）；`--version` 显示 `NOODLE STRETCHER CLI 1.0.0`。
- 命令行直达与 `--backend-v1` 的 standard/fast FLAC 与源码参考 SHA256 相同；`.opus`
  输入可处理；Opus/AAC 输出可解码；旧 `--backend-v20` 返回 2。
- 全量源码测试 60 项通过（界面端到端、命令行入口与统一分发）。

第三方许可/源码附件已按 v0.1.0 清单复核；v1.0.0 依赖未变，对应源码随 Release 一并提供。
