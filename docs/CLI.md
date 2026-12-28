# 命令行用法（标准线路 V2-frac；旧 V1/V2/V3 可显式选）

> 当前版本 **v1.5.0**（2026-12-28）。`--version` 输出 `NOODLE STRETCHER CLI 1.5.0`。
>
> 档位名与相位修复说明（2026-12-28）：默认质量档 `standard` 已更名 `veryslow`（旧名 `standard` 及短暂用过的 `meticulous` 仍作为兼容别名接受）。默认 `v2frac` 的**每个频带左右共享同一份时间映射**，已解决双声道相位漂移、声像结像准确；旧 `v1` 仍是左右独立事件。下文“标准线路”指默认算法线路 v2frac，不是档位名。

> 发布页已提供 **v1.5.0 Windows x64 预编译包**：`noodle-stretcher_v1.5.0_CPU_win-x64.zip`，解压后运行 `音乐拉面师傅_CPU.exe`。下面同时列出发布包与源码两种入口。

发布包只有一个程序：`dist\音乐拉面师傅_CPU\音乐拉面师傅_CPU.exe`。

- **无参数 / 双击**：打开桌面界面。
- **带参数**：作为命令行程序运行，执行完返回退出码；`--help`/`--version` 同样走命令行。

```powershell
.\dist\音乐拉面师傅_CPU\音乐拉面师傅_CPU.exe --help

.\dist\音乐拉面师傅_CPU\音乐拉面师傅_CPU.exe `
  "E:\Music\example.wav" "E:\Music\example_out.flac" `
  --ratio 1.2 --pitch 0 --profile veryslow --output-format flac
```

源码运行同一入口：

```powershell
$env:PYTHONPATH = "$PWD\src"
.\.venv\Scripts\python.exe -m noodle_stretcher --help
.\.venv\Scripts\python.exe -m noodle_stretcher input.wav output.flac --profile fast
```

标准线路是 `v2frac`（省略 `--stereo-mode` 即用）。旧路径仍可显式选择做对照（均非默认）：

```powershell
.\.venv\Scripts\python.exe -m noodle_stretcher input.wav output.flac --stereo-mode v1
.\.venv\Scripts\python.exe -m noodle_stretcher input.wav output.flac --stereo-mode v2
.\.venv\Scripts\python.exe -m noodle_stretcher input.wav output.flac --stereo-mode v3
```

## 参数

```text
usage: 音乐拉面师傅_CPU.exe [-h] [--ratio RATIO] [--pitch PITCH]
                           [--output-format {flac,opus,aac}]
                           [--profile {veryslow,fast,ultrafast}]
                           [--stereo-mode {v2frac,v1,v2,v3}]
                           [--device {cpu,gpu}] [--version]
                           input output
```

| 参数 | 说明 |
|---|---|
| `input` | 输入音频：WAV / MP3 / OGG / OPUS / FLAC（libsndfile 直接解码）。M4A 请用桌面界面的“添加文件”。 |
| `output` | 输出文件；输出目录需已存在。 |
| `--ratio` | 时长倍率，默认 `1.2`。 |
| `--pitch` | 音高偏移，单位半音，默认 `0`。 |
| `--output-format` | `flac`（默认，无损）、`opus`、`aac`。 |
| `--profile` | `veryslow`（默认，质量优先、最慢；旧名 `standard` / `meticulous` 仍接受）、`fast`（速度优先）或 `ultrafast`（仅 v2frac：32 带 + FP16 链，最快）。 |
| `--stereo-mode` | `v2frac`（默认，标准线路：浮点周期 + 分数延迟；每带左右共享同一时间映射，避免双声道相位漂移）、`v1`（旧逐声道整数周期，左右独立）、`v2`（旧共享左计划）、`v3`（旧相位分组实验）。 |
| `--device` | `cpu`（默认，参考实现）或 `gpu`（本分支可选速度原型；仅支持 `v2frac + veryslow`，需要独立环境可用的 PyTorch+CUDA，默认 CPU 依赖不含 torch；GPU 路径的 insert 规划可选使用本分支提供的 AOT C 内核）。 |
| `--version` | 显示版本并退出（当前 `1.5.0`）。 |
| `-h, --help` | 显示帮助。 |

