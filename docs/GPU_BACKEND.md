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

1. 左声道浮点零交叉、周期、insert/delete 计划与静音 gap（**左右共享计划的来源**）；
2. 分带、外围重采样、共享大区累加、RMS、后 EQ、文件写出；
3. delete 的共享浮点源时间映射 `q`（`fast` 的 q4 路径也只在 CPU）。

GPU 负责（仅显式 `--device gpu`，默认 CPU 路径不导入 `v2frac_gpu`/torch）：

- **insert 的共享 `q` 映射 + fade 元数据**（`render_insert_plan_gpu` / `_insert_mapping_arrays` / `_build_insert_q_gpu`）：CPU 只用向量化 NumPy 构造分段表（无逐事件 Python 循环），GPU 用 `repeat_interleave + index_copy` 填充**一份**左右共享的 f32 `q`；fade 的 `n0/F/delta/next_pos` 直接由同一计划生成，不先建 Python 列表。分段表保持 CPU `_build_mapping` 的 f32 两步舍入（`q=(n-f32(sub))+f32(add)`）；测试中 `q` 与 fade 元数据逐位相等。
- **fade 的有效性截断、权重与覆盖**（`_apply_fades_cuda`）：在 GPU 上计算连续有效前缀长度、`w_in`、`qc` 与第二次 sinc 插值，再按 f16 存储边界写回；正常映射的 fade 互不重叠时直接 scatter，异常重叠输入保留逐段顺序覆盖语义。CPU 只在极少数边界传小的元数据数组。
- **分数延迟 sinc 渲染**（`_interpolate_cuda`）：32-tap/16 相位默认，相位表仍由 CPU 生成并 f16 存；GPU 一次构造 `[L, taps]` 的 gather/乘加矩阵，张量归约求和，避免 32 次逐 tap kernel 发射与逐 chunk `zero_tp` 同步。对 CPU 原本的分块/边界/NaN 语义不变。
- **逐带 cleanup FFT**（`fft_cleanup_gpu`）：**GPU 上的 FFT 算法**，用 `torch.fft.rfft/irfft`（cuFFT）；滤波器设计、奇镜像补零、`pad` 与 `next_fast_len` 沿用当前 CPU 公式；`|H_sos|²` 用与 `_v18_cleanup_gain_cos` 相同的余弦 Horner 式在 GPU float64 上构造，rfft/irfft 用 GPU complex64，输出回 f16。`cache` 参数仅为签名兼容，**不缓存 GPU gain、不做显存池/预留**。

`v19`/`v20` 只新增可选 `cleanup_fn` 透传；不传时调用路径与签名语义保持原样。每次 `process_wav` 的 GPU 运行在元数据里写 `device="gpu_cuda_v2_frac"`、`gpu_accelerated`、`gpu_backend`、渲染/cleanup 调用计数与设备名；事件统计键仍与原 CPU 完全一致，`stereo_mode` 仍为 `per_band_left_fractional_plan_shared_by_right`、`stereo_linked=True`。

另外，`plan_events_frac_v2` 对默认的 `half_period + 无抖动` 路径增加了等价快速循环（更少每锚点分支/四元 zip，算术顺序不变）；这是当前 CPU 串行热点，同时服务 CPU 默认路径与 GPU 后端。

## 数值差异来源

GPU **不是 CPU 逐位相同实现**，但验收样本的帧数/采样率/声道/有限性正确，事件统计一致：

- insert 的 `q` 与 fade 元数据测试逐位相等；sinc 渲染的 tap 乘加由 GPU 一次 `[L,taps]` 张量归约，f32 求和次序与 CPU 逐 tap 循环不同；
- cleanup 的 cuFFT（complex64）与 scipy pocketfft 舍入不同；cos 增益的 GPU float64 实现与 NumPy 可能有 1 ulp 级差异；
- 最终仍按 CPU 的 f16 存储边界写回；不改变计划、`q`、fade 条件、档位参数、帧数或归一化。

因此验收使用解码后的 PCM 差异，不把 FLAC 文件 SHA256 当作稳定等价判据；CPU 多线程共享累加本身也会导致不同跑次之间极小的 f32 末位差。

## 实测（2026-12-28 第二轮，RTX 4060 Ti 16 GB / CUDA 12.8 / torch 2.11.0+cu128）

环境：i5-12600KF（10 物理/16 逻辑核）、31.83 GiB、Windows 10 x64、Python 3.12.14、numpy 2.5.5 / scipy 1.18.1 / soundfile 0.14.0。GPU 运行使用主开发 `.venv` 中**原本已存在**的 torch；本轮未安装/升级任何依赖，未改共享环境。固定参数 R=1.2、pitch=0、`veryslow`、`v2frac`、FLAC，独立新进程；每轮 CPU/GPU 交替（KeyShot 已关闭后测）；`parent wall` 包含解释器/torch/CUDA 启动与导入。

