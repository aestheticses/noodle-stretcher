# Changelog

## 未发布 — 2026-12-28

### 档位改名与新增 ultrafast
- 默认质量档 `standard` 更名为 **`veryslow`**（与 x264/ffmpeg 慢档同名，质量优先、最慢；其间曾短暂试用 `meticulous`）。参数与输出不变（87 带 / 0.16 准入 / 32-tap / 16 相位 / always fade）；CLI 与 Python API 继续接受旧名 `standard` 及短暂用过的 `meticulous` 并归一为 `veryslow`；桌面界面不改（仍显示“标准 / 快速”，并传旧别名 `standard`，由 CLI 归一为 `veryslow`）。
- 新增 `--profile ultrafast`（仅 `v2frac`）：32 条活动带（U32 表）、准入 0.24、七区（新增 2/3×fs 大区）、输入解码即转 FP16 且后续音频缓冲保持 FP16；cleanup 保持 4 阶，其余继承 fast。veryslow/fast 不变。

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
