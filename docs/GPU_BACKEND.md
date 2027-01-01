# 音乐拉面师傅 GPU 加速分支

状态：独立 GPU 分支 `perf/gpu-chunk-processes`，当前版本 **1.5.1**（`main` 仍为 1.5.0）。公开 GUI 与 CLI 固定使用 CUDA + V2-frac + `veryslow`；仓库只提交源码，exe 仅在本地构建自用，不提交到仓库、不上传 Release。

## 范围

- 本分支只保留 GPU 加速部分：`gpu/v2frac_gpu.py`、`gpu/planner_kernel.c`、`gpu/planner_native.py` 以及 V2-frac / v19 / v20 的 GPU 接入。
- GPU 路径的 AOT 原生事件规划器已恢复并扩展到 delete，且增加 delete 映射构造内核：C 内核覆盖 `T>N` 的 insert 与 `T<N` 的 delete 规划循环，以及 delete 的 `q`/fade 构造（ABI 3），通过 ctypes 调用（调用期间释放 GIL），编译期做，不是运行时 JIT。
- CPU 宿主/参考代码继续保留：左声道浮点零交叉、周期、事件计划外围逻辑、静音 gap、分带、外围重采样、共享大区累加、RMS、后 EQ 和文件写出仍在 CPU 上完成；GPU 运行需要这些代码。CPU 默认路径仍是纯 Python 规划与映射实现。
- 公开入口不提供 CPU、`fast`、`ultrafast` 或旧 `--stereo-mode v1/v2/v3`；这些参数会直接报错，不会静默回退 CPU。

## 1.5.1 默认长文件多进程（GPU veryslow）

外层约 40 秒的块数 `N=ceil(总时间/40秒)` 自动决定并行形状，保留 dynamic 领块与
相邻 worker 错开 2 秒启动；父进程仍按原顺序合并重叠区，不改变分块边界或输出格式。

```text
B = ceil(N / 8)          # 最少批次数，8 = 并发进程上限
P = ceil(N / B)          # 进程数 = 最大批大小（各批均衡）
W = min(4, ceil(9 / P))  # 每进程内部 worker 数，上限 4
```

- `N=1 → 1×4`，`N=2 → 2×4`，`N=9 → 5+4`（`5×2`），`N=23 → 8+8+7`（`8×2`）。
- 未设置 `NOODLE_CHUNK_PROCESSES` 时自动；显式设置（含 `1` 关闭、上限 8）仍可覆盖。
  `V20_WORKERS` 可覆盖内部线程数；`NOODLE_CHUNK_STAGGER_S` 默认 2 秒（设为 0 恢复同时启动）。
- 仅 `device=gpu` + `veryslow` 的 float32 流式路径启用；CPU、fast、float16 与只有 1 个
  外层块的短文件保持单进程。
- 1.5.1 本地 exe 把 `planner_kernel.dll`（ABI 3）打进 `_internal/noodle_stretcher/gpu/`，
  冻结运行时可用原生 insert/delete 规划与 delete 映射构造，不再回退 Python。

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

- 无参数启动独立 GPU 界面（`ui/studio_gpu.py`）：标题“音乐拉面师傅 GPU”，版本标记 `v1.5.1 GPU`，质量固定“质量优先”，输出名带 `_GPU_`。
- 带参数进入 `cli_gpu.py`：固定 `device="gpu"`、`stereo_mode="v2frac"`、`profile="veryslow"`；`--version` 输出 `NOODLE STRETCHER GPU CLI 1.5.1`。
- `--device gpu`、`--stereo-mode v2frac`、`--profile veryslow` 可写，但可选值固定；`--device cpu`、`--profile fast/ultrafast`、`--stereo-mode v1|v2|v3`、`--backend-v1` 返回参数错误。
- 输入：WAV / FLAC / MP3 / OGG / OPUS（M4A 用桌面界面）；输出：FLAC / Opus / AAC。

## GPU 替换边界

**GPU 负责**（仅 `device="gpu"`，延迟导入 torch）：

