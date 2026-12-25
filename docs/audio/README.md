# 试听对照说明

本目录是 README 的试听附件：对两段真实音频做 **保持音高的时长拉伸 ×1.2**，对比当前的 **SLCI-TSM（V17）** 与两个开源参照实现。

| 样本 | 原始规格 | 原声时长 | 拉伸后时长 |
|---|---:|---:|---:|
| **Pop** | 22,050 Hz，单声道 | 8.632 s | 10.359 s |
| **氛围人声** | 48,000 Hz，双声道 | 26.390 s | 31.668 s |

> README 中只称第二个样本为“氛围人声”，不使用它的原始文件名。试听文件是有损预览（MP3与MP4），不是无损母版。

## 文件

每个样本四个版本：**8个MP3 + 8个MP4**（另已上传为GitHub官方附件，供README的小播放按钮指向）。

- `*_original.mp3` / `.mp4`：原声（仅转成同一监听编码；时长不变）
- `*_slci_tsm.mp3` / `.mp4`：本项目发布时 V17 CPU 路径（旧的46活动带实现），FLAC PCM24 母版转码
- `*_rubberband_r3.mp3` / `.mp4`：Rubber Band Library 4.0.0 的 **R3 (finer)** 引擎
- `*_ffmpeg_atempo.mp3` / `.mp4`：FFmpeg 9.0.2 `atempo` 滤波器

- **MP3**：libmp3lame `-q:a 0` VBR V0，供README表头链接下载/打开。
- **MP4**：音频是AAC-LC 256kbps，画面只有一张640×360的静态封面（H.264，2fps），**不改变声音的时长、采样率、声道或已对齐的RMS**。仓库内保留本地副本供离线查看/下载；另将8个MP4上传为GitHub官方`user-attachments`（宿主：[试听附件 issue #1](https://github.com/aestheticses/noodle-stretcher/issues/1)）作为直链备份，每个文件在`previews.json`里有`github_attachment_url`。
- `previews.json`记录每轨精确帧数、采样率、声道、峰值、统一后的RMS，以及MP3/MP4的字节数与SHA256。

## 公平条件

- **任务相同**：时长倍率 R=1.2、pitch=0、不要求变调；输出时长严格 `round(1.2×N)` 帧。
- **本项目**：这批试听附件在源码统一 CPU/GPU 频带前生成，母版来自旧 V17 CPU 路径；帧规格与对照流程不变。当前源码的 `core.v17.process_wav(..., device="cpu")` 已改为统一的 H46 合并频带（44条SLCI活动带 + 1条低频线性支路），重新生成时不会与这批旧母版逐样点相同。
- **Rubber Band**：官方预编译 `rubberband-r3.exe` 4.0.0，`-t 1.2`（R3 finer engine），频率比1；WAV PCM16，帧数与目标完全一致。
- **FFmpeg**：`ffmpeg-win-x86_64-v9.0.2.exe`，`-af atempo=0.8333333333333334`（输出时间×1.2），PCM float。atempo 的自然输出比目标短：Pop短344帧、氛围人声短465帧；按原实验的等长做法在末尾补零到精确目标帧数（均为不足0.04%的尾差）。
- **统一响度**：先计算原声、SLCI-TSM、Rubber Band、FFmpeg 四版整体RMS，取最小值的0.95倍作为共同目标（留少量余量以免峰值过载），四版乘各自标量增益到完全相同RMS：
  - Pop：RMS `0.159398`
  - 氛围人声：RMS `0.164888`
  峰值分别见`previews.json`；四版均无数字削波。
- **监听编码**：同一套等响WAV母版分别编码成两种有损预览：①libmp3lame `-q:a 0` VBR V0 MP3；②AAC-LC 256kbps + 静态封面的H.264 MP4。两者都保留原始采样率/声道，都会引入额外有损损耗，可能掩盖算法细节差异；不能拿这些预览做客观音质分数。重新生成无损母版请用下方命令。

## 复现命令

只示意单文件；两首素材同理，氛围人声第2步不加任何变调处理。

```powershell
# 本项目当前CPU主线（内部走统一gpu2pipe纯CPU数值路径；旧试听附件由更新前的V17 CPU生成）
python -m noodle_stretcher.core.v17 Pop_ORIG.wav pop_v17.flac --ratio 1.2 --pitch 0 --device cpu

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

GitHub仓库README会剥离自定义`<audio>`/`<video>`、相对路径MP4，甚至会把指向`user-attachments`的Markdown/HTML链接强制变成大附件卡片（最小约200px高），不适合做小按钮。因此新增[GitHub Pages试听页](../listening.html)：原生`audio`、两个素材、四个版本按钮，切换时保留播放位置/状态；README的8个**小「▶ 播放」按钮**用`?track=…&v=…&autoplay=1`打开并选中对应版本。若Pages不可用，仍可直接打开本地`docs/listening.html`或`docs/audio/*.mp4`；表头版本名指向对应MP3。

## 怎么听

- **Pop**：可留意鼓点/瞬态起音是否保持力度，有没有拖尾、发糊、周期性重复或金属味；这也是局部周期插值最容易露出取舍的地方。
- **氛围人声**：可留意人声长音的稳定度、气声/齿音、高低频平衡、空间宽度和是否出现颤动或“水下感”。
- 这些是**试听材料，不是“我们更好”的结论**。本项目在×1.2原音高路径做过内部盲听与多版迭代，但不同素材、不同算法取向的听感各有取舍；欢迎带时间点反馈。通用倍率和独立变调支路主要是数值/流程验证，正式主观评价仍需更多试听。
