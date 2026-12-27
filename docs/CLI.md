# 命令行用法（V1）

发布包只有一个程序：`dist\音乐拉面师傅_CPU\音乐拉面师傅_CPU.exe`。

- **无参数 / 双击**：打开桌面界面。
- **带参数**：作为命令行程序运行，执行完返回退出码；`--help`/`--version` 同样走命令行。

```powershell
.\dist\音乐拉面师傅_CPU\音乐拉面师傅_CPU.exe --help

.\dist\音乐拉面师傅_CPU\音乐拉面师傅_CPU.exe `
  "E:\Music\example.wav" "E:\Music\example_out.flac" `
  --ratio 1.2 --pitch 0 --profile standard --output-format flac
```

源码运行同一入口：

```powershell
$env:PYTHONPATH = "$PWD\src"
.\.venv\Scripts\python.exe -m noodle_stretcher --help
.\.venv\Scripts\python.exe -m noodle_stretcher input.wav output.flac --profile fast
```

实验性立体声路径（默认仍是 V1；**只做过跑通 smoke，未验证质量**）：

```powershell
.\.venv\Scripts\python.exe -m noodle_stretcher input.wav output.flac --stereo-mode v2
.\.venv\Scripts\python.exe -m noodle_stretcher input.wav output.flac --stereo-mode v3
```

## 参数

```text
usage: 音乐拉面师傅_CPU.exe [-h] [--ratio RATIO] [--pitch PITCH]
                           [--output-format {flac,opus,aac}]
                           [--profile {standard,fast}]
                           [--stereo-mode {v1,v2,v3}] [--version]
                           input output
```

| 参数 | 说明 |
|---|---|
| `input` | 输入音频：WAV / MP3 / OGG / OPUS / FLAC（libsndfile 直接解码）。M4A 请用桌面界面的“添加文件”。 |
| `output` | 输出文件；输出目录需已存在。 |
| `--ratio` | 时长倍率，默认 `1.2`。 |
| `--pitch` | 音高偏移，单位半音，默认 `0`。 |
| `--output-format` | `flac`（默认，无损）、`opus`、`aac`。 |
| `--profile` | `standard`（默认，质量优先）或 `fast`（速度优先）。 |
| `--stereo-mode` | 实验路径：`v1`（默认，逐声道独立）、`v2`（左右共享左计划）、`v3`（相位分三组、右看左误差）。v2/v3 尚未做质量验证。 |
| `--version` | 显示版本并退出。 |
| `-h, --help` | 显示帮助。 |

命令行不会自动推导输出文件名，`output` 必须显式给出。参数错误返回 2；处理失败返回非 0。
进度日志由 V1 核心写到标准错误。

## 相关说明

- 命令行与桌面界面共用同一个 V1 核心、同一档位定义与输出格式；桌面界面额外支持 M4A 输入、
  多文件队列、默认输出到原始文件夹（源目录不可写时自动回退）。
- 源码里的 `python -m noodle_stretcher.cli_v1 ...` 是纯命令行入口，等价于带参数的统一入口；
  `pyproject.toml` 也提供源码安装用的 `noodle-stretcher-cli` 命令。
- 兼容入口 `音乐拉面师傅_CPU.exe --backend-v1 ...` 仍可用；旧 `--backend*` 标志已移除。
- V1 环境变量（`V1_WORKERS` 等）同样生效，见 [README](../README.md#环境变量v1专用)。
