# 音乐拉面师傅 GPU 加速分支

状态：独立 GPU 源码分支 `feat/gpu-backend`。公开 GUI 与 CLI 固定使用 CUDA + V2-frac + `veryslow`；只提供源码，不打包 exe，不上传 Release。

## 范围

- 本分支只保留 GPU 加速部分：`gpu/v2frac_gpu.py` 以及 V2-frac / v19 / v20 的 GPU 接入。
- 不包含 CPU 加速实现：AOT 原生 insert 规划器（`planner_native` / `planner_kernel` / Zig 构建脚本）和专用规划快速循环已移除；事件规划走与 CPU 参考相同的纯 Python 循环。
- CPU 宿主/参考代码继续保留：左声道浮点零交叉、周期、insert/delete 计划、静音 gap、分带、外围重采样、共享大区累加、RMS、后 EQ 和文件写出仍在 CPU 上完成；GPU 运行需要这些代码。
- 公开入口不提供 CPU、`fast`、`ultrafast` 或旧 `--stereo-mode v1/v2/v3`；这些参数会直接报错，不会静默回退 CPU。

## 运行

需要可用的 PyTorch + CUDA。本机实测环境：RTX 4060 Ti 16 GB、Windows 10 x64、CUDA 12.8、torch 2.11.0+cu128。

```powershell
$env:PYTHONPATH = "$PWD\src"

# GPU 桌面界面
.\.venv\Scripts\python.exe -m noodle_stretcher

# GPU 命令行
.\.venv\Scripts\python.exe -m noodle_stretcher input.wav output.flac `
  --ratio 1.2 --pitch 0 --output-format flac
