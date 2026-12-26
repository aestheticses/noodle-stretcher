# 音乐拉面师傅 · NOODLE STRETCHER — V1

V1是当前项目唯一对外算法版本（由原 V21-free 事件算法晋升，重新编号为 V1）。旧 V1–V16 原型已按要求清理，不再保留源码；v17–v20 仅作为 **内部频带/渲染数学库**被 V1 调用，不再作为可选版本对外列出。

> **界面状态**：按用户 2026-12-27 指示“先不用改界面，性能还没优化”，现有桌面界面暂保留旧后端与旧标签，尚未切到 V1。V1 当前通过 CLI / `--backend-v1` / 核心模块对外；界面切换留待性能优化完成后单独进行。旧 `--backend`、`--backend-v20`、`--backend-lab` 暂时保留只是为了让未修改的现有界面继续可用，不属于 V1 的公开用法。源码见 [src/noodle_stretcher/core/v1.py](src/noodle_stretcher/core/v1.py)。

## V1 算法要点

- **左右声道独立**：每条频带、每个声道用自己的过零点、自然周期、插入/删除事件，不共享锚点、不平均周期、不共享时间映射。
- **上升、下降过零点全部是候选锚点**：每个过零点 `cz[i]` 的候选周期是到下一个同方向过零点的完整自然周期 `cz[i+2]-cz[i]`。上升起点是正向周期，下降起点是反向周期；上一个事件可插正向，下一个可插反向，不固定奇偶。
- **整自然周期零缩放**：插入直接原样复制 `x[a:a+period]`，删除直接跳过完整周期；不重采样副本/相邻周期/整带。只在最末端裁切或补零到目标帧数。
- **半周期时间误差触发**：`err_num = T*a − N*(a+delta)`。默认 `R>1` 当 `2·err_num > N·period` 插入；`R<1` 当 `2·err_num < −N·period` 删除。`V1_TRIGGER_RULE=zero_sign` 可切回旧零阈值。
- **确定性抖动**：默认在归一化帧误差上加 `Uniform(−0.1,+0.1)` 帧、固定种子 `20261227`，每声道独立流（ch0=base、ch1=base+1）。比较用 `err_num + N*d`；`V1_DITHER_MODE=off` 可关闭，`V1_DITHER_AMPLITUDE`/`V1_DITHER_SEED` 可调。
- **六区核心准入降低到0.11**：原V20为0.22，现 `带的上界 ≤ 0.11×目标核心采样率` 才准入低rate档；standard 31条带、fast 13条带升到更高核心采样率（standard第55带3.42–3.62kHz由24k升到44.1k原生）。仅V1运行期间覆盖目标表，退出恢复，V20默认未改。
- **长静音平台兜底**：带内相对峰值低于 −160 dB、连续≥一个典型自然周期的平台不进入自然周期事件；R>1只在平台起点补零，R<1只删平台末尾静音样本，不复制跨静音假周期。
- **质量档**：standard=87活动带；fast=44活动带H46。两档仍用V20的内部频带表、校准增益/后EQ、cleanup、低频互补支路与输出封装流程。V1为CPU后端（NumPy/SciPy多进程）。

## 公开入口

### 命令行后端（V1）

```powershell
# 在仓库根目录，使用仓库 .venv
$env:PYTHONPATH = "$PWD\src"
.\.venv\Scripts\python.exe -m noodle_stretcher --backend-v1 input.wav output.flac --ratio 1.2 --pitch 0 --profile standard
```

也可直接调用核心：

```powershell
.\.venv\Scripts\python.exe -m noodle_stretcher.core.v1 input.wav output.flac --ratio 1.2 --pitch 0 --output-format flac --profile standard
```

`run_backend.bat <输入> <输出> [--ratio ... --pitch ... --profile ...]` 现在转到 V1。输出格式支持 `flac`（默认PCM24无损）、`opus`、`aac`。Python API：

```python
from noodle_stretcher.core import v1
info = v1.process_wav("input.wav", "output.flac", ratio=1.2, pitch_semitones=0.0,
                      output_format="flac", profile="standard")
```

