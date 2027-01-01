# 打包（V1.5.0，CPU-only，单一统一 exe）

本目录只有一个 PyInstaller onedir 模板 `noodle_stretcher_cpu.spec`，入口
`src/noodle_stretcher/cli.py`，产物为 `dist\音乐拉面师傅_CPU\音乐拉面师傅_CPU.exe`。

- **无参数 / 双击**：启动桌面界面（v1.5.0 单语界面，默认中文，右下角可切换 ENGLISH）；
  入口会隐藏本进程独占的控制台窗口。
- **带参数**：启动命令行（`--help`、`--version`、`input output ...`）。
- 两种用法共用同一个 exe；默认算法线路为 V2-frac，默认质量档 `veryslow`，CLI 另提供
  `fast`、`ultrafast` 与旧 `standard` / `meticulous` 兼容别名。桌面界面质量下拉仍只有
  “标准 / 快速”（英文“Standard / Fast”）。

重建（工具为仓库外目录 `stretch_design_notes\_pyi_tool` 的 PyInstaller 6.22.3，未改共享 `.venv`）：

```powershell
$env:PYTHONPATH = "<PyInstaller 所在目录>"
.\.venv\Scripts\python.exe -m PyInstaller --noconfirm --clean --distpath dist --workpath build packaging\noodle_stretcher_cpu.spec
```

