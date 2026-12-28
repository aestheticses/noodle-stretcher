# V2-frac 可选 GPU 速度原型（`feat/gpu-backend`）

> 状态：**实验室速度原型，不是 v1.5.0 正式发布功能**。CPU 仍是默认与参考实现；本轮只做速度优化，未做内存、显存、硬盘优化。GPU 原型仅支持 `--stereo-mode v2frac`（默认）与 `--profile veryslow`。

## 用法

需要一处**独立、可用的** PyTorch + CUDA 环境；CPU 运行的依赖清单不含 torch，v1.5.0 CPU 发布包也不带它。默认不启用 GPU，也不需要安装任何新依赖。

```powershell
$env:PYTHONPATH = "$PWD\src"
.\.venv\Scripts\python.exe -m noodle_stretcher input.wav output.flac `
  --ratio 1.2 --pitch 0 --profile veryslow --stereo-mode v2frac `
  --device gpu --output-format flac
```

- `--device cpu`（默认）：原 CPU V2-frac 路径。
- `--device gpu`：本分支速度原型；CUDA 不可用会报错，不会静默退回 CPU。
- `fast`/`ultrafast` 与旧 `--stereo-mode v1/v2/v3` 明确拒绝 `--device gpu`，继续使用 CPU。
- 不提供 GUI 开关，不改打包/发布流程。

## 替换边界与共享映射不变量

CPU 仍负责：

1. 左声道浮点零交叉、周期、insert/delete 计划与静音 gap；
2. 用左声道计划构造**一份**左右共享的浮点源时间映射 `q` 与 fade 元数据（`per_band_left_fractional_plan_shared_by_right`）；
3. 分带、外围重采样、共享大区累加、RMS、后 EQ、文件写出。

GPU 只替换两个数据并行数值段：

- **分数延迟 sinc 渲染 + 接缝淡化**（`gpu/v2frac_gpu.py:render_channels_fractional_gpu`）：接收同一份 CPU `q`/fades 同时处理 L/R；32-tap/16 相位默认，相位表仍由 CPU 生成；按原 f16 输入/输出存储边界，GPU 内先提升为 f32；一次构造 `[L, taps]` gather 矩阵并用张量归约求和；fade 仍按原条件截断、按 f16 写回。`fast` 的 q4 路径不在此内核范围。
- **逐带 cleanup FFT**（`fft_cleanup_gpu`）：滤波器设计、奇镜像补零、`pad` 与 `next_fast_len` 沿用当前 CPU 公式；`|H_sos|²` 用与 `_v18_cleanup_gain_cos` 相同的余弦 Horner 式在 GPU float64 上构造，rfft/irfft 用 GPU complex64，输出回 f16。`cache` 参数仅为签名兼容，**不缓存 GPU gain、不做显存池/预留**。

`v19`/`v20` 只新增可选 `cleanup_fn` 透传；不传时调用路径与签名语义保持原样。默认 CPU 调用不会导入 `v2frac_gpu` 或 torch。每次 `process_wav` 的 GPU 运行在元数据里写 `device="gpu_cuda_v2_frac"`、`gpu_accelerated`、`gpu_backend`、渲染/cleanup 调用计数与设备名；事件统计键仍与原 CPU 完全一致，`stereo_mode` 仍为 `per_band_left_fractional_plan_shared_by_right`、`stereo_linked=True`。

## 数值差异来源

GPU **不是 CPU 逐位相同实现**，但所有验收样本的帧数/采样率/声道/有限性正确，事件统计一致：

- sinc 渲染的 tap 权重乘加改由 GPU 一次 `[L,taps]` 张量归约，f32 求和次序与 CPU 逐 tap 循环不同；
- cleanup 的 cuFFT（complex64）与 scipy pocketfft 舍入不同；cos 增益的 GPU float64 实现与 NumPy 可能有 1 ulp 级差异；
- 最终仍按 CPU 的 f16 存储边界写回；不改变计划、`q`、fade 条件、档位参数、帧数或归一化。

因此验收使用解码后的 PCM 差异，不把 FLAC 文件 SHA256 当作稳定等价判据；CPU 多线程共享累加本身也会导致不同跑次之间极小的 f32 末位差。

