# 音乐拉面师傅 / NOODLE STRETCHER v1.5.0

2026-12-28 首次发布；2027-01-01 重建并原地替换同一 v1.5.0 预编译包（Windows x64 CPU-only + 源码，版本号不变）。

## 2027-01-01 重建发布（版本号仍为 1.5.0）

本次不升版本、不新建 tag 或 Release；同一 `v1.5.0` 入口只原地替换 CPU 预编译 zip 与总
校验附件，`main` 的文档与打包 spec 同步提交。重建后的 CPU 预编译包现已包含 2027-01-01
主干的以下修复：

- **频带间过渡带宽度与核心拉伸倍率联动**：`r=T/N≤1` 保持 0.02×相邻较窄带宽；`r>1` 按
  平滑饱和曲线加宽，1.25× 为 0.03、2× 为 0.08，之后趋近约 0.0843，仍取 `max(4df, …)`
  下界。V19 顺序/并行、V20、V21 与 V21-tiled 按本次实际核心倍率传参。
- **veryslow 后EQ改用最终多倍率表 `posteq5_tables_final.npz`**：按实际核心倍率 `r=T/N`
  在 0.5 / 0.8 / 1.0（零表）/ 1.038 / 1.1 / 1.25（dB 增益减半版）/ 2.0 之间选行或按
  `log2(r)` 插值；`1<r≤1.038` 直接用 1.038 表以跨过 1× 旁路的不连续点，范围外夹取
  端点。`fast` 与 `ultrafast` 保留原有单倍率表。最终表在 44.1 kHz、veryslow 默认核心下
  标定，频率轴 0–22050 Hz；元数据记录表名、SHA-256 与选表规则。
- **打包**：`packaging/noodle_stretcher_cpu.spec` 显式加入该表，CPU 单一统一 exe 重新
  编译、重签、重打 zip；版本常量、GUI 标题与 `--version` 仍为 **1.5.0**。

### 本次重建最终校验值（2027-01-01）

- zip：`noodle-stretcher_v1.5.0_CPU_win-x64.zip`，**137,876,233 B（131.49 MiB）**，
  SHA256 `353a4110b600ea29382a9449552c56c4544edd1ea0e7b61c25fd831b77e7a369`。
- 解压后 **480 个文件** / 321,117,940 B（306.24 MiB），内层 `SHA256SUMS.txt` 覆盖其余
  479 个文件。
- 主 exe：签名后 **11,064,368 B**，SHA256
  `0eaecc32ce16120f0cad34deb8ff3d3b84877e9cf3b3fce16d90c711f85fdd78`；签名前
  11,062,588 B，SHA256
  `174d4c232143983a1c40b53aaf49a78f75b351da7787a72c21456b3976a78570`。
- onedir 程序部分 **332 个文件 / 297,369,112 B（283.6 MiB）**，含
  `_internal/noodle_stretcher/core/posteq5_tables_final.npz`：1,608,659 B，SHA256
  `3cb3ea29bb22db24857c577ce9f4de000822fb2d2baa53b324cc56e81da92117`。

## 本次更新的重点：双声道相位漂移已解决

**双声道相位漂移问题已解决，声像结像准确。**

默认 **V2-frac** 线路在每个频带先由左声道浮点过零点生成时间映射，**右声道共享同一份时间映射**
（输出元数据 `stereo_mode="per_band_left_fractional_plan_shared_by_right"`）。左右声道不再各自
选择周期而在输出中相对漂移，立体声声像定位与结像随之稳定。默认 `--stereo-mode v2frac`
（CLI 与桌面界面均走此线路）直接受益。

旧 `--stereo-mode v1` 兼容路径仍是左右独立选择周期事件，保留作对照；本次修复不包含该旧路径。

## 下载与校验

- **CPU-only Windows x64 包**：`noodle-stretcher_v1.5.0_CPU_win-x64.zip`
- 大小：**137,876,233 B（131.49 MiB）**
- SHA256：`353a4110b600ea29382a9449552c56c4544edd1ea0e7b61c25fd831b77e7a369`
- 解压后 480 个文件（含 README、README_en、PSEUDOCODE、CHANGELOG、文档、试听、许可与
  内层 `SHA256SUMS.txt`）。
- 解压后运行 `noodle-stretcher_v1.5.0_CPU_win-x64\音乐拉面师傅_CPU.exe`：
  **双击 / 无参数 = 桌面界面；带参数 = 命令行**。
- 包内主 exe：**11,064,368 B**，SHA256
  `0eaecc32ce16120f0cad34deb8ff3d3b84877e9cf3b3fce16d90c711f85fdd78`
  （程序 onedir 部分 332 文件 / 283.6 MiB；zip 另含文档、许可、打包记录与内层校验清单）。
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

