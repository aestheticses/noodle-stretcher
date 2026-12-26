# 音乐拉面师傅 · NOODLE STRETCHER

**SLCI-TSM：用局部周期做“加减法”，把音乐拉长、缩短，同时保持音高。**

这是一个**算法优先**的音频时间尺度工作台。核心是 **SLCI-TSM（Subband Local-Cycle Interpolation Time-Scale Modification，子带局部周期插值时间尺度修正）**；PySide6 界面、CPU/GPU 流水线和打包都只是为了让算法可用、可听、跑得快，不是项目的主角。

当前版本：**v0.2.0** · 项目源码许可证：**MPL-2.0** · [下载CPU-only预编译包](https://github.com/aestheticses/noodle-stretcher/releases)

> **v0.2.0 更新（2026-12-26）：主要解决声像发散和音高模糊。**
>
> **声像：左右声道共用同一套时间映射。** 旧版左右声道各自决定在哪里插入、删除周期，两边的时间轴和相位差会逐渐错开，听起来声像变宽、漂移，人声或乐器不再集中在一个稳定位置。V20把同一频带的左右声道放进同一个事件：使用同一个锚点、同样的插入/删除份数和同样长的输出段。左右自然周期不同时，取两者平均作为共同输出长度，再各自做带限缩放后一起放回原位置。这样处理前后左右声道的相位差和时间关系保持一致。
>
> **音高：保留每个频带自己的自然周期。** 旧版在插入时会把副本重采样到频带中心周期对应的长度。真实周期与这个长度不一致时，原波形和副本之间会出现周期错位，表现为音高发虚、模糊，频谱上则是在主峰两侧出现多条边带。V20改为直接复制该频带自己的自然周期，用累计长度误差决定何时插入或删除完整周期；拼接后只做一次很小的整带带限修正，不再逐个事件改变周期。主峰更干净，音高更稳定。
>
> **频带数增加，边界放在半音之间。** 标准版的活动频带从 H46 的 44 个增加到 **87 个**；有限边界按 A4=440 十二平均律的相邻半音几何中点设置（MIDI 的 n+0.5），分频过渡带宽度收窄为相邻较窄带宽的 0.02 倍。频带更多，频谱划分更细；边界落在两个半音之间，常用音不容易正好卡在过渡带边缘，漏到邻带造成的谱线分裂和音色模糊也更少。
>
> **降采样减少计算量。** 核心和 cleanup 按六个采样率区处理，从低频到高频依次为 **8000、9600、12000、16000、24000、48000 Hz**。每个低频区只接收最高频率不超过该区采样率约 0.22 倍的频带，留出足够余量。频带已经被限带在目标 Nyquist 以下，所以降采样可以直接用整数抽帧（每 6、5、4、3、2 个样本取 1 个），不需要再做一次抗混叠重采样；处理完成后，每个大区只升采样一次回原采样率。标准版在本机 test.wav 上的多次测试约为原曲时长的 0.92 倍，Fast 档约再快 2 倍；不同电脑和素材会有差异。
>
> **长音频的内存控制。** CPU版对约47秒以上的输入自动分块处理：一般取45秒输入为一块、相邻块重叠2秒并做等功率交叉淡化；遇到高时长倍率或大幅升调时，按核心/输出工作帧预算自动缩短每块，保证峰值内存不随整首时长线性增长。每块结果顺序写入临时输出文件，全部完成后再统一归一化写出。实测3分钟的真实44.1kHz双声道片段，标准版峰值提交内存约3.5GB；按完整输入与处理块估算，25分钟级整曲约4.5GB，低于6GB。
>
> **听感。** 在流行、人声、器乐等不同曲风的素材上做过盲听对照，整体反馈是声像更稳定、音高更清楚，发虚和漂移减少。盲听是主观判断，不代表每个素材、每种参数都会得到相同结果；试听文件已按 V20 标准版重新生成，见下方试听对照。
>
> v0.2.0 的 CPU 版提供两档：**standard**（87 活动带，默认，高质量）和 **fast**（44 活动带，质量稍低，速度约 2 倍）。界面“质量”下拉框或源码命令行 `--profile standard|fast` 均可选择。本次声像/音高更新在 CPU 的 V20 路径；GPU 路径保持原 V17/H46 实现。
>
> 说明：下文第 2～11 节保留了 v0.1.x 的 V17/H46 算法和测速记录，用来解释基础周期算法与历史对照；v0.2.0 CPU 的实际默认实现是上面的 V20。

---

## 算法：SLCI-TSM

### 0. 一句话与核心直觉

SLCI-TSM 做的事情很直接：**把音乐拉长或缩短，同时尽量保持原来的音高。**

先把声音通过 **FFT 分成许多细频段**——v0.1.x 的 V17/H46 以及 v0.2.0 的 Fast 档每声道是 **44 个 SLCI 活动频段 + 1 条低频互补支路**；v0.2.0 默认 Standard 是 **87 个活动频段 + 1 条极低频支路**（详见顶部 v0.2.0 更新）。每个活动频段都可以单独看成一条随时间起伏的波形；**相邻两个波峰之间的一段波形，我们叫它一个“局部周期”**。

- **想拉长**：原来的周期都保留，只复制出其中几个周期；把复制出来的副本稍微拉长或压短，再插回原位。多出来的时间由这些副本提供。
- **想缩短**：保留大部分周期，均匀地拿掉几个完整的周期，再把剩下的在波峰处接上。时间就变短了。

不同的频段快慢不同，所以各自的“一个周期”长短也不同。按每个频段自己的周期去插、删，就能在改变总长度的同时，尽量保住原来的音高。

```text
拉长：… 一周期 一周期 一周期 [副本] 一周期 一周期 …
                         ↑ 只伸缩副本，原周期不动
缩短：… 一周期 一周期 一周期 一周期 一周期 …
                     └─ 删掉整个周期，在波峰处接上
```

### 试听对照：Pop ×1.2 与 氛围人声 ×1.2

两段真实素材，**保持音高地把时长拉长到1.2倍**。下面每格是一个小的「▶ 播放」按钮，点开进入试听页并自动选中该版本；同一素材的四个版本可在相同播放位置切换 A/B。表头的版本名链接是对应MP3。

#### Pop（22,050 Hz单声道 · 8.632s → 10.359s）

| [原声](docs/audio/pop_original.mp3) | [SLCI-TSM（本项目）](docs/audio/pop_slci_tsm.mp3) | [Rubber Band R3](docs/audio/pop_rubberband_r3.mp3) | [FFmpeg atempo](docs/audio/pop_ffmpeg_atempo.mp3) |
|:---:|:---:|:---:|:---:|
| [▶ 播放](https://aestheticses.github.io/noodle-stretcher/listening.html?track=pop&v=original&autoplay=1) | [▶ 播放](https://aestheticses.github.io/noodle-stretcher/listening.html?track=pop&v=slci_tsm&autoplay=1) | [▶ 播放](https://aestheticses.github.io/noodle-stretcher/listening.html?track=pop&v=rubberband_r3&autoplay=1) | [▶ 播放](https://aestheticses.github.io/noodle-stretcher/listening.html?track=pop&v=ffmpeg_atempo&autoplay=1) |

#### 氛围人声（48,000 Hz双声道 · 26.390s → 31.668s）

| [原声](docs/audio/ambience_vocal_original.mp3) | [SLCI-TSM（本项目）](docs/audio/ambience_vocal_slci_tsm.mp3) | [Rubber Band R3](docs/audio/ambience_vocal_rubberband_r3.mp3) | [FFmpeg atempo](docs/audio/ambience_vocal_ffmpeg_atempo.mp3) |
|:---:|:---:|:---:|:---:|
| [▶ 播放](https://aestheticses.github.io/noodle-stretcher/listening.html?track=ambience_vocal&v=original&autoplay=1) | [▶ 播放](https://aestheticses.github.io/noodle-stretcher/listening.html?track=ambience_vocal&v=slci_tsm&autoplay=1) | [▶ 播放](https://aestheticses.github.io/noodle-stretcher/listening.html?track=ambience_vocal&v=rubberband_r3&autoplay=1) | [▶ 播放](https://aestheticses.github.io/noodle-stretcher/listening.html?track=ambience_vocal&v=ffmpeg_atempo&autoplay=1) |

**试听条件**：三个拉伸结果都到同一目标帧数；四版统一到相同RMS（留少量峰值余量）。试听页播放libmp3lame `-q:a 0` V0 MP3预览（另有AAC 256kbps/H.264小MP4供下载）；都是有损编码，所以不应用这些预览做客观打分。完整规格、统一增益、峰值、SHA256与复现命令见 [docs/audio/README.md](docs/audio/README.md)；原始对齐数据在 [previews.json](docs/audio/previews.json)。

**怎么用**：Pop可重点听鼓点/瞬态起音是否清楚、有没有拖尾或机械重复；氛围人声可听长音的稳定、气声/齿音、空间宽度、是否有颤动/水下感。这里只提供同条件对照，**不替耳朵下“我们全面更好”的结论**；欢迎带具体时间点反馈。后续若做正式盲听/MUSHRA，应使用无损母版而不是这些有损预览。

### 周期插删示意图

![SLCI-TSM：插入周期副本和删除整周期示意](docs/images/slci_cycle_insert_delete.svg)

*上为λ>1插入一个周期副本；下为λ<1删除一个整周期。图为局部周期操作示意，非真实录音波形；PNG版见[这里](docs/images/slci_cycle_insert_delete.png)。*

### 1. 先决定“核心倍率”λ：时长 R 与音高 p 怎样一起工作

用户给的是两个独立参数：

- `R`：最终时长倍率（输出时长 ÷ 输入时长；`>1` 拉长，`<1` 缩短），默认 `1.20`；
- `p`：音高偏移半音数，默认 `0`；目标音高倍率 `S = 2^(p/12)`。

SLCI-TSM 核心本身**只做保持音高的时间伸缩**。设输入帧数 `N`：

```text
最终输出帧数   M = round(R × N)
核心目标帧数   L = round(M × S)
核心倍率       λ = L / N ≈ R × S
```

核心先把 `N` 帧变成 `L` 帧（保持原音高的 SLCI-TSM），最后由**带限多相重采样**把 `L` 帧变回 `M` 帧；重采样速度约为 `L/M ≈ S`，这一步带来音高变化，同时把时长精确落回 `R`。`p=0`（`L=M`）时自动跳过末端重采样。

几个例子：

| 用户意图 | R | p | S | 核心 λ | 发生什么 |
|---|---:|---:|---:|---:|---|
| 拉长1.5倍、不变调 | 1.5 | 0 | 1.0 | 1.50 | 核心插入周期到1.5N帧，结束 |
| 时长不变、升八度 | 1.0 | +12 | 2.0 | 2.00 | 核心先拉长2倍→带限重采样压回N帧 |
| 拉长2倍、降八度 | 2.0 | −12 | 0.5 | 1.00 | 核心不动→带限重采样把N帧变2N帧 |
| 拉长1.5倍、升3.2半音 | 1.5 | +3.2 | ≈1.203 | ≈1.805 | 核心拉1.805倍→重采样落到1.5N帧 |

输入采样率通常直接使用；当前统一引擎的频带边界固定按48 kHz H46底表定义，不随输入 `fs` 重建；cleanup与后EQ的滤波器仍按实际 `fs` 计算。时间伸缩不做输入/输出重采样；只有**输入 `fs < 44100 Hz` 且目标 `p > 0`（向上升调）** 时先把输入带限上采样到48000 Hz，之后全程在48000 Hz运算与输出。单声道不经混合处理，多声道逐声道独立处理（1–2声道走统一CPU路径，>2声道保留旧串行路径）。

### 2. 分带：统一的 H46 合并频带与“互补高通之差”分解

时间操作前，先把每个声道分成多个频带。**当前 CPU 主线（1–2 声道）与默认 GPU 路径 `gpu2pipe` 使用同一张固定频带表**，统一入口是 `gpu/gpu2pipe.py` 的 `_fixed_band_edges()`：

- 底表是固定 48 kHz 的 H46 混合密度边界：`20–5120 Hz` 用较稀疏的 28 带（原 S41 边界，密度 0.50），`5120 Hz–Nyquist` 用更密的 18 带（原 C55 边界，密度 0.70）。这个低频/中频较疏、高频较密的折中来自多轮听测，不是按等带宽切分。
- 在底表上删除内部边界 **20 Hz** 和 **40 Hz**，并把最高带上界写成 `+∞`（实际只到输入 Nyquist）。结果有 **46 条边界、45 段 = 44 条 SLCI 活动带 + 1 条低频线性支路**，日志为 `H46-merged edges=46 active=44 cut=27`。CPU 与 GPU 对同一带表运算，不再各自一套频段数。
- **0–28.284 Hz：并不是不处理，而是不做 SLCI。** 它由 `low = x − z_first` 提取成一条互补低频支路，只按时间做**线性插值（重采样）**；不做峰检测、周期插删、cleanup、单带RMS和静态后EQ。事件中的 `cleanup=False`、`rms=False`、`post_eq=False` 正是指这条支路。
- **28.284–56.568 Hz：合并为一条活动带**，由原来的 `[28.284,40]` 与 `[40,56.568]` 两带合成；它和其余 `56.568 Hz–最高带` 一起参与 SLCI。
- **最高带 `[22170.25 Hz, +∞)` 仍然经过 cleanup**，不是跳过：`_cleanup_sos_and_edge()` 对最高带只做4阶 Butterworth 高通（不是带通），margin 按固定48k最高带的名义宽度计算；如果输入 Nyquist 还没到这个高通边界，该带恒为零，才不滤波。最低的 0–28.284 Hz 线性支路才是明确不做 cleanup 的那一条。

设完整声道信号做一次 `X = rfft(x)`。对每条带边界定义平滑的互补高通掩码 `h_k(f)`；第 `k` 带在频域是 `m_k = h_k − h_{k+1}`。直接算两条irfft也能做，但利用FFT线性性可写成望远镜求和：

```text
z_k = irfft(X · h_k)
band_k = irfft(X · (h_k − h_{k+1})) = z_k − z_{k+1}
```

因此顺序滚动时，**同一边界的 `z_k` 只算一次、相邻两带共用**：高频窄带的掩码过渡宽度取 `max(4·df, 0.10×相邻较窄带宽)`，互补掩码在完整分解中相加能恢复原信号。这里统一带表的低频支路 `x − z_first` 与所有活动带之和 `z_first` 相加也恒等于 `x`；区别只是极低频支路随后走线性时间插值，不进入 SLCI。这个恒等式既是分解方式，也是后面的提速来源之一。

### 3. 每个子带怎样找局部周期

对每个带的反变换时域信号 `x_k[n]`：

1. 用局部极大值检测找出相邻峰值位置 `p_0 < p_1 < …`（`scipy.signal.find_peaks`）；
2. 定义第 `j` 个峰间周期长度为 `c_j = p_{j+1} − p_j`（样点数，随局部频率/相位自然变化）；
3. 第一个峰之前的前缀原样保留，最后一个峰之后的尾部另外处理；
4. 若一个带里没有足够多的峰（插入需要至少2个峰，删除需要至少3个），该带不能强行按周期插删，退化为**整带带限重采样**到目标帧数。

所以“一个周期”始终是某个子带里的一段真实波形，而不是一个固定的窗函数或一个节拍单位。定子带、找峰、切周期都在原始子带域完成；周期之间的插删不会直接改写其它子带的样点。

### 4. 拉长 λ > 1：原周期不动，只插入一个重采样副本

**V17金标准路径（R=1.2、pitch=0）** 做得更克制：

- 按约 `0.20 s` 的原始跨度把峰间周期分成若干组，每组包含 `5` 的整数倍个周期；`k` 个块，每块是5个连续原周期 `c0…c4`；
- 每块5个原周期**全部原样保留**；在这5个周期中选择第3个（`c2`，图中从1数起标成`c3`）复制一份，**只把这份副本单独线性重采样到长度 `D_b`**（`D_b` 是该块新增的样点数），插在原第3周期之后；
- 每个5周期块变成“5个原周期 + 1个副本”。各块副本长度用**最大余数法**按块长分配，使整组输出总长精确等于 `round(1.2 × 原始总长)`；整数样点的总和不允许跑偏，否则会跑调或时长漂移；
- 5个原周期的样点位置只是被后续插入整体后移，值本身不变。副本不是“把原周期拉伸后替换”，也不是把整段波形拉伸；它只是一份额外新增的、长度约为一个局部周期的副本。

**通用 λ > 1 路径**（R不是1.2，或R×S>1的一般情形）把同一思想推广到任意倍率：

```text
额外样点 extra = target − N
估计副本数 C ≈ round(extra × 周期数 / 峰间总跨度)
在周期索引上等距选 C 个周期：
    j_k = floor((k + 0.5) × 周期数 / C),  k=0…C−1
副本长度 D_k 按所选周期的长度 c_{j_k} 加权分配（每份至少1样点）：
    Σ D_k = extra
把第 j_k 个周期重采样到 D_k 个样点，接在该周期之后
```

倍率越大，`C` 越多；同一周期可以被选中多次（一个周期插多份副本）。原周期保持自己的样点，只有新增副本被重采样。所有陪集/副本和原始样点的目标位置由累计插入长度决定，所以边界前后的相位从峰处继续，不需要 STFT 相位推进。

### 5. 缩短 λ < 1：删掉整周期，不把插入公式“取负”

缩短是独立分支，不是把拉长的副本长度设成负数：

1. 需要删掉的样点数 `need = N − target`；
2. 以 `need × 周期数 / 峰间总跨度` 估计要删的整周期数，在周期索引上分层均匀抽取若干完整周期；每层带固定随机种子，结果可复现；
3. 对选中/未选中的周期做交换微调，让被删周期长度之和尽量接近 `need`；
4. 保留的周期按原顺序、原样点接续（在相邻峰处拼接）。删后自然长度与目标通常还差若干整数样点，这一极小余数由**带限多相重采样**补齐到精确目标帧数；
5. 若峰太少（<3）或退化，则同样改为整带带限重采样，而不是硬删半个周期。

因此缩短时每条子带的总时长会自然变短；余数重采样只吸收整数取整/分配误差，不承担主要时长变化。

### 6. 周期操作之后：cleanup、相干相加、RMS 与静态后EQ

局部插删周期会让子带波形带外泄漏/产生周期边界伪影，所以每条带按原顺序做收尾：

- **逐带零相位cleanup（44 条SLCI活动带）**：4阶 Butterworth 的幅频平方 `|H_sos(e^jw)|²`，通带在原带边界两侧各外扩 `0.25 × 带宽`。当前 CPU 主线与默认 GPU 路径采用同一频域口径：两端做奇镜像延拓、补零到2的幂，在频域乘零相位响应后逆变换裁回原长；CPU用NumPy float32 FFT，GPU用cuFFT float32，增益系数仍用float64复数多项式计算。CPU和GPU的全部44条活动带都走此步（最高带只做高通）；0–28.284 Hz 线性支路不做cleanup。
- **逐带能量校正**：每条活动带先记录拉伸前的输入均方 `pin`，cleanup后再计算 `pout`，以 `sqrt(pin/pout)` 作为带增益并限制在 ±12 dB 内，再进入相加。这样各带伸缩后的能量回到各自输入水平，而不是只靠一个全局RMS盖住。
- **相加与RMS恢复**：所有活动带按同一目标帧数对齐后相加；该活动带合成支路恢复到输入该声道的RMS。
- **静态后EQ**：用一张离线标定的 `4097` 点增益表（0–24 kHz，仅非负dB，最大约 `+6.73 dB`，主要在约4.2 kHz附近），做零相位FFT幅度均衡，抬回白噪声响应里由分带/cleanup形成的频带边界小谷。当前 CPU 与 GPU 同为 float32 频域EQ（RMS用float64计算），均衡后再恢复一次RMS。
- **峰值保护**：若整段峰值 `> 1`，所有声道所有样点乘同一增益归一到0 dBFS，然后写 FLAC PCM24；否则保持原电平。声道间的相对比例不改变。

所以最终输出不是某一个带的“听感”，而是多条处理后带的相干叠加：**当前 CPU 与默认 GPU 同为44条经过cleanup的SLCI活动带，加1条0–28.284 Hz线性时间插值支路**。两条路共用带表、计划与cleanup/EQ数值口径；由于CPU FFT与cuFFT的末位舍入不同，FLAC字节不承诺完全一致，实测差异见“加速优化”一节。**局部周期决定怎么伸缩，cleanup/EQ决定伸缩后各带怎样重新合成。**

### 7. 它与其它时间伸缩方法的区别

| 方法 | 核心操作 | 典型特点 |
|---|---|---|
| 普通重采样/变速 | 改变播放速率 | 时长和音高绑定，不能单独变调/保调 |
| STFT 相位声码器 | 帧间相位推进、重排频谱帧 | 成熟、保音高；瞬态易涂抹，持续音可能出现相位感/“水下感” |
| WSOLA/OLA类 | 在波形中寻找相似帧后重叠相加 | 语音常用；固定窗与相似度搜索决定折中，大伸缩可能重复/拖尾 |
| **SLCI-TSM（本项目）** | **子带内选局部峰间整周期；原周期保留，只重采样插入的副本或删除整周期；逐带cleanup/EQ** | 原始周期样点不被重采样；周期局部自适应；代价是逐带找峰/滤波，计算量较大，非周期强的噪声/打击子带会退回重采样 |

SLCI-TSM不是“想当然把波形拉长”。它的取舍是明确的：**尽量保留已有周期的样点，把时长变化集中到新增的局部副本或选中的整周期删除上**，再用带级cleanup和标定EQ偿还频域代价。

### 8. 设计取舍与验证状态（不要忽略）

- **H46频带、每5周期插第3周期副本的V17路径**在 `R=1.2、pitch=0` 经过多轮内部听测/盲听迭代；具体的频带数量与边界来自这些听测的折中，不是从单一客观指标推导出来的。
- 通用 `λ>1`、`λ<1` 分支与独立变调使用同族插入/删除机制，已完成数值、帧计划、多采样率与界面/打包流程验证；但**没有把“所有倍率/所有音高、所有曲风都优于其它算法”作为已验证结论**。不同算法各有取向，请以下面试听素材和自己的素材为准。
- 原周期“保留样点”不等于数学无损：cleanup、后EQ与最后峰值归一仍会改变波形；对强非周期/瞬态信号，周期峰的含义会变弱，此时阈值退化到带限重采样是刻意保留的退路。
- 算法是确定性的（删除位置的固定种子随机只用于复现）；没有使用机器学习模型/外部云端服务。输入音频只在本机处理。

### 9. 把整条链路串起来：伪代码与一个具体走例

忽略输入条件的低采样率上采；下面是当前统一 CPU/GPU 路径、`R=1.2、pitch=0` 主干（`λ≠1`）的压缩伪代码：

```text
process(x[N], fs, R, p):
    M = round(R*N)                       # 最终输出帧数
    S = 2^(p/12); L = round(M*S)         # 核心帧数
    λ = L/N                              # 核心倍率≈R*S
    if λ != 1:
        edges = _fixed_band_edges()      # H46合并：44活动带 + 极低频支路
        X = rfft(x); z_1 = irfft(X * h_1)
        low = x - z_1
        low_y = linear_time_resample(low, N -> L)  # 不做SLCI/cleanup/RMS/EQ
        y = zeros(L)
        for k in 1..44:
            band = z_k - z_{k+1}
            pin = mean(band * band)                  # 拉伸前输入带功率
            stretched = stretch_band(band, fs, λ)    # 插入/删除局部周期
            cleaned = cleanup_fft(stretched, edges[k], edges[k+1])  # float32频域|H|²
            pout = mean(float64(cleaned)^2)
            y += cleaned * clamp(sqrt(pin/pout), -12dB, +12dB)
        y *= rms(x) / rms(y)             # 活动带合成支路恢复声道RMS
        y = post_eq_float32(y)           # float32频域静态谷补偿，再保持RMS
    else:
        y, low_y = split_at_first_boundary(x)  # 核心倍率=1：只在高/低支路分别重采样
    if L != M:
        y = bandlimited_resample(y, L -> M)       # 独立变调在这里发生
        low_y = bandlimited_resample(low_y, L -> M)
        y *= rms(x) / rms(y)                      # 只恢复活动带支路RMS
    y += low_y                           # 低频支路最后相加，不参与RMS/EQ
    if max(|y|) > 1: y *= 1/max(|y|)       # 整段统一归一，避免削波
    write_FLAC_PCM24(y); return y
```

拿试听里的《氛围人声》做一次数字走例（帧数计算对当前路径成立；试听页里的MP3现为V20标准版重新生成的输出，下面的周期/分组说明仍按v0.1.x的V17示例讲基础原理）：输入是 `N=1,266,728` 帧、48,000Hz、双声道、26.390s；要 `R=1.2、p=0`，于是

```text
M = round(1.2 × 1,266,728) = round(1,520,073.6) = 1,520,074 帧
S = 1，L = M，λ = 1.2
```

当前统一路径每个声道在H46-merged下是44条SLCI活动带加1条0–28.284Hz低频线性插值支路，双声道共88条活动带和2条低频支路；活动带各自找峰、各自走插入路径。以48kHz、V17金标准为例，分组目标约0.20s=9,600帧原始跨度；每组取接近该跨度的5的倍数个周期，每5周期块原样保留5个周期并插入1份第3周期的重采样副本。最终双声道都精确对齐到1,520,074帧（31.668s）；经逐带cleanup、逐带能量校正、相加、RMS恢复、静态后EQ，再与低频支路相加；因为整段峰值超过1，最后按所有声道共享的增益归一到0 dBFS并写FLAC PCM24。

### 10. 想读/改代码，从哪里进

当前统一 CPU 主线的实现入口在 [`src/noodle_stretcher/gpu/gpu2pipe.py`](src/noodle_stretcher/gpu/gpu2pipe.py)：`process_wav(device="cpu")`（1–2 声道）会转到 `process_wav_cpu_gpu_style()`，以纯 CPU 运行 `decomp_mode="fused2"` 的 tiled 参考路径，不需要torch/CUDA。`src/noodle_stretcher/core/v17.py` 保留帧计划、周期操作基础函数与 >2 声道兼容的旧串行路径。想读/改统一路径，按下面这张表：

| 你要看的步骤 | 函数/常量 | 作用 |
|---|---|---|
| 时长/音高 → 帧计划 | `v17.plan_controls()`、`ControlPlan` | `M`、`L`、`S`、`λ`、实际音高音分、整数帧保护 |
| 统一H46-merged带表 | `gpu2pipe._fixed_band_edges()`、`v17.band_transition_widths()`、`v17._highpass_mask()` | 固定48k H46底表，删20/40Hz边界，44活动带+低频支路；CPU/GPU共用 |
| 分带与极低频支路 | `gpu2pipe._front_task()`（CPU）、`_gpu_front_task()`（GPU） | `z_k`滚动、`band_k=z_k−z_{k+1}`；`low=x−z_first`只做线性时间插值 |
| 找峰计划/渲染 | `_plan_v17_payloads()`、`_render_tile()`（CPU）、`_render_v17_gpu()`（GPU） | 5周期组、第3周期副本与最大余数法；CPU与GPU同计划，渲染精度由各自后端决定 |
| 通用λ>1 / λ<1 | `_plan_insert_payloads()`、`_plan_delete_payloads()`、`_render_tile()` / `_render_tile_gpu()` | 均匀选周期、副本重采样、分层选整周期、余数带限重采样 |
| cleanup | `_fft_cleanup_cpu()`、`_fft_cleanup_gpu()`、`_cleanup_sos_and_edge()` | 4阶Butterworth幅频平方的零相位频域清理，CPU用float32 NumPy FFT，GPU用cuFFT |
| 后EQ | `_apply_power_equalizer_cpu_gpu_style()`、`_apply_power_equalizer_gpu()`、`v17.load_eq_table()` | 标定谷补偿；CPU与GPU同表、同float32频域口径 |
| 整文件入口 | `v17.process_wav()` → `gpu2pipe.process_wav_cpu_gpu_style()` / `process_wav_lab()` | 读格式、上采条件、帧计划、独立变调与FLAC PCM24写出 |

`core/long_cuts.py`只负责GPU外层长文件的分段位置，不参与单段SLCI数学；`ui/studio.py`只负责收集参数、显示状态与动效，不改变算法。想复现上面的数学走例，CPU最短路径仍是调用`process_wav(input, output, ratio=1.2, pitch_semitones=0, device="cpu")`；它会自动进入当前统一的纯CPU管线。`v17.stretch_signal()`等旧串行函数保留给多声道兼容和历史对照，不再承担1–2声道的正式CPU主线。

### 11. 默认算法参数速查（H46 / V17，48kHz）

| 参数 | 默认值 | 含义/影响 |
|---|---|---|
| H46底表低频/中频带密度 | `0.50`（S41边界） | 固定48k底表中原28带；删20/40Hz边界后，`<5120Hz`还剩26条SLCI活动带，另有0–28.284Hz线性支路（不参与SLCI） |
| H46底表高频带密度 | `0.70`（C55边界） | `≥5120Hz`共18条SLCI活动带；更高频带密度保留更多谱细节；加上低频26带，共44条活动带 |
| 极低频支路（CPU/GPU同为） | `0–28.284Hz` | 由`low=x−z_first`提取，只做线性时间插值；不做峰检测、周期插删、cleanup、单带RMS/后EQ |
| V17分组目标原跨度 | `0.20 s` | 选接近该跨度的5的整数倍周期，避免局部长度过短/过长 |
| V17金标准 | `R=1.2, pitch=0` | 每5个原周期保留全部原样样点，只插第3周期的重采样副本 |
| cleanup滤波器 | 4阶Butterworth幅频平方，外扩`0.25×带宽` | 零相位频域清理；CPU用float32 NumPy FFT，GPU用cuFFT，增益构造用float64 |
| 逐带能量校正 | `sqrt(pin/pout)`，限幅±12dB | cleanup后用输入带功率`pin`校正输出带功率`pout`，再相加 |
| 掩码过渡宽度 | `max(4·df, 0.10×相邻较窄带宽)` | 平滑互补分带，避免硬切带边产生振铃 |
| 后EQ表 | 4097点，0–24kHz，非负dB（最大≈`+6.73dB`） | float32频域均衡；只抬白噪声响应标定的带边谷，RMS用float64计算并在均衡后再恢复 |
| 输出/峰值 | FLAC PCM24；`pre_peak>1`时全段同一增益归一到0dBFS | 不引入声道间电平偏移；不经过有损编码 |

这些常量集中在`v17.py`顶部（`DENSITY_SCALE`、`TARGET_BATCH_SECONDS`、`CLEANUP_MARGIN_RATIO`、`H46_*`、`INPUT_UPSAMPLE_*`）；它们不是“好看的名字”，而是直接改变带数、周期分组和清理边界的算法参数。统一带表由`gpu/gpu2pipe.py`的`MERGED_EDGE_INDICES=(1,3)`与`_fixed_band_edges()`唯一定义，CPU主线与默认GPU路径都调用它。修改前应先读第8节的验证状态并重新做数值/听感验证。

---

## 加速优化（次要：让算法跑得动的工程实现）

算法是主体，加速只是把同一套SLCI-TSM送到CPU/GPU上跑。**下列耗时是在本机同一首《氛围人声》（26.39s、48kHz双声道、R=1.2、pitch=0、输出FLAC PCM24）上的完整墙钟**，包含 Python 启动、读文件、处理、写文件；三轮交替运行取平均（2026-12-25，CPU统一路径改完后重测）：

| 实现方式 | 三轮墙钟（秒） | 平均（秒） | 耗时 ÷ 音频时长 ↓ |
|---|---:|---:|---:|
| **CPU统一路径（当前源码，纯CPU tiled参考）** | 32.819 / 32.826 / 32.907 | **32.851** | **1.24×** |
| **GPU默认路径（当前源码，gpu2pipe）** | 15.235 / 15.330 / 14.194 | **14.920** | **0.57×** |

**数值越小越好**；`<1`表示比素材播放更快（实时率<1）。上表是 v0.1.x 的 V17 历史测速：GPU 平均14.92秒处理完26.39秒音频（约0.57×），CPU统一路径平均32.85秒（约1.24×）。v0.2.0 CPU 已改用 V20，实测速度见顶部更新说明。本机：Intel i5-12600KF（10核16线程）、31.8GB RAM、NVIDIA RTX 4060 Ti 16GB、Windows 64位；这是单机单素材实测，**不是所有电脑/所有曲风的保证值**。

- **CPU统一路径（1–2声道）**：`v17.process_wav(device="cpu")` 转到 `gpu2pipe.process_wav_cpu_gpu_style()`，以 `decomp_mode="fused2"` 在纯CPU上运行新式 tiled 管线。它不导入torch/CUDA；分带用GPU同表的固定H46-merged边界；cleanup与后EQ用与GPU同式的float32频域算法；逐带能量校正、累加、RMS与峰值处理保持float64。
- **GPU默认路径**：`gpu2pipe`：2个合并的“前置+分解”worker（每声道1个）→ 6个GPU tile worker（15秒分块）→ 2个合成worker（每声道1个，负责cleanup/累加/后EQ）。前置/分解的FFT和带间累加保持float64（压到float32会严重失真），tile渲染/cleanup/EQ用float32，RMS/汇总仍float64；cleanup增益缓存、GPU内累加、批处理与分段复用减少同步/显存开销。
- **CPU与GPU数值对拍**：当前源码在同一26.39s输入上，CPU与GPU各轮内部FLAC SHA256均稳定复现。CPU与GPU之间不再有频带表或cleanup算法的差异，仅剩CPU FFT与cuFFT、GPU归约/累加顺序造成的浮点末位差：实测最大绝对样点差 `9.54e-7`、RMS差 `1.41e-7`、相关系数 `0.99999999999973`，PCM24 最大差8个LSB。3s合成音频、36s真实音频、R=1.5、R=1.0/p=+2 等对拍也均为 float32 舍入量级。因此应表述为**同数值口径、浮点误差内一致**，不宣称逐字节相同。旧CPU路径（另一种实现）与GPU的显著差异已不适用于当前源码。
- **长文件**：`auto`模式下若整首全长处理预计超显存，会先在低响度位置找零交叉剪口（首目标120s，之后递推），20ms等功率交叉淡化；每段可独立子进程释放CUDA上下文。分段结果与“整首一次处理”**不是逐样点等价**（各段cleanup/EQ边界、逐段RMS不同），已在限制中说明。

---

## 功能与操作

- **时长拉伸**：倍率>1变长、<1变短；**独立音高**按半音偏移（可小数），与时长互不干扰。
- **输入**：WAV、FLAC、MP3、OGG、M4A；支持拖放/多文件队列批量处理。
- **输出**：FLAC PCM24（默认/无损）；Opus 220kbps VBR（libopus c9，48kHz，24-bit TPDF dither，仅输入fs<88.2kHz可选）；AAC纯质量VBR q3（FFmpeg原生，实际码率随内容变化）。
- **本地离线**：音频不上传；输出目录自选；开始前有磁盘空间预估（峰值需求×1.10）；写前冒烟检查输出路径。
- **进度与中断**：真实阶段进度、完成/失败恢复界面。
- **果冻动效**：点击开始后整窗抓图投影成对称梯形，底边固定；顶层进度条实时重绘并随界面伸缩；运行中只有形变后的“终止”区域可点。CPU模式包络周期9.6s、晃动1.2s；**选GPU模式时两者减半为4.8s/0.6s**；始终由同一正弦包络驱动（相位0.75起步、t=0包络为0、振幅0.26）。`NOODLE_STRETCHER_JELLY=0` 可关闭。

### 下载预编译包（Windows x64，免安装）

前往 [GitHub Releases](https://github.com/aestheticses/noodle-stretcher/releases) 下载 **v0.2.0 CPU-only预编译包**（Windows x64，约291MiB解压后体积）：

`stretch_studio_V20_CPU_20261226` 发布目录（zip文件名以Release附件为准）

1. 解压到有写权限的目录；
2. 保持 `音乐拉面师傅_CPU.exe` 与 `_internal` 同目录；
3. 双击 `音乐拉面师傅_CPU.exe`。

下载版**只含CPU路径**：不带PyTorch/CUDA/cuDNN，不需要Python，GPU按钮被禁用并提示原因；不能通过CPU包开启GPU。exe目前未做代码签名，SmartScreen可能提示“未知发布者”，请确认来自本仓库Release。

### 从源码运行GPU加速

GPU版不提供预编译下载（全量包约4.3GB，并涉及NVIDIA CUDA/cuDNN专有组件）。需要NVIDIA GPU、支持CUDA 12.8的驱动、Python 3.10+（本版在3.12.14验证）；本版验证过的PyTorch是 `torch==2.11.0+cu128`（以PyTorch官网安装选择器为准）。

```powershell
git clone https://github.com/aestheticses/noodle-stretcher.git
cd noodle-stretcher

python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -U pip
.\.venv\Scripts\python.exe -m pip install -e ".[ui]"

# 按 PyTorch 官网选择 CUDA 版本；本版验证过的组合：
.\.venv\Scripts\python.exe -m pip install torch==2.11.0+cu128 --index-url https://download.pytorch.org/whl/cu128

.\.venv\Scripts\python.exe -m noodle_stretcher
```

源码模式默认选GPU；没有CUDA版PyTorch时可切CPU，或设 `$env:NOODLE_STRETCHER_CPU_ONLY="1"` 以CPU-only界面启动。自行打包GPU exe：

```powershell
.\.venv\Scripts\python.exe -m pip install pyinstaller
.\.venv\Scripts\python.exe -m PyInstaller --noconfirm --clean packaging\noodle_stretcher.spec
# 产物：dist\音乐拉面师傅\  （onedir，含_internal，约4.29GiB）
```

CPU-only发布包由 `packaging\noodle_stretcher_cpu.spec` 构建（排除了torch/CUDA）。详见[打包说明](packaging/README.md)。

### 命令行

```powershell
# 当前CPU统一路径（1–2声道；内部转到gpu2pipe纯CPU数值路径）
python -m noodle_stretcher.core.v17 input.wav output.flac --ratio 1.2 --pitch 0 --device cpu

# 当前GPU路径（gpu2pipe）
python -m noodle_stretcher.gpu.gpu2pipe input.flac output.flac `
  --ratio 1.1034 --pitch 1.0 --decomp-mode gpu2pipe --output-format flac

# 可选 --output-format opus / aac；--pitch单位是半音；--ratio是输出时长/输入时长
# 旧的torch GPU分支：python -m noodle_stretcher.core.v17 ... --device gpu
```

实际参数以 `--help` 为准。UI子进程也走同样的模块入口。

### 目录结构

```text
src/noodle_stretcher/
  core/v17.py             CPU入口、帧计划、周期操作基础函数（>2声道保留旧串行路径）
  core/long_cuts.py       长文件低响度剪口规划
  gpu/gpu2pipe.py         统一H46合并带表；CPU纯NumPy参考与GPU 2+6+2流水线
  gpu/long_mode.py         分段、等功率交叉淡化、流式拼接
  export/audio.py         Opus/AAC直出编码
  ui/studio.py            PySide6界面、果冻动效
tools/                    研发阶段诊断与历史实验（不属正常运行路径）
docs/audio/               试听MP3、试听说明、previews.json
docs/images/              算法示意图（SVG/PNG）
packaging/                PyInstaller GPU/CPU spec、CPU-only runtime hook
tests/                    轻量回归测试
licenses/                 第三方许可全文/SBOM
```

## 已知限制

- **高倍率GPU显存风险（时长倍率4×，现行版暂未修复）**：外层长文件分段只按输入侧时长切段，输入段不会因为输出倍率变大而缩短；现有显存预检也按输入帧数估算，没有按放大后的输出工作集收紧。指定**4×**时长时，单个外层段的输出可达约**8分钟（480秒，48kHz约2304万帧）**。按当前GPU路径的显存经验模型外推到这一输出规模，峰值需求约**24GiB**（这是模型估算，不是实测峰值；会受曲目、分段位置、驱动与缓存等影响）。这已超过16GB显卡的物理显存，实际运行可能显存不足/OOM。**现行版本暂未修复该问题**，不要把“自动分段”当作高倍率长文件的安全保证；处理此类素材前请先评估显存，并保留原始文件。
- 当前预编译Release是**CPU-only、Windows x64**；GPU需自行从源码安装/构建。v0.2.0 CPU预编译包已经包含V20的standard/fast两档；上文加速表的32.85秒是v0.1.x的V17历史数据，不是v0.2.0的V20测速。
- 新版`gpu2pipe`默认覆盖**双声道、采样率≥44.1kHz、时长倍率≥1**；其他配置由界面回退旧后端。
- 当前统一CPU路径支持1–2声道（与默认GPU路径的声道范围一致，且额外支持单声道、任意倍率/变调）；>2声道暂回退到旧的串行CPU路径（原46带算法），尚未统一。GPU的极低频线性支路与CPU一样不做cleanup/EQ。
- `R=1.2、pitch=0` 是听测最多的金标准路径；通用倍率/变调支路经数值与流程验证，但不对所有素材/参数承诺同等听感优势。
- Opus只允许输入采样率<88.2kHz；AAC纯质量VBR q3为FFmpeg实验性模式，实际码率不固定，请试听验收。
- 长文件分段做20ms等功率交叉淡化，使用了逐段RMS/全长FFT，与“整首一次处理”**不是逐样点等价**；极短素材的实际音高/时长受整数帧取整影响更大。
- CPU与GPU现在共用带表和cleanup/EQ数值口径；由于CPU FFT与cuFFT的末位舍入，PCM24仍可能有个位LSB差异，不承诺逐字节一致（实测差异见加速章节）。GPU失败不会偷偷回退CPU，界面会明确报错。
- v0.2.0仍在持续改进，算法/接口可能继续调整；原始素材请自行备份。

## 许可与第三方

**本项目原创源代码与打包配置以 Mozilla Public License 2.0（MPL-2.0）发布**，见[LICENSE](LICENSE)。MPL-2.0是文件级 copyleft：对本项目许可文件上的修改需继续以MPL-2.0公开；它可与许可不同的组件组合，但那些组件仍适用自己的许可。

- 第三方许可通知：[THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)
- 精确版本、源码URL/pin与第三方GPL/LGPL对应源码交付说明：[THIRD_PARTY_SOURCES.md](THIRD_PARTY_SOURCES.md)
- 官方许可全文、Qt/PySide6 SBOM、FFmpeg构建证据、x264/x265/FFmpeg/PyAV说明：[licenses/third_party/](licenses/third_party/)

**MPL-2.0只适用于本项目许可人有权许可的原创部分。** 当前CPU-only发布包同时捆绑PySide6-Essentials/shiboken6 6.12.1、Qt 6.12.1、PyAV 19.1.0、FFmpeg 9.1、x264 0.165.x、x265 4.3+1、libsndfile、NumPy、SciPy等第三方组件；具体许可以随附官方文本为准。其中FFmpeg实际DLL自报**GPL-3.0-or-later**，x264与x265为**GPL-2.0-or-later**（x265本发行选择GPL而非商业许可）；这些组件仍按各自条款提供，不因本项目源码改用MPL-2.0而变成MPL-2.0。PyTorch/CUDA/cuDNN不属于CPU-only Release。

再次分发CPU-only二进制时，除保留本项目`LICENSE`、第三方通知和`licenses/`外，还必须同时履行随包GPL组件的对应源码等义务：把`THIRD_PARTY_SOURCES.md`列出的精确源码归档放在同一Release，或提供同等有效的源码获取方式。**v0.1.0 Release已随附9份第三方源码归档及`SHA256SUMS.txt`**（见[Release附件](https://github.com/aestheticses/noodle-stretcher/releases/tag/v0.1.0)），GitHub也为tag自动提供本项目源码zip/tar.gz。若只取用本项目原创源代码、不带这些第三方GPL组件，则按MPL-2.0遵守根目录`LICENSE`即可。

## 参与/反馈

欢迎在[Issues](https://github.com/aestheticses/noodle-stretcher/issues)反馈。提交请附：版本、CPU/GPU模式、输入格式/采样率/声道/时长、复现参数和界面状态；**试听反馈请注明素材、算法对比版和具体时间点**。请勿上传未获授权的音频。

---

**音乐拉面师傅 / NOODLE STRETCHER v0.2.0** · SLCI-TSM · 本地处理，不上传音频 · 项目源码许可证 MPL-2.0