| 输入（时长/采样率） | CPU parent wall 中位 (s) | GPU parent wall 中位 (s) | 加速比 | 配对轮次比范围 | GPU worker wall 中位 (s) | CPU/GPU 峰值树 RSS 中位 (MiB) | GPU allocated / reserved / NVMLΔ (MiB) |
|---|---:|---:|---:|---|---:|---|---|
| 第三民族交响乐前 40 s（44.1 kHz，2 轮） | 71.807（54.833–88.782） | **14.759**（14.511–15.006） | **4.865×** | 3.654–6.118× | 11.939 | 1402.2 / 2158.4 | 1446–1677 / 1726–1814 / 1861–1949 |
| 玉兰操 20–30 s 切片（10 s，44.1 kHz，2 轮） | 14.362（14.248–14.476） | **6.333**（6.176–6.489） | **2.268×** | 2.231–2.307× | 3.627 | 468.5 / 1288.8 | 877–1414 / 1322–1848 / 1457–1993 |
| 氛围人声 `test.wav`（26.39 s，48 kHz，1 轮） | 38.421 | **11.534** | **3.331×** | 3.331× | 8.808 | 939.6 / 1706.5 | 1526 / 1994 / 2129 |

- 与第一轮 GPU（`ad39136`，同一 A/B harness）相比，本轮 GPU parent wall：40 s 82.057→14.759 s（**5.56×**）、10 s 19.164→6.333 s（**3.03×**）、26.39 s 59.253→11.534 s（**5.14×**）。CPU wall 在不同系统负载/时段会波动（上表 CPU 40 s 两轮差异尤其明显），所以同时给出配对范围与本轮 GPU 绝对耗时。
- 短样本的 parent wall 包含约 2.5 s 的 torch/CUDA 启动/导入，因此 10 s 的 parent 加速比（2.27×）低于 worker 内纯处理加速（约 3.7×）；长样本该固定启动成本占比更小。
- 配对输出（GPU 对当轮 CPU 参考）：

| 输入 | 输出帧 / 采样率 / 声道 | 全部 finite | 最大绝对样本差 | 差 RMS (dBFS) | SNR (dB) | 事件统计相等 | 共享映射相等 |
|---|---|---:|---:|---:|---:|---|---|
| 40 s | 2,116,800 / 44,100 / 2 | 是 | 6.53e-5 | −127.42 | 96.61 | 是 | 是 |
| 10 s | 529,200 / 44,100 / 2 | 是 | 1.28388e-4 | −115.37 | 96.70 | 是 | 是 |
| 26.39 s | 1,520,074 / 48,000 / 2 | 是 | 1.32918e-4 | −110.19 | 96.34 | 是 | 是 |

### GPU 利用率与资源（当前版）

额外单次 40 s 采样（`scripts/profile_gpu_util.py`，NVML 50 ms 采样；脚本整体 wall 12.72 s）：GPU 利用率 **平均 22.4%、中位 10%、p90 70%、最大 100%**，超过 50% 的采样时间占 **16.8%**；显存 NVML 峰值 5192.4 MiB（基线 3473.6 MiB，增量 1718.8 MiB）。**GPU 大部分时间在等 CPU 的事件规划，不是显存/算力吃满**。

- 当前 GPU 进程树峰值 RSS 高于 CPU（40 s：2.11 GiB vs 1.37 GiB），原因是 torch/CUDA 运行时与 GPU 侧 q/fade/gather 张量；**只测量、未优化**。
- 本轮未做（等用户确认）：**内存优化**（分配/线程/缓存策略等）、**显存优化**（池化、分块降显存、常驻 gain 缓存、`empty_cache` 等）、**硬盘优化**（缓存/临时文件/压缩/落盘策略等）。后续候选建议（均未实现）：把事件规划移出 Python GIL 或改写成更低开销的串行实现（当前是 40 s 的主要瓶颈）、把外部分带 FFT 搬到 GPU（收益受前述 GIL 瓶颈限制）、delete 路径的 q 生成 GPU 化、对短样本按频带长度选择 CPU/GPU cleanup。

## 验证与复现

单元测试（CUDA 不可用则自动跳过 GPU 用例）：7 项，包含 `q`/fade 逐位对拍、单带 insert/delete、cleanup 对照、CPU 默认不导入 torch 等。

```powershell
$env:PYTHONPATH = "$PWD\src"
.\.venv\Scripts\python.exe -m unittest tests.test_v2_frac_gpu -v
```

基准脚本与原始结果在仓库外归档 `F:\DSH\default-workspace\stretch_design_notes\V1.5.0_GPU加速_20261228\`：`scripts\benchmark_v2frac.py`、`scripts\final_ab_r2_config.json`、`scripts\analyze_results.py`、`logs\final_ab_r2_results.json`、`logs\final_ab_r2_summary.md`、`logs\gpu_util_40s_r2.json`。复现时请先准备独立 CUDA 环境并确认没有其他 GPU 任务占用，再跑交替 A/B；资源数字仅代表本机。
