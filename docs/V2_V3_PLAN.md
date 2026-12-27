# V2 / V3 实现与待办收尾计划（仅跑通，无人值守）

> 注（2026-12-28）：文中 `standard` 档已更名 `veryslow`，旧名 `standard` / `meticulous` 仍兼容；本文是历史计划记录。

日期：2026-12-27。依据：[docs/V2.md](V2.md)、[docs/V3.md](V3.md)、issue #2、#3、#4。
状态：**已完成（2026-12-27，仅跑通 smoke）**。无人值守执行：主代理拆分任务、指挥子代理、
审核与提交；遇到阻塞按本计划的回退方式处理并如实记录。
子代理使用 `deepseek-account/deepseek-flash`（官方 dpF），`reasoning_effort=low`。
**测试门槛只有“跑通”：能转换、输出可读、目标帧数正确、关键路径无异常；
不做全面回归、不做性能测量、不做听感评分、不调 `θ` / 淡化阈值。**
**跑通验收的《幽蘭操》素材只取前 12 秒（0–12 s）截取，不跑全曲。**

## 目标

1. 实现 V2：每频带、每声道对共享左声道计划（右跟随同一源区间调度）；边界闭合检查 +
   0.25 周期同窗交叉淡化；`quiet` 用该频带左右交集；默认 V1 输出不变。
2. 实现 V3：每频带按相位差分左/中/右三个双声道组；组内左右各自用自然周期（不平均）；
   右声道触发用相对左声道的累计误差 `Δ=e_R−e_L=S_L−S_R`；默认 V1 输出不变。
3. 完成 #2：V1 长文件 spool 分块 zstd 无损压缩（待办）。
4. 修好 #3：《幽蘭操 1》开头静音段的转换杂音。
5. 不重建 exe、不改分发/发布；所有新路径默认关闭，CLI 显式选择。

“待办的后两项”按当前上下文解释为：**#2 分块 zstd spool** 与 **#3 开头静音杂音**；
#4 的相位实验由 V2/V3 两条实现路线承担。

## 契约与写入边界

- V2 新模块：`src/noodle_stretcher/core/v2.py`（`stretch_band_v2_joint`、
  `stretch_signal_v2_components`、`process_wav`）。新增 `tests/test_v2_smoke.py`。
- V3 新模块：`src/noodle_stretcher/core/v3.py`（`stretch_band_v3_joint`、
  `stretch_signal_v3_components`、`process_wav`）。新增 `tests/test_v3_smoke.py`。
- 默认 V1：`v1.process_wav` / `stretch_signal_v1_components` / UI 不变。`plan_events_v1`
  只加一个默认关闭的 `quiet_mask=None` 可选参数，不改变现有调用结果。
- CLI：主会话（lead）最后加显式 `--stereo-mode {v1,v2,v3}`（默认 v1），只在显式 v2/v3 时
  调度新模块；不改 GUI。
- V2/V3 可复用现有 `v20` 的分带/cleanup/RMS/EQ 管线，仅在每带进入 V2/V3 调度器时替换
  行为。不要修改 `v18` 的通用数值逻辑。
- #2 写入：`core/v18.py`、新 zstd spool 模块（若拆）、`tests/test_*spool*`、必要的
  `docs/PERFORMANCE.md` 小节；不得改 V1 算法。
- #3 写入：定位到的故障文件（优先最小修复）；独占该函数/文件段落。若需改
  `core/v18.py` 的同一文件，先与 #2 的写者协调或由 lead 串行处理；不得改 V2/V3 新模块。
- 所有子代理改完不要 `git commit`；lead 统一审核、提交。不要同时改 `v1.py` 的 CLI 区块。

## 工作包（按并行度/依赖）

### WP-A — V2 实现（子代理 A）

按 `docs/V2.md` 实现：左声道 `plan_events_v1` 提议；右声道使用同一份源片段调度（同一
anchor/period/counts、相同源位置），不是右自己的计划；端点值和斜率检查，闭合失败时用
`round(p/4)` 帧互补升余弦同窗交叉淡化（不改变总帧数）；每个接缝都处理；共同 `quiet_mask`
（左右都静音才做 gap 事件，单边静音回退并记录）。
**跑通标准**：对短合成双声道调用 `process_wav`／`stretch_signal_v2_components` 成功，
输出长度==`round(N*ratio)`，有限值；含一个跨边界案例（例如左右相差相位使右不闭合）不会
崩溃；V1 默认调用不经过 V2。

### WP-B — V3 实现（子代理 B）

按 `docs/V3.md` 实现：每频带做相位拆分（解析信号，`δ=angle(zR)−angle(zL)`，阈值/软权重
参数化），三组都保持 L/R；左声道按 V1，右用自己过零/周期但用 `Δ=S_L−S_R` 触发。
`quiet_g=quietL&quietR`；不平均周期；不引入 V2 交叉淡化。`θ`、smoothing、低能量/反相
fallback 先给可调默认值，不调参。
**跑通标准**：对短合成双声道调用 `process_wav`／`stretch_signal_v3_components` 成功，
输出长度==`round(N*ratio)`、有限值；三组相加的拆分前后恒等可做最小断言（可选）；
V1 默认调用不经过 V3。

### WP-C — 待办 #2：分块 zstd spool（子代理 C）

