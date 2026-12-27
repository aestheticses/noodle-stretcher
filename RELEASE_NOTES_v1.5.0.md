# 音乐拉面师傅 / NOODLE STRETCHER v1.5.0

2026-12-28 · 源码版本

## 本次更新的重点：双声道相位漂移已解决

**双声道相位漂移问题已解决，声像结像准确。**

默认 **V2-frac** 线路在每个频带先由左声道浮点过零点生成时间映射，**右声道共享同一份时间映射**
（输出元数据 `stereo_mode="per_band_left_fractional_plan_shared_by_right"`）。左右声道不再各自
选择周期而在输出中相对漂移，立体声声像定位与结像随之稳定。默认 `--stereo-mode v2frac`
（CLI 与桌面界面均走此线路）直接受益。

旧 `--stereo-mode v1` 兼容路径仍是左右独立选择周期事件，保留作对照；本次修复不包含该旧路径。

## 档位与性能

- **默认质量档更名为 `veryslow`**：仍是原来的 87 带 / 0.16 准入 / 1/16 样本网格 /
  32-tap / 16 相位 / always fade，算法与输出不变。旧名 `standard` 与短暂用过的
  `meticulous` 继续作为兼容别名（CLI 与 Python API），统一归一为 `veryslow`。
- **V2-frac `fast` 升级**：44 条活动带、准入 0.20、1/4 样本网格（2 位小数、4 相位）、
  q4 整数坐标、16-tap Kaiser（β=5.50）、关闭接缝 fade，insert 映射向量化。
  旧 V1/V2/V3 的 fast 档仍为 0.16，不受影响。同机 40 s 标准测例（44.1 kHz、双声道、
  ratio 1.2）：旧 fast 31.21 s / 1.265 GB → 新 fast **13.11 s / 1.242 GB**
  （wall −58.0%），RMS 差 <0.00001 dB。
- **新增 `ultrafast`（仅 `v2frac`）**：32 条活动带（U32 表）、准入 0.24、七区（新增
  2/3×fs 大区）、输入解码即转 FP16 且后续音频缓冲保持 FP16（FFT/乘加以
  f32/complex64 计算，结果回 f16；仅最终写文件转 f32），cleanup 保持 4 阶，其余继承 fast。

同机、ratio 1.2、pitch 0、FLAC PCM24 的单次实测（wall / 峰值 RSS）：

| 输入 | veryslow | fast | ultrafast |
|---|---|---|---|
| `test.wav`（48 kHz，26.39 s） | 37.69 s / 1.006 GB | 9.56 s / 0.879 GB | **6.63 s / 0.869 GB** |
| 第三民族交响乐前 40 s（44.1 kHz） | 52.98 s / 1.474 GB | 13.11 s / 1.242 GB | **9.69 s / 1.199 GB** |
| 幽兰操 20–30 s 切片（44.1 kHz） | 13.23 s / 0.493 GB | 3.18 s / 0.403 GB | **2.20 s / 0.392 GB** |

`ultrafast` 尚未经过主观听感验收；`test.wav` 上 RMS 比 fast 低约 1.13 dB、比 veryslow
低约 1.68 dB（另两例 RMS 差 <0.001 dB）。各输入/机器结果可能不同；速度与电平数字不是音质评分。

## 桌面界面与命令行

- **双语界面简化为单语界面**：窗口右下角新增两个小方块 **“□ 中文　□ ENGLISH”**，
  点击即时切换整套界面语言（标题、标签、按钮、下拉、占位与提示、状态、队列计数与
  文件元信息、文件对话框）。默认中文；可用 `NOODLE_STRETCHER_LANG=en` 指定启动语言。
- 质量下拉仍只有“标准 / 快速”（英文界面为“Standard / Fast”），不新增 ultrafast 选项；
  界面“标准”底层继续传旧别名 `standard`，由 CLI 归一为默认档 `veryslow`。
  既有布局、果冻动效、输入输出格式与默认输出行为不变。
- 版本号统一为 **1.5.0**：`noodle_stretcher.__version__`、`pyproject.toml`、GUI 标题
  `v1.5.0`、CLI `--version` 输出 `NOODLE STRETCHER CLI 1.5.0`。
- 长文件外层分段为标称 40 s、在 ±5 s 内按 10 ms hop 搜索 0.2 s 最低 RMS 细窗剪口、
  重叠 0.2 s；搜索仍受 `V18_CHUNK_WORK_FRAMES` 工作帧预算约束。

## 获取与验证

- **本版目前仅提供源码，未重新打包 exe**；发布页上的预编译包仍为 v1.0.0。v1.5.0 请从仓库按
  README 的“从源码运行”步骤运行。
- 新增 `tests/test_ui_i18n.py`（3 项）：中英文单语切换与英文界面中文残留扫描、英文初始构建、
  状态双语对重渲染。核心/CLI/UI 静态与 i18n 回归共 **95 项通过（1 项跳过）**。
- 历史遗留的 5 项界面端到端逐位对比失败与 `test_v21_tiled` fast 失败在改动前 HEAD 同样存在，
  不属于本次改动范围，未在本次修复。
- 文档同步：README 更新说明与已知限制、[docs/CLI.md](docs/CLI.md)、
  [CHANGELOG.md](CHANGELOG.md) 与发布说明。

完整基准、报告与原始日志保存在本机分析归档中（不随仓库发布）。