命令行不会自动推导输出文件名，`output` 必须显式给出。参数错误返回 2；处理失败返回非 0。
进度日志由 V2-frac 核心写到标准错误。

默认 `v2frac` 在每个频带先由左声道生成浮点周期/零交叉时间映射，右声道共享同一份映射
（输出元数据 `stereo_mode="per_band_left_fractional_plan_shared_by_right"`）；左右声道不再
各自选择周期而在输出中相对漂移，声像结像保持准确。`--stereo-mode v1` 兼容路径不在此修复范围内。

`--profile fast` 走 V2-frac fast 档：44 活动带、准入 0.20、周期 1/4 样本
（2 位小数/4 相位）、16-tap Kaiser（β=5.50）、q4 整数坐标、关闭接缝 fade；
`veryslow` 档仍为 87 带、0.16 准入、1/16 样本、32 tap、16 相位与 always fade；旧名 `standard` / `meticulous` 等价。
旧 `--stereo-mode v1/v2/v3` 的 fast 参数保持原样。

`--profile ultrafast` 仅支持默认的 `--stereo-mode v2frac`：32 条活动带（U32 表）、
准入 0.24、七区核心采样率（新增 2/3×fs 大区）、输入解码即转 FP16 且后续音频缓冲
保持 FP16（FFT/乘加内部用 f32/complex64），cleanup 保持 4 阶。其余沿用 fast 的
4 相位/q4、16-tap β=5.50、关闭 fade 与 8 worker。

`--device gpu` 是 2026-12-28 分支上的**可选速度原型**，不改变 CPU 默认行为与发布包：
CPU 仍生成左声道事件计划（左右共享计划语义的来源）；GPU 负责 `veryslow` insert 路径
的共享浮点映射 `q` 展开、fade 元数据/权重、分数延迟 sinc 渲染与逐带 cleanup FFT（CUDA）。
GPU 路径的 insert 累计循环还可由 AOT 编译的原生 C 内核执行（无运行时 JIT；需在包目录
有构建好的 `planner_kernel.dll`，缺失则自动回退纯 Python；`NOODLE_DISABLE_NATIVE_PLANNER=1`
可关闭对照，`NOODLE_PLANNER_DLL` 可指定 DLL 路径，构建说明见 GPU_BACKEND.md）。
delete 的事件规划与 `q` 展开仍走 CPU 纯 Python。当前不支持 `fast`/`ultrafast` 或旧
`--stereo-mode`，也不承诺与 CPU 逐位一致（应使用解码 PCM 的样本差/SNR 验收）。
GPU 插值默认 `chunk=65536`（可用环境变量 `V2_FRAC_GPU_CHUNK` 设正整数覆盖，供显存/速度
对照）；与之前的 `262144` 相比峰值显存明显降低，单次摸底未见明显退化，实测见 GPU_BACKEND.md。
长文件的流式临时 zstd spool 会做 byte-shuffle（CPU/GPU 共用；解码字节不变、临时磁盘占用
更小，结束后仍由现有逻辑删除）。**主机内存未优化**；也不提供 GPU 开关的桌面界面项。

## 相关说明

- 命令行与桌面界面共用同一个标准 V2-frac 核心、同一档位定义与输出格式；桌面界面额外支持 M4A 输入、
  多文件队列、默认输出到原始文件夹（源目录不可写时自动回退）。
- 源码里的 `python -m noodle_stretcher.cli_v1 ...` 是纯命令行入口，等价于带参数的统一入口；
  `pyproject.toml` 也提供源码安装用的 `noodle-stretcher-cli` 命令。
- 兼容入口 `音乐拉面师傅_CPU.exe --backend-v1 ...` 仍可用；旧 `--backend*` 标志已移除。
- V1 环境变量（`V1_WORKERS` 等）同样生效（V2-frac 复用它的档位/线程设置），见 [README](../README.md#环境变量v1专用)。
- GPU 原型的依赖、范围、对拍口径和基准摘要见 [GPU_BACKEND.md](GPU_BACKEND.md)；GPU 路径仅供速度与资源验证，不是 v1.5.0 正式发布功能。
