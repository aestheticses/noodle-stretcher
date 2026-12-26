# 试听对照说明（v0.2.0）

本目录是 README 的试听附件：对两段真实音频做 **保持音高的时长拉伸 ×1.2**，对比 **本项目 V20 标准版（CPU、standard档）** 与两个开源参照实现。

| 样本 | 原始规格 | 原声时长 | 拉伸后时长 |
|---|---:|---:|---:|
| **Pop** | 22,050 Hz，单声道 | 8.632 s | 10.359 s |
| **氛围人声** | 48,000 Hz，双声道 | 26.390 s | 31.668 s |

> README 中只称第二个样本为“氛围人声”，不使用它的原始文件名。试听文件是有损预览（MP3与MP4），不是无损母版。

## v0.2.0 更新

- 本项目的 `*_slci_tsm.*` 试听文件已从旧 **V17（H46、44活动带）** 换成 **V20标准版（87活动带、六区核心降采样、抽帧降采样）** 的R1.2、pitch=0母版。
- V20的左右声道共用事件时间映射，减少声像漂移；自然周期整周期插删减少音高模糊；更多频带和半音中点边界提高频率分辨率。
- 因为V20标准版Pop母版的raw RMS略低于旧共同目标，按原公平规则重新取四版最小值×0.95后，**Pop四个版本一起降到新的共同RMS 0.150501**（原为0.159398），四版仍严格等响；氛围人声共同RMS保持0.164888，原声/Rubber Band/FFmpeg三路未变，只替换了本项目一路。

## 文件

每个样本四个版本：**8个MP3 + 8个MP4**。

- `*_original.mp3` / `.mp4`：原声（仅转成同一监听编码；时长不变）
- `*_slci_tsm.mp3` / `.mp4`：本项目 **V20标准版CPU**（FLAC PCM24母版转码）
- `*_rubberband_r3.mp3` / `.mp4`：Rubber Band Library 4.0.0 的 **R3 (finer)** 引擎
- `*_ffmpeg_atempo.mp3` / `.mp4`：FFmpeg 9.0.2 `atempo` 滤波器

- **MP3**：libmp3lame `-q:a 0` VBR V0，供README表头链接下载/打开。
- **MP4**：音频是AAC-LC 256kbps，画面只有一张640×360的静态封面（H.264，2fps），**不改变声音的时长、采样率、声道或已对齐的RMS**。
- `previews.json`记录每轨精确帧数、采样率、声道、峰值、统一后的RMS，以及MP3/MP4的字节数与SHA256。
- 原先 `previews.json` 里的GitHub附件直链对应的是旧V17/旧电平文件：本次重新编码的条目已移除旧 `github_attachment_url`，避免指向错误版本；待新Release重新上传附件后再补新URL。本地 `docs/listening.html` 直接读取本目录MP3，不依赖这些附件URL。

## 公平条件

- **任务相同**：时长倍率 R=1.2、pitch=0、不要求变调；输出时长严格 `round(1.2×N)` 帧。
- **本项目**：`noodle_stretcher.core.v20`，CPU，`--profile standard`，FLAC PCM24；母版由V20标准版87带路径重新生成。
- **Rubber Band**：官方预编译 `rubberband-r3.exe` 4.0.0，`-t 1.2`（R3 finer engine），频率比1；WAV PCM16。
- **FFmpeg**：`ffmpeg-win-x86_64-v9.0.2.exe`，`-af atempo=0.8333333333333334`（输出时间×1.2），PCM float；自然输出短于目标的尾差按旧办法末尾补零到精确目标帧数。
- **统一响度**：四版raw RMS取最小值的0.95倍作为共同目标，再各自乘标量增益到完全相同RMS：
  - Pop：RMS `0.150501`（四版均重新对齐）
  - 氛围人声：RMS `0.164888`（原声/Rubber/FFmpeg不变，本项目V20对齐到此）
- **监听编码**：同一套等响WAV母版分别编码成两种有损预览：①libmp3lame `-q:a 0` VBR V0 MP3；②AAC-LC 256kbps + 静态封面的H.264 MP4。两者都保留原始采样率/声道，都会引入额外有损损耗，可能掩盖算法细节差异；不能拿这些预览做客观音质分数。

## 复现命令

只示意单文件；两首素材同理，氛围人声不加任何变调处理。

```powershell
# 本项目 v0.2.0：V20标准版CPU（87活动带、六区核心降采样、抽帧降采样）
python -m noodle_stretcher.core.v20 Pop_ORIG.wav pop_v20.flac --ratio 1.2 --pitch 0 --profile standard

# Rubber Band Library 4.0.0 R3
rubberband-r3.exe -t 1.2 Pop_ORIG.wav pop_rubberband.wav

# FFmpeg 9.0.2 atempo
ffmpeg -y -i Pop_ORIG.wav -af "atempo=0.8333333333333334" -c:a pcm_f32le pop_ffmpeg.wav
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

README的8个小「▶ 播放」按钮指向[GitHub Pages试听页](../listening.html) `?track=…&v=…&autoplay=1`；本地可直接打开 `docs/listening.html` 或 `docs/audio/*.mp4`。试听页的SLCI-TSM按钮现在播放本目录的 **V20标准版** 文件。

## 怎么听

- **Pop**：可留意鼓点/瞬态起音是否保持力度，有没有拖尾、发糊、周期性重复或金属味；这也是局部周期插值最容易露出取舍的地方。
- **氛围人声**：可留意人声长音的稳定度、气声/齿音、高低频平衡、空间宽度和是否出现颤动或“水下感”。
- 这些是**试听材料，不是“我们全面更好”的结论**；欢迎带具体时间点反馈。