把长文件流式 spool 从裸 float32 改为**固定块 zstd**（推荐 1–4 MiB 块，1–3 级；采用项目
已有 `zstandard`）。必须支持现有“按偏移回写重叠区 + 顺序读取扫描/编码”的访问模式：按块
解压→改→重压并写回，不能写成一条连续压缩流。保持默认（V1）输出路径可用，失败回退到
未压缩 spool；处理完成/取消清理临时文件。保持现有 UI 磁盘估算必须同步（否则告知）。
**跑通标准**：强制小分块阈值跑一个短输入，确认走了压缩 spool、峰值临时文件变小、输出
仍能被 `soundfile` 读出且目标帧数正确，临时文件清理；不要求全面性能/哈希回归。

### WP-D — 待办 #3：开头静音杂音（子代理 D）

用 `E:\Music\幽蘭操 1.mp3` 定位并复现“转换后开头静音段一个杂音”。优先找出确定根因，
做最小修复；必要时加最小回归（不要只针对文件名、不要改变整体算法）。
**跑通标准**：同一设置转换完成、输出可读，修复前能观察到开头异常/修复后消失
（用波形/差分/边界统计等能说明的证据）；记录所用设置。若需 274 s 全曲跑成，可先用
短截取定位，最后用全曲确认一次。若根因在 V2/V3 才能解决，请报告，不硬改。

## 并行与整合顺序

1. lead 写本计划、创建共享任务与写 scope，并预览 `plan_events_v1` 的 `quiet_mask`
   接入（默认关闭）是否可在不改行为下完成。
2. 并行启动 A（V2）、B（V3）、C（#2），D（#3）在确认其写入文件不与 C 冲突后并行。
   同一文件同一时刻只有一个写者；如冲突由 lead 排序。
3. lead 在 A/B 完成后加 CLI `--stereo-mode` 接线，跑最小合成烟测；再跑一次真实
`E:\Music\幽蘭操 1.mp3` 的**前 12 秒**截取确认 V2、V3 都“能转完”。
4. lead 审核 #2、#3 的差异与证据，运行各自 smoke；若失败退回给原代理（同一代理）修。
5. 汇总：哪些真正跑通、哪些只是部分、还有哪些阻塞。**不以“测试通过很多”替代事实**。

## 验收记录（已跑通）

| 项 | 命令/入口 | 结果 | 证据 |
|---|---|---|---|
| V2 合成跑通 | `python -m unittest tests.test_v2_smoke -v` | 6 tests OK | 见 `tests/test_v2_smoke.py`；含右不闭合/多份/删除 case |
| V3 合成跑通 | `python -m unittest tests.test_v3_smoke -v` | 6 tests OK | 见 `tests/test_v3_smoke.py`；含相位方向/权重和1/右相对左误差/gap delete 时序 |
| V2/V3 幽蘭操前 12 秒跑通 | CLI `--stereo-mode v2` / `v3`，standard，ratio 1.2，pitch 0，FLAC | 两者各 635040 帧、44.1 kHz、2 声道、有限值；V2 30.3 s，V3 43.2 s | `_work\v2v3_impl_20261227\yulan_12s_v2_std_r1.2.flac`、`yulan_12s_v3_std_r1.2.flac`（输入 `yulan_12s.wav`，529200 帧） |
| #2 zstd spool | `tests.test_zstd_spool_smoke`（带 `NOODLE_ZSTD_REAL_SAMPLE`） | 8 tests OK；真实 12 s 走 zstd、帧数可读、清理通过 | 固定 2 MiB/level 2；smoke 强制小阈值验证 zstd 路径、FLAC 与未压回退逐字节一致 |
| #3 开头杂音 | 12 s 切片 standard x1.2 与 x0.86/−1；`tests.test_v19_boundary_smoke` | 修前 0–20 ms RMS 0.02191→修后 5.886e-5；0–300 ms RMS 回到输入底噪 4.307e-4；x0.86/−1 峰 0.09245→1.628e-4 | `_work\bug3_leading_20261227\REPORT.md`、`D1_IMPLEMENTATION.md`、`out_D1_standard.flac`、`out_D1_x086_pm1.flac` |

另：lead 复跑 `tests.test_v2_smoke tests.test_v3_smoke tests.test_zstd_spool_smoke tests.test_v19_boundary_smoke tests.test_v1 tests.test_v19 tests.test_v20` → 38 tests OK（1 skipped 为可选真实样本，另行带环境变量复跑 8 tests OK）；CLI 默认/显式开关烟测通过。未跑全量回归、全曲、听感或性能。

未关闭的已知边界：`v19.stretch_signal_v19_components(workers=1)` 的 sequential 分支仍调用
`gpu2pipe._apply_power_equalizer_cpu_gpu_style`（该函数也是圆周 FFT，未补零），V1 默认
standard/fast 均走 workers=8 parallel，不受影响；旧 `_process_wav_chunked` memmap 路径仍用
未压缩 spool，只有 `stream_output=True` 的长文件路径改用 zstd。

## 明确不做

- 不做全面数值对拍、全部 60 项回归、性能基准、听感/ABX 评分。
- 不调 V2 的 SEAM_OK 阈值/淡化形状，不调 V3 的 θ/soft 权重以求更好听。
- 不重建 exe、不更新 GitHub Release、不修改 README 已知限制以外的发布材料。
- 不把 V2/V3 设为默认路径，不改 GUI 的质量档 UI。
- 不把“跑通”写成“质量已验证”。
