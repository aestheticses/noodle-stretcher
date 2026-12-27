# 音乐拉面师傅 / NOODLE STRETCHER v1.0.0

> 注（2026-12-28）：默认质量档 `standard` 已更名为 `veryslow`，旧名 `standard`（及短暂用过的 `meticulous`）仍作为兼容别名接受。本页为 v1.0.0 发布时记录，下文保留当时的原名与数据。

2026-12-27 发布。本版把算法、桌面界面、命令行和打包统一到 **V1**：左右声道各自按全部过零点
的自然周期做时间伸缩，插入/删除整个周期，不做周期重采样；新增后处理档位、Opus 输入和
试听对照，并把桌面界面与命令行合并为同一个 exe。

## 下载与校验

- **CPU-only Windows x64 包**：`noodle-stretcher_v1.0.0_CPU_win-x64.zip`
- 大小：**123,007,055 B（117.31 MiB）**
- SHA256：`4e10f9e776db3af6f29d1c150e31cfac4098d463eac4ed6243c5be172c0184e0`
- 解压后 437 个文件（含 README、文档、许可与试听）。
- 解压后运行 `音乐拉面师傅_CPU.exe`：**双击/无参数 = 桌面界面；带参数 = 命令行**。
- 包内主 exe：10,907,928 B，SHA256
  `74570613c911e987f819a4d9b961a7e837d2f3a7da59cd294b8dd7ef4603b9eb`
  （程序 onedir 部分 329 文件 / 280.7 MiB；zip 另含文档/许可，共 437 文件）。

## 本版内容

- **V1 算法**：左右声道独立；全部上升/下降过零点为候选；周期为 `cz[i]→cz[i+2]` 的完整自然
  周期；按半周期累计时间误差决定插入或跳过整个周期，周期本身不缩放/不重采样。
  standard = 87 活动带 / 0.11 核心准入 / `Uniform(−0.1,+0.1)` 帧抖动（种子 20261227，每声道
  独立流）；fast = 44 活动带 / 0.16 准入 / 关闭抖动。
- **单一 exe**：桌面与命令行共用一个程序，无参数启动 GUI、带参数走 CLI；双击时隐藏自己的
  控制台窗口，后台处理不产生新的可见控制台。旧独立命令行 exe 不再发布。
- **界面**：质量下拉只显示“标准/快速”，不显示内部参数或重复说明；默认输出到原始文件夹，
  源目录不可写时自动回退；长文件显示分块进度；启动前检查可写性和磁盘空间。
- **输入/输出**：输入 WAV / MP3 / OGG / OPUS / FLAC / M4A；输出 FLAC PCM24、Opus、AAC。
  V1.0.0 新增 **Opus 输入**；桌面界面支持 M4A，命令行支持前五种。
- **性能**：同机 8 秒参考样本，standard 9.747→5.883 s（−39.6%），fast 6.457→3.992 s
  （−38.2%）；峰值工作集两档均降 29.1%。测量方法、失败尝试与未达标项见
  [docs/PERFORMANCE.md](https://github.com/aestheticses/noodle-stretcher/blob/v1.0.0/docs/PERFORMANCE.md)。
- **验证**：全量 **60 项测试通过**（界面端到端、命令行入口、统一分发等）；实测单一 exe 的
  GUI/CLI、standard/fast FLAC 与源码参考哈希一致、Opus 输入与 Opus/AAC 输出可解码。
- **试听**：Pop 与氛围人声的 V1 standard 对照已更新；试听页
  <https://aestheticses.github.io/noodle-stretcher/listening.html>，
  文件和说明见 `docs/audio/`。周期插删示意图先画原始音频 FFT 分频，再把选中的频带送入
  自然周期复制/跳过对照。
- **README**：保留仓库原有长文结构，文首加“2026-12-27 更新说明”，并同步到 V1 的算法、入口、
  限制与目录说明。

## 自签开发者签名

主 exe 附带一个**自签名开发者证书**的 Authenticode 签名：Subject `CN=赵水六`，指纹
`859E6E00156882E3471BF36B6D2B94190B80148E`，Authenticode + SHA-256，无时间戳。该证书不受公共
CA 信任，**不会消除 SmartScreen / 未知发布者提示**；`Get-AuthenticodeSignature` 的
`Status` 为 `UnknownError` 属预期。只签了我们自己的主 exe，未签 `_internal` 第三方 DLL。
证书与重签说明见 `packaging/SIGNING.md`；私钥不在仓库或发布包中。

## 第三方源码与许可

随同本 Release 附上 9 份第三方对应源码归档和 `SHA256SUMS.txt`（与本项目代码无关的
v0.1.0 附件相同版本，已逐份复核）：

`pyside-setup-everywhere-src-6.12.1.tar.xz`、`qtbase-everywhere-src-6.12.1.tar.xz`、
`qtsvg-everywhere-src-6.12.1.tar.xz`、`qtimageformats-everywhere-src-6.12.1.tar.xz`、
`ffmpeg-9.1.tar.xz`、`x264-0480cb05fa188d37ae87e8f4fd8f1aea3711f7ee.tar.bz2`、
`x265_4.3.tar.gz`、`av-19.1.0.tar.gz`、`pyav-ffmpeg-9.1-2-buildtree.tar.gz`。

许可：本项目原创代码与打包配置采用 MPL-2.0；随包 FFmpeg（实际自报 GPL-3.0-or-later）、
x264/x265（GPL-2.0-or-later）等保留各自许可。详见仓库
`LICENSE`、`THIRD_PARTY_NOTICES.md`、`THIRD_PARTY_SOURCES.md` 与 `licenses/third_party/`。
GitHub 也会为 `v1.0.0` tag 自动提供本项目源码 zip/tar.gz。

## 已知限制

- **CPU-only**：V1 不提供 GPU 路径；`gpu2pipe` 只是复用的纯 CPU 函数。性能数字来自本机
  8 秒合成样本的 5 次中位，其他机器/音频需实测；长文件按块处理且可能耗时。
- 长文件临时盘峰值未达 −25% 目标（仍是单个 float32 spool），峰值提交内存只降 12–13%、
  未达 −20%；峰值工作集降 29.1%。详见性能文档。
- `standard` 可用 `V1_*` 环境变量做对照实验；环境覆盖后的结果不是标准档默认。
- Opus 输出限输入采样率 < 88.2 kHz；AAC q3 是实验性质量 VBR；试听文件是 MP3/MP4 有损预览。
- 自签签名不证明公共身份，系统可能继续提示未知发布者。

## 主要入口

- 仓库与文档：<https://github.com/aestheticses/noodle-stretcher>
- 在线试听：<https://aestheticses.github.io/noodle-stretcher/listening.html>
- 更新记录：<https://github.com/aestheticses/noodle-stretcher/blob/v1.0.0/CHANGELOG.md>
- 命令行：<https://github.com/aestheticses/noodle-stretcher/blob/v1.0.0/docs/CLI.md>
