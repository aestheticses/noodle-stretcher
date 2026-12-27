# 试听对照说明（V1.0.0）

> 注（2026-12-28）：默认质量档 `standard` 已更名为 `veryslow`，旧名 `standard`（及短暂用过的 `meticulous`）仍作为兼容别名接受；下文命令与 `previews.json` 保留发布时的原名。

本目录是 README 的试听附件：对两段真实音频做 **保持音高的时长拉伸 ×1.2**，对比 **本项目 V1 标准版（CPU、standard 档）** 与两个开源参照实现。

| 样本 | 原始规格 | 原声时长 | 拉伸后时长 |
|---|---:|---:|---:|
| **Pop** | 22,050 Hz，单声道 | 8.632 s | 10.359 s |
| **氛围人声** | 48,000 Hz，双声道 | 26.390 s | 31.668 s |

> README 中只称第二个样本为“氛围人声”，不使用它的原始文件名。试听文件是有损预览（MP3与MP4），不是无损母版。

## V1 更新

- 本项目的 `*_slci_tsm.*` 试听文件已从 **V20标准版** 换成 **V1 标准版（CPU、standard档、87活动带）** 的 `R=1.2、pitch=0` 母版。
- V1 事件算法改为**全部上升/下降过零点为候选，按半周期累计时间误差原样复制整个自然周期或跳过整个自然周期，不做周期重采样**；cleanup、能量校正、后EQ 等沿用 V20。
- 按原公平规则取四版最小值×0.95：V1 standard 的 raw RMS（Pop 0.178694、氛围人声 0.190534）高于原共同目标，因此共同 RMS 保持 **Pop 0.150501、氛围人声 0.164888**，其余三版文件不变，只替换本项目一路。
- 修正了 `previews.json` 里 Pop 原声的帧数/时长元数据（实际原声为 190,344 帧、8.632 s；以前误写成拉伸后的目标值）；原声音频文件本身未改。

## 文件

每个样本四个版本：**8个MP3 + 8个MP4**。

- `*_original.mp3` / `.mp4`：原声（仅转成同一监听编码；时长不变）
- `*_slci_tsm.mp3` / `.mp4`：本项目 **V1 标准版 CPU**（FLAC PCM24母版转码）
- `*_rubberband_r3.mp3` / `.mp4`：Rubber Band Library 4.0.0 的 **R3 (finer)** 引擎
- `*_ffmpeg_atempo.mp3` / `.mp4`：FFmpeg 9.0.2 `atempo` 滤波器

- **MP3**：libmp3lame `-q:a 0` VBR V0，供README表头链接下载/打开。
- **MP4**：音频是AAC-LC 256kbps，画面只有一张640×360的静态封面（H.264，2fps），**不改变声音的时长、采样率、声道或已对齐的RMS**；V1 路的封面文案已改为 V1。
- `previews.json` 记录每轨精确帧数、采样率、声道、峰值、统一后的RMS，以及MP3/MP4的字节数与SHA256。表中 `slci_tsm` 的 `algorithm` 为 `V1 standard CPU (R1.2,pitch0)`。
- `previews.json` 中旧 GitHub 附件直链（如还有）对应的是旧文件；本地 `docs/listening.html` 直接读取本目录 MP3，不依赖附件URL。

## 公平条件

- **任务相同**：时长倍率 R=1.2、pitch=0、不要求变调；三个拉伸结果都到同一目标帧数。
- **本项目**：`noodle_stretcher.core.v1`，CPU，`--profile standard`，FLAC PCM24；母版由V1标准版87带路径重新生成。
- **Rubber Band**：官方预编译 `rubberband-r3.exe` 4.0.0，`-t 1.2`（R3 finer engine），频率比1；WAV PCM16。
- **FFmpeg**：`ffmpeg-win-x86_64-v9.0.2.exe`，`-af atempo=0.8333333333333334`（输出时间×1.2），PCM float；自然输出短于目标的尾差按旧办法末尾补零到精确目标帧数。
- **统一响度**：四版raw RMS取最小值的0.95倍作为共同目标，再各自乘标量增益到完全相同RMS：
  - Pop：RMS `0.150501`（四版均对齐）
  - 氛围人声：RMS `0.164888`（原声/Rubber/FFmpeg不变，本项目V1对齐到此）
  - V1 scaled peaks：Pop `0.842228`，氛围人声 `0.865395`。
- **监听编码**：同一套等响WAV母版分别编码成两种有损预览：①libmp3lame `-q:a 0` VBR V0 MP3；②AAC-LC 256kbps + 静态封面的H.264 MP4。两者都保留原始采样率/声道，都会引入额外有损损耗，可能掩盖算法细节差异；不能拿这些预览做客观音质分数。

## 复现命令

只示意单文件；两首素材同理，氛围人声不加任何变调处理。

```powershell
# 本项目 V1.0.0：V1 standard CPU（87活动带、全过零自然周期、零周期缩放）
python -m noodle_stretcher input.wav output.flac --ratio 1.2 --pitch 0 --profile standard --output-format flac
# 等价：python -m noodle_stretcher.core.v1 input.wav output.flac --ratio 1.2 --pitch 0 --profile standard

# Rubber Band Library 4.0.0 R3
rubberband-r3.exe -t 1.2 input.wav output.wav

# FFmpeg 9.0.2 atempo
ffmpeg -y -i input.wav -af "atempo=0.8333333333333334" -c:a pcm_f32le output.wav
```

随后按上面“统一响度”步骤对齐；再编码预览：

```powershell
# MP3（表头下载链接）
ffmpeg -y -i aligned.wav -c:a libmp3lame -q:a 0 out.mp3

# MP4（README内嵌小播放器；cover.png为640x360静态封面）
ffmpeg -y -loop 1 -framerate 2 -i cover.png -i aligned.wav -map 0:v:0 -map 1:a:0 `
  -t <与aligned.wav相同的时长（秒）> -c:v libx264 -preset veryfast -tune stillimage `
  -crf 20 -pix_fmt yuv420p -r 2 -g 20 -c:a aac -b:a 256k -movflags +faststart out.mp4
```

README的8个「▶ 播放」按钮指向[GitHub Pages试听页](../listening.html) `?track=…&v=…&autoplay=1`；本地可直接打开 `docs/listening.html` 或 `docs/audio/*.mp4`。试听页的 **V1（本项目）** 按钮现在播放本目录的 **V1 标准版** 文件。

## 怎么听

- **Pop**：可留意鼓点/瞬态起音是否保持力度，有没有拖尾、发糊、周期性重复或金属味；这也是局部周期插值最容易露出取舍的地方。
- **氛围人声**：可留意人声长音的稳定度、气声/齿音、高低频平衡、空间宽度和是否出现颤动或“水下感”。
- 这些是**试听材料，不是“我们全面更好”的结论**；欢迎带具体时间点反馈。
