# 音乐拉面师傅 · GPU 加速分支

本分支是独立的 GPU 加速分支，当前版本 **1.5.1**（`main` 仍为 1.5.0）。仓库只提交源码：exe 仅在本地构建自用，不提交进仓库，也不发布 Release。

## 2027-01-01 修复：最终多倍率后EQ与联动过渡带（仍为 1.5.1）

本次只修 GPU 分支的 veryslow 算法，**版本号保持 1.5.1**；既有 2026-12-31 本地
exe 未重建，不包含本次源码修复，仓库也不提交或发布 exe。

- **最终多倍率后EQ**：veryslow 改用 `posteq5_tables_final.npz`，按实际核心倍率
  `r=T/N` 在 0.5 / 0.8 / 1.0（零表）/ 1.038 / 1.1 / 1.25 / 2.0 之间选行，或按
  `log2(r)` 插值；`1<r≤1.038` 直接用 1.038 表，`r==1` 旁路，范围外夹端点。
  1.25× 行为 dB 增益减半版。fast 与 ultrafast 仍保留原有单倍率后EQ表。
- **过渡带宽度联动**：顺序/并行核心都按 `T/N` 联动宽度；`r≤1` 为 0.02×较窄带宽，
  1.25× 为 0.03，2× 为 0.08，之后平滑趋近约 0.0843，仍受 `4df` 下界约束。
- **覆盖入口**：V19 顺序/并行、V20 veryslow、V21、V21-tiled；`v2_frac` 返回元数据
  记录 `posteq_table`、`posteq_table_sha256`、`posteq_selection` 与 `core_ratio`。
- **打包资源**：`packaging/noodle_stretcher_gpu.spec` 已加入最终表，`pyproject.toml`
  的 `core/*.npz` 包数据规则也已覆盖；供后续同版本 1.5.1 重建使用。

## 1.5.1：长文件默认自动多进程

长文件的 GPU veryslow 路径不再需要手动设置进程数：按外层约 40 秒的块数 `N`
自动推导（`roundup(a,b) = ceil(a/b)`）：

```text
N = roundup(总时间, 40秒)
B = roundup(N, 8)            # 最少批次数，8 = 并发进程上限
P = roundup(N, B)            # 进程数 = 最大批大小（各批均衡）
W = min(4, roundup(9, P))    # 每进程内部 worker 数，上限 4
```

- `N=1` → `1×4`，`N=2` → `2×4`，`N=9` → 两批 `5+4`、`5×2`，`N=23` → 三批 `8+8+7`、`8×2`。
- 保留 **dynamic 领块 + 相邻 worker 错开 2 秒**；`NOODLE_CHUNK_PROCESSES`、`V20_WORKERS`、
  `NOODLE_CHUNK_STAGGER_S` 仍可显式覆盖（调试/基准用）。
- 仅 `device=gpu` + `veryslow` 的 float32 流式路径生效；CPU、fast、float16 与只有
  1 个外层块的短文件保持单进程。
- 1.5.1 本地 exe 已包含 AOT 原生 insert/delete 规划器与 delete 映射内核
  （`planner_kernel.dll`，ABI 3）；构建说明与校验见 `packaging/README_GPU.md`。

以下为 2026-12-28 移除原生规划器后的历史基线（RTX 4060 Ti 16 GB，`veryslow`，R=1.2，FLAC；3 次中位数，耗时包含 Python / PyTorch / CUDA 启动与导入；倍数按导出音频的实时播放时长计算，括号内按输入时长）：

- 40 s 输入，导出 48 s：约 22.2 s，**2.2 倍**实时播放（1.8 倍）。
- 10 s 输入，导出 12 s：约 6.8 s，**1.8 倍**实时播放（1.5 倍）。
- 26.39 s 输入，导出 31.67 s：约 16.7 s，**1.9 倍**实时播放（1.6 倍）。

## AOT 原生 insert/delete 规划器与 delete 映射构造（仅 GPU 路径）

GPU 路径的 V2-frac 事件规划循环（`T>N` 的 insert 与 `T<N` 的 delete）
以及 delete 的源时间映射 `q`/fade 构造已改为预编译 C 内核
（`planner_kernel.dll`，ABI 3），在 CPU 宿主上通过 ctypes 调用（调用期间
释放 GIL）；不引入 JIT，不需要运行时编译。CPU 默认路径仍是纯 Python 参考
实现，不加载原生库。delete 的 `q` 仍是在 CPU 构造后上传 GPU，并非 GPU 构造。