返回 `info` 关键字段：`version="V1"`、`algorithm_label="V1"`、`device="cpu_v1"`、`event_core="v1"`、`trigger_rule="half_period"`、`core_admission_ratio=0.11`、`anchor_mode="all_rising_and_falling_zero_crossings"`、`dither_mode="uniform"`、`dither_seed=20261227`、`dither_amplitude_frames=0.1`。

### 环境变量（V1专用）

| 变量 | 默认 | 作用 |
|---|---|---|
| `V1_WORKERS` | `8` | 核心并行worker数（质量档用CLI `--profile standard|fast`，默认standard） |
| `V1_TRIGGER_RULE` | `half_period` | 可设 `zero_sign` 用旧零阈值规则 |
| `V1_CORE_ADMISSION_RATIO` | `0.11` | 六区核心采样率准入系数 |
| `V1_DITHER_MODE` | `uniform` | `off`关闭抖动 |
| `V1_DITHER_AMPLITUDE` | `0.1` | 帧误差抖动幅度（±帧） |
| `V1_DITHER_SEED` | `20261227` | 基准随机种子（每声道=base+ch） |

旧 V21-free 的 `V21_FREE_*` 环境变量在当前 V1 中不再使用。旧版本数值/报告仍在 `stretch_design_notes` 归档，可按 git 历史重现。

### 桌面界面

现有界面代码/标签尚未按 V1 改造（用户明确先缓）；它目前仍通过旧后端运行，不代表 V1 的性能或默认。V1接入默认UI/CLI中的“UI”部分留待后续性能优化后实施；CLI与核心已切到V1。

## 验证

- 单测：`python -X utf8 -m unittest discover -s tests -v` → **39 tests OK**（2026-12-27 V1重命名后）。
- 默认配置 C#456 实跑（ratio1.038、pitch+1半音、standard）：398,592帧、8.304s、48kHz双声道FLAC PCM24、RMS0.2439899434、Peak0.61201108；与重命名前±0.1帧输出 **PCM逐样本完全一致、SHA256相同**。
- 关键测试：左右独立；所有过零点候选/正反周期均可且实际混用；插入副本与源周期逐样本相同且禁用重采样后仍通；删除区间不重叠且手写期望相等；静音兜底；确定性抖动可复现/可关闭；调度与元数据；CLI `--backend-v1` 分发；旧界面后端兼容暂保留。

## 目录

```
src/noodle_stretcher/core/v1.py        V1唯一对外算法（当前默认抖动±0.1帧）
src/noodle_stretcher/core/v17.py       内部数学库：带表、FFT掩膜、基础帧计划
src/noodle_stretcher/core/v18.py       内部数学库：过零点、频带核心帧计划基础
src/noodle_stretcher/core/v19.py       内部数学库：多worker带/区调度
src/noodle_stretcher/core/v20.py       内部数学库：V20表、校准、六区资源
src/noodle_stretcher/core/v21.py       V21阶段内部实验，V1默认不调用
src/noodle_stretcher/core/v21_tiled.py  V21阶段tile实验，V1默认不调用
src/noodle_stretcher/cli.py            --backend-v1入口（旧UI旧参数暂兼容）
src/noodle_stretcher/ui/studio.py      当前旧界面（暂未切V1）
run_backend.bat                        V1命令行入口
```

## 版本清理

按用户确认，已将备份中的V8–V16旧原型源码及对应v6通用原型快照/缓存删除，共24个文件（`.py`/`.pyc`）；删除前 SHA256/大小/路径清单：`../stretch_design_notes/V1旧原型删除清单_20261227.txt`。备份中未发现单独命名的V1–V4源码；V17原型与V1当前源码、内部数学库未删。旧设计报告仍保留为历史证据，不影响V1对外入口。

## 许可

原创源码采用 MPL-2.0；第三方库/编码器组件保留各自许可证，详见 `LICENSE`、`THIRD_PARTY_NOTICES.md`、`THIRD_PARTY_SOURCES.md` 与 `licenses/third_party/`。
