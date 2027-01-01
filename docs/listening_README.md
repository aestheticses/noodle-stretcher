# 三算法 × 四原文件试听集

生成日期：2027-01-01（Asia/Shanghai）；最后更新：2027-01-01（Asia/Shanghai，交付音频改为 Opus VBR 约 220 kbps + 中英双语页）

试听入口：[中文版](index.html) · [English](index.en.html)。两版共用同一份 `audio/`。

## 结论

- **共 40 个 Opus 试听文件**（Ogg Opus，VBR 约 220 kbps）：4 个原文件 + 3 个算法 × 3 个条件 × 4 首 = 4 + 36 = 40；每首 10 个。交付包内不再放 FLAC；40 个最终 FLAC 作为母版保留在备份与历史记录中，用于客观测量与追溯。
- 3 个算法：**SLCI-TSM 1.5.1 GPU、Tachyon 2.2.1 Demo、Rubber Band 4.0.0 R3**。每首 3 个处理条件：`0.8× 时长且降 2 个半音`、`1.25× 时长`、`2× 时长`。
- 所有 40 个 **FLAC 母版成品**的帧数与目标帧数之差均为 **0**。39 个母版（全部处理文件以及 01/03/04 的原文件）统一为 **−22.805087 LUFS**（静态增益、无压缩、无限幅），真峰值为 **−15.034 至 −4.341 dBTP**；`02_little_windy_forest` 的 `original.flac` 母版保留用户改短后的文件，实测 **−22.850048 LUFS**（比其他母版低约 0.045 LU）。**这些客观读数是 FLAC 母版的读数，不是 Opus 解码后的测量值。**
- 统一目标沿用上一版的 **−22.805086563 LUFS**，不是本次峰值约束的结果。上一版中 `02_little_windy_forest` 的 Tachyon 1.25× 原始读数已到 +0.04 dBTP，当时只能统一到该值；采用减半的 1.25× 后EQ表并重做四首后，峰值安全上限为 **−19.464351257 LUFS**，高于沿用目标，未上调以保持跨版本可比。页面顶部和 `metrics.json` 均保留这些数值。
- **Tachyon 的 0.8× / −2 半音格是“Tachyon + 重采样”混合流程**，不是纯 Tachyon 单步输出。其余 Tachyon 两格（1.25×、2×）为纯时长拉伸、保持音高。
- 四首的 12 个 SLCI-TSM 文件均使用最终联动过渡带与最终 postEQ；**最终表的 1.25× 行已按用户决定把 dB 增益减半，其他六行不变**。postEQ 在核心内、末端音高重采样前施加，按实际核心倍率选表/插值，而不是直接按最终时长比 0.8 选表。
- `index.html`（中文）与 `index.en.html`（English）均无 JavaScript、无盲听功能，两页结构、样式与播放器顺序一致，共用同一组 40 个 `audio/.../*.opus`；深灰底 `#2a2c2f`、正文 12 px、小字 10–11 px、4 首各一个紧凑表格，每个播放器标签明示算法与条件。

## 2027-01-01 更新记录

### 初次更新：02 改短 + 最终过渡带/后EQ 重做

