# 音乐拉面师傅 GPU 版（`feat/gpu-backend`）

> 状态：**独立 GPU 源码版**，公开 GUI 与 CLI 固定走 CUDA；基于 CPU 版 v1.5.0 的 V2-frac 与共享时间映射。只在本机开发，只有源码，不打包 exe，不上传 Release。第三轮完成了 GPU 速度优化；第四轮按用户授权优化了**显存占用与磁盘占用**（主机内存仍未优化，只做测量记录）。GPU 版公开入口只支持 `--stereo-mode v2frac` 与 `--profile veryslow`；GPU 路径的 insert 规划状态机可选使用提前编译（AOT）的 C 内核（无运行时 JIT，DLL 缺失自动回退纯 Python）。

## 用法

需要一处可用的 **PyTorch + CUDA** 环境；当前实测为 RTX 4060 Ti 16 GB / CUDA 12.8 / torch 2.11.0+cu128。CPU 参考路径与测试仍保留在源码中，但本分支不提供 CPU 产品入口、CPU 预编译包或旧 V1/V2/V3 公开选项。

```powershell
$env:PYTHONPATH = "$PWD\src"
# 无参数：GPU 桌面界面
.\.venv\Scripts\python.exe -m noodle_stretcher
# 带参数：GPU 命令行
.\.venv\Scripts\python.exe -m noodle_stretcher input.wav output.flac `
  --ratio 1.2 --pitch 0 --profile veryslow --output-format flac
