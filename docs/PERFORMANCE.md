# V1 性能实测与优化记录（2026-12-27）

> **档位名说明（2026-12-28）**：本文中的 `standard` 是默认质量档的旧名，现名 **`veryslow`**（旧名 `standard` / `meticulous` 仍作为兼容别名接受）。下文保留当时基准的历史命名与数字，结论不变。

## 1. 结论

> 注：本页是当时基准的历史记录。当时 standard 准入为0.11、时间误差抖动±0.1帧、六档目标率固定按48k；
> 当前 V1 standard 已改为0.16准入并随输入采样率联动，下表数字不能直接代表当前版本。

本轮以 **V1 当前定义** 为基准；未用旧 V20/V21 的快照当 V1 基线，也没有让任何优化回退
standard 的 0.11 准入、±0.1 帧抖动、全上升/下降过零候选/正反周期/半周期触发，或
fast 的 0.16 准入、44 带、关闭时间误差抖动。

测前：`f8bf9e0`（V1 已带上述 standard/fast 定义）。测后核心：`b326c27`。之后的提交只动
界面、公开入口/文档与构建产物，不改这次 `--backend-v1` 数值测量路径。

| profile | 指标 | 测前 | 测后 | 变化 |
|---|---|---:|---:|---:|
| standard | 端到端实际耗时（中位） | 9.747 s | **5.883 s** | **−39.6%** |
| standard | 全进程树累计 CPU（中位） | 15.344 s | **11.078 s** | **−27.8%** |
| standard | 进程树峰值工作集（中位） | 502.6 MiB | **356.4 MiB** | **−29.1%** |
| standard | 进程树峰值提交/私有内存（中位） | 1498.6 MiB | 1300.9 MiB | −13.2% |
| fast | 端到端实际耗时（中位） | 6.457 s | **3.992 s** | **−38.2%** |
| fast | 全进程树累计 CPU（中位） | 9.266 s | **6.438 s** | **−30.5%** |
| fast | 进程树峰值工作集（中位） | 449.6 MiB | **318.7 MiB** | **−29.1%** |
| fast | 进程树峰值提交/私有内存（中位） | 1446.4 MiB | 1270.2 MiB | −12.2% |

结论：实际耗时、累计 CPU、峰值工作集三项超过计划中的 20%/15%/20% 目标；**提交内存只降
12–13%，未到 20% 目标**。我们保留这项真实结果，不把工作集的降幅写成提交内存降幅。

固定输入与参数：`Csharp456_dry.wav`（48 kHz、双声道、384,000 帧、8.0 s），
`--ratio 1.038 --pitch 1 --output-format flac`，调用公共 CLI `--backend-v1`；每档预热 1 次，
随后 5 次“新 Python 进程”作为热缓存组，另 3 次新进程作为冷启动记录（**OS 页缓存未清，
只是新进程，不是可控冷页缓存**）。median 为 5 次。新进程启动/导入固定成本在两端同样计入。

测前 18 次 + 测后 18 次 CLI 全部 exit 0；每档 9 次输出的 SHA256 全部相同。解码后的 PCM
与测前逐样本一致（标准档/快速档 hash 相同）：

- standard `16524098e166b940bfecb2dc9ef551b3a73fcdfd3b8cb1bfa75d6129aeb2997b`
- fast `9568c896617ef18977472bda3b7de29a106773120f81221c70b55ba4ed8ff558`

新进程（`cold_newproc`）三档中位：standard 9.732→5.869 s，fast 6.562→4.049 s。

## 2. 环境与口径

- 主机：DESKTOP-TPIC20V；Intel Core i5-12600KF（10 物理核 / 16 逻辑线程），31.83 GiB RAM，
  Windows 10 10.0.19045；Python 3.12.14（Windows venv；Windows 上 venv 的 python.exe 是
  启动器，会再起真实解释器子进程，CPU 统计包含两者）。
- 依赖：numpy 2.5.5 / scipy 1.18.1 / soundfile 0.14.0 / psutil 7.2.2。
- wall：父进程 `perf_counter` 包住整次 CLI。CPU：Win32 `GetProcessTimes` 取 launcher + 实际
  解释器的 user+system 总和。内存：每 20 ms 轮询进程树，累计 working set / private(pagefile)，
  取采样峰值的中位；20 ms 采样是下界，另给 OS 峰值计数器作参照。
