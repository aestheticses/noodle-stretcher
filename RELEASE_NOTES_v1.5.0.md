# 音乐拉面师傅 / NOODLE STRETCHER v1.5.0

2026-12-28 发布（Windows x64 CPU-only 预编译包 + 源码）

## 本次更新的重点：双声道相位漂移已解决

**双声道相位漂移问题已解决，声像结像准确。**

默认 **V2-frac** 线路在每个频带先由左声道浮点过零点生成时间映射，**右声道共享同一份时间映射**
（输出元数据 `stereo_mode="per_band_left_fractional_plan_shared_by_right"`）。左右声道不再各自
选择周期而在输出中相对漂移，立体声声像定位与结像随之稳定。默认 `--stereo-mode v2frac`
（CLI 与桌面界面均走此线路）直接受益。

旧 `--stereo-mode v1` 兼容路径仍是左右独立选择周期事件，保留作对照；本次修复不包含该旧路径。

## 下载与校验

- **CPU-only Windows x64 包**：`noodle-stretcher_v1.5.0_CPU_win-x64.zip`
- 大小：**117,813,246 B（112.36 MiB）**
- SHA256：`bf0330201724305bf903495a0a839bc19ae03ef370d83481fdae085baee044a4`
- 解压后 434 个文件（含 README、文档、试听、许可与内层 `SHA256SUMS.txt`）。
- 解压后运行 `noodle-stretcher_v1.5.0_CPU_win-x64\音乐拉面师傅_CPU.exe`：
  **双击 / 无参数 = 桌面界面；带参数 = 命令行**。
- 包内主 exe：**11,060,792 B**，SHA256
  `c2c0dd3ea58dcc0070be15fbb64defea130709dae35f2a485047208dcb27144e`
  （程序 onedir 部分 331 文件 / 282.1 MiB；zip 另含文档、许可、打包记录与内层校验清单）。
- Release 另附 9 份第三方对应源码归档与总 `SHA256SUMS.txt`（zip + 9 份源码）。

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
低约 1.68 dB（另两例 RMS 差 <0.001 dB）。`ultrafast` 的 FP16 并行路径不是逐位确定的：
同输入重跑可能出现量级为 1e-3 满量程的末位差异。各输入/机器结果可能不同；速度与电平
数字不是音质评分。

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

## 试听对照（2026-12-28 更新）

- `docs/audio` 的 8 个预览全部换为 **Opus 180kbps VBR**（libopus complexity 9，输出
  48 kHz；Pop 单声道、氛围人声双声道），取代旧 8 个 MP3 + 8 个 MP4；目标 180kbps，
  实际含容器平均约 **177.7–189.3 kbps**（VBR 随素材/版本浮动）。
- 本项目一路由 V1 standard 换为 **V1.5.0 fast**（V2-frac 默认共享立体声时间映射，
  44 带 / 0.20 准入 / q4 1/4 网格 / 16-tap Kaiser β=5.50 / fade off，FLAC PCM24 母版）；
  原声、Rubber Band R3、FFmpeg atempo 三路保留。共同 RMS 不变（Pop 0.150501、
  氛围人声 0.164888）；fast raw RMS 为 Pop 0.179404395、氛围人声 0.190592084，
  对齐增益分别 0.838891、0.865133。
- `docs/listening.html` 与 README 表头链接同步改用 `.opus`，播放器标签更新为
  “V1.5.0 fast（本项目）”；所有预览均为有损编码，不能替代无损母版或客观音质评分。

## 预编译包验证

- 以本机 PyInstaller 6.22.3 重建单一统一 exe；签名后实测 `--version` 为 1.5.0，
  `--help` 正常含三档与 `--stereo-mode`。