```

- 无参数启动独立 GPU 界面（`ui/studio_gpu.py`）：标题“音乐拉面师傅 GPU”，版本标记 `v1.5.0 GPU`，质量固定“质量优先”，输出名带 `_GPU_`。
- 带参数进入 `cli_gpu.py`：固定 `device="gpu"`、`stereo_mode="v2frac"`、`profile="veryslow"`；`--version` 输出 `NOODLE STRETCHER GPU CLI 1.5.0`。
- `--device gpu`、`--stereo-mode v2frac`、`--profile veryslow` 可写，但可选值固定；`--device cpu`、`--profile fast/ultrafast`、`--stereo-mode v1|v2|v3`、`--backend-v1` 返回参数错误。
- 输入：WAV / FLAC / MP3 / OGG / OPUS（M4A 用桌面界面）；输出：FLAC / Opus / AAC。

## GPU 替换边界

**GPU 负责**（仅 `device="gpu"`，延迟导入 torch）：

- `veryslow` insert 路径的共享浮点映射 `q`：CPU 用向量化 NumPy 构造分段表，GPU 用 `repeat_interleave + index_copy` 填一份左右共享的 f32 `q`。
- `q` 与 fade 元数据逐位对齐 CPU 规则；fade 的有效前缀、权重、插值、覆盖在 GPU 上完成，异常重叠保留逐段顺序覆盖语义。
- 分数延迟 sinc 渲染：GPU 一次构造 `[L, taps]` 的 gather/乘加矩阵，`taps=32`、`phases=16`、Kaiser β=8.6。
- 逐带 cleanup FFT：`torch.fft.rfft/irfft`（cuFFT）；增益用 GPU float64 构造，FFT 用 complex64，输出回 f16。
- `V2frac_gpu` 默认 `chunk=65536`（`V2_FRAC_GPU_CHUNK` 可覆盖），gather 索引在 int32 范围内用 int32、超出回退 int64；这些只影响显存/临时张量，不改变计划、`q` 或输出帧数。

**CPU 宿主负责**：

1. 左声道浮点零交叉、周期、insert/delete 计划与静音 gap；这是左右共享计划的来源。insert/delete 规划均为纯 Python 参考循环。
2. 分带、外围重采样、共享大区累加、RMS、后 EQ、文件写出。
3. delete 的共享浮点源时间映射 `q`（仍是 CPU `_build_mapping`，随后交给 GPU 渲染）。

`v19`/`v20` 只增加可选 `cleanup_fn` 透传；不传时调用路径与签名语义保持原样。GPU 运行在元数据中写 `device="gpu_cuda_v2_frac"`、`gpu_accelerated`、`gpu_backend`、渲染/cleanup 调用计数与设备名。

共享映射不变量保持不变：

- `stereo_mode="per_band_left_fractional_plan_shared_by_right"`
- `stereo_linked=True`
- 每个频带右声道复用左声道的浮点时间映射；事件统计与 CPU 参考一致；不会退回左右独立选周期。

## 正确性与测试

GPU 不是 CPU 的逐位相同实现：sinc 的 f32 归约顺序、cuFFT 与 pocketfft 的舍入、GPU cos 的 1 ulp 差和 f16 写回都会造成末位差异。`q` 与 fade 元数据由测试逐位对拍；整轨验收使用解码 PCM 的样本差和 SNR，不使用 FLAC 文件哈希。

第二轮 CPU/GPU 配对样本（与当前 CPU 参考同算法）：

| 输入 | 最大绝对样本差 | 差 RMS (dBFS) | SNR (dB) | 事件统计 | 共享映射 |
|---|---:|---:|---:|---|---|
| 40 s 交响乐 | 6.53e-5 | −127.42 | 96.61 | 相等 | 相等 |
| 10 s 玉兰操 | 1.28388e-4 | −115.37 | 96.70 | 相等 | 相等 |
| 26.39 s 氛围人声 | 1.32918e-4 | −110.19 | 96.34 | 相等 | 相等 |

测试范围包括：单带 insert/delete CPU/GPU 对拍、`q`/fade 逐位对拍、fade 边界（NaN、越界、重叠、末尾截断）、cleanup FFT 对拍、端到端帧数/采样率/声道/有限性/事件统计/共享映射、GPU 质量与旧路径拒绝、GPU 界面参数与真实端到端、GPU CLI 的固定档位与参数拒绝、GPU chunk 默认/覆盖。

本轮全量测试：**124 项，117 通过、6 失败、1 跳过**（含冻结子进程入口测试）。6 项失败与未修改 `main` 上已有的逐样本相等断言相同（5 项 `test_ui_v1_integration` + 1 项 `test_v21_tiled`），不是本次改动引入。

## 本轮实测（移除 CPU 加速后的 GPU 版）

条件：RTX 4060 Ti 16 GB、`veryslow`、R=1.2、pitch=0、FLAC；公开 GPU CLI；每次独立进程，3 次取中位数；耗时包含 Python/PyTorch/CUDA 启动与导入。由于规划循环和 AOT 原生规划器已移除，下面数字比历史上“GPU + CPU 加速”的组合慢，这是本分支当前的真实速度。

| 输入 | 导出时长 | 耗时中位 | 按输出时长算实时倍率 | 按输入时长算实时倍率 |
|---|---:|---:|---:|---:|
| 第三民族交响乐前 40 s | 48.0 s | 22.2 s | 2.16× | 1.80× |
| 玉兰操 20–30 s 切片 10 s | 12.0 s | 6.8 s | 1.76× | 1.47× |
| 氛围人声 26.39 s | 31.67 s | 16.7 s | 1.89× | 1.58× |

原始数据：`F:\DSH\default-workspace\stretch_design_notes\V1.5.0_GPU加速_20261228\logs\gpu_only_readme_bench_20261228.json`；输出样例在 `F:\DSH\default-workspace\_work\gpu_edition_check_20261228\bench\`。

## 限制

- 公开 GPU 版只支持 `veryslow`；`fast`/`ultrafast` 与旧 stereo 路径不在本版内。
- delete 规划与 `q` 展开、分带、外围合成仍是 CPU；GPU 利用率不高，主要等待 CPU 侧零交叉/事件规划。
- 没有 AOT 原生规划器、没有 CPU 专用的规划快速循环、没有 CPU/GPU 切换选项。
- 没有主观听感盲测；没有打包 exe、没有 Release、没有向远端推送。
- 仅在 RTX 4060 Ti 16 GB / Windows 10 x64 上实测；其它 GPU、驱动、系统未验证。
