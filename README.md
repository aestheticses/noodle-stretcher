# 音乐拉面师傅 GPU 版 · NOODLE STRETCHER GPU

独立的 GPU 源码分支，基于 CPU 版 v1.5.0 的 **SLCI-TSM / V2-frac** 时间伸缩算法与桌面界面。**本分支只有源码：不打包 exe，不上传 Release，不向 Git 远端推送。**

GPU 版把桌面界面和命令行都固定到 CUDA 后端，当前只支持 **V2-frac + veryslow（质量优先）**。CPU 版仍留在 `main` 分支，单独发布。

## 界面

GPU 界面从 CPU 版派生，放在 [`src/noodle_stretcher/ui/studio_gpu.py`](src/noodle_stretcher/ui/studio_gpu.py)。布局、文件队列、中文/英文切换和导出行为沿用 CPU 版，只改了版本身份和运行档位：

- 标题为“音乐拉面师傅 GPU / NOODLE STRETCHER GPU”，版本标记 `v1.5.0 GPU`；
- 右上角显示“本地 GPU 处理”；
- GPU 质量下拉只保留“质量优先”（英文 `Quality`），对应 `veryslow`；
- 后台任务固定传 `--device gpu --stereo-mode v2frac --profile veryslow`；
- 输出文件名带 `_GPU_`，如 `song_GPU_x1.2.flac`；
- 不提供 CPU、快速档或旧 V1/V2/V3 的界面选项。

![GPU 版界面](docs/gpu_edition_ui_zh.png)

## 运行

需要 Windows x64（当前只在 Windows 10 x64 实测）、Python 3.12、带 CUDA 的 PyTorch，以及 GUI 使用的 PySide6 / PyAV。GPU 运行环境实测为 **RTX 4060 Ti 16 GB / CUDA 12.8 / torch 2.11.0+cu128**；其它 GPU、驱动和系统未实测。

先按 PyTorch 官方说明装好带 CUDA 的 torch，再安装项目：

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -U pip
# 先按 PyTorch 官方 CUDA 版说明安装 torch；
# 或已配置好 CUDA 源时用： pip install -e ".[ui,gpu]"
.\.venv\Scripts\python.exe -m pip install -e ".[ui]"
```

启动 GPU 桌面界面：

```powershell
.\.venv\Scripts\python.exe -m noodle_stretcher
```

或双击 `run_stretch_studio.bat`。无参数进入 GPU 界面；带参数进入 GPU 命令行。

命令行示例：

```powershell
.\.venv\Scripts\python.exe -m noodle_stretcher input.wav output.flac `
  --ratio 1.2 --pitch 0 --output-format flac
```

- `--ratio`：时长倍率；`--pitch`：半音偏移，两者互不绑定。
- `--output-format`：`flac`（默认）、`opus`、`aac`。
- `--profile`：只接受 `veryslow`；`standard` / `meticulous` 只作兼容别名并归一为 `veryslow`。
- `--device gpu`、`--stereo-mode v2frac` 可以写，但可选值固定为 `gpu` 和 `v2frac`。
- `--version` 输出 `NOODLE STRETCHER GPU CLI 1.5.0`。
- 输入格式：WAV / FLAC / MP3 / OGG / OPUS；M4A 用桌面界面。输出目录需已存在。
- 传入 `--device cpu`、`--profile fast`、`--profile ultrafast`、`--stereo-mode v1|v2|v3` 或 `--backend-v1` 会直接报参数错误，不会偷偷回退 CPU。

完整命令行说明见 [`docs/CLI.md`](docs/CLI.md)。

## 与 CPU 版的关系

本分支对外只提供 GPU 版；但 GPU 后端还没有把所有环节搬上 GPU，所以仓库里仍保留 CPU 宿主代码与参考实现：

- **GPU 负责**：`veryslow` insert 路径的共享浮点映射 `q` 展开、fade 元数据/权重、分数延迟 sinc 渲染、逐带 cleanup FFT（cuFFT）。
- **CPU 宿主负责**：左声道浮点零交叉和周期、insert/delete 事件规划、静音 gap、分带、外围重采样、共享大区累加、RMS、后 EQ 和文件写出。
- insert 的累计状态机可选使用提前编译的 C 内核 `planner_kernel.dll`（无运行时 JIT；DLL 缺失时自动回退纯 Python）。它已在包目录存在，源码可由 `tools/build_planner_native.py` 重建；第四轮清理了 Zig 构建缓存，重建需要重新安装 Zig。
- delete 的规划和 `q` 展开、`fast` / `ultrafast` 渲染仍只在 CPU 实现，因此 GPU 版不提供这些档位。
- 源码里的内部测试和 CPU 参考函数仍会被调用；它们不是本分支对外提供的 CPU 产品路径。