- 冻结版冒烟（1.5 s / 48 kHz / 双声道、ratio 1.2、pitch 0）：`veryslow` / `fast` /
  `ultrafast` FLAC 均成功，与源码同参数输出帧数一致（86,400 帧）；`veryslow`、`fast`
  与源码差异最大为 512 个 int32 单位（2.38e-7 满量程、差异 RMS 约 −145 dBFS），
  `ultrafast` 差异最大 0.000732 满量程、差异 RMS −87.01 dBFS（FP16 并行末位差）。
  `--profile standard` 与 `veryslow`、`--backend-v1` 与默认 CLI 的 fast 输出均在同样
  的末位差范围内；`ultrafast` 配 `--stereo-mode v1` 正确返回 2。
- 冻结版 `fast` 的 Opus、AAC 直出均可解码（48 kHz、双声道、86,400 帧）；Opus 文件作为
  输入再转 FLAC 成功。
- 冻结 GUI 无参数启动成功：可见窗口只有 Qt 主窗、无可见控制台；中文标题为
  `音乐拉面师傅  v1.5.0 - 音乐拉面师傅`，以 `NOODLE_STRETCHER_LANG=en` 启动为
  `NOODLE STRETCHER  v1.5.0 - NOODLE STRETCHER`，`WM_CLOSE` 正常退出。
- 试听更新后已重新生成 zip 并替换 Release 附件：exe 字节未变（SHA256 同上），
  包内 434 文件，内层逐文件校验 433/433 通过。
- 源码回归：核心/CLI/UI 静态与 i18n 测试 **95 项通过（1 项跳过）**（含新增的 3 项
  `test_ui_i18n`）。历史遗留的 5 项界面端到端逐位对比失败与 `test_v21_tiled` fast 失败
  在改动前 HEAD 同样存在，不属于本次改动范围，未在本次修复。

## 自签开发者签名

主 exe 附带一个**自签名开发者证书**的 Authenticode 签名：Subject `CN=赵水六`，指纹
`859E6E00156882E3471BF36B6D2B94190B80148E`，Authenticode + SHA-256，无时间戳。该证书不受公共
CA 信任，**不会消除 SmartScreen / 未知发布者提示**；`Get-AuthenticodeSignature` 的
`Status` 为 `UnknownError` 属预期。只签了我们自己的主 exe，未签 `_internal` 第三方 DLL。

证书与重签说明见 [packaging/SIGNING.md](packaging/SIGNING.md)；私钥不在仓库或发布包中。

## 第三方源码与许可

v1.5.0 与 v1.0.0 使用同一组运行时依赖，9 份第三方对应源码归档与固定 SHA256 均未改变，
随本 Release 一并提供，并列入总 `SHA256SUMS.txt`：

`pyside-setup-everywhere-src-6.12.1.tar.xz`、`qtbase-everywhere-src-6.12.1.tar.xz`、
`qtsvg-everywhere-src-6.12.1.tar.xz`、`qtimageformats-everywhere-src-6.12.1.tar.xz`、
`ffmpeg-9.1.tar.xz`、`x264-0480cb05fa188d37ae87e8f4fd8f1aea3711f7ee.tar.bz2`、
`x265_4.3.tar.gz`、`av-19.1.0.tar.gz`、`pyav-ffmpeg-9.1-2-buildtree.tar.gz`。

第三方许可与对应源码义务说明见仓库 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)、
[THIRD_PARTY_SOURCES.md](THIRD_PARTY_SOURCES.md) 与 `licenses/`。本项目原创代码以 MPL-2.0
发布；随包 GPL/LGPL 组件仍按各自条款提供。GitHub 为该 tag 自动提供本项目源码 zip/tar.gz。

## 文档

- [README.md](README.md)：V1.5.0 更新说明、已知限制（默认 V2-frac 已解决相位漂移）、
  下载/源码/命令行用法。
- [CHANGELOG.md](CHANGELOG.md)、[docs/CLI.md](docs/CLI.md)、
  [packaging/README.md](packaging/README.md)：档位、接口、构建与冒烟记录。
- [docs/audio/README.md](docs/audio/README.md) 与 [docs/listening.html](docs/listening.html)：
  V1.5.0 fast 试听说明、180kbps VBR Opus 预览与复现命令。
