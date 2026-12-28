# 试听对照说明（V1.5.0）

本目录是 README 的试听附件：对两段真实音频做 **保持音高的时长拉伸 ×1.2**，对比
**本项目 V1.5.0 fast（V2-frac，CPU）** 与两个开源参照实现。

| 样本 | 原始规格 | 原声时长 | 拉伸后时长 |
|---|---:|---:|---:|
| **Pop** | 22,050 Hz，单声道 | 8.632 s | 10.359 s |
| **氛围人声** | 48,000 Hz，双声道 | 26.390 s | 31.668 s |

> 试听文件是 **Opus 180kbps VBR（libopus，complexity 9）** 有损预览，不是无损母版；
> Opus 解码统一为 48 kHz（Pop 为单声道，氛围人声为双声道）。

## V1.5.0 更新

- 本项目的 `*_slci_tsm.opus` 一路由 V1.0.0 的 V1 standard 换成 **V1.5.0 fast**：
  V2-frac 线路、44 条活动带、准入 0.20、1/4 样本网格 q4 整数坐标、16-tap Kaiser
  （β=5.50）、关闭接缝 fade；默认每频带左右声道共享同一份时间映射（`--stereo-mode v2frac`）。
  `R=1.2、pitch=0` 母版为 FLAC PCM24。
- 原声、Rubber Band R3、FFmpeg atempo 三路素材与处理不变，只重新编码为同一 Opus 规格；
  四版仍统一到相同 RMS。
- 试听预览全部从 **MP3 V0 + AAC 256kbps/MP4** 换为 **Opus 180kbps VBR**：8 个 `.opus`
  取代原来的 8 个 MP3 与 8 个 MP4；旧文件仍保存在 v1.0.0 Release 与本机改前备份中。
- `docs/listening.html` 播放器与 README 表头链接同步改为 `.opus`，并显示
  “V1.5.0 fast（本项目）”。请使用支持 Ogg Opus 的浏览器播放（Chrome / Edge / Firefox 等）。

## 文件

每个样本四个版本，共 **8 个 `.opus`**：

- `*_original.opus`：原声（不拉伸；仅转成同一监听编码）
- `*_slci_tsm.opus`：本项目 **V1.5.0 fast（V2-frac，CPU，`--profile fast`）**
- `*_rubberband_r3.opus`：Rubber Band Library 4.0.0 的 **R3 (finer)** 引擎
- `*_ffmpeg_atempo.opus`：FFmpeg 9.0.2 `atempo` 滤波器

监听编码：libopus，**目标 180kbps、VBR on、complexity 9、输出 48 kHz**，编码前无额外
dither/限幅。VBR 实际平均码率随内容浮动：本目录 8 个文件含容器平均约 **177.7–189.3
kbps**（Pop 183.1–187.1，氛围人声 177.7–189.3）。

`previews.json` 记录每轨源帧数、采样率、声道、时长、统一后的 RMS、峰值，以及
`opus_bytes` / `opus_sha256` / `opus_decoded_frames` / `opus_avg_kbps_including_container`；
`slci_tsm` 的 `algorithm` 为 `V1.5.0 fast (V2-frac, shared stereo time map) CPU (R1.2,pitch0)`。

## 公平条件

- **任务相同**：时长倍率 `R=1.2`、`pitch=0`、不要求变调；三个拉伸结果都到同一目标帧数：
  Pop 228,413 帧（10.359 s），氛围人声 1,520,074 帧（31.668 s）。
- **本项目**：`noodle_stretcher.core.v1`（默认分派 V2-frac），CPU，`--profile fast`，
  默认 `--stereo-mode v2frac`（左右共享同一时间映射），FLAC PCM24。
- **Rubber Band**：官方预编译 `rubberband-r3.exe` 4.0.0，`-t 1.2`（R3 finer 引擎），
  频率比 1；WAV PCM16。
- **FFmpeg**：`ffmpeg-win-x86_64-v9.0.2.exe`，`-af atempo=0.8333333333333334`
  （输出时间 ×1.2），PCM float；自然输出短于目标的尾差按旧办法末尾补零到精确目标帧数。
- **统一响度**：四版 raw RMS 取最小值的 0.95 倍作为共同目标，再各自乘标量增益到完全相同
  RMS（四版对齐前已核对）：
  - Pop：共同 RMS `0.150501`；V1.5.0 fast raw RMS `0.179404395`（增益 `0.838891`）；
  - 氛围人声：共同 RMS `0.164888`；V1.5.0 fast raw RMS `0.190592084`（增益 `0.865133`）。
  - fast 的 raw RMS 高于原共同目标 ÷ 0.95，因此共同目标与旧三路增益保持不变。
  - 对齐后 fast peaks：Pop `0.838891`，氛围人声 `0.865133`。
- **监听编码**：同一套等响 WAV 母版分别编码为 **Opus 180kbps VBR（c9，48 kHz）**。
  有损编码会引入额外损耗，可能掩盖算法细节差异；不能拿这些预览做客观音质分数。

## 复现命令

只示意单文件；两首素材同理，氛围人声不加任何变调处理。

```powershell
# 本项目 V1.5.0：默认 V2-frac 线路，fast 档（V1.5.0）
python -m noodle_stretcher input.wav output.flac --ratio 1.2 --pitch 0 --profile fast --output-format flac
# 等价：python -m noodle_stretcher.core.v1 input.wav output.flac --ratio 1.2 --pitch 0 --profile fast

# Rubber Band Library 4.0.0 R3
rubberband-r3.exe -t 1.2 input.wav output.wav

# FFmpeg 9.0.2 atempo
ffmpeg -y -i input.wav -af "atempo=0.8333333333333334" -c:a pcm_f32le output.wav
```

随后按上面“统一响度”步骤对齐到共同目标 RMS，再编码为 Opus：

```powershell
# Opus 180kbps VBR（libopus complexity 9，输出 48 kHz；单声道/双声道随母版）
ffmpeg -y -hide_banner -loglevel error -i aligned.wav -map_metadata -1 `
  -c:a libopus -b:a 180k -vbr on -compression_level 9 -ar 48000 out.opus
```

README 的 8 个「▶ 播放」按钮指向 [GitHub Pages 试听页](../listening.html)
`?track=…&v=…&autoplay=1`；本地可直接打开 `docs/listening.html` 或 `docs/audio/*.opus`。
试听页的 **V1.5.0 fast（本项目）** 按钮播放本目录的 V1.5.0 fast 文件。

## 怎么听

- **Pop**：可留意鼓点/瞬态起音是否保持力度，有没有拖尾、发糊、周期性重复或金属味；
  这也是局部周期插值最容易露出取舍的地方。
- **氛围人声**：可留意人声长音的稳定度、气声/齿音、高低频平衡、空间宽度和是否出现颤动或
  “水下感”；V1.5.0 fast 的左右共享时间映射用于避免双声道相位漂移。
- 这些是**试听材料，不是“我们全面更好”的结论**；欢迎带具体时间点反馈。