- 事件规划：`T>N` insert 与 `T<N` delete 的串行累计/选择循环由 AOT C 内核（`planner_kernel.dll`，ABI 3）执行；调用期间释放 GIL。计划统计由 C 返回，`removed` 仍由 Python 用同一批周期求和，保持逐位一致。CPU 侧的零交叉/静音掩膜与分带仍是输入。
- `veryslow` insert 路径的共享浮点映射 `q`：CPU 用向量化 NumPy 构造分段表，GPU 用 `repeat_interleave + index_copy` 填一份左右共享的 f32 `q`。
- delete 路径的共享浮点源时间映射 `q` 与 fade 元数据：由 AOT C 内核 `build_delete_mapping_f32` 在 CPU 上排序/合并删除区间并构造（调用期间释放 GIL），`q` 的两次 float32 舍入与 fade 的 round-half-even 逐位对齐 Python 参考；构造完成后上传 GPU，不是 GPU 构造。
- `q` 与 fade 元数据逐位对齐 CPU 规则；fade 的有效前缀、权重、插值、覆盖在 GPU 上完成，异常重叠保留逐段顺序覆盖语义。
- 分数延迟 sinc 渲染：GPU 一次构造 `[L, taps]` 的 gather/乘加矩阵，`taps=32`、`phases=16`、Kaiser β=8.6。
- 逐带 cleanup FFT：`torch.fft.rfft/irfft`（cuFFT）；增益用 GPU float64 构造，FFT 用 complex64，输出回 f16。
- `V2frac_gpu` 默认 `chunk=65536`（`V2_FRAC_GPU_CHUNK` 可覆盖），gather 索引在 int32 范围内用 int32、超出回退 int64；这些只影响显存/临时张量，不改变计划、`q` 或输出帧数。

**CPU 宿主负责**：

1. 左声道浮点零交叉、周期与静音 gap；这是左右共享计划的来源。事件规划循环本身仅在 GPU 路径交给原生内核；CPU 默认路径为纯 Python 参考实现。
2. 分带、外围重采样、共享大区累加、RMS、后 EQ、文件写出。
3. delete 的映射 `q`/fade 构造已交给 AOT C 内核（CPU 上构造后交给 GPU 渲染）；`NOODLE_DISABLE_NATIVE_MAPPING=1` 时保留纯 Python `_build_delete_mapping` 作对照。

`v19`/`v20` 只增加可选 `cleanup_fn` 透传；不传时调用路径与签名语义保持原样。GPU 运行在元数据中写 `device="gpu_cuda_v2_frac"`、`gpu_accelerated`、`gpu_backend`、渲染/cleanup 调用计数与设备名，以及 `gpu_planner_backend`、`gpu_planner_native_calls`、`gpu_planner_native_insert_calls`、`gpu_planner_native_delete_calls`、`gpu_planner_native_delete_mapping_calls`、`gpu_delete_mapping_backend`、`gpu_planner_native_scope`。DLL 缺失或 ABI 不匹配时自动回退纯 Python；`NOODLE_DISABLE_NATIVE_PLANNER=1` 禁用全部原生，`NOODLE_DISABLE_NATIVE_MAPPING=1` 只禁用 delete 映射构造；`NOODLE_PLANNER_DLL` 可指定 DLL 路径。

2027-01-01 起，veryslow 的后EQ虽仍在 CPU 宿主执行，但表改为按每次核心调用的
实际倍率 `T/N` 从 `posteq5_tables_final.npz` 选行/按 `log2(T/N)` 插值（V19 顺序/并行、
V20、V21、V21-tiled 的 veryslow 入口一致；fast/ultrafast 保留原表单）。过渡带宽度
同样按 `T/N` 联动（≤1 为 0.02，1.25× 为 0.03，2× 为 0.08，之后趋近约 0.0843，受
`4df` 下界约束）。GPU 替换边界（延迟导入 torch、sinc/fade/cleanup 在 GPU、分带外围
与后EQ在 CPU）不变；`v2_frac` 输出元数据新增 `posteq_table`、`posteq_table_sha256`、
`posteq_selection` 与 `core_ratio`。**版本号仍为 1.5.1。**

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

2026-12-31 加入原生双路径规划器后的全量测试：**137 项，130 通过、6 失败、1 跳过**；原生专项 8 项全部通过。同日加入原生 delete 映射构造后全量 **143 项，136 通过、6 失败、1 跳过**，6 项既有失败与基线相同（5 项 `test_ui_v1_integration` + 1 项 `test_v21_tiled`）；原生专项 14 项、GPU 专项 13 项全部通过。随机 fuzz 500 组计划 × fade 开/关，`q` 位模式与 fade 字段 0 不一致；40 s 真实音频 87 个 delete 频带的 `q`/fade 对拍 0 不一致（632,364 条 fade）。

