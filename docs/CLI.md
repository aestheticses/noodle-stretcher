# 命令行版（V1）

发布包同时提供桌面版和命令行版。命令行版是独立 console 程序，不加载 Qt，和桌面版使用
同一个 `noodle_stretcher.core.v1` 核心与 `standard` / `fast` 定义。

```powershell
# Release 解压后的命令行版
.\noodle-stretcher-cli\noodle-stretcher-cli.exe --help

# 源码运行
$env:PYTHONPATH = "$PWD\src"
.\.venv\Scripts\python.exe -m noodle_stretcher.cli_v1 --help
```

## 用法

```text
noodle-stretcher-cli.exe [-h] [--ratio RATIO] [--pitch PITCH]
                         [--output-format {flac,opus,aac}]
                         [--profile {standard,fast}] [--version]
                         input output
```

| 参数 | 说明 |
|---|---|
| `input` | 输入音频文件（由 libsndfile 直接解码；常见 WAV / FLAC / OGG / MP3）。M4A 请用桌面版或先转成 WAV。 |
| `output` | 输出文件；输出目录需已存在。 |
| `--ratio` | 时长倍率，默认 `1.2`。 |
| `--pitch` | 音高偏移，单位半音，默认 `0`。 |
| `--output-format` | `flac`（默认，无损）、`opus`、`aac`。 |
| `--profile` | `standard`（默认，质量优先）或 `fast`（速度优先）。 |
| `--version` | 显示版本并退出。 |
| `-h, --help` | 显示帮助。 |

示例（PowerShell）：

```powershell
.\noodle-stretcher-cli\noodle-stretcher-cli.exe `
  "E:\Music\example.wav" "E:\Music\example_out.flac" `
  --ratio 1.2 --pitch 0 --profile standard --output-format flac
```

默认输出为 FLAC PCM24；`opus` 为 220 kbps VBR（输入需 < 88.2 kHz）；`aac` 为质量 VBR。
命令行不会自动推导输出文件名，`output` 必须显式给出。参数错误返回 2；处理失败返回非 0。
进度日志由 V1 核心写到标准输出/标准错误。

## 与桌面版的关系

- 两个可执行文件同一核心、同样默认 `standard`、`fast`、以及 FLAC/Opus/AAC 输出。
- 桌面版 exe 的 `--backend-v1`（`音乐拉面师傅_CPU.exe --backend-v1 ...`）仍可用于兼容调用；
  独立命令行版入口是 `noodle-stretcher-cli.exe`（源码模块 `noodle_stretcher.cli_v1`）。
- 源码安装时也会提供 `noodle-stretcher-cli` 命令（pyproject `[project.scripts]`）。
- 复杂输入与 queue、M4A 解码、默认输出到源文件旁/回退等由桌面版处理；命令行版只处理单个
  输入文件并写入显式 `output`。
- V1 环境变量（`V1_WORKERS` 等）对两个入口同样生效，见 [README](../README.md#环境变量)。

## 验证

- `tests/test_cli_v1.py` 覆盖入口转发、`--help`/`--version`、所有参数传到 V1 核心。
- PyInstaller console 包 `dist\noodle-stretcher-cli\` 已构建并实跑：`--help`、`--version`、
  standard/fast FLAC 输出与桌面 exe/源码 API 的参考 SHA256 相同。