## 实测（2026-12-28，RTX 4060 Ti 16 GB / CUDA 12.8 / torch 2.11.0+cu128）

环境：i5-12600KF（10 物理/16 逻辑核）、31.83 GiB、Windows 10 x64、Python 3.12.14、numpy 2.5.5 / scipy 1.18.1 / soundfile 0.14.0。GPU 运行使用主开发 `.venv` 中**原本已存在**的 torch；本轮未安装/升级任何依赖，未改共享环境。固定参数 R=1.2、pitch=0、`veryslow`、`v2frac`、FLAC，独立新进程；每轮 CPU/GPU 交替。

| 输入（时长/采样率） | CPU wall 中位 (s) | GPU wall 中位 (s) | 加速比 | CPU 峰值树 RSS 中位 (MiB) | GPU 峰值树 RSS 中位 (MiB) | GPU allocated / reserved / NVMLΔ (MiB) |
|---|---:|---:|---:|---:|---:|---|
| 第三民族交响乐前 40 s（44.1 kHz，2 轮） | 120.793 | 82.057 | **1.472×** | 1361.7 | 2185.6 | 1480–1670 / 1620–1876 / 1953–2015 |
| 玉兰操 20–30 s 切片（10 s，44.1 kHz，2 轮） | 24.260 | 19.164 | **1.266×** | 479.6 | 1170.7 | 1157–1165 / 1622–1862 / 1763–1998 |
| 氛围人声 `test.wav`（26.39 s，48 kHz，1 轮） | 80.348 | 59.253 | **1.356×** | 958.4 | 1602.3 | 1592 / 2146 / 2285 |

配对输出（GPU 对 CPU 参考）：

| 输入 | 输出帧 / 采样率 / 声道 | 全部 finite | 最大绝对样本差 | 差 RMS (dBFS) | SNR (dB) | 事件统计相等 | 共享映射相等 |
|---|---|---:|---:|---:|---:|---|---|
| 40 s | 2,116,800 / 44,100 / 2 | 是 | 6.52e-5 | −127.42 | 96.61 | 是 | 是 |
| 10 s | 529,200 / 44,100 / 2 | 是 | 1.2815e-4 | −115.37 | 96.70 | 是 | 是 |
| 26.39 s | 1,520,074 / 48,000 / 2 | 是 | 1.32799e-4 | −110.19 | 96.35 | 是 | 是 |

补充：在 GPU 渲染开启的受控短 A/B 中，40 s 输入启用 GPU cleanup 比只用 CPU cleanup 约快 8.0%（80.57 s vs 87.52 s，单轮）；10 s 输入反而约慢 3.6%（17.40 s vs 16.80 s，单轮）。因此 `--device gpu` 默认同时启用 GPU cleanup；短样本收益小/略退化，属于后续可优化点。该 A/B 用交替起进程，未替代上表多轮基准。

### 未做（等用户确认）

- **不做内存优化**（分配/线程/缓存策略等）；
- **不做显存优化**（池化、分块降显存、常驻 gain 缓存、`empty_cache` 等）；
- **不做硬盘优化**（缓存/临时文件/压缩/落盘策略等）。

本原型的 GPU 峰值内存高于 CPU 是**只测量、未优化的结果**。后续候选建议（均未实现）：只在长带上启用 GPU cleanup 的阈值策略、将 CPU 的 `q`/fade 元数据构造向量化（当前仍逐事件循环）、把 fade 元数据筛选/索引构造移入 GPU、批处理多个频带减少 launch/同步开销。

## 验证与复现

单元测试（CUDA 不可用则自动跳过 GPU 用例）：

```powershell
$env:PYTHONPATH = "$PWD\src"
.\.venv\Scripts\python.exe -m unittest tests.test_v2_frac_gpu -v
```

基准脚本与原始结果在仓库外归档 `F:\DSH\default-workspace\stretch_design_notes\V1.5.0_GPU加速_20261228\`：`scripts\benchmark_v2frac.py`、`scripts\final_ab_config.json`、`scripts\analyze_results.py`、`logs\final_ab_results.json`、`logs\final_ab_summary.md`。复现时请先准备独立 CUDA 环境并确认没有其他 GPU 任务占用，再跑交替 A/B；资源数字仅代表本机。
