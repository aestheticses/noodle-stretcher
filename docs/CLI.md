# GPU 版命令行用法

> 当前版本 **v1.5.1 GPU 源码版**。`--version` 输出 `NOODLE STRETCHER GPU CLI 1.5.1`。
>
> 本分支仓库只提交源码：exe 仅在本地构建自用，不提交到仓库，也不上传 Release。CPU 版命令行与发布包在 `main` 分支（仍为 1.5.0）。

GPU 版公开入口只有一个算法组合：**CUDA + V2-frac + veryslow（质量优先）**。它沿用 CPU 版的共享时间映射规则（`per_band_left_fractional_plan_shared_by_right`），不提供 CPU 档位、快速档和旧 V1/V2/V3 路径。

## 入口

```powershell
$env:PYTHONPATH = "$PWD\src"

# 桌面界面（无参数）
.\.venv\Scripts\python.exe -m noodle_stretcher

# 命令行
.\.venv\Scripts\python.exe -m noodle_stretcher input.wav output.flac `
  --ratio 1.2 --pitch 0 --output-format flac

# 帮助 / 版本
.\.venv\Scripts\python.exe -m noodle_stretcher --help
.\.venv\Scripts\python.exe -m noodle_stretcher --version
```

`run_backend.bat` 把参数原样转给同一个 GPU 命令行入口；`run_stretch_studio.bat` 启动 GPU 桌面界面。源码安装后的 `noodle-stretcher`、`noodle-stretcher-gpu`、`noodle-stretcher-gpu-cli`、`noodle-stretcher-cli` 也都指向同一个入口。

## 参数

```text
usage: 音乐拉面师傅 GPU 版 [-h] [--ratio RATIO] [--pitch PITCH]
                         [--output-format {flac,opus,aac}]
                         [--profile PROFILE] [--device {gpu}]
                         [--stereo-mode {v2frac}] [--version]
                         input output
```

| 参数 | 说明 |
|---|---|
| `input` | 输入音频：WAV / FLAC / MP3 / OGG / OPUS（libsndfile 直接解码）；M4A 请用桌面界面的“添加文件”。 |
| `output` | 输出文件；输出目录需已存在。 |
| `--ratio` | 时长倍率，默认 `1.2`。 |
| `--pitch` | 音高偏移，单位半音，默认 `0`。 |
| `--output-format` | `flac`（默认，无损）、`opus`、`aac`。 |
| `--profile` | 只接受 `veryslow`；`standard` / `meticulous` 仅作兼容别名并归一为 `veryslow`。 |
| `--device` | 只接受 `gpu`，默认就是 `gpu`。 |
| `--stereo-mode` | 只接受 `v2frac`，默认就是 `v2frac`。 |
| `--version` | 显示 GPU 版版本并退出（当前 `1.5.1`）。 |
| `-h, --help` | 显示帮助。 |

命令行不会自动推导输出文件名，`output` 必须显式给出。参数错误返回 2；处理失败返回非 0。处理进度写到标准错误。

## 被拒绝的 CPU 选项

`--device cpu`、`--profile fast`、`--profile ultrafast`、`--stereo-mode v1|v2|v3` 在 GPU 版中都会直接报参数错误，不会静默回退到 CPU。`--backend-v1` 等旧的 CPU 专用入口同样被拒绝。

内部源码和测试仍保留 CPU 参考实现与 `core.v1` 的通用解析器，因为 GPU 后端需要 CPU 做零交叉、事件规划、分带、外围合成和输出；它们不是本分支对外提供的 CPU 产品入口。

## 实际执行范围

- CPU 生成左声道浮点零交叉与周期；每个频带的右声道共享同一份左声道时间映射。
- GPU 负责 `veryslow` 的 insert 共享映射 `q` 展开、fade 元数据/权重、分数延迟 sinc 渲染与逐带 cleanup FFT（cuFFT）。
- GPU 路径的 insert/delete 事件规划循环由 AOT 原生 C 内核执行（ABI 3，仅 `device="gpu"`；DLL 缺失时自动回退纯 Python）；CPU 默认路径仍是纯 Python，本分支没有 CPU 产品入口或专用 CPU 快速循环。
- delete 的源时间映射 `q`/fade 元数据由 AOT C 内核 `build_delete_mapping_f32` 在 CPU 上构造后上传 GPU（不是 GPU 构造；`NOODLE_DISABLE_NATIVE_MAPPING=1` 可回退 Python 参考）；GPU 版不提供 `fast` / `ultrafast`。
- 当前 GPU 插值默认 `chunk=65536`，长文件流式 zstd spool 使用 byte-shuffle。数值验收以解码 PCM 的样本差/SNR 为准，不保证与 CPU 逐位相同。
- 显存与临时磁盘处理的详细实现和基准见 [GPU_BACKEND.md](GPU_BACKEND.md)。

## 诊断环境变量（可选，默认关闭）

- `NOODLE_CHUNK_TRACE_DIR`：多进程块级流水线使用（源码与 1.5.1 冻结 exe 均有效）。**默认不设置**：不创建 trace 目录、文件或日志。设为目录路径后，父进程写 `parent_trace.jsonl`、每个 worker 写 `worker_trace_<pid>.jsonl`，记录 worker 启动、块领取/完成、`render_done` 耗时与帧数、`worker_exit` 的 GPU/规划器计数、合并/峰值扫描/编码阶段时间；不改变计划、计算或输出。每次运行请给一个全新的空目录，避免与旧轮次混合。
- 多进程默认自动开启（仅 `device=gpu` + `veryslow` 的 float32 流式路径；只有 1 个外层块时自动为单进程）：块数 `N=ceil(总时间/40秒)`，批次数 `B=ceil(N/8)`，进程数 `P=ceil(N/B)`，内部 worker 数 `W=min(4,ceil(9/P))`。例如 1 块 `1×4`、2 块 `2×4`、9 块两批 `5+4` 即 `5×2`、23 块三批 `8+8+7` 即 `8×2`。
- 可显式覆盖：`NOODLE_CHUNK_PROCESSES`（未设置/空白自动；设为 `1` 关闭；显式值封顶 8）、`V20_WORKERS`、`NOODLE_CHUNK_STAGGER_S`（默认 2 秒）、`NOODLE_CHUNK_DISPATCH`（默认 dynamic，`static` 回退轮询）。