## 试听对照（2027-01-01 更新）

- 双语试听页与 `docs/audio/<四首>/` 共提供 **40 个 Opus**：4 个原文件 + 3 个算法 × 3 个
  条件 × 4 首 = 4 + 36。三个算法为 **SLCI-TSM 1.5.1 GPU、Tachyon 2.2.1 Demo、
  Rubber Band 4.0.0 R3**；每首三个条件为 `0.8× 时长且降 2 个半音`、`1.25×`、`2×`。
  其中 Tachyon 的 `0.8× / −2 半音` 格是“Tachyon + 重采样”混合流程，其余两格为纯时长
  拉伸；SLCI-TSM（含 1.25× 减半后EQ行）为 GPU 路线试听，不是本 CPU 包的输出。
- 全部为 Ogg Opus VBR，48 kHz 双声道（libopus，目标 220 kbps、complexity 9），由等响
  FLAC 母版直接转码；实测 40 个文件平均 **219.05 kbps**（逐文件 204.65–232.36 kbps，
  中位数 220.80 kbps），合计 17,848,045 B，解码总时长 651.374 s。FLAC 母版只留作测量与
  追溯，不随包交付；客观读数只针对 FLAC 母版，不等于听感结论。
- 入口为 `docs/listening.html`（中文）与 `docs/listening_en.html`（English），两页共用
  同一组 40 个文件，标签逐项明示算法与条件，无盲听、无 JavaScript。详细方法、逐文件
  指标与复现记录见 `docs/listening_README.md`、`docs/listening_metrics.json`。
- `docs/audio/` 顶层原 8 个 **Opus 180kbps VBR** 预览（Pop 与氛围人声、2026-12-28 的
  two-sample 对照）仍保留，供历史链接与旧说明使用；新试听集不覆盖它们。
- 此前 `docs/audio` 顶层 180kbps VBR 说明、四路同 RMS 对齐与 fast 对照记录继续见
  `docs/audio/README.md`；本次更新仅新增三算法双语试听集，不改旧文件字节。

## 预编译包验证

- **构建**：本机 PyInstaller 6.22.3（Python 3.12.14）重建单一统一 exe，exit 0；输出
  332 个文件 / 297,369,112 B（283.6 MiB）。未签 exe 11,062,588 B，签名后 11,064,368 B
  （SHA256 见上）；重签证书、SHA-256 与 `Status=UnknownError` 说明见下节。
- **版本与帮助**：签名后 `--version` → `NOODLE STRETCHER CLI 1.5.0`（exit 0）；
  `--help` exit 0 并列出 `veryslow` / `fast` / `ultrafast` 与 `--stereo-mode`。
- **真实处理**：1.0 s / 48 kHz / 双声道输入，`--ratio 1.25 --pitch 0 --profile veryslow
  --output-format flac`，exit 0；输出 60,000 帧 / 48 kHz / 双声道 / PCM24，全部有限值，
  RMS 约 0.1581，无缺表错误。包内最终表哈希与源码一致（见上）。
- **数值差异**：冻结版与源码同参数输出的 PCM 最大绝对差 `2.38e-7`、约 25,230/120,000
  个采样值有差；同构建重复运行之间也为 `2.38e-7` 量级（并行浮点累加顺序），故该路径
  不是逐位确定，不能要求 FLAC 文件哈希相同。
- **zip 完整性**：最终候选 `testzip` 无坏条目，独立解压得到 480 文件 / 321,117,940 B；
  内层逐文件校验 **479/479 通过**，无缺失、无多余文件；解出的 exe 再跑 `--version` 与
  上述 1.25× 处理均 exit 0，输出 60,000 帧 PCM24 且全部有限。
- **源码回归（实测）**：全量 **121 项：114 通过、6 项失败、1 项跳过**。6 项失败为既有
  遗留（5 项 `test_ui_v1_integration` 逐样本严格相等，1 项 `test_v21_tiled` 的 fast
  参考比较），与本次新增 12 项后EQ/过渡带测试无关；新增 12 项均通过。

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
- [docs/listening_README.md](docs/listening_README.md)、
  [docs/listening.html](docs/listening.html) 与 [docs/listening_en.html](docs/listening_en.html)：
  2027-01-01 三算法 × 四原文件双语试听集（40 个约 220 kbps Opus）的方法、逐文件指标与
  复现记录；[docs/audio/README.md](docs/audio/README.md) 保留旧顶层 8 个 180kbps 两样本
  fast 对照的说明。