- 用户把交付目录内 `audio/02_little_windy_forest/original.flac` 改短为 **510,329 帧 / 11.572086 秒**（SHA-256 `eac238487d22de2bdf72942f8903d375cae17efe53860fe5860e8c19498d7ef9`）。本轮直接以该文件作为 02 的输入，交付时保留其字节不动；`StretchStudio` 根目录下的完整原源仍为 554,429 帧 / 12.572086 秒，未被修改。
- 四首的 **12 个 SLCI-TSM 文件先全部重做**（当时使用调整前的最终 postEQ 表，SHA-256 `F81B…5D174`）：最终联动过渡带 + 最终 postEQ，12 个输出帧数全部命中目标。该次 1.25× 中间成品保留在 `masters\slci-tsm_posteq_final\` 作为历史记录；**当前发布的四个 1.25× 文件已由下节的减半表重做版替换，不应再使用这批历史中间成品**。
- 为让同一首四个版本时长一致，`02_little_windy_forest` 的 Tachyon 与 Rubber Band 三个条件也按新输入重做（6 个文件）；其他三首的 Tachyon/Rubber Band 未重做。
- 共更新 19 个文件（18 个处理成品 + 1 个 02 原文件副本；后者字节未变），并同步更新 `listen` 镜像、`metrics.json` 和 `logs\source_manifest.json`。其余 21 个文件保持原样。
- 后EQ表只在生成进程内替换 `v20.V20_POSTEQ_TABLE`，未写入生产默认表。最终过渡带联动改动仍在 `noodle-stretcher-gpu` 工作树中，**未提交、未推送**。

### 后续采纳：主路线最终表的 1.25× 行 dB 增益 ×0.5

- 用户确认采用减半的 1.25× 表，替换原来的 1.25× 行。本版把 canonical `analysis\posteq5_20270101\posteq5_tables_final.npz` 及其 CSV 镜像中的 **1.25 行 dB 增益整体 ×0.5**：原范围 −2.905420 / +10.776241 dB → −1.452710 / +5.388121 dB。其余六行、频率轴与倍率轴逐值不变；1.0 仍为零表。表 SHA-256 `F81B9F02D3316F3EDE421B467A9665FE3C8A02BFB4C5105DA288D0995F75D174` → **`3CB3EA29BB22DB24857C577CE9F4DE000822FB2D2BAA53B324CC56E81DA92117`**。执行脚本 `scripts\adopt_posteq125half.py`。
- **四首的 SLCI-TSM 1.25× 已用新表重新生成并替换试听包对应成品**。01/03/04 输入仍是 `input\*.wav`，02 输入是交付目录中用户改短的 `audio\02_little_windy_forest\original.flac`。新 raw 在 `masters\update_final_20270101\slci_125_posteq50\`，等响成品在 `masters\update_final_20270101\slci_125_posteq50_final\`；info JSON 在 `logs\slci_125half_info\`，日志在 `logs\slci_125half_<source_id>.log`；归一化与指标更新脚本为 `scripts\adopt_posteq125half_package.py`。
- 四首 1.25× 最终读数：

| source_id | 帧数 | 核心倍率 | raw LUFS | raw dBTP | 静态增益 dB | 最终 LUFS | 最终 dBTP |
|---|---:|---:|---:|---:|---:|---:|---:|
| `01_symphony_no5_iv` | 799,888 | 1.250000781 | −12.756485 | −0.878069 | −10.048602 | −22.805087 | −10.926671 |
| `02_little_windy_forest` | 637,911 | 1.249999510 | −19.974432 | −3.515534 | −2.830654 | −22.805087 | −6.346188 |
| `03_welcome_to_the_new_world` | 670,429 | 1.250000466 | −14.918474 | +0.053459 | −7.886613 | −22.805087 | −7.833153 |
| `04_love_is_the_answer_2024` | 622,339 | 1.250000502 | −13.680374 | +0.053798 | −9.124713 | −22.805087 | −9.070917 |

- 新表只影响最终主路线表；**其余 36 个试听文件保持上一阶段字节不变**（相对本次更新前的交付备份）。生产默认后EQ表与仓库代码未改，未提交、未推送。此前 01/02 单独候选是把整条最终曲线临时 ×0.5 的试作；正式表只把 1.25 行减半，直接以新表默认生成的 01/02 raw 与候选仅有 float32 LSB 级差异（最大绝对值 <5e-7），**本版正式使用新表直接生成的 raw**。

### 最新：交付音频改为 Opus VBR 约 220 kbps + 中英双语页

- 用户决定不用 FLAC 试听，试听包改为 **VBR 220 kbps 左右的 Opus**，并从当前 40 个成品 FLAC **直接转码**。本轮**没有重新渲染、没有改算法/参数/增益/母版**；FLAC 成品只作为母版保留在备份和工作历史中，继续用于客观测量与复现。
- 编码：PyAV 19.1.0 调用 **libopus**；目标 `bit_rate = 220000`、`vbr = on`、`compression_level = 9`、输出 48 kHz 立体声，输入为 FLAC 解码后的浮点 `flt` 并重采样到 48 kHz。仅生成 Ogg Opus，不添加额外元数据。
- 实测（按解码后音频样本计）：40/40 个文件可独立重新解码，全部为 `opus` / **48 kHz / 双声道**；合计 **17,848,045 bytes（17.02 MiB）**，解码总时长 **651.374 秒**；平均码率 **219.05 kbps**（按总大小/总时长加权 219.21 kbps），逐文件范围 **204.65–232.36 kbps**、中位数 220.80 kbps。VBR 码率随内容浮动，不把“220 kbps”表述为每个文件精确值。
- 逐文件的实际码率、大小、解码样本数、时长与 SHA-256 写入 `metrics.json` 的 `files[].delivery`；原 FLAC 母版的帧数、响度、真峰值、增益与 SHA-256 保留在 `files[].master`。顶层 `delivery` 记录编码参数、统计范围与母版备份位置。
- 中文页保留 `index.html`，新增英文页 `index.en.html`；两页只需语言切换链接，共用一组 40 个 `.opus`。源仓库 `docs` 镜像为 `listening.html` / `listening_en.html`，共用 `docs/audio/<source_id>/*.opus`，源 README 的试听段改为两个公开链接：
  - 中文：`https://aestheticses.github.io/noodle-stretcher/listening.html`
  - English：`https://aestheticses.github.io/noodle-stretcher/listening_en.html`
- 本次改动前完整备份：`F:\DSH\backupfiles\Listening_3Algorithms_4Sources_before_bilingual_opus_20270101_1257`，其中包含改前试听包（含 40 个 FLAC）、旧 `index.html`、`README.md`、`metrics.json`，以及改前的 CPU `README.md`、`docs/listening.html` 和 `docs/audio` 旧文件。

## 文件与目录

交付目录 `Listening_3Algorithms_4Sources` 的结构：

```text
index.html
index.en.html
README.md
metrics.json
audio/
  01_symphony_no5_iv/
    original.opus
    slci-tsm__x0.8_p-2st.opus
    tachyon__x0.8_p-2st.opus
    rubberband-r3__x0.8_p-2st.opus
    slci-tsm__x1.25.opus
    ...
  ...
```

命名规则：

- 原文件：`audio/<source_id>/original.opus`。
- 处理文件：`audio/<source_id>/<algorithm>__<condition>.opus`。
- 算法 token：`slci-tsm`、`tachyon`、`rubberband-r3`。
- 条件 token：`x0.8_p-2st`、`x1.25`、`x2`。
- 页面里的 `<audio src>` 使用相对路径 `audio/.../*.opus`；`metrics.json` 的 `files[].delivery.relpath` 是相对交付目录的权威路径。`files[].master` 保存 FLAC 母版的帧数、测量读数、路径与 SHA-256；其中 `flac_backup_relpath` 是相对本轮备份根目录的路径（以 `Listening_3Algorithms_4Sources/` 开头）。`raw_*` 等字段是母版生成时的溯源信息，不属于交付目录结构。
- 交付包 `audio/` 仅包含 40 个 `.opus` 交付音频；一个原始来源附带的 `.xmp` 元数据侧车文件仍保留，不属于试听音频。FLAC 母版不在交付包内。

4 个原文件的有效输入（01/03/04 取自 `StretchStudio` 根目录，02 取交付目录内用户改短后的副本；根目录下的源文件均**未被修改**）：

| source_id | 有效输入文件 | 帧数 | 时长 |
|---|---|---:|---:|
| `01_symphony_no5_iv` | Symphony no. 5 in Cm, Op. 67 - IV. Allegro - Davis High School Symphony Orchestra.flac | 639,910 | 14.510431 秒 |
| `02_little_windy_forest` | `original.flac` FLAC 母版（用户改短；交付包中为转码后的 `original.opus`，母版在备份与历史记录中） | 510,329 | 11.572086 秒 |
| `03_welcome_to_the_new_world` | AlexBeroza_-_Welcome_to_the_new_world_1.flac | 536,343 | 12.161973 秒 |
| `04_love_is_the_answer_2024` | SiobhanD_-_Love_is_the_answer_(2024_reworked)_1.flac | 497,871 | 11.289592 秒 |

02 的根目录完整原源仍为 554,429 帧 / 12.572086 秒；`logs\source_manifest.json` 同时保留 `original_full_source_sha256` 作为溯源。

## 音频规格与等响处理

- 共享输入：源 FLAC 解码后写为 PCM 24-bit、44.1 kHz、立体声 WAV。
- 算法原始输出：SLCI-TSM 为 FLAC；Tachyon 为 32-bit float WAV；Rubber Band R3 为 PCM 24-bit WAV。Tachyon 的 0.8× / −2 半音格另有重采样后的 PCM 24-bit WAV。
- **交付试听文件全部为 Ogg Opus、48 kHz、立体声**（VBR，libopus complexity 9，目标 220 kbps；实测逐文件 204.65–232.36 kbps、平均 219.05 kbps）。**FLAC 母版全部为 PCM 24-bit、44.1 kHz、立体声**，不在交付包内。
- 响度测量（针对 FLAC 母版）：ITU-R BS.1770-4 综合响度；真峰值用 4× 多相过采样。逐文件母版读数（最终与原始、增益、帧数、SHA-256）在 `metrics.json` 的 `files[].master`；Opus 交付文件的码率、大小、解码时长与 SHA-256 在 `files[].delivery`。**未用 Opus 解码结果做响度/峰值打分。**
- 等响只施加一个全程固定的线性增益，不压缩、不限幅、不做动态处理。
- 目标沿用与本次安全核算：

```text
沿用目标 = -22.805086563 LUFS（上一版在旧原始读数下确定）
本轮峰值安全上限 = min_i( LUFS_i - 1.0 - true_peak_dBTP_i )
                 = -19.464351257 LUFS  > 沿用目标
```

| 项目 | 实测 |
|---|---:|
| 请求目标 | −16.0 LUFS |
| 本轮峰值安全上限 | −19.464351257 LUFS |
| 实际沿用目标 | −22.805086563 LUFS |
| 本轮安全上限瓶颈 | `02_little_windy_forest__slci-tsm__x2`：−20.020 LUFS、−1.556 dBTP |
| 施加的静态增益 | −14.244 至 +1.649 dB（02 用户原文件增益为 0） |
| 39 个统一文件 | −22.805087 LUFS（相对目标偏差 < 0.000001 LU） |
| 02 用户原文件 | −22.850048 LUFS（低 0.045 LU） |
| 40 个 FLAC 母版的综合响度 | −22.850048 至 −22.805087 LUFS |
| 40 个 FLAC 母版的真峰值 | −15.034 至 −4.341 dBTP |
| 40 个原始读数范围 | 综合响度 −24.454 至 −8.562 LUFS；真峰值最高 +0.537 dBTP |

**01/03/04 的原文件是等响副本**：它们的 `original.flac` 是源 FLAC 的样本经 PCM 24-bit 转换并施加静态等响增益后的 FLAC，不是源 FLAC 的字节级复制件。**02 的原文件例外**：保留用户改短后的文件字节，无新增时间/音高处理、无新增增益，因此读数为 −22.850048 LUFS。`StretchStudio` 根目录和源许可记录未改动；若需要未经增益的原始文件，01/03/04 可直接使用根目录源文件，02 的根目录源是改短前的完整长度。

每个源文件的 3 个目标帧数和 9 个处理目标帧数见 `metrics.json` 的 `sources[].targets_frames`；母版成品的 `files[].master.frame_delta_vs_target` 全部为 0。

## Tachyon 的 0.8× / −2 半音混合流程

Tachyon 2.2.1 没有移调参数，只做保持音高的时长拉伸。按用户确认的方案，这一格使用两段处理：

1. Tachyon 先把时长压到  
   `0.8 × 2^(−2/12) = 0.7127189676×` 输入时长（保留音高），输出 32-bit float WAV。
2. 将 Tachyon 预拉伸输出做多相重采样，使时长放大到恰好 `0.8×` 输入时长；采样点被“读慢”，音高随之降低 2 个半音。重采样只改变采样点间隔/时长与音高，**不调用另一套时间拉伸算法**。

实际实现：

- 每首先计算预拉伸目标帧数 `floor(N × 0.8 × 2^(−2/12) + 0.5)`，再以该帧数对应的比例调用 Tachyon（因此 4 首的比例略有不同）。
- 重采样：`scipy.signal.resample_poly(x, up, down, axis=0, window=("kaiser", 10.0))`；`up/down` 由 `Fraction(target_final_frames, pre_resample_frames).limit_denominator(8192)` 取得。
- 4 首实际结果（01/03/04 的 `trim_or_pad_samples` 为 0；02 重采样后比目标多 1 样本，尾端裁 1 样本）：

| source_id | Tachyon 预拉伸比例 | Tachyon 预拉伸帧数 | 重采样 up/down | 最终帧数（=目标） | 实测音高变化 |
|---|---:|---:|---:|---:|---:|
| `01_symphony_no5_iv` | 0.712718976106 | 456,076 | 7021 / 6255 | 511,928 | −2.000000 半音 |
| `02_little_windy_forest` | 0.712718657964 | 363,721 | 8790 / 7831 | 408,263 | −1.999999 半音 |
| `03_welcome_to_the_new_world` | 0.712719285979 | 382,262 | 1989 / 1772 | 429,074 | −1.999976 半音 |
| `04_love_is_the_answer_2024` | 0.712718756465 | 354,842 | 4922 / 4385 | 398,297 | −2.000014 半音 |

- 页面在该单元格明确标注“**Tachyon 时长压缩 + 重采样移调**”；`metrics.json` 的 `method`、`tools.tachyon.x0.8_p-2st_hybrid`、`tool_run_records.tachyon_resample` 均记录该混合流程。
- Tachyon 的 1.25× 与 2× 两格没有重采样，是纯 Tachyon 时长拉伸。

### 440 Hz 测试音验证

初次构建时，工作目录内用 2.000 秒、440 Hz、0.2 峰值的立体声测试音验证 0.8× / −2 半音路径（结果在 `_work/3algorithms_4sources_20270101/validation/pitch_validation.json`，仅作验证，不放入交付）：

| 处理 | 最终帧数 | 峰值频率 | 相对 440 Hz |
|---|---:|---:|---:|
| 测试音原件 | 88,200（2.000 秒） | 440.000 Hz | 0.000 半音 |
| Rubber Band R3 | 70,560（1.600 秒） | 391.995 Hz | −2.000 半音 |
| SLCI-TSM | 70,560（1.600 秒） | 391.992 Hz | −2.0002 半音 |
| Tachyon 预重采样 | 62,862（1.425442 秒） | 440.000 Hz | 0.000 半音 |
| Tachyon + 重采样（最终） | 70,560（1.600 秒） | 391.996 Hz | −2.000 半音 |

期望的降 2 半音频率为 `440 × 2^(−2/12) = 391.995 Hz`。时长检查与音高检查均通过。

## 三套工具与参数

### SLCI-TSM（音乐拉面师傅 GPU 版）

- 版本：`NOODLE STRETCHER GPU CLI 1.5.1`。
- 本地项目：`C:\Users\Mirax\Documents\deepseek-harness\default-workspace\noodle-stretcher-gpu`。工作树含此前对过渡带联动的改动，**未提交、未推送**；生产默认后EQ表未写入。
- 该 GPU 分支公开入口只有一个算法组合：CUDA + V2-frac + `veryslow`（质量优先）；`standard`/`meticulous` 仅兼容别名。
- 本轮由 `scripts\slci_final_worker.py` 调用同一 `v2_frac.process_wav` 入口（等价参数 `--ratio R --pitch P --profile veryslow --device gpu --stereo-mode v2frac`），并在进程内替换 postEQ 表。渲染核心仍使用：

```text
python -m noodle_stretcher input.wav output.flac --ratio R --pitch P --output-format flac --profile veryslow --device gpu --stereo-mode v2frac
```

- 三条件参数：`R=0.8, P=−2`；`R=1.25, P=0`；`R=2, P=0`。原生同时支持时长比例与音高偏移。
- **最终联动过渡带**：令 `r = 目标帧数 / 输入帧数`。`r≤1` 时 `f=0.02`；`r>1` 时 `t=r−1`，`f=0.02+0.06430220975908302×(1−exp(−2.704465208885661×t²))`。各带过渡宽度为 `max(4·d·f, f×相邻较窄带宽)`；`r=1.25` 时 `f≈0.03`，`r=2` 时 `f≈0.08`。
- **最终 postEQ**：表为 `analysis\posteq5_20270101\posteq5_tables_final.npz`（SHA-256 `3CB3EA29BB22DB24857C577CE9F4DE000822FB2D2BAA53B324CC56E81DA92117`），倍率轴 `[0.5, 0.8, 1.0, 1.038, 1.1, 1.25, 2.0]`，1.0 为零表。**2027-01-01 采纳：仅 1.25× 行 dB 增益为调整前的 ×0.5（原 −2.905420/+10.776241 dB → −1.452710/+5.388121 dB），其余六行不变。** `r<1` 在 0.5/0.8/1.0 间按 log2 插值；`1<r≤1.038` 用 1.038 表；`1.038≤r≤2` 在 1.038/1.1/1.25/2 间按 log2 插值；范围外夹取。`scripts\slci_final_worker.py` 默认读取当前 canonical 表；其 `--posteq-scale` 仅作临时曲线缩放试作，不用于本版正式成品。
- **按核心倍率而非最终时长比选表**：`--pitch −2` 时核心把 `N→round(M×2^(−2/12))` 帧，再由末端带限重采样把核心帧数拉到最终 `M` 帧。postEQ 在核心内、重采样之前施加，因此 `0.8× / −2 半音` 应按实际核心倍率（本批约 `0.7127187`，即 0.5 与 0.8 表之间）选表插值，不能直接套 0.8 表。1.25× 与 2× 的条件实际核心倍率分别约 `1.250000`、`2.0`。
- 运行环境：RTX 4060 Ti 16 GB（CUDA 可用）。12 个输出全部帧差 0，核心倍率依次为 01：0.712718976 / 1.250000781 / 2；02：0.712718658 / 1.249999510 / 2；03：0.712717422 / 1.250000466 / 2；04：0.712718756 / 1.250000502 / 2。采用减半表后四首 1.25× 再次直接以新表默认重生成，核心倍率与帧数不变。只保存输出、info JSON 与日志，未记录逐次耗时；上一版的 78.39 秒合计不再作为更新版读数。

### Tachyon Audio Time Stretch

- 版本：官方 **2.2.1 Demo**，MSI 管理解包到工具目录后运行，未做系统安装；可执行文件为 `tats.exe`。
- 命令（PowerShell 直接启动）：`tats.exe <input> -r <ratio> -q 4 -cs 0.0 -v 2 -o <output.wav>`。
- `-q 4` 为最高质量；`-cs 0.0` 为默认 Crisp/Smooth；未显式改动 Transient Mode（默认 Dense）；输出为 32-bit float WAV。Tachyon 没有移调参数。
- Demo 每次输出上限 30 秒；本批最长的 ×2 输出为 Symphony 的 **29.020862 秒**，未触发上限。
- 启动注意：在本机用 Python `subprocess` 启动 `tats.exe` 时，`TempFileManager.createTempFile` / `java.io.File.createTempFile` 报“拒绝访问”，留下 0 字节输出；相同可执行文件和参数由 PowerShell 直接调用则正常。因此批处理拉伸由 PowerShell 执行，Python 只做后续读取、重采样与测量。
- 初次 12 个拉伸输出全部成功，墙钟合计 847.29 秒（单次 35.27–117.84 秒），4 个重采样合计 0.11 秒。本次因 02 变短，只重做了 02 的三个拉伸：35.89 / 68.44 / 89.73 秒，并只重新执行了 02 的重采样（0.029 秒）；其余 9 个拉伸与 3 个重采样未重做。不同批次不合计为统一基准。
- **Demo 限制**：Tachyon Demo 仅限非商业用途、最长输出 30 秒；本交付中 Tachyon 的处理结果受此 Demo 条件约束。

### Rubber Band R3

- 版本：Rubber Band Library **4.0.0**，`rubberband-r3.exe`。使用 R3 / finer 引擎。
- 命令：`rubberband-r3.exe -3 --fine -t <ratio> --pitch <semitones> input output`；其余默认。
- 三条件参数：`-t 0.8 --pitch -2`；`-t 1.25 --pitch 0`；`-t 2 --pitch 0`。原生同时支持时长比例与音高偏移。
- 输出为 PCM 24-bit WAV；12 个输出全部帧差 0。初次 12 次运行墙钟合计 20.22 秒（单次最长 3.49 秒）；本次只重做 02 三条，耗时未单独记录。

> 时间是本机单次墙钟读数，部分运行期间有其他处理并发执行，不是受控基准；不能把耗时当作音质结论。Tachyon 的耗时主要来自其单线程风格的拉伸过程与 Demo 限制，不能仅凭该数字比较算法质量。

## 页面与复验

- `index.html`（中文）与 `index.en.html`（English）均不包含 `<script>`、外部 CDN 或网络请求；无盲听、无隐藏标签。两页的标题、说明、条件标签与页脚已分别本地化，表格结构和 40 个播放器的顺序完全一致，只共用同一组 `audio/.../*.opus`。`docs/listening.html` 与 `docs/listening_en.html` 是仓库镜像，共用 `docs/audio/` 下同一组文件，页脚改指 `listening_README.md` / `listening_metrics.json`。
- 两页顶部均显示文件总数、本次 Opus 转码与母版读数限定、沿用等响目标及 02 原文件的例外、工具版本、SLCI 最终过渡带/postEQ 选表规则、Tachyon 混合格标识；每首底部显示署名、来源页和许可链接；顶部提供中文 / English 无脚本语言切换。
- 排版：`body` 背景 `#2a2c2f`（rgb 42, 44, 47），面板 `#33363a`，正文 `12px`，最大宽度 1180 px；4 首纵向排列。每首原文件占一整行（跨 3 个算法列），下面 3 行 × 3 列为算法处理结果。
- 本轮用 Windows 无头 Edge（159.0.4402.78，`--headless=new`，窗口 1160×1000；自动化播放验证另加 `--autoplay-policy=no-user-gesture-required`，页面本身没有脚本）分别打开四页：**每页 40/40 个 audio 成功载入元数据，0 个错误；`uniqueSrcCount=40`；`hasScriptTag=false`；`externalResourceCount=0`；`clientWidth=scrollWidth=1105`（视口扣除纵向滚动条），无横向溢出**；中文页高度 1266 px、英文页 1282 px。截图与 JSON 在 `validation\page_bilingual_opus_20270101\`（四张 `page_*_opus_20270101.png`、四份 `*.json`）。
- 每页均抽查索引 0 原文件、索引 2 Tachyon 0.8× / −2 半音格、索引 39 最后一个处理文件：三者均成功开始并暂停，`advanced=true`，`currentTime` 前进约 0.39–0.46 秒。页面报告的 `audio.duration` 与 Opus 解码时长逐文件对应，最大绝对差约 **6.5 ms**（Ogg/Opus 容器与解码时间戳取整差异），不是音频内容不同。
- 交付目录与 `docs` 镜像的逐项复核由 `scripts\verify_opus_delivery.py` 执行：包内恰有 40 个 `.opus`、0 个 `.flac`，40/40 的 SHA-256 / 大小与转码清单和 `metrics.json` 的 `files[].delivery` 一致；`docs/audio/<source_id>/` 的 40 个文件与包内逐字节一致；两套页面的 40 个 `src` 唯一、全为 `.opus`、与文件存在性和 40 文件清单一致，中英文页顺序一致；语言切换和页脚相对链接目标存在。包内 README/metrics 与 docs 镜像的 `listening_README.md` / `listening_metrics.json` 也逐字节一致。源仓库 README 含中文、英文两个公开试听链接，旧 `?track=` 试听链接已无。
- 母版核对：本轮改动前 40 个交付 FLAC 与备份逐字节一致（其中包括 02 改短后的原文件），随后才删除交付包内 FLAC 并换入 Opus；`metrics.json` 中 40 个母版的测量字段沿用上一轮实测结果，母版 FLAC 的 SHA-256 与备份文件一致，已在 `files[].master` 保存，可按 `files[].master.flac_backup_relpath` 追溯。本轮**没有重新渲染、没有重测或重算母版的响度/真峰值**，只新增 Opus 的码率、大小、解码时长与 SHA-256。
- 现在交付页不再有 FLAC 可播放文件，建议使用支持 Ogg Opus 的现代桌面浏览器；本次只在 Windows 无头 Edge 上做了自动化验证；音频播放抽查只验证了“可加载、可开始、可暂停”，不是听感测试。两版页面无 JavaScript，语言切换与页脚均使用普通相对链接；公开站点打开时依赖 GitHub Pages 提供静态文件，未从公网 URL 另行复测。
- 本次没有进行主观听感评价；BS.1770 等客观读数针对 FLAC 母版，不等于 Opus 解码后的测量值，也不等于听感或算法优劣结论。

## 来源与许可

| source_id | 署名 | 许可 | 来源页 |
|---|---|---|---|
| `01_symphony_no5_iv` | Ludwig van Beethoven（作曲）；Davis High School Symphony Orchestra（演奏） | [Public Domain Mark 1.0 Universal](https://creativecommons.org/publicdomain/mark/1.0/) | 许可记录未提供来源页 |
| `02_little_windy_forest` | Kyster | [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/) | https://freesound.org/people/Kyster/sounds/99281/ |
| `03_welcome_to_the_new_world` | Alex feat. Jeris | [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/) | https://ccmixter.org/files/AlexBeroza/71377 |
| `04_love_is_the_answer_2024` | Siobhan Dakay feat. Snowflake、Ms. Vybe（Kendra） | [NonCommercial Sampling Plus 1.0](https://creativecommons.org/licenses/nc-sampling+/1.0/) | https://ccmixter.org/files/SiobhanD/69154 |

说明：

- 第 2 首的许可与署名来自 `StretchStudio` 的《音频来源与许可.md》记录；第 3 首说明基于 Jeris feat. Admiral Bob 的版本并含 Admiral Bob《RGFUNK》样本；第 4 首基于 Ms.Vybe《Tha Crash》与 Madam Snowflake《Love Is (Top of my Christmas List)》。具体来源与许可备注见 `metrics.json` 中的 `sources`。
- 第 4 首的许可为旧式 **NonCommercial Sampling Plus 1.0**，仅限非商业使用；不要把它误当作站点页脚的 CC BY-NC 4.0。处理后的音频继续受原素材许可约束；转载或再发布时请保留署名、许可链接与来源页。
- 第 1 首的 Public Domain Mark 1.0 是公有领域标记而不是 CC 许可协议；记录中未核实来源页，若用于公开页面建议补充来源证据。
- Tachyon 输出另有 Demo 版非商业与 30 秒输出限制；本交付不就任何超出上述许可的用途授权。

## 复现与工作文件

- 处理脚本、原始中间输出、日志、验证测试音与工作页在 `C:\Users\Mirax\Documents\deepseek-harness\default-workspace\_work\3algorithms_4sources_20270101`。该目录按约定在交付 7 天后清理；交付目录本身保留。
- 本次新增/使用的关键文件：`scripts\slci_final_worker.py`（最终过渡带工作树 + 进程内最终 postEQ，默认读当前 canonical 表；可临时指定 `--posteq-scale` 做整曲线缩放试作）、`scripts\adopt_posteq125half.py`（只把最终表 1.25 行 ×0.5 并更新 NPZ/CSV）、`scripts\adopt_posteq125half_package.py`（四首新 raw 等响、变换四条 metrics 读数与运行记录）、`scripts\update_listening_posteq.py`（上一阶段 02 改短与初次重做使用，不用于本次四文件替换）、`scripts\verify_listening_update.py`（只读核验三方 40 文件并补齐工作镜像）。当前 1.25× 的 raw 在 `masters\update_final_20270101\slci_125_posteq50\`，等响成品在 `masters\update_final_20270101\slci_125_posteq50_final\`；采用调整前表的上一阶段 12 条 SLCI 中间成品保留在 `masters\slci-tsm_posteq_final\`；02 的 Tachyon/Rubber Band 中间成品在 `masters\update_final_20270101\`；最终 postEQ 表及 CSV 镜像在 `analysis\posteq5_20270101\`。
- 本轮 Opus / 双语页新增脚本：`scripts\convert_opus.py`（从 40 个成品 FLAC 用 PyAV/libopus 转码到 `work\opus\`，写 `work\opus_manifest.json`）、`scripts\update_metrics_opus.py`（在旧 metrics 上拆出 `master` / `delivery` 与顶层 `delivery` 统计）、`scripts\build_bilingual_pages.py`（从备份旧页增量生成包内与 docs 的中英文四份 HTML）、`scripts\validate_page.mjs`（CDP 驱动无头 Edge 检查页面）、`scripts\verify_opus_delivery.py`（只读逐项校验并生成本轮报告）。转码暂存 `work\opus\`，四页浏览器结果和报告在 `validation\page_bilingual_opus_20270101\`。
- 本轮（交付音频改为 Opus + 中英双语页）改动前完整备份：`F:\DSH\backupfiles\Listening_3Algorithms_4Sources_before_bilingual_opus_20270101_1257`，包含改前完整试听包（40 FLAC + 旧 index/README/metrics）、CPU 仓库改前 `README.md`、`docs/listening.html` 与旧 `docs/audio`。本轮没有单独备份整个 `_work`；脚本与工作中间产物均保留在原工作目录。
- 本次（1.25× 减半表采纳）更新前备份：`F:\DSH\backupfiles\Listening_3Algorithms_4Sources_before_posteq125half_20270101_1205`（交付目录 44 文件）与 `F:\DSH\backupfiles\3algorithms_4sources_20270101_work_before_posteq125half_20270101_1205`（旧 `metrics.json`、`index.html`、`README.md`、`scripts\`、`listen\`、`logs\` 与 `table\posteq5_tables_final.npz` / `.csv`）。更早的 02 改短/初次重做前备份 `F:\DSH\backupfiles\Listening_3Algorithms_4Sources_before_slci-posteq-regen_20270101_1135` 与对应 work 备份也保留。
- 本机 Python 写入 `Music` 下的交付目录会被系统拒绝，因此发布与删除交付包内旧 FLAC 用 PowerShell 完成，并在删除前逐文件核对 Opus 与暂存、FLAC 与备份一致；`verify_opus_delivery.py` 只读取交付目录与 docs，校验报告只写 `_work`。重新生成时不要误以为步骤失败，也不要把交付目录改成 Python 可写。
- `metrics.json` 记录每个文件的方法与身份、`files[].master` 的母版帧数/综合响度/真峰值/峰值/RMS/静态增益/SHA-256、`files[].delivery` 的 Opus 码率/大小/解码时长/SHA-256，以及三套工具的版本/参数与运行记录。`files[].master` 的测量值沿用上一轮实测记录（字段改名/分组，数值未重算）；`files[].delivery` 与顶层 `delivery` 是本轮转码与实测写入。复核码率/大小/解码时长/哈希以本轮脚本和实际 Opus 文件为准；复核母版响度等读数以保留的 FLAC 母版实际测量为准。