```

- 公开 CLI 固定使用 `device="gpu"`、`stereo_mode="v2frac"`、`profile="veryslow"`；`--device gpu`、`--stereo-mode v2frac`、`--profile veryslow` 可以写，但 CPU、`fast`/`ultrafast` 与旧 `v1/v2/v3` 均被拒绝，不会静默回退 CPU。
- 包目录存在 `planner_kernel.dll` 时，GPU 路径的 insert 规划自动使用 AOT 原生内核；没有 DLL / ABI 不匹配时自动回退纯 Python。`NOODLE_DISABLE_NATIVE_PLANNER=1` 可强制关闭做 A/B，`NOODLE_PLANNER_DLL` 可指定其他 DLL 路径。CPU 参考路径不导入该模块。
- 桌面界面在 `ui/studio_gpu.py`，从 CPU 版界面派生；标题、版本标记和状态显示 GPU，质量固定为“质量优先”（`veryslow`），输出文件名带 `_GPU_`。
- 不提供 CPU 开关；不打包 exe、不发布 Release、不 push。

## 独立 GPU 界面与公开入口

- `ui/studio_gpu.py` 定义 `GpuStudioWindow`，继承 CPU 版 `StretchStudioWindow`，只覆盖版本身份（名称/版本标记/本地处理标签）、质量选项（仅 `veryslow`）、输出文件名标记（`_GPU_`）和固定设备（`gpu` + `v2frac`）。界面布局、队列、导出与语言切换继续复用 CPU 版。
- 无参数启动 `noodle_stretcher` 时，`cli.py` 直接分派到 `ui.studio_gpu.main`；带参数时进入 `cli_gpu.py`，固定 `device="gpu"`、`profile="veryslow"`、`stereo_mode="v2frac"`，拒绝 CPU、fast/ultrafast、旧 stereo 模式和 `--backend-v1`。
- CPU 参考实现、`core.v1` 的通用解析器和 CPU 测试仍保留在源码中，供 GPU 宿主逻辑与对拍使用；它们不是本分支公开的 CPU 产品入口。
- 源码运行脚本 `run_stretch_studio.bat` 调 `-m noodle_stretcher`，`run_backend.bat` 也走同一个 GPU 公开入口；本分支不构建 exe。

## 可选 AOT 原生 insert 规划器（第三轮）

- **范围**：`plan_events_frac_v2` 的 T>N insert 状态机（默认 `half_period`+无抖动快速分支，以及 `zero_sign`/抖动通用插入分支）；仍消费/产出 float64 数组，按与 Python 参考相同的运算顺序与舍入。delete 规划仍走纯 Python。
- **实现**：`gpu/planner_kernel.c` 由 Zig 的独立 C 编译器提前编译为 DLL（构建 flag `-O3 -ffp-contract=off -fno-fast-math`）；`gpu/planner_native.py` 用标准库 ctypes `CDLL` 调用。CDLL 调用期间释放 GIL，现有 8 个 band worker 线程可以真正并行跑 insert 循环；没有 JIT、没有运行时编译、没有新增 Python 运行时依赖。
- **接入方式**：仅 `stretch_band_v2_frac_joint(device="gpu")` 给 `plan_events_frac_v2` 传 `insert_accel`；CPU 默认路径不传，参考实现保持原样；原生不可用时为 `None`，自动回退。
- **构建**（仅构建期需要 Zig）：

```powershell
python -m pip install ziglang        # 构建期工具，不需要进入运行时依赖清单
python tools/build_planner_native.py
```

  输出 `src/noodle_stretcher/gpu/planner_kernel.dll`（仓库 `.gitignore` 已忽略 `*.dll`）。本机实际验证的是 Windows x64；其它平台可使用同名 C 源与构建脚本（输出 `.so`/`.dylib`），未实测。第三轮时 Zig 工具放在仓库外归档的 `build_tools/`，没有改主 `.venv` 的包；第四轮清理时已删除约 530 MiB 的 Zig 包/缓存，只保留 `build_tools/planner_kernel.dll` 备份。重新构建前需再次 `pip install ziglang`（或用 `--zig-pythonpath` 指向重新解包的 Zig）。
- **正确性**：在 10 s/40 s 的真实 87 带输入上，原生与 Python 的 `counts`、`gap_zero_insert`、`inserted` 逐带完全一致，并加入 `tests/test_v2_frac_native_planner.py`（DLL 缺失时自动跳过原生用例）。GPU 元数据新增 `gpu_planner_backend`（`native_aot_insert_c` 或 `python_reference`）与 `gpu_planner_native_calls`。

## 显存与磁盘占用优化（第四轮）

授权范围是**显存与磁盘占用**；主机内存仍未优化，只在基准里记录进程树峰值 RSS。以下改动不改变算法、计划、`q`、fade、输出格式或归一化。

### 显存

- **GPU 插值 chunk 默认 262144 → 65536**：`GPU_INTERP_CHUNK`（`V2_FRAC_GPU_CHUNK` 可设正整数覆盖）是 `render_insert_plan_gpu` / `render_channels_fractional_gpu` 的默认 `chunk`。`_interpolate_cuda` 的 `[L, taps]` gather/权重矩阵、`index_select` 索引与临时输出都按 chunk 构造；8 个 band worker 并发时旧默认的临时量占峰值的主要部分。65536 保持相同的 plan、`q`、fade 与 f32 累加语义，只改变渲染临时量的大小。
- **gather 索引用 int32**：`_interpolate_cuda` 的 `base/offs/idx` 在 `n + 2*half ≤ INT32_MAX` 时用 int32（超过时自动回退 int64）；`index_select` 数值与 int64 索引相同，`[L, taps]` 索引矩阵每个 worker 每 chunk 减半（65536×32 约省 8 MiB）。
- **单次摸底（修改过程中；10 s 玉兰操 / 40 s 第三民族交响乐；chunk 扫描使用 int64 索引；均为 torch 本进程峰值，不受 KeyShot 显存占用影响；墙钟受当时 GPU 占用影响，只作方向参考）**：

| 输入 | chunk | worker wall (s) | peak allocated (MiB) | peak reserved (MiB) | NVMLΔ (MiB) |
|---|---:|---:|---:|---:|---:|
| 10 s | 262144 | 2.767 | 901.7 | 1406.0 | 1525.4 |
| 10 s | 131072 | 2.863 | 568.7 | 922.0 | 1056.8 |
| 10 s | **65536** | 2.707 | **332.6** | **454.0** | **590.6** |
| 10 s | 32768 | 3.117 | 251.7 | 312.0 | 424.0 |
| 40 s | 262144 | 8.247 | 1359.4 | 1412.0 | 1565.9 |
| 40 s | 131072 | 8.503 | 843.6 | 866.0 | 1034.2 |
| 40 s | **65536** | 8.208 | **607.4** | **738.0** | **892.4** |
| 40 s | 32768 | 10.007 | 567.2 | 674.0 | 1281.9 |

  再降到 32768 只多省约 40–80 MiB，却明显更慢（10 s 约 +15%、40 s 约 +22%），所以不设为默认。按“**合理利用显存、不要太大**”的目标不再继续压小；单次峰值会因 8 线程调度而有波动。
- 修改后（int32 索引）10 s 单次摸底：chunk 65536 为 **272.4 / 348.0 MiB**（allocated / reserved），chunk 262144 为 560.5 / 1028.0 MiB；相对同 chunk 的 int64 索引（332.6 / 454.0、901.7 / 1406.0）进一步下降。以上均为单次摸底；本轮没有取得完整的空载交替 A/B（等待期间 KeyShot 反复/持续占用 GPU），墙钟只作方向参考。
- **未采用 PyTorch 分配器环境变量**：`PYTORCH_CUDA_ALLOC_CONF=expandable_segments:True` 在 Windows 实测不受支持（warning，显存更高）；`backend:cudaMallocAsync` 也更慢、峰值更高。默认分配器保持不动；不添加 `empty_cache()` 或常驻缓存。

### 临时磁盘与 spool

- 长输入（超过约 40 s）走 `_process_wav_chunked_stream`，在输出目录写 `.noodle_v21_stream_*.zst` 临时 zstd spool，`finally` 中删除。容器仍为 2 MiB 固定未压缩块、zstd 2 级、随机回写/顺序读，不改变块大小/级别/清理时机。
- `ChunkedZstdSpool` 新增可选 `shuffle_lanes`（默认 1，保持原有通用行为）：压缩前把每个未压缩块按帧宽做 byte-shuffle，即把 float32 立体声的 8 个字节位置拆成 8 个平面，再送 zstd；解码时逆变换。这样既按声道分离，也让高/低位字节分别建模。尾部不足一帧的字节原样保留，可逆；无 zstd 或压缩异常时的 raw 回退不 shuffle，仍是原始字节。`v18` 传入 `shuffle_lanes = nch * storage_dtype.itemsize`（float32 立体声=8，ultrafast 的 fp16 立体声=4），并在 info 里写 `spool_shuffle_lanes`。
- **80 s 长输入实测（同一输入、R=1.2、veryslow、GPU；修改前 e72b1e5 vs 修改后）**：`spool_uncompressed_bytes` 均为 **33,868,800 B**；修改前 `spool_stored_bytes=31,396,679 B`，修改后 **26,706,719 B**（**−4,689,960 B，−14.94%**；为原始未压缩字节的 78.85%）。`spool_peak_disk_bytes` 与 stored 一致（写入时可回收）；结束后 `.noodle_*` 临时文件均不存在。修改前那次 GPU 几乎空载（开始时利用率 3%）worker wall 16.113 s；修改后那次 KeyShot 占用 GPU（98%），worker wall 21.810 s **不可当作性能对比**；修改后没有取得可靠的空载总墙钟。按“合理够用”的目标没有为此继续等待 GPU 空闲或调优。
- 该功能对 CPU 和 GPU 的长文件流式路径都生效（同一 `v18` 流式实现）；输出算法不变。验证：`test_zstd_spool_smoke` 新增 byte-shuffle 跨块回写/非整帧尾部/raw 回退测试；现有的“zstd spool 与未压缩回退产出相同 FLAC SHA-256”测试覆盖了实际无损性。

### 清理与限制

- 第四轮清理了 Zig 构建缓存：归档 `build_tools/` 的 `ziglang_pkg`、wheel、`zig_cache`、`native_test`（约 **530.3 MiB**）与工作树 `build/planner_native_zig`（**68.86 MiB**），合计释放 **628,226,381 B ≈ 599.12 MiB**；保留包内 `planner_kernel.dll` 与归档 `build_tools/planner_kernel.dll` 备份。清理后重建原生规划器需要再次安装 Zig（`pip install ziglang`），见上文构建段。
- 主机内存未做优化：没有改线程/缓存/分配策略；基准中的进程树 RSS 只作为记录。`zstd_spool` 的 shuffle 只是在块级编解码前多一份约 2 MiB 的临时字节缓冲。
- 限制：只在本机（RTX 4060 Ti 16 GB / Windows 10 x64）测量；显存峰值随 band 数、线程调度、音频长度与 GPU/BLAS 版本变化。GPU 版公开入口只支持 `v2frac + veryslow`。不影响 main、v1.5.0 tag 或 Release。

## 替换边界与共享映射不变量

CPU 仍负责：

1. 左声道浮点零交叉、周期、insert/delete 计划与静音 gap（**左右共享计划的来源**；GPU 路径的 insert 状态机主体可选由上述 AOT C 内核执行，delete 仍为纯 Python）；
2. 分带、外围重采样、共享大区累加、RMS、后 EQ、文件写出；
3. delete 的共享浮点源时间映射 `q`（`fast` 的 q4 路径也只在 CPU）。

GPU 负责（GPU 版公开入口固定走 CUDA；CPU 参考路径不导入 `v2frac_gpu`/torch）：

- **insert 的共享 `q` 映射 + fade 元数据**（`render_insert_plan_gpu` / `_insert_mapping_arrays` / `_build_insert_q_gpu`）：CPU 只用向量化 NumPy 构造分段表（无逐事件 Python 循环），GPU 用 `repeat_interleave + index_copy` 填充**一份**左右共享的 f32 `q`；fade 的 `n0/F/delta/next_pos` 直接由同一计划生成，不先建 Python 列表。分段表保持 CPU `_build_mapping` 的 f32 两步舍入（`q=(n-f32(sub))+f32(add)`）；测试中 `q` 与 fade 元数据逐位相等。
- **fade 的有效性截断、权重与覆盖**（`_apply_fades_cuda`）：在 GPU 上计算连续有效前缀长度、`w_in`、`qc` 与第二次 sinc 插值，再按 f16 存储边界写回；正常映射的 fade 互不重叠时直接 scatter，异常重叠输入保留逐段顺序覆盖语义。CPU 只在极少数边界传小的元数据数组。
- **分数延迟 sinc 渲染**（`_interpolate_cuda`）：32-tap/16 相位默认，相位表仍由 CPU 生成并 f16 存；GPU 一次构造 `[L, taps]` 的 gather/乘加矩阵，张量归约求和，避免 32 次逐 tap kernel 发射与逐 chunk `zero_tp` 同步。对 CPU 原本的分块/边界/NaN 语义不变。
- **逐带 cleanup FFT**（`fft_cleanup_gpu`）：**GPU 上的 FFT 算法**，用 `torch.fft.rfft/irfft`（cuFFT）；滤波器设计、奇镜像补零、`pad` 与 `next_fast_len` 沿用当前 CPU 公式；`|H_sos|²` 用与 `_v18_cleanup_gain_cos` 相同的余弦 Horner 式在 GPU float64 上构造，rfft/irfft 用 GPU complex64，输出回 f16。`cache` 参数仅为签名兼容，**不缓存 GPU gain、不做显存池/预留**。

`v19`/`v20` 只新增可选 `cleanup_fn` 透传；不传时调用路径与签名语义保持原样。每次 `process_wav` 的 GPU 运行在元数据里写 `device="gpu_cuda_v2_frac"`、`gpu_accelerated`、`gpu_backend`、渲染/cleanup 调用计数与设备名；本轮另写 `gpu_planner_backend`、`gpu_planner_native_calls`；事件统计键仍与原 CPU 完全一致，`stereo_mode` 仍为 `per_band_left_fractional_plan_shared_by_right`、`stereo_linked=True`。

另外，`plan_events_frac_v2` 对默认的 `half_period + 无抖动` 路径增加了等价快速循环（更少每锚点分支/四元 zip，算术顺序不变）；这是当前 CPU 串行热点，同时服务 CPU 参考路径与 GPU 后端。

## 数值差异来源

GPU **不是 CPU 逐位相同实现**，但验收样本的帧数/采样率/声道/有限性正确，事件统计一致：

- insert 的 `q` 与 fade 元数据测试逐位相等；sinc 渲染的 tap 乘加由 GPU 一次 `[L,taps]` 张量归约，f32 求和次序与 CPU 逐 tap 循环不同；
- cleanup 的 cuFFT（complex64）与 scipy pocketfft 舍入不同；cos 增益的 GPU float64 实现与 NumPy 可能有 1 ulp 级差异；
- 最终仍按 CPU 的 f16 存储边界写回；不改变计划、`q`、fade 条件、档位参数、帧数或归一化。

因此验收使用解码后的 PCM 差异，不把 FLAC 文件 SHA256 当作稳定等价判据；CPU 多线程共享累加本身也会导致不同跑次之间极小的 f32 末位差。

## 实测（2026-12-28 第三轮：AOT 原生 insert 规划器）

条件：同机 RTX 4060 Ti 16 GB / CUDA 12.8；i5-12600KF（10 物理/16 逻辑核）、31.83 GiB、Windows 10 x64、Python 3.12.14、numpy 2.5.5；主 `.venv` 的运行时包未增/未升降（Zig 是构建期工具，第四轮后不再留在归档）；固定 R=1.2、pitch=0、`veryslow`、`v2frac`、FLAC。每组每轮在 `gpu_python`（`NOODLE_DISABLE_NATIVE_PLANNER=1`）与 `gpu_native` 间交替、独立新进程；`parent wall` 含解释器/torch/CUDA 启动与导入。

| 输入（轮数） | GPU Python parent 中位 (s) | GPU Native parent 中位 (s) | parent 加速 | GPU Python worker 中位 (s) | GPU Native worker 中位 (s) | worker 加速 | 原生调用数 |
|---|---:|---:|---:|---:|---:|---:|---:|
| 第三民族交响乐前 40 s（3 轮） | 14.96（14.82–15.44） | **10.98**（10.90–11.37） | **1.36×** | 12.04 | **8.13** | **1.48×** | 87/87 |
| 玉兰操 20–30 s 切片 10 s（3 轮） | 6.67（6.39–6.68） | **5.47**（5.44–5.60） | **1.22×** | 3.83 | **2.65** | **1.45×** | 87/87 |
| 氛围人声 `test.wav` 26.39 s（2 轮） | 12.11（11.93–12.28） | **9.95**（9.46–10.44） | **1.22×** | 9.24 | **7.09** | **1.30×** | 87/87 |

- **配对输出与事件统计**：`gpu_native` 相对 `gpu_python` 最大绝对样本差 1.19e-7～7.15e-7，差 RMS −150.08～−139.14 dBFS，SNR 119.21～125.88 dB；全部事件统计完全相等，`gpu_planner_native_calls` 均为 87（Python 对照为 0、backend=`python_reference`）。这些残差来自同一计划下多线程 f32 累加的末位顺序，不是计划差异；逐带验证中计划的 `counts/gap_zero/inserted` 与 Python 完全一致。
- **资源（只记录，未做优化）**：进程树峰值 RSS 中位（Python→Native）40 s：2121.5→1890.6 MiB；10 s：1312.4→1277.9 MiB；26.39 s：1784.65→1692.8 MiB。完整读写与 GPU 分配数字见归档 `logs/native_ab/`。
- **加速来源**：40 s 上一次旧的阶段剖面里 `plan_events_frac_v2` 是最大线程 CPU 块；原生只替换其中的 insert 状态机（逐带对拍验证）。剩余剖面（本轮 40 s，`profiles/gpu_cpu_stages_40s_r3.json`）中 `plan_events_frac_v2` 仍占线程 CPU 31.6%，其中零交叉/静音区域等预处理是主要部分；GPU 利用率采样（`logs/gpu_util_40s_r3.json`，50 ms）仍为平均 21.2%、中位 8%、p90 54%、>50% 的采样占 12.1%。**下一步若继续提速，应原生化零交叉/静音区域预处理，而不是再改 dtype 或继续搬 GPU 微操作。**
- 注：第二轮的历史数字（下方）是在同一 A/B harness 的上一提交上测得，不能与本轮新数字混用做单轮比较；本轮以 `gpu_python` 与 `gpu_native` 的配对中位为准。

## 实测（2026-12-28 第二轮，历史）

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

### GPU 利用率与资源（第二轮，历史）

额外单次 40 s 采样（`scripts/profile_gpu_util.py`，NVML 50 ms 采样；脚本整体 wall 12.72 s）：GPU 利用率 **平均 22.4%、中位 10%、p90 70%、最大 100%**，超过 50% 的采样时间占 **16.8%**；显存 NVML 峰值 5192.4 MiB（基线 3473.6 MiB，增量 1718.8 MiB）。**GPU 大部分时间在等 CPU 的事件规划，不是显存/算力吃满**。

- 第二轮时 GPU 进程树峰值 RSS 高于 CPU（40 s：2.11 GiB vs 1.37 GiB），原因是 torch/CUDA 运行时与 GPU 侧 q/fade/gather 张量；**只测量、未优化**。
- 第二轮时显存/硬盘优化尚未授权；用户后来在第四轮批准了**显存与磁盘占用**优化（见上方新节），**主机内存优化仍未做**。剩余候选建议（均未实现）：把事件规划移出 Python GIL 或改写成更低开销的串行实现（当前是 40 s 的主要瓶颈）、把外部分带 FFT 搬到 GPU（收益受前述 GIL 瓶颈限制）、delete 路径的 q 生成 GPU 化、对短样本按频带长度选择 CPU/GPU cleanup。

## 验证与复现

单元测试（CUDA 不可用则自动跳过 GPU 用例）：`tests.test_v2_frac_gpu` 8 项，含 `q`/fade 逐位对拍、单带 insert/delete、cleanup 对照、CPU 默认不导入 torch、GPU 插值 chunk 默认/环境覆盖等；`tests.test_v2_frac_native_planner` 4 项，含 insert 快速/通用分支对拍、静音 gap、CPU 默认不调用原生、GPU 路径确实调用原生（DLL 缺失时自动跳过原生用例）；`tests.test_zstd_spool_smoke` 覆盖 spool 的跨块/回退无损与 byte-shuffle 往返。

第四轮最终代码上：核心回归 **74 tests OK（1 skipped）**；全量 **122 tests：6 failures、1 skipped、其余 115 通过**，6 条失败与未修改 main 上已有的 6 条逐样本相等断言相同（不是本轮引入、也不是运行失败）；日志 `logs/regression_round4_core.log` / `logs/regression_round4_full.log`。

第四轮曾准备用 `scripts/bench_round4_ab.py` 做旧提交 vs 当前默认的空载交替 A/B，但执行等待期间 KeyShot 持续/反复占用 GPU（多次 97–100%，并出现新渲染进程），没有取得可靠的空载结果；没有关闭用户进程，也没有把被占用的墙钟用于性能结论。脚本与旧提交源码快照已留在归档，方便 GPU 空闲时复跑；这不影响本轮显存/磁盘改动和功能验证。

```powershell
$env:PYTHONPATH = "$PWD\src"
.\.venv\Scripts\python.exe -m unittest tests.test_v2_frac_gpu tests.test_v2_frac_native_planner -v
```

基准脚本与原始结果在仓库外归档 `F:\DSH\default-workspace\stretch_design_notes\V1.5.0_GPU加速_20261228\`：

- 第四轮：`scripts\bench_round4_ab.py`、`scripts\round4_ab_config.json`（空载 A/B 脚本，**本轮未取得空载结果**）、`scripts\benchmark_v2frac.py`（增加诊断 `--chunk` 和 spool 信息字段）、`logs\vram_10s_*.json`、`logs\vram_40s_*.json`、`logs\spool_test_80s_worker.json`、`logs\spool_shuffle_test_80s_worker.json`、`logs\disk_cleanup_build_caches.log`、`logs\regression_round4_core.log`、`logs\regression_round4_full.log`；结论与限制见第四轮报告 `显存与磁盘占用优化报告.md`。
- 第三轮：`scripts\bench_native_ab.py`、`scripts\native_ab_config.json`、`logs\native_ab_results.json`、`logs\native_ab_summary.json`、`logs\gpu_util_40s_r3.json`、`profiles\gpu_cpu_stages_40s_r3.json`。
- 第二轮及更早（历史）：`logs\final_ab_r2_results.json`、`logs\final_ab_r2_summary.md`、`logs\gpu_util_40s_r2.json` 等。

复现时请先准备独立 CUDA 环境并确认没有其他 GPU 任务占用；资源数字仅代表本机。