共享映射不变量保持不变：每个频带的右声道始终复用左声道的浮点时间映射，元数据仍是 `per_band_left_fractional_plan_shared_by_right`，不会退回左右独立选周期。

## 速度

测试条件：固定 `ratio=1.2`、`pitch=0`、`veryslow`、`v2frac`、FLAC；parent wall 包含 Python/torch/CUDA 启动与导入。第二轮是 CPU/GPU 交替配对，第三轮是 GPU Python / GPU Native 交替配对；两组数字不同轮，不能直接拼成同一轮对比。

第二轮 CPU/GPU 配对（2 轮 / 1 轮）：

| 输入 | CPU | GPU | 加速 |
|---|---:|---:|---:|
| 第三民族交响乐前 40 s | 71.81 s | 14.76 s | 4.87× |
| 玉兰操 20–30 s 切片（10 s） | 14.36 s | 6.33 s | 2.27× |
| 氛围人声 `test.wav`（26.39 s） | 38.42 s | 11.53 s | 3.33× |

第三轮 AOT 原生 insert 规划器相对纯 Python GPU 路径：

| 输入 | GPU Python | GPU Native | 加速 |
|---|---:|---:|---:|
| 第三民族交响乐前 40 s | 14.96 s | 10.98 s | 1.36× |
| 玉兰操 20–30 s 切片（10 s） | 6.67 s | 5.47 s | 1.22× |
| 氛围人声 `test.wav`（26.39 s） | 12.11 s | 9.95 s | 1.22× |

第四轮把显存 chunk 默认值降到 65536、改用 int32 gather 索引，并给长文件 spool 加 byte-shuffle。当时 KeyShot 占用 GPU，没有取得严格空载 A/B，只做了单次摸底，因此这轮不给出新的端到端加速比。

正确性：GPU 路径对 CPU 参考在三个样本上的 SNR 约 **96.3–96.7 dB**，帧数、采样率、声道和有限性正确，事件统计与共享映射一致；原生规划与 Python 规划的逐带 `counts / gap_zero_insert / inserted` 相同，最终原生 GPU 与 Python GPU 的 SNR 约 **119–126 dB**。GPU 不是 CPU 的逐位相同实现，验收使用解码 PCM 的样本差和 SNR，不用 FLAC 文件哈希。

## 已知边界

- GPU 利用率仍然不高：第三轮后 40 s 输入的平均 GPU 利用率约 21.2%，主要等待 CPU 侧的零交叉/静音区域预处理和事件规划。
- 只验证了 `veryslow`、`v2frac`、`ratio=1.2`、`pitch=0` 的 FLAC 路径；其它倍率/音高和 opus/aac 仅由共享管线覆盖，未做逐项 GPU 专项基准。
- 没有做主观听感盲测；当前结论是数值与速度，不是“GPU 版听感优于 CPU 版”。
- 显存占用优化（chunk/int32 索引）、运行时 spool 磁盘占用优化和构建缓存清理已包含在本分支，详见 [`docs/GPU_BACKEND.md`](docs/GPU_BACKEND.md) 与归档报告；主机内存没有做专项优化。
- 仅在本机验证，未推送、未创建 PR/Release，也没有预编译 exe。
- 本轮改动后的全量测试为 **127 项：120 通过、6 失败、1 跳过**；6 项失败与未修改 `main` 上的既有逐样本相等断言相同，新增的 GPU 界面/命令行 5 项测试全部通过。

## 文档与证据

- [GPU 后端说明](docs/GPU_BACKEND.md)：替换边界、共享映射不变量、各轮实现、数值差异与复现命令。
- [命令行用法](docs/CLI.md)：GPU 版参数、固定档位与错误行为。
- [GPU 加速归档](<../stretch_design_notes/V1.5.0_GPU加速_20261228/README.md>)：旧 GPU 方法参考、各轮报告、日志、基准脚本与输出样例。
- 试听页与 CPU 版发布包属于 `main` 分支，不在本分支提供：[CPU 版 v1.5.0 Release](https://github.com/aestheticses/noodle-stretcher/releases/tag/v1.5.0)。

项目原创代码许可证为 **MPL-2.0**；PyTorch、PySide6、FFmpeg 等第三方组件遵循各自许可证。