- 内核：`src/noodle_stretcher/gpu/planner_kernel.c`，`planner_abi_version()==3`；
  保留 `plan_insert_f64`、`plan_delete_f64`，新增 `build_delete_mapping_f32`
  （在 C 内排序并合并删除区间、填 float32 `q`、生成 fade 元数据）；编译使用
  `-ffp-contract=off -fno-fast-math`，`q` 的两次 float32 舍入与参考一致。
- 绑定：`src/noodle_stretcher/gpu/planner_native.py`；DLL 缺失或 ABI 不匹配时
  返回 `None`，GPU 路径自动走 Python 参考实现；C 内核返回非 0 时 Python
  抛错，不静默回退。
- 开关：`NOODLE_DISABLE_NATIVE_PLANNER=1` 禁用全部原生（事件规划与映射）；
  `NOODLE_DISABLE_NATIVE_MAPPING=1` 只禁用 delete 映射构造（事件规划仍走原生）；
  `NOODLE_PLANNER_DLL` 可指定 DLL 路径。仅 `device="gpu"` 生效。
- 构建（需要 Zig 0.17.x 的 Python 包）：

  ```powershell
  .\.venv\Scripts\python.exe tools\build_planner_native.py `
    --zig-pythonpath <包含 ziglang 包的目录>
  ```

  产物写入 `src/noodle_stretcher/gpu/planner_kernel.dll`（本机当前 226,304 B，
  SHA256 `816d5ee4021ab9e551f6ff0ac71433c49edfd034e0669cbc226e826ee8c9116e`）。
  DLL 被 `.gitignore` 忽略，不随源码提交；缺失时自动回退。
- 元数据：`gpu_planner_backend`（`native_aot_insert_delete_c` 或
  `python_reference`）、`gpu_planner_native_calls`、
  `gpu_planner_native_insert_calls`、`gpu_planner_native_delete_calls`、
  `gpu_planner_native_delete_mapping_calls`、`gpu_delete_mapping_backend`
  （`native_aot_delete_mapping_c` 或 `python_reference`）、
  `gpu_planner_native_scope`。
- 正确性：原生专项 14 项测试通过；全量 143 项为 136 通过、6 项既有失败、
  1 跳过（失败项与改前基线相同）。40 s 真实音频逐带对拍：delete 计划与
  `q`/fade 87/87 个频带、insert 计划 87/87 个频带全字段相等，0 不一致；
  随机 500 组计划 × fade 开/关的 `q` 位模式与 fade 字段 0 不一致。
- 单进程 40 s delete 映射 A/B（`veryslow`、GPU、R=0.921、pitch=-1、独立
  进程，事件规划两侧都用原生，只切换映射构造）：四对 Python 映射
  30.216/24.658/28.449/25.112 s，原生映射 12.021/11.926/10.768/11.948 s，
  四对均原生更快，加速比 2.07–2.64×。单线程同一计划映射微基准
  22.148 ms → 3.048 ms（7.27×）。运行期间 KeyShot 仍在活动，这些是受外部
  占用影响的实测值，不是隔离环境的稳定上限。A/B 输出最大样本差 4.77e-7、
  SNR 123.25–123.42 dB，与同配置重复运行噪声同级。
- 限制：原生化覆盖 GPU 路径的事件规划循环与 delete 映射构造；零交叉、
  静音掩膜、分带、外围合成仍在 CPU。delete `q`/fade 只在 CPU 上以 C 构造，
  随后上传 GPU，不是 GPU 构造。8×2 块级多进程下的规划器实测见下方实验节；
  8×2 下的映射 A/B：890 s / 23 块输入的两对方向相反（未通过，见实验节末）；
  5 分钟 / 8 块输入重测三对均原生更快（−21.94% / −1.28% / −51.25%，中位 21.94%，
  其中快档同档一对仅 1.28%、跨档一对 51.25% 不能全归因于映射），不能把上面的
  单进程倍率外推到多进程。

## 长文件块级多进程（1.5.1 默认自动）

长文件的 V2-frac + GPU veryslow 路径把外层约 40 秒的块分给最多 8 个
持久工作进程并行渲染，父进程仍按原顺序合并重叠区；不改变分块边界或输出格式。
未设置 `NOODLE_CHUNK_PROCESSES` 时按上面的 `B=ceil(N/8)`、`P=ceil(N/B)` 自动推导，
内部 worker 数按 `min(4, ceil(9/P))` 自动推导。

```powershell
# 默认无需设置：进程数/内部线程数按块数自动推导（见上）
# 调试时可显式覆盖（仍封顶 8 个进程）：
$env:NOODLE_CHUNK_PROCESSES = '8'
$env:V20_WORKERS = '2'
# 可选：相邻 worker 的启动间隔（秒），默认 2
$env:NOODLE_CHUNK_STAGGER_S = '2'
# 可选：轻量 chunk 流水线 trace（默认关闭；不设置时不创建目录、文件或日志）
# 开启时每次运行给一个全新的空目录；每个进程写独立的 JSONL
$env:NOODLE_CHUNK_TRACE_DIR = 'F:\DSH\default-workspace\_work\proc_bench_20261230\parallel_map_20261231\trace\my_run'
```

- 未设置时自动推导；设为 `1` 时回到单进程；显式值大于 8 按 8 处理。只有 1 个外层块时
  自动值为 1，仍走单进程路径。
- `NOODLE_CHUNK_STAGGER_S` 只影响多进程模式：第 2 个 worker 起，每个在其前一个
  启动后等待该秒数再启动（1.5.1 起默认 2 秒；设为 `0` 可同时启动）。
- `NOODLE_CHUNK_TRACE_DIR` 只用于观测：未设置或为空白时 `open_trace` /
  `open_worker_trace` 返回 `None`，不建目录、文件、日志；开启后父进程写
  `parent_trace.jsonl`，每个 worker 写 `worker_trace_<实际pid>.jsonl`，记录
  `render_plan`、`worker_start`、`chunk_claim` / `chunk_assigned`、`render_start` /
  `render_done`（含 `render_s`、`write_s`、`frames`）、`worker_exit`（含
  `planner_counters`、`gpu_counters`）与父进程的合并/峰值扫描/编码跨度。job JSON 带
  `worker_index`，汇总脚本按它对齐，避免 Windows venv 启动器 PID 与真实 worker
  PID 不同。trace 不改变计划、计算或输出；不设置时不产生 trace 写入。
- 仅 `device=gpu` + `profile=veryslow` 的 float32 流式路径启用。CPU、其他档位、
  float16、非流式路径以及只有 1 个外层块的短文件都忽略此开关。
- 并行模式会在输出目录边写临时数据：一个完整的 `input.raw`（float32）、
  各块原始结果和原有的 zstd spool。需要预留额外空间并避免让资源管理器停在
  该目录；正常完成、worker 失败或 Ctrl+C 会清理临时文件。
- 非正常强杀父进程时 Windows job object 会结束 worker，但临时目录可能残留，
  可在确认没有转换进程后手动删除输出目录的 `.noodle_chunks_*`。
- 6 分钟实测（RTX 4060 Ti 16 GB，R=0.921、pitch=-1，10 个外层块）：
  串行 166.93 s → 3 进程×4 线程 79.98 s（约 2.09×）；系统显存峰值
  1910 → 2722 MiB，进程树内存合计峰值 2.18 → 4.72 GiB。两版输出同为
  14,621,796 帧 PCM24 FLAC，解码最大差 4.77e-7、SNR 121.93 dB。
- 每 worker 默认线程数为 `min(4, ceil(9 / 进程数))`：1–2 个进程为 4 线程、
  3–4 个进程为 3 线程、5–8 个进程为 2 线程；可用 `V20_WORKERS` 显式覆盖。
- 23 个外层块实测（890 秒真实切片，同机源码运行，本分支上限 8）：3×4 436.56 s、
  4×3 192.57 s、5×3 175.55 s、6×2 174.68 s；6×2 与 5×3 只差 0.87 s（0.5%），
  近似打平。8×3 加 `NOODLE_CHUNK_STAGGER_S=2`（相邻 worker 错开 2 s 启动）为
  165.25 s，比 5×3 快 10.3 s（5.9%），CPU 平均 10.67 核、RSS 峰值 11.83 GiB。
  12×2 同样错开 2 s 为 166.64 s，与 8×3 基本持平（慢 1.39 s）；CPU 平均 10.76 核、
  显存峰值 6757 MiB、RSS 峰值 15.65 GiB。
  10×3（显式 `V20_WORKERS=3`，同 2 s 错开）跑两次：164.32 s 与 200.58 s；后者中段
  有约 50 s 低 CPU 平台（10 个 worker 都在，原因未确认），按偶发异常处理。复测
  只比 8×3 快 0.93 s，属同一档；CPU 平均 10.84 核、显存峰值 6652 MiB、RSS 峰值
  14.14 GiB。
  外层块分派已默认改为动态领取（`NOODLE_CHUNK_DISPATCH=static` 可回退 `i % P`
  轮询）：8×2 + 错开 2 s 下静态 163.76 s，动态两次 159.51 s / 161.61 s（快
  1.3%–2.6%）；动态两次 CPU 平均约 10.0 核、显存峰值 5092–5331 MiB、RSS 峰值
  11.1–11.2 GiB。
  2026-12-31 在 8×2 下复测原生 insert/delete 规划器（仅 delete，R=0.921）：
  两对实测方向不一致，原生分别慢 3.32 s 与 55.26 s；第二对原生 CPU 平均
  7.41 核（Python 轮 9.96 核），CPU 时间合计反而少 4.4%，与等待/外部占用
  一致，不能归因于原生内核。worker 已单独验证原生 delete 调用 87 次，四组
  输出 PCM 最大差均 4.77e-7（SNR 122.5–122.8 dB）。**8×2 下尚无稳定收益
  证据**，需在受控环境复测。
  2026-12-31 深夜在 8×2 下验证原生 delete 映射构造（事件规划两侧都原生，仅用
  `NOODLE_DISABLE_NATIVE_MAPPING=1` 切换映射；890 s、23 块、动态分派、错开 2 s）：
  两对方向相反——第 1 对 Python 155.206 s → 原生 243.147 s（原生慢 56.66%），
  第 2 对原生 178.784 s → Python 384.393 s（原生快 53.49%，2.15×）；只有 1/2 对
  原生更快，耗时降低中位数 −1.59%（门槛 ≥5%）。两映射 GPU 计数逐项相同
  （渲染 2001 次、fade 段 14,005,152、cleanup 4002、fallback 0），`fades` 四元组/
  列表差异在消费端等价；快档轮自身 8.55–10.43 核，慢档 3.91–5.52 核，
  `main_nat_r2` / `main_py_r2` 的 GPU SM 平均时钟 2132 / 1171.6 MHz、平均功耗
  34.27 / 22.8 W，且 `main_nat_r2` 期间主机 CPU 平均 85.64%（共享桌面噪声）。
  **主试验未通过预注册门槛，不做 4×4 / 6×3 / 8×3 调参**；第 3 对按用户指令中止、
  不计。输出 PCM 两对最大差 4.77e-7、SNR 122.50–122.63 dB；全量测试
  146 项：139 通过、6 项既有失败、1 跳过。详见归档报告
  `GPU加速delete映射并行验证报告_20261231.md` 与 `logs\gpu_parallel_*`。
  2026-12-31 02:20 按用户要求用 5 分钟 8 块切片（`slice8seg_input.flac`，8 块）重测
  8×2（同配置，3 对）：原生更快 3/3，耗时分别降低 21.94%、1.28%、51.25%，中位
  21.94%。第 1 对两轮同处慢档（约 4.1 核、SM 1.2 GHz），21.94% 为同档证据；第 2 对
  两轮同处快档（7.3–8.4 核、SM 2.0–2.3 GHz），1.28% 接近噪声；第 3 对跨档（Python
  慢档、原生快档），51.25% 不能全归因于映射。输出均 12,184,830 帧，三对 A/B 最大
  差 4.77e-7、SNR 122.16–122.26 dB；worker/块计数 8/8、del=696、nat map=696 / py
  map=0，全部干净退出。默认不变、未重打 exe；**未做** 4×4 / 6×3 / 8×3 调参。见归档
  报告 `GPU加速delete映射8块8x2验证报告_20261231.md` 与 `logs\gpu_parallel8_*`。
  见实验归档报告；以上实测均未重新打包 exe。