同日加入可选块级 trace 后全量 **146 项，139 通过、6 失败、1 跳过**（既有失败项不变）；`tests/test_chunk_trace.py` 3 项通过，原生专项 + GPU 专项 27 项通过。trace 由 `NOODLE_CHUNK_TRACE_DIR` 开启，默认未设置时不建目录/文件/日志，不改变计算或输出。

2027-01-01 移植最终多倍率后EQ表与联动过渡带后全量 **160 项：153 通过、6 失败、1 跳过**（6 项失败与上列既有失败同名：5 项 `test_ui_v1_integration` + 1 项 `test_v21_tiled`）。新增 `test_posteq_final` 7 项、`test_v19_transition_ratio` 5 项与 `test_v20` 6 项共 18 项全部通过；版本号仍为 1.5.1。

## 2026-12-28 历史基线（移除 CPU 加速后的 GPU 版）

条件：RTX 4060 Ti 16 GB、`veryslow`、R=1.2、pitch=0、FLAC；公开 GPU CLI；每次独立进程，3 次取中位数；耗时包含 Python/PyTorch/CUDA 启动与导入。由于当时的版本移除了规划循环和 AOT 原生规划器，下面数字比历史上“GPU + CPU 加速”的组合慢；这是 2026-12-28 的历史基线，不代表 2026-12-31 恢复原生规划器后的速度。

| 输入 | 导出时长 | 耗时中位 | 按输出时长算实时倍率 | 按输入时长算实时倍率 |
|---|---:|---:|---:|---:|
| 第三民族交响乐前 40 s | 48.0 s | 22.2 s | 2.16× | 1.80× |
| 玉兰操 20–30 s 切片 10 s | 12.0 s | 6.8 s | 1.76× | 1.47× |
| 氛围人声 26.39 s | 31.67 s | 16.7 s | 1.89× | 1.58× |