- 每次运行都从全新子进程开始；清空 `V1_*`/`V20_*` 投毒环境变量后再启动。同一台机器、
  同一份输入、同一命令行，串行运行。没有用“跨次缓存输出”或降低音质换数字。
- 原始 JSON/日志/测试脚本在本次临时工作区 `_work\v1_perf_20261227\`（归档副本见交接归档）。

## 3. 做过的优化（逐项保留/回退）

V20/V21 的历史优化只当**候选库**，先确认 V1 是否真走到。审计结论：`scipy.fft`、
`next_fast_len`、抽帧+每区一次升采样、固定顺序归并、多速率表在 V1 已生效；事件小重采样
矩阵缓存对 V1 零缩放核心零命中（未接）；V21 tile spool / 跨tile stateful cleanup / 外层
低响度剪口依赖 V19 主声道+qlen 计划或会改分段时间轴，均未采用。真实的大热点是 V1 自己的
逐锚点 Python 事件规划（C#456 共 12,547,282 个锚点）和 cleanup 增益构造。

### 3.1 事件规划标量循环（算法实现层，不改规则）— `fe05774`、`ab9bbc3`、`1131861`、`b326c27`

- 原实现逐锚点从 numpy 数组取标量（`int(anchors[i])` 等），8 线程大量争 GIL；改成先转
  Python list 再循环，只保留同一套整数/浮点运算及顺序。
- 用整数恒等式 `(T−N)*a − N*delta == T*a − N*(a+delta)` 预计算误差项和 `N*c`，但不改
  半周期判据；standard 的 ±0.1 抖动、每声道种子与所有过零候选原样。
- 首版整带 `tolist()` 增加内存峰值（约 +50 MiB）；改为每 16k/4k 锚点的 chunk、处理完即
  释放循环变量/数组，只在当前 chunk 持有 Python 对象。最后提前 `del` 过零/静音旧数组。
- 实测最终规划器把总时间从 9.747 s 推到 5.883 s，内存工作集也从 502.6→356.4 MiB。
- 对拍：C#456 standard/fast 全部 174/88 带声道输出 hash 与测前一致；另用随机 50k 信号
  （m>CHUNK，insert/delete × 有无长静音 4 组）与逐锚点参考实现比 `counts/skip/gap/removed`
  全部相等（外部探针）。

### 3.2 cleanup 增益求值 — `a01706e`

- `v18._v18_cleanup_gain_cos` 保持原 SOS 系数、float64 运算与 Horner 顺序，改为按频点分块
  + 复用 `num/den/gain` 工作缓冲的 `out=` ufunc；从全长广播临时数组变为 32768 点块。
- 87/87 个真实 `(sos,nfft)` 与 180 个合成用例返回的 float32 `array_equal`/bytes 全同；
  单线程微基准约 9.1×，最大单次 tracemalloc 峰值 8.64→1.65 MB；端到端标准档 A/B 约 −5.8%。
- 没有改滤波公式、滤波长度或跨tile近似。

### 3.3 去多余整带拷贝 — `8eebd43`

- `_assemble_plan_v1` 直接按目标 T 分配，写时按 T 截断，不再 `natural_len→out[:T].copy()`
  的整带复制；静音补零/尾部 pad 仍按原语义，op 仍按完整 natural_len 校验。
- v19 worker 去掉 `yclean_all(tf,nc)` 中转，每声道 cleanup 后立即按原 gain 公式/原 += 顺序
  累加；`np.any(bands != 0.0)` 改 `np.any(bands)`。dynamic-gain 旧路径保留列视图 dot 的
  逐位行为。
- 53 个主例+107 个截断例 `array_equal`；C#456 与 `V20_CORE_DOWN=0`/shared 旧路径哈希一致。
- 干净 C4-only A/B：standard 持平（GIL/FFT 噪声内），fast 约 −3.9%；主要收益是少一整份
  `(Tds,nc)` 临时数组与少一次每带全量复制。

### 3.4 共享大区累加 — `a73387e`

- 给 `v20.stretch_signal_v20_components`/`process_wav` 加可选 `shared_zone_acc` 透传（V20
  默认 False 不变），V1 传 True：V1 workers 直接用 6 个全进程唯一大区累加数组（每区一个
  lock），不再各存 16.55 MB ×8 本地累加器。
- 代价：加法结合顺序由锁顺序决定，不再固定 worker 顺序归并。实测 C#456 的 standard/fast
  每次重复 FLAC 哈希一致、9 次全部同 hash；小规模测试也重复一致。**接受此取舍**：按
  V21 第一阶段已验证的共享累加路线，PCM24 下观察到逐样本一致；没有把它宣传为“任何调度
  次序逐位可证”。
- 若将来要求严格固定浮点顺序，应回退为每 worker 部分和+固定归并。

### 3.5 长文件流式输出 — `99d4838`

- 把 v20→v18 的 `stream_output` 透传并在 `v1.process_wav` 打开；沿用同一 45 s/2 s/2.4M
  预算/分块起点（不改边界），只把长文件的整首 float32 memmap 改为普通临时文件顺序写读，
  避免整首映射驻留（V21 第一阶段路线），输出帧数/hash 与分块参考一致（强制小块测试）。

### 3.6 未采用/回退的候选

- 把长文件输出临时文件改成渐进 FLAC PCM24：测过，无归一化可省很多磁盘，但常见
  `pre_normalize_peak>1` 的音频需要重渲染（52 s 实测 58 s→117 s，2× 退化），且这是音质/
  时长敏感路径；已整体回退 `v18.py` 实验，不进入提交。**运行时临时盘峰值未降 25%**。
- 事件小重采样矩阵缓存：V1 零缩放不调用，不接。
- V21 tile spool、跨tile stateful cleanup、V21 outer low-loudness cuts：依赖旧事件计划/
  改分段，会改变 V1 输出，未采用。
- 调低 worker 数：4/5/6/7/8 在当前 C1 后实测 wall 与内存互有噪声、无稳定收益，保留默认 8。
- 不采用：降带数、改准入、关抖动（fast 的关闭是产品定义，不是性能投机）、关 cleanup、
  改归一化、改分段边界。

### 3.7 长文件流式 spool 固定块 zstd 无损压缩（待办 #2，2026-12-27 已实现）

- 范围：`v18._process_wav_chunked_stream`（`stream_output=True`，默认 V1 走此路）的临时
  spool 从裸 float32（`.noodle_v21_stream_*.f32`）改为 `core/zstd_spool.py` 的
  `ChunkedZstdSpool`（`.noodle_v21_stream_*.zst`）。旧 memmap 路径
  `_process_wav_chunked` 未改；V1 算法、分块边界、帧数、归一化不变，仅临时字节容器变化。
- 容器：未压缩块固定 2 MiB（要求区间 1–4 MiB），每块独立 zstd 帧、2 级（要求 1–3 级）；
  内存索引记录每块记录偏移/压缩长度/raw 长度/flag。重叠区回写走「读块→解压→改→重压」；
  能复用旧记录槽（含文件尾扩展）就原位覆盖，必要时原地压实（compaction），只重压被触及
  的块；顺序峰值扫描/编码按块解压读取，不把整首放进内存。
- 失败回退：zstandard 不可用时所有块存未压缩记录；某次压缩异常时该块及之后的块按未压缩
  记录存，同一容器按 flag 区分。smoke 验证未压缩回退与 zstd 的 FLAC 输出字节一致。
- 清理：spool 在 finally 中 close + unlink（完成/异常/取消）；文件名保留
  `.noodle_v21_stream_` 前缀，UI 的 taskkill 兜底清理按前缀匹配，仍生效。
- 返回信息新增 `spool_codec`（zstd/mixed/raw）、`spool_block_bytes`、`spool_zstd_level`、
  `spool_block_count`、`spool_zstd_blocks`、`spool_raw_blocks`、`spool_uncompressed_bytes`、
  `spool_stored_bytes`、`spool_peak_disk_bytes` 等字段。
- 跑通 smoke：`tests/test_zstd_spool_smoke.py`，命令
  `$env:PYTHONPATH='src'; .venv\Scripts\python.exe -m unittest tests.test_zstd_spool_smoke -v`
  → 7 tests OK（约 1.4 s）。强制 `V18_CHUNK_SECONDS=0.25/overlap=0.05`、block=8192 B：
  0.5 s/8 kHz 双声道输入走 zstd（`v1.process_wav(profile="fast")`：`spool_codec=zstd`，
  5 块，累计 11 次 zstd 块写入，目标 4800 帧可读）；spool 峰值 35,448 B < 未压缩
  38,400 B，目录只剩 `in.wav/out.flac`。`v18.process_wav(stream_output=True)` 同阈值
  也走 zstd，与未压缩回退的 FLAC SHA256 相同；
  模拟第二次 chunk 渲染异常后无 `.noodle_v21_stream_*` 残留。
- 真实样本（可选 smoke，只跑前 12 s）：`幽蘭操 1.mp3` 前 12 s（529,200 帧/44.1 kHz/双声道），
  V1 fast、ratio=1.2、`V18_CHUNK_SECONDS=4.0/overlap=0.5`、默认 2 MiB/zstd 2：4 块，输出
  635,040 帧可读；spool 未压缩 5,080,320 B → 峰值 4,702,293 B（92.6%，降 7.4%），无残留。
  只是无损/清理/峰值抽查，不做全曲与端到端性能 benchmark；float32 PCM 压缩率有限，不承诺
  FLAC 级压缩比。UI 磁盘预估仍按 float32 上限保守估算（估多不估少，无需同步；若要让文案
  精确提及 `.zst`/压缩率，由 lead 决定是否另改 UI 文案）。

## 4. 静态磁盘与界面

- 旧 V20 试听（8 MP3+8 MP4、listening.html、旧 V20 波形图等）已归档到仓库外
  `stretch_design_notes\V0.2_旧试听与图示归档_20261227\`。为发布恢复试听：`docs/audio`
  更新为 V1 的 8 MP3+8 MP4 + README + previews.json，`docs/listening.html` 与
  `docs/images/slci_cycle_insert_delete.*` 也改为 V1；约 9.5 MiB。仓库 tracked 从
  148 files / 12,402,245 B → **154 files / 12,423,073 B（约 12.42 MB，+0.2%）**；
  此前“−80%”是试听移出期间的临时树，恢复 V1 试听后不再成立。
- 生成物：删除 `src/noodle_stretcher/gpu/_cpu_tiled_lab_traces` 的 31 个旧实验 trace
  （4,301,208 B）和各 `__pycache__`（小计 960,097 B；都是可再生、未跟踪），两类合计
  5,261,305 B。不删除 `.venv`（本机共享开发环境）。
- `.git` 历史仍保留旧大文件对象（约 14 MB），本轮不重写历史、不 force push。
- 界面删除旧 `DeviceSwitch`/GPU/旧版本分支和转码母版路径；修复任务被 taskkill /F 强杀
  后 `.noodle_v21_stream_*.f32`/`.noodle_v20_*.f32` 残留：启动前快照、只删本次新出现的，
  正常/失败/取消/无进程中断都清理；原文件保留。磁盘预估按 V1 实际 spool 保守估算。
- 界面 V1-only + 真实 QProcess 测试、命令行入口与统一分发等最终全量 **60 tests OK**。

## 5. 已知限制/待发布

- 运行时临时盘峰值 **未降 25%**：长文件仍旧是单个 float32 spool（52 s 标准档实测
  20,726,784 B；完成/取消后 0 残留，实测成功）。有效的降幅是静态仓库/交付占用；不要
  把两者混为一谈。
- 峰值提交/私有内存只降 12–13%，未达 20% 目标；工作集降 29.1%。
- 本轮 `.venv` 无 PyInstaller；复用本机仓库外工具目录的 PyInstaller 6.22.3 成功按
  `packaging/noodle_stretcher_cpu.spec` 重建单一统一 exe 到 `dist\音乐拉面师傅_CPU\`
  （329 文件、280.7 MiB；无参数=GUI，带参数=命令行）。命令行直达/`--backend-v1` 的
  standard/fast 0.5 s 样本 FLAC 与源码 API SHA256 相同；Opus/AAC 可解码为
  28,800 帧/48 kHz/双声道；`.opus` 输入可处理；旧 `--backend-v20` 返回 2。无参数模拟双击
  只出现主窗口、无可见控制台；offscreen 启动存活（随后由测试主动终止）。
- 所有性能数字仅测本机、该合成 8 s 样本；其他音频/机器需重测。长 52 s 标准档最终流式
  smoke：57.68 s、峰值工作集 1.432 GiB、峰值临时 spool 20,726,784 B、结束后无残留，
  输出 SHA256 与临时 FLAC spool 回退实验前的稳定输出相同（`60d8f482…a2743`）。它只作
  正确性/清理抽查，不与旧版作耗时对比。
