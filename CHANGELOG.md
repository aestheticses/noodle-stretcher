# Changelog

## 1.5.0 — 2027-01-01 重建发布（版本号不变）

### CPU 主路线：联动过渡带与最终多倍率后EQ
- **频带间过渡带宽度联动**：`v19._v19_transition_ratio(r)` 在 `r<=1` 保持 `0.02`；
  `r>1` 按平滑饱和曲线加宽，标定点为 1.25× `0.03`、2× `0.08`（2× 后继续趋近约
  `0.0843`，不截平），宽度仍取 `max(4df, factor×相邻较窄带宽)`。V19 顺序/并行入口与
  V21 tiled 均传入本次实际核心倍率 `T/N`（核心目标帧数/输入帧数），不是最终时长比。
- **最终多倍率后EQ**：新增资源 `src/noodle_stretcher/core/posteq5_tables_final.npz`
  （SHA-256 `3cb3ea29bb22db24857c577ce9f4de000822fb2d2baa53b324cc56e81da92117`），
  频率轴 0–22050 Hz，倍率轴 0.5/0.8/1.0/1.038/1.1/1.25/2.0；1.0 行为精确零表，
  1.25 行已按用户决定 dB 增益减半（其余行不变，审计信息在表内 `notes`）。
  `v20.v20_posteq_table_for_ratio(core_ratio)` 按实际核心倍率选行/插值：`r<=1` 在
  0.5/0.8/1.0 间按 `log2(r)` 插值；`1<r<=1.038` 直接用 1.038 行以跨过 1× 旁路不连续；
  `1.038<r<2` 在 1.038/1.1/1.25/2.0 间插值；范围外夹取端点表。
- **生效范围**：默认 `veryslow` 的 V20/V2-frac/V21/V21-tiled 路径均使用最终表；
  `fast` 与 `ultrafast` 保留原有单倍率校准表。最终表由 44.1 kHz、veryslow 默认核心的
  多倍率白噪声标定，其它采样率高于 22050 Hz 的频段不在标定范围内。
- **元数据**：`v20.process_wav()` 返回的 `posteq_table` / `posteq_table_sha256` /
  `posteq_selection` 记录所用后EQ资源与规则；V2-frac 的输出元信息继承这些字段。
- **测试**：新增 `tests/test_v19_transition_ratio.py`（5 项）与
  `tests/test_posteq_final.py`（7 项），覆盖曲线标定点/单调性、顺序与并行核心实际倍率传递、
  表哈希与减半行、选表/插值/旁路边界、默认 V2-frac 实际调用及 V21/tiled 分派。

