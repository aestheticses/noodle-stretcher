# 音乐拉面师傅 · NOODLE STRETCHER — V1

**V1 是本项目唯一对外算法版本，也是当前桌面界面与命令行唯一入口。** V1 为 CPU 后端：
左右声道独立、按全部过零点自然周期原样插入/删除，不做周期重采样。旧 V1–V16 原型源码已清理；
v17–v20 仅作为 V1 的内部频带/渲染数学库保留，不再作为可选版本或公开入口列出。V1 不是旧
V20/V21 的改名回归：事件核心、时间映射与频带准入均已按 V1 规则重构。

## 快速开始

测试环境：Windows 10 x64、Python 3.12.14、16 逻辑核 CPU。其他系统/版本未在本轮实测。

```powershell
cd <仓库根>
$env:PYTHONPATH = "$PWD\src"

# 桌面界面（源码，无参数；只走 V1）
.\.venv\Scripts\python.exe -m noodle_stretcher
# 或 run_stretch_studio.bat

# 命令行（源码，带参数）
.\.venv\Scripts\python.exe -m noodle_stretcher --help
.\.venv\Scripts\python.exe -m noodle_stretcher input.wav output.flac `
  --ratio 1.2 --pitch 0 --profile standard --output-format flac

# 打包版：只有一个 exe，双击（无参数）= 桌面界面，带参数 = 命令行
.\dist\音乐拉面师傅_CPU\音乐拉面师傅_CPU.exe
.\dist\音乐拉面师傅_CPU\音乐拉面师傅_CPU.exe --help
```

完整命令行用法见 [docs/CLI.md](docs/CLI.md)。`run_backend.bat` 也进入同一个 V1 核心。
支持输出 `flac`（默认 PCM24 无损）、`opus`、`aac`。旧 `--backend`、`--backend-v20`、
`--backend-lab`、`--export-audio` 已移除并返回 2；`--backend-v1` 兼容入口保留。
输入格式：桌面版 WAV / MP3 / OGG / OPUS / FLAC / M4A；命令行版 WAV / MP3 / OGG / OPUS /
FLAC（libsndfile 可直接读取）。

Python API：

```python
from noodle_stretcher.core import v1
info = v1.process_wav("input.wav", "output.flac", ratio=1.2, pitch_semitones=0.0,
                      output_format="flac", profile="standard")
