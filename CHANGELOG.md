# Changelog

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
- 新增独立命令行版：`noodle_stretcher.cli_v1`、`noodle-stretcher-cli.exe`（console
  PyInstaller 模板 `packaging/noodle_stretcher_cli.spec`）与 `docs/CLI.md`；同一 V1 核心，
  支持 `--help`/`--version`/`--ratio`/`--pitch`/`--profile`/`--output-format`。
- 界面文案精简：移除“准入/活动带/±0.1帧/抖动”等内部参数、页面底部重复说明和冗长
  tooltip；质量下拉改“标准 / 快速”，只保留必要操作提示。

### 仓库与文档
- 旧 V20 试听 demo 的 `docs/audio`、`docs/listening.html`、`docs/images`（21 个 git 文件，
  ~9.6 MiB）移出当前树并归档到仓库外历史目录，释放工作树占用。
- 删除旧 GPU 打包模板与无用 runtime hook；补齐 `docs/PERFORMANCE.md`、本 changelog、
  `RELEASE_NOTES_v1.0.0.md`；README/packaging 说明改为 V1-only 真实入口。
- 56 项测试通过（含真实 offscreen QProcess 界面测试 10 项、命令行入口测试 3 项）。
- 用本地 PyInstaller 6.22.3 重建桌面版（329 文件 / 280.7 MiB；exe SHA256
  `2a34ed8def27ab0bd9f7b0ffa093f00dfb1ae341d4215d9681921a5608d01290`）和命令行版
  （189 文件 / 205.7 MiB；exe SHA256
  `82e51f457bcdb923857d5650225173e3bf083fc47587f03bad77e257e05ca07d`）。
  两版 standard/fast FLAC 与源码输出逐字节相同；GUI 的旧标志返回 2、Opus/AAC 可解码；
  命令行 `--help`/`--version` 正常。

### 已知限制
- 运行时临时盘峰值未降 25%（长文件仍为单个 float32 spool；52 s 标准档实测 20,726,784 B）。
  峰值提交内存只降 12–13%，未到 20% 目标；工作集降 29.1%。
- 发布上传、tag 与 GitHub Release 尚未创建（本轮按要求止于发布前）；发布前只需走
  `RELEASE_NOTES_v1.0.0.md` 的上传清单。

## 0.1.0 — 2026-12-25

初始公开版本（历史上游记录见仓库 git 标签/Release）。其 V20 试听材料已随 V1 发布移出当前树。
