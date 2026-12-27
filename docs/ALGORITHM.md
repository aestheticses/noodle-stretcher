# V1 算法与 Python API

V1 是项目当前唯一对外算法，CPU 后端。桌面界面与命令行都调用同一个
`noodle_stretcher.core.v1`。v17–v20 只作为内部频带/渲染数学库，不再作为可选版本或公开
入口。

## 质量档

| profile | 界面名称 | 活动带 | 六区核心准入 | 时间误差抖动 | 说明 |
|---|---|---:|---:|---|---|
| `standard` | 标准 | 87 | `0.11` | `Uniform(−0.1,+0.1)` 帧，固定种子 20261227，每声道独立流 | 默认，质量优先 |
| `fast` | 快速 | 44 | `0.16` | **关闭**（`off`，幅度 0.0） | 速度优先，音质稍低 |

两档都保留全部上升/下降过零候选、正反自然周期、半周期时间误差触发、整自然周期零缩放。

## 算法要点

- **左右声道独立**：每条频带、每个声道用自己的过零点、自然周期、插入/删除事件，不共享
  锚点、不平均周期、不共享时间映射。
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
- **长文件**：按 45 s / 2 s / 2.4M 工作帧预算分块，V1 使用流式临时 spool 并清理。

## Python API

```python
from noodle_stretcher.core import v1
info = v1.process_wav("input.wav", "output.flac", ratio=1.2, pitch_semitones=0.0,
                      output_format="flac", profile="standard")
```

`info` 包含 `version="V1"`、`algorithm_label="V1"`、`device="cpu_v1"`、`event_core="v1"`、
`profile`、`trigger_rule="half_period"`、`core_admission_ratio`、`anchor_mode`、
`dither_mode`、`dither_seed`、`dither_amplitude_frames` 等字段。

## 环境变量

| 变量 | 默认 | 作用 |
|---|---|---|
| `V1_WORKERS` | `8` | 并行 worker 数（两档共用） |
| `V1_TRIGGER_RULE` | `half_period` | 可设 `zero_sign` 用旧零阈值研究规则（两档共用） |
| `V1_CORE_ADMISSION_RATIO` | `0.11` | **standard** 的六区核心准入系数 |
| `V1_DITHER_MODE` | `uniform` | **standard**：`off` 关闭抖动 |
| `V1_DITHER_AMPLITUDE` | `0.1` | **standard** 的帧误差抖动幅度（±帧） |
| `V1_DITHER_SEED` | `20261227` | **standard** 基准随机种子（每声道=base+ch） |

fast 的 `0.16 / off / 0.0` 是档位定义，不受后四个环境变量改写。旧 V21-free 的 `V21_FREE_*`
在当前 V1 中不再使用。