```

`info` 关键字段：`version="V1"`、`algorithm_label="V1"`、`device="cpu_v1"`、
`event_core="v1"`、`profile`、`trigger_rule="half_period"`、`core_admission_ratio`、
`anchor_mode="all_rising_and_falling_zero_crossings"`、`dither_mode`、`dither_seed`、
`dither_amplitude_frames`。两档分别为：

| profile | 活动带 | 六区核心准入 | 时间误差抖动 | 其他 |
|---|---:|---:|---|---|
| `standard`（默认） | 87 | `0.11` | Uniform(−0.1,+0.1) 帧，固定种子 20261227，每声道独立流 | 当前默认/最高质量 |
| `fast` | 44 | `0.16` | **关闭**（`off`，幅度 0.0） | 更快、质量稍低 |

## V1 算法要点

- **左右声道独立**：每条频带、每个声道用自己的过零点、自然周期、插入/删除事件，不共享锚点、
  不平均周期、不共享时间映射。
- **全部上升/下降过零点都是候选锚点**：每个过零点 `cz[i]` 的候选周期是到下一个同方向
  过零点的完整自然周期 `cz[i+2]-cz[i]`；上升起点是正向周期，下降起点是反向周期；事件可
  在正反方向之间切换，不固定奇偶。
- **整自然周期零缩放**：插入直接原样复制 `x[a:a+period]`，删除直接跳过完整周期；不重采样
  副本/相邻周期/整带，只在最末端裁切或补零到目标帧数。
- **半周期时间误差触发**：`err_num = T*a − N*(a+delta)`。默认 `R>1` 当
  `2·err_num > N·period` 插入；`R<1` 当 `2·err_num < −N·period` 删除。
- **确定性抖动（仅 standard）**：在归一化帧误差上加 `Uniform(−0.1,+0.1)` 帧，固定种子
  `20261227`，每声道独立流（ch0=base、ch1=base+1）。fast 固定关闭时间误差抖动。
- **六区核心准入**：带的上界 `≤ 准入系数×目标核心采样率` 才进低采样率区，否则升到更高
  rate；standard `0.11`（V20 旧默认 0.22），fast `0.16`。核心由 V1 事件算法处理，cleanup/
  RMS/后 EQ 复用内部数学库，退出后恢复旧库默认表。
- **长静音平台兜底**：相对带峰值低于 −160 dB、连续 ≥ 一个典型自然周期的平台不进入自然
  周期事件；R>1 只在平台起点补零，R<1 只删平台末尾静音样本。
- **长文件**：完全沿用原 45 s/2 s/2.4M 工作帧分块公式；V1 使用流式临时 spool 并清理。

## 环境变量

| 变量 | 默认 | 作用 |
|---|---|---|
| `V1_WORKERS` | `8` | 并行 worker 数（两档共用） |
| `V1_TRIGGER_RULE` | `half_period` | 可设 `zero_sign` 用零阈值研究规则（两档共用）；`half_period` 为当前默认 |
| `V1_CORE_ADMISSION_RATIO` | `0.11` | **standard** 的六区核心准入系数 |
| `V1_DITHER_MODE` | `uniform` | **standard**：`off` 关闭抖动 |
| `V1_DITHER_AMPLITUDE` | `0.1` | **standard** 的帧误差抖动幅度（±帧） |
| `V1_DITHER_SEED` | `20261227` | **standard** 基准随机种子（每声道=base+ch） |

fast 的 `0.16 / off / 0.0` 是档位定义，不受后四个环境变量改写。旧 V21-free 的 `V21_FREE_*`
在当前 V1 中不再使用。

## 桌面界面

桌面界面已切为 V1 唯一入口：无 CPU/GPU 或旧版本选择，无旧后端标签；始终调用
`noodle_stretcher.core.v1`，直接传 `--profile`/`--output-format` 并写最终文件。质量下拉只
显示“标准 / 快速”（分别对应 `standard` / `fast`）；界面不显示活动带、准入、抖动等内部参数。
取消/失败/正常完成都会清理本次新产生的 `.noodle_v20_*` / `.noodle_v21_stream_*` 临时文件，
保留运行前已有文件。界面保留原暖棕灰外观、队列、倍率/音高联动、磁盘预检和本地进度。

**输出目录**默认取第一个源文件所在目录；若该目录不可写（本机受控环境会拒绝 Python/重建
exe 写 Music 等用户目录），自动回退到可写的工作区 `F:\DSH\default-workspace\output` 并在
状态栏显示；仍可用“浏览…”手动修改。点击开始前会用真实创建/删除探针验证输出目录可写，
不可写只报明确中文错误，不再进入 `tempfile` 的 10000 次重试空转导致“未响应”。长文件状态
栏会显示“第 i/n 块处理中”，比如 25分40秒的 MP3 在 standard、1.2× 下分为36块，首块约
38秒更新一次进度（整首约22分钟，并非秒开）。

## 性能（2026-12-27 本机实测）

同一台 i5-12600KF（10 物理/16 逻辑核）、32 GiB、Windows 10、Python 3.12.14；C#456 8 秒
48 kHz 双声道输入，`--ratio 1.038 --pitch 1 --output-format flac`，每档预热 1 次后取 5 次
“新 Python 进程”的中位数（全进程树采样）。完整方法/原始数据见
[docs/PERFORMANCE.md](docs/PERFORMANCE.md)。

| profile | 版本 | 端到端实际耗时 | 进程树累计 CPU | 峰值工作集 | 峰值提交 |
|---|---:|---:|---:|---:|---:|
| standard | 测前基线 | 9.747 s | 15.344 s | 502.6 MiB | 1498.6 MiB |
| standard | V1 优化后 | **5.883 s（−39.6%）** | **11.078 s（−27.8%）** | **356.4 MiB（−29.1%）** | 1300.9 MiB（−13.2%） |
| fast | 测前基线 | 6.457 s | 9.266 s | 449.6 MiB | 1446.4 MiB |
| fast | V1 优化后 | **3.992 s（−38.2%）** | **6.438 s（−30.5%）** | **318.7 MiB（−29.1%）** | 1270.2 MiB（−12.2%） |

测前/测后共 36 次 CLI 均 exit 0；每档 9 个输出 SHA256 全部一致，与测前逐样本 PCM 相同：
standard `16524098e166b940bfecb2dc9ef551b3a73fcdfd3b8cb1bfa75d6129aeb2997b`，
fast `9568c896617ef18977472bda3b7de29a106773120f81221c70b55ba4ed8ff558`。
固定 87/44 带、准入、抖动与全部过零候选规则未变。峰值提交（`private/commit`）未达 20%
降幅目标（−12~−13%），据此如实记录。小体积静态残留清理与旧 V20 试听页面移除另见性能文档。

## 验证

- 全量单测（含真实 offscreen QProcess 界面测试）：`python -X utf8 -m unittest discover -s tests -v`
  → **60 tests OK**（2026-12-27，最终 UI/CLI/V1 工作树；含界面端到端与统一入口/命令行测试）。
- 覆盖：左右独立；全过零候选/正反周期；整周期零缩放；删除不重叠；静音兜底；standard/fast
  默认值与 fast 防环境投毒；共享累加确定性；长文件流式输出；CLI 旧标志拒绝；界面无旧控件；
  offscreen 端到端 standard/fast FLAC PCM 与直接 V1 相同；Opus/AAC 直出；长输入取消清理；
  3 声道失败和坏 WAV 预检。
- 全量 `git diff --check` 通过；源码/测试/文档不含生成物；v1 默认参数锁测试覆盖 `0.11`、
  `±0.1帧`、全部上升/下降过零点及 fast `0.16`/关闭抖动。
- 已用本机 PyInstaller 6.22.3 按 `packaging/noodle_stretcher_cpu.spec` 重建为**单一统一 exe**
  `dist\音乐拉面师傅_CPU\音乐拉面师傅_CPU.exe`（329 文件、280.7 MiB；SHA256
  `887f0196b997c5832550a5e39b6d7fe59c219a225710fc62b6cf86e22598e7b3`）。
  无参数（双击模拟）打开 GUI 且不留下可见控制台；带参数 `--help`/`--version` 与直达
  standard/fast FLAC 均通过（与源码参考 SHA256 相同）；Opus 输入、Opus/AAC 输出可解码；
  旧标志返回 2。详见 [docs/CLI.md](docs/CLI.md) 与 `RELEASE_NOTES_v1.0.0.md`。
- 已附加**自签名开发者 Authenticode 签名**（Subject `CN=NOODLE STRETCHER Developer`，
  SHA-256，无时间戳；证书不受公共 CA 信任，因此**不消除 SmartScreen**）。证书、备份与
  重签步骤见 [packaging/SIGNING.md](packaging/SIGNING.md)。

## 目录

```
src/noodle_stretcher/core/v1.py         V1 唯一对外算法与公开 CLI 核心
src/noodle_stretcher/core/v17.py       内部数学库：带表、FFT 掩膜、基础帧计划
src/noodle_stretcher/core/v18.py       内部数学库：过零、cleanup、长文件分块/输出
src/noodle_stretcher/core/v19.py       内部数学库：多 worker 带/区调度
src/noodle_stretcher/core/v20.py       内部数学库：V20 表、校准、六区资源
src/noodle_stretcher/core/v21*.py      V21 历史实验，不对外、不被 V1 默认调用
src/noodle_stretcher/cli.py            统一入口（无参数界面 / 带参数命令行）
src/noodle_stretcher/cli_v1.py        命令行参数入口（统一 exe 与源码共用）
src/noodle_stretcher/ui/studio.py       V1-only 桌面界面
tests/                                 含 test_ui_v1_integration.py 真实 QProcess 测试
packaging/                             单一统一 exe 的 PyInstaller 模板与说明
packaging/SIGNING.md                   自签开发者 Authenticode 签名的证书/重签步骤
docs/PERFORMANCE.md                    性能方法、前后数据、失败尝试与已知限制
docs/CLI.md                            命令行版参数与用法
```

## 许可

原创源码采用 MPL-2.0；第三方库/编码器组件保留各自许可证，详见 `LICENSE`、
`THIRD_PARTY_NOTICES.md`、`THIRD_PARTY_SOURCES.md` 与 `licenses/third_party/`。