### 打包与发布（2027-01-01 重建）
- **PyInstaller 资源**：`packaging/noodle_stretcher_cpu.spec` 的显式 `datas` 加入
  `core/posteq5_tables_final.npz`；PyInstaller 6.22.3（Python 3.12.14）重建到
  `_work\cpu_v150_release_20270101\dist\音乐拉面师傅_CPU\`，onedir **332 个文件 /
  297,369,112 B（283.6 MiB）**。版本号保持 **1.5.0**，不新建 tag 或版本。
- **重签**：重建后重新应用 `CN=赵水六` 自签 Authenticode（SHA-256，指纹
  `859E6E00156882E3471BF36B6D2B94190B80148E`，`Status=UnknownError` 为未受信任自签的
  预期结果）。未签 exe **11,062,588 B**，SHA256
  `174d4c232143983a1c40b53aaf49a78f75b351da7787a72c21456b3976a78570`；
  签名后 exe **11,064,368 B**，SHA256
  `0eaecc32ce16120f0cad34deb8ff3d3b84877e9cf3b3fce16d90c711f85fdd78`。
- **冻结验证**：`--version` 输出 `NOODLE STRETCHER CLI 1.5.0`；`--help` exit 0 并列出
  三档与 `--stereo-mode`；1.0 s / 48 kHz / 双声道输入以 ratio 1.25、pitch 0、`veryslow`
  转 FLAC，exit 0，输出 60,000 帧 / 48 kHz / 双声道 PCM24、有限值，且无缺表错误。
  `_internal/noodle_stretcher/core/posteq5_tables_final.npz` 大小 1,608,659 B、SHA256
  `3cb3ea29bb22db24857c577ce9f4de000822fb2d2baa53b324cc56e81da92117`，与源码一致。
  冻结输出与源码同参数输出的 PCM 最大绝对差为 `2.38e-7`；同构建重复运行也有同量级差异
  （并行浮点累加顺序），不是逐位一致的数值路径。
- **发布包**：zip 解压后 **480 个文件**，内层 `SHA256SUMS.txt` 覆盖除自身外的
  **479 个文件**（479/479 通过）。在旧包基础上新增 `README_en.md`、`PSEUDOCODE.md`、
  最终多倍率后EQ表、双语试听页与 `docs/audio/<四首>/` 40 个约 220 kbps Opus；旧顶层
  8 个 180 kbps Opus 保留。Release 说明位于 GitHub Release 页面（不入 zip，避免 zip
  自身哈希自引用）；zip 与 9 份第三方源码归档的大小/SHA256 见 Release 附件
  `noodle-stretcher_v1.5.0_SHA256SUMS.txt`。同一 `v1.5.0` Release 的预编译 zip 与总校验
  附件原地替换。
- **源码回归（2027-01-01 实测）**：全量 **121 项：114 通过、6 项失败、1 项跳过**。
  6 项失败仍为既有问题（5 项 `test_ui_v1_integration` 逐样本严格相等、1 项
  `test_v21_tiled` 的 fast 参考比较），与新增的 12 项后EQ/过渡带测试无关。

## 1.5.0 — 2026-12-28

### 立体声相位（本次更新重点）
- **解决双声道相位漂移，声像结像准确**：默认 V2-frac 线路在每个频带先由左声道浮点过零点
  生成时间映射，**右声道共享同一份时间映射**
  （输出元数据 `stereo_mode="per_band_left_fractional_plan_shared_by_right"`）；左右声道不再
  各自选择周期而在输出中相对漂移，立体声声像定位与结像随之稳定。默认 `--stereo-mode v2frac`；
  旧 `v1` 兼容路径仍为左右独立事件，保留作对照。

### 算法线路与档位
- V2-frac 成为默认标准线路（CLI/UI 通过 `v1.main` 分派）：左声道浮点零交叉/周期
  （1/16 采样点网格），共享浮点源时间映射 + 32-tap Kaiser-windowed-sinc 分数延迟；
  T>N 插入与 T<N 删除走同一套浮点算法；默认关闭时间误差抖动。
- 默认质量档 `standard` 更名为 **`veryslow`**（质量优先、最慢；其间曾短暂试用 `meticulous`）。
  参数与输出不变（87 带 / 0.16 准入 / 1/16 样本网格 / 32-tap / 16 相位 / always fade）；CLI 与
  Python API 继续接受旧名 `standard` 及 `meticulous` 并归一为 `veryslow`。
- V2-frac `fast` 升级：44 条活动带、准入 0.20、周期 1/4 样本网格（2 位小数、4 相位）、
  q4 整数坐标（`q4>>2` / `q4&3`）、16-tap Kaiser（β=5.50）、关闭接缝 fade，insert 映射向量化；
  保留双向过零锚点与 `T<N` 浮点 delete。同机 40 s 标准测例（44.1 kHz、双声道、ratio 1.2）：
  旧 fast 31.21 s / 1.265 GB → 新 fast **13.11 s / 1.242 GB**（wall −58.0%），RMS 差 <0.00001 dB。
  旧 V1/V2/V3 的 fast 档仍是 0.16，不受此改动影响。
- 新增 `--profile ultrafast`（仅 `v2frac`）：32 条活动带（U32 表）、准入 0.24、七区（新增
  2/3×fs 大区）、输入解码即转 FP16 且后续分带/插值/cleanup/累加/后 EQ 音频缓冲保持 FP16
  （FFT 与乘加内部用 f32/complex64，结果回 f16；仅最终写文件转 f32）；cleanup 保持 4 阶，
  其余继承 fast。同机 ratio 1.2、pitch 0、FLAC PCM24 单次实测：`test.wav`（26.39 s）
  **6.63 s / 0.869 GB**（fast 9.56 s、veryslow 37.69 s）；第三民族交响乐 40 s
  **9.69 s / 1.199 GB**（fast 13.11 s、veryslow 52.98 s）；幽兰操 20–30 s 切片
  **2.20 s / 0.392 GB**（fast 3.18 s、veryslow 13.23 s）。`ultrafast` 未做主观听感验收；
  `test.wav` 上 RMS 比 fast 低约 1.13 dB（另两例 RMS 差 <0.001 dB）。
- 长文件外层分段改为标称 40 s、在 ±5 s 内按 10 ms hop 搜索 0.2 s 最低 RMS 细窗剪口、
  重叠 0.2 s；搜索仍受 `V18_CHUNK_WORK_FRAMES` 工作帧预算约束。

### 桌面界面与版本
- 双语界面简化为**单语界面**：窗口右下角新增两个小方块 **“□ 中文　□ ENGLISH”**，
  点击即时切换全部界面文本（标题、标签、按钮、下拉、占位与提示、状态栏、队列计数与
  文件元信息、文件对话框）；默认中文，`NOODLE_STRETCHER_LANG=en` 可指定启动语言。
  质量下拉仍为“标准 / 快速”（英文为“Standard / Fast”），不新增 ultrafast 选项；
  既有布局、果冻动效与默认输出行为不变。界面“标准”底层仍传 `standard`，由 CLI 归一为 `veryslow`。
- 版本号统一 **1.5.0**：`noodle_stretcher.__version__`、`pyproject.toml`、GUI 标题
  （`v1.5.0`）与 CLI `--version`（`NOODLE STRETCHER CLI 1.5.0`）。
- 新增 `tests/test_ui_i18n.py`（3 项）：单语切换与英文界面中文残留扫描、英文初始构建与
  状态、状态双语对随语言重渲染。README、`docs/CLI.md` 与
  `RELEASE_NOTES_v1.5.0.md` 更新为 V1.5.0。
- 试听对照（2026-12-28 更新）：`docs/audio` 全部换为 **Opus 180kbps VBR**（libopus
  complexity 9，输出 48 kHz）；本项目一路由 V1 standard 换为 **V1.5.0 fast**（V2-frac，
  共享立体声时间映射），原声 / Rubber Band R3 / FFmpeg atempo 三路保留；四版共同 RMS
  不变（Pop 0.150501、氛围人声 0.164888）。试听页同步改用 `.opus`，不再包含旧 MP3/MP4。
- v1.5.0 Windows x64 CPU-only 预编译包（`noodle-stretcher_v1.5.0_CPU_win-x64.zip`）已发布：
  单一 exe（GUI+CLI）、自签 Authenticode，含文档/许可/内层逐文件 SHA256SUMS。冻结版
  `--version`、三档 FLAC、Opus/AAC 直出、Opus 输入与中英文 GUI 启动冒烟通过；9 份第三方
  对应源码归档（哈希与 v1.0.0 相同）随 Release 附件发布。

## 1.0.0 — 2026-12-27

### V1 成为唯一公开算法
- 原 V21-free 事件核心正式晋升为 V1：公开模块 `noodle_stretcher.core.v1`、CLI
  `--backend-v1`、`run_backend.bat`；旧 V1–V16 原型源码已从备份清理，v17–v20 仅保留为
  V1 内部频带/渲染数学库。
- V1 事件规则：左右声道完全独立；全部上升/下降过零点为候选，正向/反向自然周期均可；
  整自然周期原地复制/删除零缩放；半周期时间误差触发；长静音平台兜底。

### 档位定义
- **standard（默认）**：87 活动带，六区核心准入 `0.11`，时间误差抖动
  `Uniform(−0.1,+0.1)` 帧（种子 20261227，每声道独立流），全部过零候选。
- **fast**：44 活动带，准入 `0.16`，**关闭时间误差抖动**；其余事件规则与 standard 相同。

### 性能（同机 C#456 8 s 实测，5 次新进程热缓存中位）
- standard：端到端 9.747→5.883 s（−39.6%），CPU 15.344→11.078 s（−27.8%），
  峰值工作集 502.6→356.4 MiB（−29.1%），峰值提交 1498.6→1300.9 MiB（−13.2%）。
- fast：端到端 6.457→3.992 s（−38.2%），CPU 9.266→6.438 s（−30.5%），
  峰值工作集 449.6→318.7 MiB（−29.1%），峰值提交 1446.4→1270.2 MiB（−12.2%）。
- 方法与原始证据见 [docs/PERFORMANCE.md](docs/PERFORMANCE.md)。本轮优化包含 V1 事件规划
  标量循环/分块内存、cleanup 增益分块就地 Horner、去掉整带复制、共享大区累加、长文件
  流式输出；未改 standard 锁定参数，standard/fast 输出 PCM 与测前逐样本相同。

### 界面与公开入口
- 桌面界面是 V1 唯一入口：删除 CPU/GPU 切换、旧 V17/V20/V21 标签与旧后端路径；始终调用
  V1，直接输出 FLAC PCM24 / Opus / AAC（无 UI FLAC 母版转码）；输出名 `V1`/`V1fast`。
- CLI 移除 `--backend`、`--backend-v20`、`--backend-lab`、`--export-audio`；未知 `--…` 返回 2。
- 修复强制取消时 `.noodle_v21_stream_*.f32` / `.noodle_v20_*.f32` 临时 spool 残留：
  按运行前快照只删本次新增文件，正常/失败/取消都清理；预置旧文件保留。
- 修复点击开始“未响应”：默认输出改为源文件旁边；源目录不可写时自动回退到
  `F:\DSH\default-workspace\output` 并显示提示。启动前增加真实可写探针，不可写目录明确
  报错，不再进入 `tempfile` 的 PermissionError 10000 次重试空转。长文件状态栏显示
  “第 i/n 块处理中”（25:40 的 MP3 为36块，首块约38秒）。新增 3 项针对性界面测试。
- 新增命令行模式并合并打包为**单一 exe**：无参数/双击=桌面界面，带参数=命令行
  （`--help`/`--version`/`--ratio`/`--pitch`/`--profile`/`--output-format`）。
  入口为 `noodle_stretcher.cli`，见 `docs/CLI.md`；console 子系统 exe 在双击时会隐藏自
  己独占的控制台，GUI 启动的后端子进程不会出现新的可见控制台。
- 界面文案精简：移除“准入/活动带/±0.1帧/抖动”等内部参数、页面底部重复说明和冗长
  tooltip；质量下拉改“标准 / 快速”，只保留必要操作提示。
- 新增 Opus 输入：桌面版队列/拖放/文件对话框支持 `.opus`（Ogg Opus，libsndfile 直接解码）
  与新增端到端测试；命令行版同样接受 `.opus` 输入。
- 输出目录默认占位改为“（默认）原始文件夹”。

### 仓库与文档
- 恢复 README 为 GitHub main 的长文结构（算法/操作/限制章节顺序保留），文首加入简洁的
  “2026-12-27 更新说明”；更新算法、V1 统一入口、限制等实际变化。
- 试听更新为 V1：`docs/audio` 只替换本项目一路（V1 standard CPU，87活动带），其余
  原声/Rubber Band/FFmpeg 不变；`docs/listening.html` 标签、封面与
  `docs/images/slci_cycle_insert_delete.*` 示意图同步改到 V1（并补上“原始音频 → FFT 分频 →
  选中频带接入下方正弦波”的上游示意），修正 Pop 原声元数据帧数。
- 删除旧 GPU 打包模板与无用 runtime hook；补齐 `docs/PERFORMANCE.md`、本 changelog、
  `RELEASE_NOTES_v1.0.0.md`；README/packaging 说明改为 V1-only 真实入口。
- 60 项测试通过（含真实 offscreen QProcess 界面测试与统一入口/命令行测试）。
- 用本地 PyInstaller 6.22.3 重建单一统一 exe（329 文件 / 280.7 MiB；主 exe 10,906,150 B，
  重建后 SHA256 `278e9f5d58464436e30180099b16228a7e1b3422c1a6e90b06d8e344a9690ee0`）。
  命令行 `--help`/`--version`/直达参数以及 `--backend-v1` 的 standard/fast FLAC 与源码
  参考逐字节相同；Opus 输入、Opus/AAC 输出可解码；无参数双击模拟仅出现主窗口、无可见
  控制台窗口；旧标志返回 2。
- 主 exe 追加**自签开发者 Authenticode 签名**（Subject `CN=赵水六`，SHA-256，
  无时间戳；签名后 10,907,928 B，SHA256
  `74570613c911e987f819a4d9b961a7e837d2f3a7da59cd294b8dd7ef4603b9eb`）。该证书不受公共
  CA 信任，已明确标注**不会消除 SmartScreen**；私钥不进仓库，见 `packaging/SIGNING.md`。

### 已知限制
- 运行时临时盘峰值未降 25%（长文件仍为单个 float32 spool；52 s 标准档实测 20,726,784 B）。
  峰值提交内存只降 12–13%，未到 20% 目标；工作集降 29.1%。
- 已于 2026-12-27 发布：tag `v1.0.0`，GitHub Release
  <https://github.com/aestheticses/noodle-stretcher/releases/tag/v1.0.0>。

## 0.1.0 — 2026-12-25

初始公开版本（历史上游记录见仓库 git 标签/Release）。其 V20 试听已归档，当前树为 V1 试听。