原始数据：`F:\DSH\default-workspace\stretch_design_notes\V1.5.0_GPU加速_20261228\logs\gpu_only_readme_bench_20261228.json`；输出样例在 `F:\DSH\default-workspace\_work\gpu_edition_check_20261228\bench\`。

## 2026-12-31 原生 insert/delete 规划器 A/B

条件：同一 40 s 切片、`veryslow`、GPU、独立进程；原生与 `NOODLE_DISABLE_NATIVE_PLANNER=1` 各跑一次。逐带计划审计（87 个频带）显示 delete 与 insert 的计划字段全部与 Python 参考相等，0 个不一致。

| 配置 | 时段 | Python | Native | 加速比 | 输出最大样本差 | 输出差 RMS（SNR） |
|---|---|---:|---:|---:|---:|---:|
| delete R=0.921, pitch=-1 | 00:09–00:11，GPU 外部占用高 | 38.60 s | 26.42 s | 1.46× | 4.77e-7 | 6.05e-8（123.32 dB） |
| delete R=0.921, pitch=-1 | 00:16–00:17，占用较低 | 19.04 s | 14.76 s | 1.29× | 4.77e-7 | 6.64e-8（122.52 dB） |
| insert R=1.2, pitch=0 | 00:09–00:11，GPU 外部占用高 | 22.32 s | 14.84 s | 1.50× | 3.58e-7 | 5.63e-8（124.13 dB） |
| insert R=1.2, pitch=0 | 00:16–00:17，占用较低 | 20.06 s | 9.02 s | 2.22× | 3.58e-7 | 5.63e-8（124.12 dB） |

输出差来自 GPU sinc/cuFFT/累加路径重复运行的非确定性，与历史同配置两次 GPU 运行的 5.96e-7 同量级；计划数组本身逐位相等。40 s delete 剖面中 `_build_delete_mapping` 为 37.92 线程秒，已与原生事件规划 35.38 线程秒同量级。

8×2 块级多进程（890 s、23 块、动态分派、2 s 错开）复测两对：原生分别慢 3.32 s（第一对，KeyShot 占用不对称）与 55.26 s（第二对，KeyShot 已退出）。第二对原生 CPU 平均 7.41 核（Python 轮 9.96 核）、CPU 时间合计反而少 4.4%，与等待/外部占用一致，不能归因于原生内核；worker 内已单独验证原生 delete 调用 87 次，四组输出 PCM 最大差均 4.77e-7。**8×2 下尚无稳定收益证据**，需在受控环境复测。详见归档报告第 3.3 节和日志 `logs\gpu_nativeplan_*`。

## 2026-12-31 delete 源时间映射 `q`/fade 原生 AOT A/B

条件：同一 40 s 输入、`veryslow`、GPU、R=0.921、pitch=-1、独立进程；两侧事件规划都走原生，仅用 `NOODLE_DISABLE_NATIVE_MAPPING=1` 切换映射构造。运行期间 KeyShot 仍在活动（GPU 采样显示外部占用，各轮显存基线采样为 3573.0–6121.8 MiB，约 3.5–6.0 GiB），所以四对的绝对时间有波动，下面报告的是同轮实测值和同对倍率，不是隔离环境上限。

| 轮次（运行顺序） | Python 映射 | 原生映射 | 加速比 |
|---|---:|---:|---:|
| r1（py → nat） | 30.216 s | 12.021 s | 2.51× |
| r2（nat → py） | 24.658 s | 11.926 s | 2.07× |
| r3（py → nat） | 28.449 s | 10.768 s | 2.64× |
| r4（nat → py） | 25.112 s | 11.948 s | 2.10× |

四对均原生更快；均值 Python 27.11 s、原生 11.67 s（约 2.32×）。元数据：Python 映射轮 `gpu_delete_mapping_backend=python_reference`、映射调用 0 次；原生轮 `native_aot_delete_mapping_c`、映射调用 87 次；两侧 `gpu_planner_native_delete_calls=87`。

单线程微基准（同一 40 s 左声道整段 delete 计划，T=1,624,644，5,553 个 fade）：Python 中位 **22.148 ms**，原生中位 **3.048 ms**，**7.27×**。四对 A/B 输出间最大绝对样本差 3.58e-7 或 4.77e-7，SNR 123.25–123.42 dB；原生 vs 上轮纯 Python 输出最大差 4.77e-7、SNR 123.05 dB。数据与脚本见归档报告及 `logs\gpu_deletemapping_*`。

### 2026-12-31 深夜：可选块级 trace 与 8×2 映射 A/B（未通过）

**可选 trace**：新增 `src/noodle_stretcher/core/chunk_trace.py` 与 `NOODLE_CHUNK_TRACE_DIR`（默认关闭；未设置/空白时 `open_trace`/`open_worker_trace` 返回 `None`，不创建目录、文件、日志）。开启后父进程写 `parent_trace.jsonl`，每个 worker 写 `worker_trace_<实际pid>.jsonl`，事件含 `render_plan`、`worker_start`、`chunk_claim`/`chunk_assigned`、`render_start`/`render_done`（`render_s`、`write_s`、`frames`）、`worker_exit`（`planner_counters`、`gpu_counters`）及父进程合并/峰值扫描/编码跨度。job JSON 增加 `worker_index`，汇总脚本按编号对齐（Windows venv 启动器 PID 不等于真实 worker PID）。trace 仅写 JSONL，不参与计算；开启时每次运行应使用全新的空目录。提交 `58508c6`；全量 146 项：139 通过、6 既有失败、1 跳过。

**8×2 主试验**：同一 890 s 切片、23 块、`NOODLE_CHUNK_PROCESSES=8`、`V20_WORKERS=2`、stagger 2、dynamic、`veryslow`、R=0.921、pitch=-1；两侧事件规划都走原生，仅用 `NOODLE_DISABLE_NATIVE_MAPPING=1` 切换映射。预热 1 轮不计，按 `py→nat`、`nat→py`、`py→nat` 计划三对；第 3 对第一轮中途按用户指示停止，不计。

| 对 | 顺序 | Python 映射 | 原生映射 | 原生相对变化 |
|---|---|---:|---:|---:|
| 第 1 对 | py → nat | 155.206 s | 243.147 s | 慢 87.941 s（+56.66%） |
| 第 2 对 | nat → py | 384.393 s | 178.784 s | 快 205.609 s（−53.49%，2.15×） |

两对方向相反；只有 1/2 对原生更快；耗时降低中位数 **−1.59%**（门槛 ≥5%）；最差一对明显倒退；第 3 对缺失 → **主试验未通过，不进入 4×4 / 6×3 / 8×3 调参**，默认配置不变。原因证据：两映射 GPU 计数逐项相同（`gpu_render_calls=2001`、`gpu_fade_segments=14,005,152`、`gpu_cleanup_calls=4002`、fallback 0；原生映射调用 2001 次，Python 映射 0 次）；`fades` 四元组与列表在 `_apply_fades_cuda` 内转为相同 int64/float32 数组，已排除容器差异。轮次呈两档：快档自身 8.55–10.43 核、155–179 s，慢档 3.91–5.52 核、243–384 s；`main_nat_r2` / `main_py_r2` 的 GPU SM 平均时钟 2132 / 1171.6 MHz、平均功耗 34.27 / 22.8 W，且 `main_nat_r2` 期间主机 CPU 平均 85.64%（峰值 100%）。桌面常驻 Wallpaper Engine、Steam webhelper、EdgeWebView、微信、豆包、Photoshop 等，属共享桌面噪声，不能据此判定收益。

**正确性**：9 个已完成轮次（4 冒烟 + 1 预热 + 4 主）均 `rc=0`，worker 8/8（冒烟 3/3）、块 23/23（冒烟 3/3）、`del=2001`（冒烟 261）、`map=2001/0`、全部干净退出。主输出均 36,148,329 帧 PCM24 FLAC，两对 A/B 最大差 4.77e-7、SNR 122.50–122.63 dB（同配置重复 3.58e-7），原生映射对 PCM 无可见影响。冒烟 3×4（不计判定）两对原生快 13.35% / 12.13%，仅作线索。详细数据见归档报告 `GPU加速delete映射并行验证报告_20261231.md` 与 `logs\gpu_parallel_*`。

**同日 02:20 的 8 块（5 分钟）重测**：按用户要求改用 `slice8seg_input.flac`（13,230,000 帧、8 块、300 s；SHA256 `07384d1ae44b18501d447de4cf9a81821f93cde95ed9d9553f9e79e1c09e14c9`）在独立目录重做 8×2 的 3 对 A/B（预热 1 轮不计，配置同上）。结果 3 对全部原生更快：第 1 对 Python 124.486 s → 原生 97.177 s（−21.94%，1.281×），第 2 对原生 63.757 s → Python 64.586 s（原生 −1.28%，1.013×），第 3 对 Python 121.239 s → 原生 59.109 s（−51.25%，2.051×）；中位 −21.94%，最差一对仍快 1.28%，按三对门槛形式通过。限定：第 1 对两轮同处慢档（自身 4.08/4.18 核、SM 1200/1236 MHz、功耗 23.2/23.1 W）是干净的 21.94% 证据；第 2 对两轮同处快档（7.25/8.44 核、SM 2025/2303 MHz），1.28% 接近噪声；第 3 对跨档（Python 慢档、原生快档），51.25% 不能全归因于映射。7 轮均 worker 8/8、块 8/8、`del=696`、nat `map=696` / py `map=0`、干净退出；输出 12,184,830 帧，三对 A/B 最大差 4.77e-7、SNR 122.16–122.26 dB。该结果不改变 23 块 / 890 s 主试验“未通过”的结论，也不外推到 23 块或整首；默认配置未改、未重打 exe，**未做** 4×4 / 6×3 / 8×3 调参。详见归档报告 `GPU加速delete映射8块8x2验证报告_20261231.md` 与 `logs\gpu_parallel8_*`。

## 限制

- 公开 GPU 版只支持 `veryslow`；`fast`/`ultrafast` 与旧 stereo 路径不在本版内。
- 原生加速覆盖 GPU 路径的事件规划循环与 delete 映射构造；零交叉、静音掩膜、分带、外围合成仍在 CPU。delete `q`/fade 由 C 在 CPU 上构造后上传 GPU，不是 GPU 构造；insert `q` 由 GPU 构造。
- 映射 A/B 的 40 s 单进程结果（2.07–2.64×）不能外推到多进程；8×2 下已完成两对验证，但方向相反、受共享桌面 GPU/CPU 噪声干扰，**未通过预注册门槛**，无稳定收益证据，也未据此调并行形状。
- CPU 默认路径仍是纯 Python；没有 CPU 产品入口，也没有 CPU/GPU 切换选项。
- 没有主观听感盲测；1.5.1 本地 exe 已构建并校验，但不提交进仓库、不上传、不做 Release。
- 仅在 RTX 4060 Ti 16 GB / Windows 10 x64 上实测；其它 GPU、驱动、系统未验证。