生成物在 `.gitignore` 的 `dist/`、`build/`，不提交 Git。发布时上传
`dist\音乐拉面师傅_CPU\` 的整个目录，并附根目录 `LICENSE`、`THIRD_PARTY_NOTICES.md`、
`THIRD_PARTY_SOURCES.md`、`licenses/third_party/`、`docs/`、`README.md`、`README_en.md`、
`CHANGELOG.md`、`PSEUDOCODE.md`、`packaging/` 与内层逐文件 `SHA256SUMS.txt`；Release
说明 `RELEASE_NOTES_v1.5.0.md` 只发在 Release 页面，不放进 zip（避免其中的 zip 哈希
自引用）。

**签名在构建之后、压缩之前**：exe 带自签开发者签名（Subject `CN=赵水六`，不受公共
CA 信任，不消除 SmartScreen）；重建会抹掉签名，必须重新应用，步骤/公开证书/备份见
`packaging/SIGNING.md`。不要签 `_internal` 里的第三方组件。

Spec 含 `noodle_stretcher.ui.studio`、`cli_v1`、`core.v1` 及 v17–v20 内部数学库、
`gpu.gpu2pipe`（V1 借用的 CPU 数值函数，不是 GPU 后端）、`export.audio`、`av` 与四份核心
数据文件（含最终多倍率后EQ表 `posteq5_tables_final.npz`）；排除 `torch`/CUDA/GPU 子包。
依赖 `numpy`/`scipy`/`soundfile`，界面另需
`PySide6-Essentials`/`av`。

## 2027-01-01 v1.5.0 重建发布（版本号不变）

- **原因**：CPU 主干已加入最终多倍率后EQ与联动过渡带，需要把新表与代码纳入 v1.5.0
  预编译包；版本号、tag 与 Release 入口保持不变，原地替换 zip 与总校验附件。
- **工具与产物**：Python 3.12.14 + PyInstaller 6.22.3，构建目录
  `_work\cpu_v150_release_20270101`。冻结输出 **332 个文件 / 297,369,112 B
  （283.6 MiB）**，含 `_internal\noodle_stretcher\core\posteq5_tables_final.npz`
  **1,608,659 B**、SHA256
  `3cb3ea29bb22db24857c577ce9f4de000822fb2d2baa53b324cc56e81da92117`。
- **签名前 exe**：**11,062,588 B**，SHA256
  `174d4c232143983a1c40b53aaf49a78f75b351da7787a72c21456b3976a78570`。
- **签名后 exe**：**11,064,368 B**，SHA256
  `0eaecc32ce16120f0cad34deb8ff3d3b84877e9cf3b3fce16d90c711f85fdd78`。
  `Get-AuthenticodeSignature`：`SignatureType=Authenticode`、`Status=UnknownError`、
  Signer `CN=赵水六`、指纹 `859E6E00156882E3471BF36B6D2B94190B80148E`（自签未受信任
  的预期结果；只签主 exe，不签 `_internal`）。
- **冻结冒烟**：`--version` → `NOODLE STRETCHER CLI 1.5.0`；`--help` exit 0 并列出三档与
  `--stereo-mode`。1.0 s / 48 kHz / 双声道输入，ratio 1.25、pitch 0、`veryslow` 转
  FLAC：exit 0，**60,000 帧** / 48 kHz / 双声道 / PCM24，有限值且无缺表现象。与源码同参数
  输出的 PCM 最大绝对差 `2.38e-7`；同构建重复运行也有同量级差异（并行浮点累加顺序）。
  将 zip 解压到独立目录后，解出的 exe 重跑 `--version` 与上述 1.25× 处理同样通过。
- **包内容**：在 2026-12-28 旧包基础上新增最终后EQ表、`README_en.md`、`PSEUDOCODE.md`、
  `docs/listening_en.html`、`docs/listening_README.md`、`docs/listening_metrics.json` 与
  `docs/audio/<四首>/` 40 个约 220 kbps Opus；旧顶层 8 个 180 kbps Opus 保留。zip 解压后
  共 **480 个文件**，内层 `SHA256SUMS.txt` 覆盖其余 **479 个文件**并全部校验通过；候选
  zip 已做 `testzip` 与独立解压全量核对。最终 zip 大小/SHA256 见 Release 正文与总
  `SHA256SUMS.txt`（zip 自身不入包内文档，避免自引用）。
- **源码测试（2027-01-01 实测）**：全量 **121 项：114 通过、6 项既有失败、1 项跳过**；
  失败为 5 项 `test_ui_v1_integration` 与 1 项 `test_v21_tiled` fast，和先前基线一致。
  新增 12 项（后EQ选表/资源哈希/默认路径/V21 与 tiled/过渡带）均通过。

## V1.5.0 构建与冒烟（2026-12-28）

- 工具：PyInstaller 6.22.3；Python 3.12.14；命令同上，exit 0。
- 输出：`dist\音乐拉面师傅_CPU\音乐拉面师傅_CPU.exe` + `_internal`；331 文件，
  295,756,874 B（282.1 MiB）。
- 签名前 exe：11,059,009 B，SHA256
  `349ede34d669e3dabe8529a372987c28ef98a16e8539b75b47fe4d53ae7af4f1`。
- 签名后 exe：**11,060,792 B**，SHA256
  `c2c0dd3ea58dcc0070be15fbb64defea130709dae35f2a485047208dcb27144e`。
- `Get-AuthenticodeSignature`：`SignatureType=Authenticode`、`Status=UnknownError`、
  Signer `CN=赵水六`、指纹 `859E6E00156882E3471BF36B6D2B94190B80148E`；这是自签未受信任
  的预期结果，不消除 SmartScreen / 未知发布者提示。
- `--version` → `NOODLE STRETCHER CLI 1.5.0`；`--help` 正常含三档与 `--stereo-mode`。
- 1.5 s / 48 kHz / 双声道输入，ratio 1.2、pitch 0：
  - `veryslow` / `fast` / `ultrafast` FLAC 均 exit 0；与源码同参数输出帧数一致（86,400 帧），
    差异为并行数值计算的末位差：`veryslow`、`fast` 最大 512 个 int32 单位
    （2.38e-7 满量程，差异 RMS 约 −145 dBFS）；`ultrafast` 最大 0.000732 满量程、
    差异 RMS −87.01 dBFS（FP16 并行路径已知非逐位确定，见基准归档）。
  - `--profile standard` 与 `veryslow` 的最大差 512 个 int32 单位（旧别名归一为默认档）；
    `--backend-v1`（桌面后端实际调用方式）与默认 CLI 的 fast FLAC 差同为 512。
  - `fast` 输出 Opus 与 AAC 均可解码（48 kHz、双声道、86,400 帧）；Opus 文件再作输入
    输出 FLAC 成功；`ultrafast` 配 `--stereo-mode v1` 返回 2。
- 冻结 GUI 冒烟：`QT_QPA_PLATFORM=offscreen` 启动 8 s 仍存活；正常启动时可见窗口只有
  `Qt6121QWindowIcon` 主窗，标题 `音乐拉面师傅  v1.5.0 - 音乐拉面师傅`，无可见
  `ConsoleWindowClass`，`WM_CLOSE` 正常退出；`NOODLE_STRETCHER_LANG=en` 启动标题
  `NOODLE STRETCHER  v1.5.0 - NOODLE STRETCHER`。冻结 UI 的逐控件语言切换与队列测试由
  源码 offscreen 测试覆盖。
- 发布包内容：上述 exe 目录 + 文档/许可/打包文件 + 内层逐文件 `SHA256SUMS.txt`。
  9 份第三方对应源码归档（PySide6、Qt 三包、FFmpeg、x264、x265、PyAV、pyav-ffmpeg
  构建树）与 v1.0.0 完全相同，已逐份复核 SHA256；随 v1.5.0 Release 一并上传，并附
  总 `SHA256SUMS.txt`（zip + 9 份源码）。
- 2026-12-28 试听更新后重新打包：`docs/audio` 中 16 个 MP3/MP4 预览换为 8 个
  **Opus 180kbps VBR**（V1.5.0 fast 一路 + 原声 / Rubber Band R3 / FFmpeg）；exe 未变
  （哈希同上），zip 重新生成并替换 Release 附件。

## 历史：V1.0.0 构建与冒烟（2026-12-27）

- 当时质量档仍称 `standard`；PyInstaller 6.22.3，329 文件 / 280.7 MiB。
  exe 未签名 10,906,150 B，签名后 10,907,928 B，SHA256
  `74570613c911e987f819a4d9b961a7e837d2f3a7da59cd294b8dd7ef4603b9eb`。
- 实跑：无参数独立新控制台模拟双击只出现 Qt 主窗、无可见控制台；`--help` 含 OPUS；
  `--version` 显示 `NOODLE STRETCHER CLI 1.0.0`；standard/fast FLAC 与源码参考 SHA256
  相同；Opus 输入与 Opus/AAC 输出正常；旧 `--backend-v20` 返回 2；源码 60 项测试通过。
- 第三方许可/源码附件按 v0.1.0 清单复核；v1.0.0 依赖未变，对应源码随 Release 一并提供。
