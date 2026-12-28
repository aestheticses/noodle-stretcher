# 音乐拉面师傅 · NOODLE STRETCHER

**开源的音频变调器 / 保音高变速工具（time-stretch & pitch-shift）：把音乐拉长、缩短而尽量不改音高，也能独立变调；支持 Windows 桌面界面与命令行。**

这是一个**算法优先**的音频时间尺度工作台。核心是 **SLCI-TSM（Subband Local-Cycle Interpolation Time-Scale Modification，子带局部周期插值时间尺度修正）**——一条不同于相位声码器（phase vocoder）、WSOLA、PSOLA 的保音高变速路线。**当前默认线路是 V2-frac**（浮点自然周期 n+k/16 + 分数延迟，CLI/UI 默认）；旧 V1 保留为 `--stereo-mode v1` 的兼容路径。下文不少参数和公式仍以 V1 旧基线为记录；标准线路的要点见下方更新说明。

> **关键词 / Keywords**：音频变调器算法 · 变速不变调 · 保音高时长拉伸 · 音频时间伸缩 · 独立变调 · 音高偏移 · pitch shifter · pitch shifting · time-stretch algorithm · time-scale modification · TSM · SLCI-TSM

当前版本：**v1.5.0** · 项目源码许可证：**MPL-2.0** · [下载预编译包 v1.5.0](https://github.com/aestheticses/noodle-stretcher/releases/tag/v1.5.0)

> **V1.5.0（2026-12-28）更新说明**
> - **本次更新的重点：解决双声道相位漂移，声像结像准确。** 默认 V2-frac 线路每个频带先由左声道浮点过零点生成时间映射，**右声道共享同一份时间映射**（输出元数据 `stereo_mode="per_band_left_fractional_plan_shared_by_right"`），不再左右各自选择周期而在输出中相对漂移；立体声声像定位与结像随之稳定。旧 `--stereo-mode v1` 兼容线路仍为左右独立事件，保留作对照。
> - **质量档**：默认质量档更名为 **`veryslow`**（旧名 `standard`、短暂用过的 `meticulous` 仍为兼容别名，统一归一为 `veryslow`；87 带 / 0.16 准入 / 1/16 样本网格 / 32-tap / 16 相位 / always fade 的算法与输出不变）；`fast` 升级为 44 带 / 0.20 准入 / 1/4 样本网格 q4 整数坐标 / 16-tap Kaiser（β=5.50）/ 关闭 fade；新增 **`ultrafast`**（仅 v2frac）——32 带 U32 表、准入 0.24、七区增加 2/3×fs 大区、输入解码后立即转 FP16 且后续音频缓冲保持 FP16、cleanup 保持 4 阶。旧 V1/V2/V3 的 fast 参数不变。
> - **桌面界面**：双语界面简化为**单语界面**；窗口右下角新增两个小方块 **“□ 中文　□ ENGLISH”**，点击即时切换整套界面语言（默认中文；`NOODLE_STRETCHER_LANG=en` 可指定启动语言）。质量下拉仍只有两项（中文“标准 / 快速”，英文“Standard / Fast”），既有布局与功能不变；界面“标准”底层仍传旧名 `standard`，由 CLI 归一为默认档 `veryslow`。
> - **版本号**：GUI 与 CLI 统一 **v1.5.0**（`python -m noodle_stretcher --version` 输出 `NOODLE STRETCHER CLI 1.5.0`）。
> - **Windows x64 预编译包**：已提供 CPU-only 包 `noodle-stretcher_v1.5.0_CPU_win-x64.zip`（单一 exe，含 GUI 与 CLI、文档与许可），见 [v1.5.0 Release](https://github.com/aestheticses/noodle-stretcher/releases/tag/v1.5.0)。
> - **试听更新（2026-12-28）**：`docs/audio` 全部换为 **180kbps VBR Opus**（libopus complexity 9，48 kHz）；本项目一路由 V1 standard 换为 **V1.5.0 fast（V2-frac，左右共享时间映射）**，原声 / Rubber Band R3 / FFmpeg atempo 三路保留，四版重新对齐到相同 RMS（Pop 0.150501、氛围人声 0.164888）。
> - **实测（同机、ratio 1.2、pitch 0、FLAC PCM24，单次 wall）**：`test.wav`（48 kHz、26.39 s）`ultrafast` **6.63 s / 0.869 GB**（fast 9.56 s、veryslow 37.69 s）；第三民族交响乐前 40 s（44.1 kHz）**9.69 s / 1.199 GB**（fast 13.11 s、veryslow 52.98 s）；幽兰操 20–30 s 切片 **2.20 s / 0.392 GB**（fast 3.18 s、veryslow 13.23 s）。`ultrafast` 未做主观听感验收；`test.wav` 上 RMS 比 fast 低约 1.13 dB、比 veryslow 低约 1.68 dB（另两例 RMS 差 <0.001 dB），详见 [CHANGELOG.md](CHANGELOG.md) 与 [RELEASE_NOTES_v1.5.0.md](RELEASE_NOTES_v1.5.0.md)。
> - **长文件分块**：外层分段改为**标称 40 s、在 ±5 s 内按 10 ms hop 搜索 0.2 s 最低 RMS 细窗剪口、重叠 0.2 s**；搜索仍受 `V18_CHUNK_WORK_FRAMES` 工作帧预算约束。
> - fast 的可调实验环境变量：`V2_FRAC_FAST_TAPS`、`V2_FRAC_FAST_BETA`、`V2_FRAC_FAST_FADE`、`V2_FRAC_FAST_FADE_DIVISOR`、`V2_FRAC_FAST_CLEANUP_ORDER`、`V20_FAST_WORKERS`；默认值即产品定义。

> **2026-12-27 更新说明**
> - **V2-frac 成为标准线路**：默认 `--stereo-mode v2frac`（CLI/UI 通过 `v1.main` 分派）走 V2-frac；左声道浮点零交叉/周期（1/16 采样点网格），左右共享同一浮点源时间映射 + 32-tap Kaiser-windowed-sinc 分数延迟；T>N 插入与 T<N 删除走同一套浮点算法；默认关闭时间误差抖动。
> - 桌面界面、命令行与打包统一入口：两者合并为同一个 exe，无参数/双击打开界面，带参数走命令行。旧 V1 可显式用 `--stereo-mode v1`。
> - V1 事件算法改为**全过零候选、整自然周期零缩放**；`veryslow`（当时称 `standard`）87 带 / 0.16 准入 / **关闭时间误差抖动**，`fast` 44 带 / 0.16 准入 / 关闭抖动；六档目标采样率随输入采样率联动（48k 参考比例 1/6,1/5,1/4,1/3,1/2,1）。
> - 界面文案精简（质量只显示“标准 / 快速”），新增 **Opus 输入**，默认输出到原始文件夹。
> - 试听对照当时已用 V1 standard 重新生成；V1.5.0 已更新为 fast + Opus 180k VBR，见上方更新说明。完整变更见 [CHANGELOG.md](CHANGELOG.md)。

---

## 算法：SLCI-TSM

### 0. 一句话与核心直觉

SLCI-TSM 做的事情很直接：**把音乐拉长或缩短，同时尽量保持原来的音高。**

V1 先把每个声道通过 **FFT 分成许多细频段**（veryslow 为 87 条活动带 + 1 条极低频支路；fast 为 44 条活动带 + 1 条支路）。每个活动频段都可以单独看成一条随时间起伏的波形。V1 用**过零点**定义自然周期：对每个过零点 `cz[i]`，到下一个同方向过零点 `cz[i+2]` 之间的波形就是一个完整自然周期；上升、下降过零点都是候选锚点。

- **想拉长**：原来的周期都保留；当输出时间落后超过当前自然周期的**一半**时，把当前自然周期**原样复制**一份插进去。
- **想缩短**：当输出时间超前超过当前自然周期的**一半**时，直接**跳过**这个完整自然周期。
- 插入/删除都以整自然周期为单位，**周期本身不重采样、不缩放**；整数取整的差只在输出末尾裁剪或补零。
- **左右声道完全独立**：每条频带、每个声道用自己的过零点、自然周期与事件，不共享锚点、不平均周期、不共享时间映射。

```text
拉长：… 原周期 原周期 原周期 [原样复制一份] 原周期 …
缩短：… 原周期 原周期 原周期 原周期 …
                   └── 跳过整个自然周期 ──┘
```

### 试听对照：Pop ×1.2 与 氛围人声 ×1.2

两段真实素材，**保持音高地把时长拉长到1.2倍**。下面每格是一个小的「▶ 播放」按钮，点开进入试听页并自动选中该版本；同一素材的四个版本可在相同播放位置切换 A/B。表头的版本名链接是对应 Opus（180kbps VBR）。

#### Pop（22,050 Hz单声道 · 8.632s → 10.359s）

| [原声](docs/audio/pop_original.opus) | [V1.5.0 fast（本项目）](docs/audio/pop_slci_tsm.opus) | [Rubber Band R3](docs/audio/pop_rubberband_r3.opus) | [FFmpeg atempo](docs/audio/pop_ffmpeg_atempo.opus) |
|:---:|:---:|:---:|:---:|
| [▶ 播放](https://aestheticses.github.io/noodle-stretcher/listening.html?track=pop&v=original&autoplay=1) | [▶ 播放](https://aestheticses.github.io/noodle-stretcher/listening.html?track=pop&v=slci_tsm&autoplay=1) | [▶ 播放](https://aestheticses.github.io/noodle-stretcher/listening.html?track=pop&v=rubberband_r3&autoplay=1) | [▶ 播放](https://aestheticses.github.io/noodle-stretcher/listening.html?track=pop&v=ffmpeg_atempo&autoplay=1) |

#### 氛围人声（48,000 Hz双声道 · 26.390s → 31.668s）

| [原声](docs/audio/ambience_vocal_original.opus) | [V1.5.0 fast（本项目）](docs/audio/ambience_vocal_slci_tsm.opus) | [Rubber Band R3](docs/audio/ambience_vocal_rubberband_r3.opus) | [FFmpeg atempo](docs/audio/ambience_vocal_ffmpeg_atempo.opus) |
|:---:|:---:|:---:|:---:|
| [▶ 播放](https://aestheticses.github.io/noodle-stretcher/listening.html?track=ambience_vocal&v=original&autoplay=1) | [▶ 播放](https://aestheticses.github.io/noodle-stretcher/listening.html?track=ambience_vocal&v=slci_tsm&autoplay=1) | [▶ 播放](https://aestheticses.github.io/noodle-stretcher/listening.html?track=ambience_vocal&v=rubberband_r3&autoplay=1) | [▶ 播放](https://aestheticses.github.io/noodle-stretcher/listening.html?track=ambience_vocal&v=ffmpeg_atempo&autoplay=1) |

**试听条件**：三个拉伸结果都到同一目标帧数。试听页播放 libopus **180kbps VBR**（complexity 9，输出 48 kHz）Opus 预览；有损编码，所以不应用这些预览做客观打分。完整规格、统一增益、峰值、SHA256与复现命令见 [docs/audio/README.md](docs/audio/README.md)；原始对齐数据在 [previews.json](docs/audio/previews.json)。本项目列是 **V1.5.0 fast（V2-frac，CPU，左右共享时间映射）** 的 1.2× 输出；其他参照保持同条件。

**怎么用**：Pop可重点听鼓点/瞬态起音是否清楚、有没有拖尾或机械重复；氛围人声可听长音的稳定、气声/齿音、空间宽度、是否有颤动/水下感。这里只提供同条件对照，**不替耳朵下“我们全面更好”的结论**；欢迎带具体时间点反馈。

### 周期插删示意图

![V1：原始音频分频后，选中频带接入自然周期插删示意](docs/images/slci_cycle_insert_delete.svg)

*上方：原始音频经 FFT 分频得到许多频带，取选中的频带送入下方“原”波形。左下：λ>1 在过零点后原样插入一个完整自然周期；右下：λ<1 跳过完整自然周期。图为结构示意，非真实录音波形；PNG 版见[这里](docs/images/slci_cycle_insert_delete.png)。*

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

V1 沿用 V20 的固定频带边界与帧数控制（veryslow 87 条活动带，fast 44 条）；cleanup 与后 EQ 的滤波器仍按实际 `fs` 计算。

### 2. 分带：veryslow 87 带 / fast 44 带与互补高通分解

V1 不再另造频带表，直接沿用 V20 的两套固定表，且每个声道独立做完整分带：

- **veryslow（默认；旧名 standard / meticulous）**：1 条极低频支路 + 87 条活动带。活动带 1 约为 28.3058–35.656 Hz，之后是 2 半音带与 1 半音带；最上面一带上界为无穷、实际到输入 Nyquist。
- **fast**：H46 合并表，1 条极低频支路 + 44 条活动带。低频/中频较疏、高频较密。
- **极低频支路**只做线性时间插值，不做周期插删、cleanup、单带 RMS 和后 EQ；它与所有活动带相加仍恢复原信号。

设完整声道信号做一次 `X = rfft(x)`。对每条带边界定义平滑的互补高通掩码 `h_k(f)`；第 `k` 带在频域是 `m_k = h_k − h_{k+1}`。利用 FFT 线性性可写成望远镜求和：

```text
z_k = irfft(X · h_k)
band_k = irfft(X · (h_k − h_{k+1})) = z_k − z_{k+1}
```

因此顺序滚动时，**同一边界的 `z_k` 只算一次、相邻两带共用**。V1 在六区核心采样率中继续使用 V20 的准入规则：带的上界 `≤ 准入系数 × 目标核心采样率` 才进低 rate 区，否则升到更高 rate；veryslow 与 fast 的默认准入系数均为 `0.16`（veryslow 可用 `V1_CORE_ADMISSION_RATIO` 覆盖）。六档目标采样率不再是固定的 48k 绝对值，而是以 48k 的 `8000/9600/12000/16000/24000/48000` 为参考比例 **随输入采样率联动**：48k→原表，44.1k→`7350/8820/11025/14700/22050/44100`，96k→`16000/19200/24000/32000/48000/96000`。

### 3. 每个子带怎样找局部周期

对每个声道、每个活动带的时域信号 `x_k[n]`：

1. 找该带内全部**上升和下降过零点** `cz[0], cz[1], …`；
2. 每个过零点 `cz[i]` 的候选自然周期是从它到下一个**同方向**过零点：`cz[i+2] − cz[i]`；上升零点起是正周期，下降零点起是反周期；事件可在正反方向间切换，不固定奇偶；
3. 每个声道独立求过零点、周期和事件；不读其它声道，也不取双声道平均；
4. 低于相对带峰值 −160 dB、长度达到一个典型自然周期的长静音平台不参与周期事件，只在平台起点补零（R>1）或从平台末尾删静音（R<1）；
5. 过零点不足（`<4` 个）或没有可用自然周期时，不做整带重采样，原带只在末端裁切或补零到目标帧数。

所以“一个周期”始终是某个子带里的一段真实完整自然周期，不是固定窗函数，也不是节拍单位。

### 4. 拉长 λ > 1：整周期零缩放复制

V1 按每个锚点的累计时间误差决定何时插入。设当前锚点原文位置 `a`、周期 `period = cz[i+2]−cz[i]`、`delta` 为此前已插入的累计输出样点：

```text
err_num = T*a − N*(a + delta)
默认 half_period 规则： 2*err_num > N*period   → 在该周期后原样复制一份 period 帧
```

插入后 `delta` 增加 `period`，再判当前锚点是否还要再插；同一锚点可连续插入多份。**插入的整段 `x[a:a+period]` 与源周期逐样点相同，不做带限/线性重采样，也不做双声道平均。** 旧的“每 5 个周期插第 3 个周期副本”“最大余数分配”规则已不再使用。

**时间误差抖动（默认关闭）**：veryslow 与 fast 默认都不加时间误差抖动。旧的 `uniform`（`d ∈ (−0.1,+0.1)`，比较 `err_num + N*d`）仅作为实验路径保留：显式设 `V1_DITHER_MODE=uniform`、`V1_DITHER_AMPLITUDE=0.1` 时启用；固定种子 `20261227`，每声道独立流（seed + 声道号）。`V1_TRIGGER_RULE=zero_sign`、`V1_DITHER_SEED` 仍可覆盖做对照实验。

所有事件完成后，自然长度若与目标还差少量整数帧，只在**输出末尾**裁剪或补零；绝不能重采样相邻周期或整带。

### 5. 缩短 λ < 1：直接跳过整自然周期

缩短是独立分支，不是把拉长公式取负：

1. 对每个锚点同样按 `err_num = T*a − N*(a + delta)` 计算；
2. 默认规则 `2*err_num < −N*period` 时**跳过整个当前自然周期**；
3. 删除同样使用 half-period 触发（默认无时间误差抖动）；跳过的周期不重叠，下一次从该周期末尾之后继续；
4. 全带过少（`<4` 个过零点）时不硬删，只保留原带并在输出末端裁/补到目标帧数；
5. 长静音平台只从平台末尾删除静音样本，不碰相邻有声周期，也不跨静音取自然周期。

旧的分层随机选周期、等长交换微调、删后余数带限重采样都不再用于 V1 的周期事件。

### 6. 周期操作之后：cleanup、相加、RMS 与静态后EQ

局部插删周期会让子带波形带外泄漏/产生周期边界伪影，所以每条带按原顺序做收尾：

- **逐带零相位cleanup**：4阶 Butterworth 的幅频平方 `|H_sos(e^jw)|²`，零相位频域处理；veryslow 87 条活动带、fast 44 条都走此步，极低频线性支路不做 cleanup。
- **逐带能量校正**：每条活动带记录拉伸前的输入均方 `pin`，cleanup 后再算 `pout`，用 `sqrt(pin/pout)` 做增益并限制在 ±12 dB 内。
- **相加与RMS恢复**：该声道的活动带按同一目标帧数对齐后相加，再恢复到输入该声道信号的活动带合成支路 RMS。
- **静态后EQ**：veryslow 与 fast 各用自己的固定后 EQ 表做零相位频域幅度均衡，恢复带边小谷；这一步之后保持 RMS。
- **峰值保护**：若整段峰值 `> 1`，所有声道所有样点乘同一个增益归一到 0 dBFS，再写 FLAC PCM24；否则保持原电平，声道间比例不变。

所以最终输出不是某一个带的“听感”，而是多条处理后带的相干叠加：**每条声道各有整套活动带（veryslow 87 / fast 44）再加一条极低频线性时间插值支路**。`cleanup/EQ` 决定伸缩后各带怎样重新合成。

### 7. 它与其它时间伸缩方法的区别

| 方法 | 核心操作 | 典型特点 |
|---|---|---|
| 普通重采样/变速 | 改变播放速率 | 时长和音高绑定，不能单独变调/保调 |
| STFT 相位声码器 | 帧间相位推进、重排频谱帧 | 成熟、保音高；瞬态易涂抹，持续音可能出现相位感/“水下感” |
| WSOLA/OLA类 | 在波形中寻找相似帧后重叠相加 | 语音常用；固定窗与相似度搜索决定折中，大伸缩可能重复/拖尾 |
| **SLCI-TSM / V1（本项目）** | **每个声道、每个子带按全部过零点找自然周期；按半周期时间误差整周期原样复制/跳过；不做周期重采样；逐带cleanup/EQ** | 原始周期样点不被重采样；周期随局部波形自适应；代价是逐带找零/滤波，计算量较大，非周期强的信号会退回到仅末端裁/补 |

SLCI-TSM 不是“想当然把波形拉长”。它的取舍是明确的：**尽量保留已有自然周期的样点，把时长变化集中到完整周期的原样复制或跳过**，再用带级cleanup和标定EQ偿还频域代价。

### 8. 设计取舍与验证状态（不要忽略）

- V1 的 `veryslow` 与 `fast` 都经过自动测试（帧数、逐样本、profile 默认值、长文件流式、界面/CLI 端到端）；`0.16 / 0.16` 准入、半周期阈值和**默认关闭时间误差抖动**是 V1 的锁定定义，六档目标率随输入 fs 联动。
- 通用 `λ>1`、`λ<1` 分支与独立变调使用同族插入/删除机制，已完成数值、帧计划、多采样率与界面/打包流程验证；但**没有把“所有倍率/所有音高、所有曲风都优于其它算法”作为已验证结论**。不同算法各有取向，请以下面试听素材和自己的素材为准。
- 原周期“保留样点”不等于数学无损：cleanup、后EQ与最后峰值归一仍会改变波形；对强非周期/瞬态信号，周期峰的含义会变弱，此时只保留原带并在末端裁/补是刻意保留的退路。
- 算法是确定性的（默认无随机抖动；如显式启用旧抖动路径也是固定种子）；没有使用机器学习模型/外部云端服务。输入音频只在本机处理。

### 9. 把整条链路串起来：伪代码与一个具体走例

忽略输入条件的低采样率上采，下面是 V1（veryslow/fast）`R=1.2、pitch=0` 主干的高层伪代码：

```text
process(x[N], fs, R, p, profile):
    M = round(R*N)                       # 最终输出帧数
    S = 2^(p/12); L = round(M*S)         # 核心帧数
    λ = L/N                              # 核心倍率≈R*S
    if λ != 1:
        edges = V20 band table(profile)  # veryslow 87 / fast 44 active bands + low branch
        for each channel ch independently:
            split x[ch] into bands (telescoping high-pass masks)
            low = low-frequency branch     # linear interpolation only
            y = zeros(L)
            for k in active bands:
                stretched = V1 event plan/assemble(band, L, profile)
                             # all-zero-crossing natural cycles; copy/skip whole period
                             # no period resample; only endpoint trim/pad
                cleaned = zero-phase cleanup(stretched)
                y += cleaned * band gain   # sqrt(pin/pout), clamp ±12 dB
            y *= rms(original active-band sum) / rms(y)
            y = static_post_eq(y)          # per-profile table; keep RMS
            if L != M: y = bandlimited_resample(y, L -> M)  # pitch shift
            y += low (resampled L->M if needed)
    else:
        y = identity / low-only processing（不改事件）
    if max(|y|) > 1: y *= 1/max(|y|)       # 所有声道共享同一增益
    write_FLAC_PCM24(y); return y
```

拿试听里的《氛围人声》做一次数字走例：输入是 `N=1,266,728` 帧、48,000Hz、双声道、26.390s；要 `R=1.2、p=0`，于是

```text
M = round(1.2 × 1,266,728) = round(1,520,073.6) = 1,520,074 帧
S = 1，L = M，λ = 1.2
```

在 V1 veryslow 下，每个声道是 87 条活动带加 1 条极低频支路；左右声道各自找过零点、各自按半周期误差决定复制/跳过完整自然周期（默认无时间误差抖动）。最终两个声道都精确对齐到 1,520,074 帧（31.668s）；再逐带 cleanup/能量校正、相加、RMS恢复、静态后EQ，与低频支路相加；整段峰值超过 1 时按所有声道共享的增益归一到 0 dBFS 并写 FLAC PCM24。

### 10. 想读/改代码，从哪里进

V1 的入口在 [`src/noodle_stretcher/core/v1.py`](src/noodle_stretcher/core/v1.py)。它只替换事件计划/装配，外层分带、六区渲染、cleanup、RMS、后EQ 与文件 IO 复用 V20 的 CPU 流程；v17–v20 只是内部数学库。想读/改 V1，按下面这张表：

| 你要看的步骤 | 函数/常量 | 作用 |
|---|---|---|
| 时长/音高 → 帧计划 | `v17.plan_controls()` | `M`、`L`、`S`、`λ` 与实际音高 |
| 频带表 | `v20.V20_BAND_EDGES`、`v20.V20_FAST_BAND_EDGES` | veryslow 87 活动带 / fast 44 活动带 |
| 过零点 | `v18.zero_crossings()` | 一个声道一条带内的上升/下降过零点 |
| V1 事件计划 | `v1.plan_events_v1()` | 全过零候选、半周期阈值、静音平台；默认无时间误差抖动 |
| 整周期装配 | `v1._assemble_plan_v1()` / `v1.stretch_band_v1()` | 原样复制/跳过整周期，仅末端裁/补 |
| 声道独立入口 | `v1.stretch_band_v1_joint()` | 每声道独立事件；默认无抖动 |
| V1 整文件 | `v1.stretch_signal_v1_components()` / `v1.process_wav()` | 切换 V1 核心、整文件输出/返回元数据 |
| 外层 | `v20.stretch_signal_v20_components()` | 分带、六区渲染、cleanup、RMS、后EQ |

`v18`–`v20` 里的旧串行/实验函数仍有历史用途，但不再作为可选公开版本。`ui/studio.py` 只收集参数、显示状态与进度，不改变算法。

### 11. 默认算法参数速查（V1，48kHz）

| 参数 | 默认值 | 含义/影响 |
|---|---|---|
| 活动带数 | veryslow `87` / fast `44` | 各自再加 1 条极低频线性插值支路；左右声道各自分带 |
| 候选锚点 | 全部上升/下降过零点 | `cz[i]` 的周期到下一个同方向零点 `cz[i+2]`；不固定奇偶 |
| 拉长/缩短触发 | `half_period` | `2*err_num > N*period` 插，`2*err_num < −N*period` 删；可设 `V1_TRIGGER_RULE=zero_sign` |
| 六区核心准入 | V1/V2/V3：veryslow `0.16` / fast `0.16`；**V2-frac fast `0.20`** | 带的上界 `≤ 系数×目标核心采样率` 才进低 rate 区，否则升到高 rate；六档核心目标采样率按输入 fs 联动 |
| 时间误差抖动 | **默认关闭**（veryslow / fast） | 旧实验路径可显式设 `V1_DITHER_MODE=uniform` + `V1_DITHER_AMPLITUDE=0.1`；种子 `20261227`，每声道独立流 |
| 整周期缩放 | **关闭** | 插入的周期原样复制；删除不重采样邻周期；仅输出末端裁/补 |
| cleanup | 4阶 Butterworth 幅频平方，零相位 | 活动带逐带；极低频线性支路不做 |
| 逐带能量校正 | `sqrt(pin/pout)`，限幅 ±12dB | cleanup 后回到输入带功率 |
| 后EQ | 分档固定表 | 零相位频域，均衡后保持 RMS |
| 输出/峰值 | FLAC PCM24；`pre_peak>1` 时全段统一归一到0dBFS | 各声道共享同一增益；OPUS/AAC 为可选有损输出 |

这些常量集中在 `v1.py`、`v20.py`、`v19.py`、`v18.py` 与校准表里；改带表、阈值、抖动或 cleanup 前应先重跑数值/界面/打包测试并重新试听。

---

## 加速优化（次要：让算法跑得动的工程实现）

同一台 i5-12600KF（10 物理/16 逻辑核）、32 GiB、Windows 10 x64；C#456 8 秒 48 kHz 双声道输入，`--ratio 1.038 --pitch 1 --output-format flac`；每档预热 1 次后取 5 次新进程的中位数（全进程树采样）。**完整方法、原始数据与未达目标的项见 [docs/PERFORMANCE.md](docs/PERFORMANCE.md)。**

| profile | 指标 | 优化前 | 优化后 | 变化 |
|---|---:|---:|---:|---:|
| veryslow | 端到端耗时 | 9.747 s | **5.883 s** | −39.6% |
| veryslow | 进程树累计 CPU | 15.344 s | **11.078 s** | −27.8% |
| veryslow | 峰值工作集 | 502.6 MiB | **356.4 MiB** | −29.1% |
| veryslow | 峰值提交 | 1498.6 MiB | 1300.9 MiB | −13.2% |
| fast | 端到端耗时 | 6.457 s | **3.992 s** | −38.2% |
| fast | 进程树累计 CPU | 9.266 s | **6.438 s** | −30.5% |
| fast | 峰值工作集 | 449.6 MiB | **318.7 MiB** | −29.1% |
| fast | 峰值提交 | 1446.4 MiB | 1270.2 MiB | −12.2% |

测前/测后 veryslow 与 fast 的输出 PCM 逐样本相同（每种 9 个输出哈希相同）。本轮优化包括 V1 事件规划标量循环/分块内存、cleanup 增益分块就地 Horner、去掉整带复制、共享大区累加、长文件流式输出；没有改 veryslow/fast 的锁定参数。

当前发布包是 **CPU-only**：旧的 GPU 路径、PyTorch/CUDA 专项与“CPU/GPU切换”不在发布包内。8 秒参考样本在本机单次约 4–6 秒；长曲按块处理，速度随 CPU 与素材而定。本开发分支另附**可选 GPU 速度原型**（默认仍是 CPU；显式 `--device gpu` 才启用，仅支持 `veryslow`，把 insert 的共享 `q`/fade 展开、分数延迟 sinc 渲染、接缝淡化与逐带 cleanup FFT 交给 PyTorch+CUDA；GPU 路径的 insert 规划循环还可由包内 AOT C 内核执行，无运行时 JIT，DLL 缺失回退纯 Python）。GPU 插值默认 `chunk=65536`（可用 `V2_FRAC_GPU_CHUNK` 覆盖），长文件流式临时 zstd spool 会做 byte-shuffle 以降低临时磁盘占用；**主机内存未做优化**。GPU 依赖不进入 CPU 发布包，细节与验收边界见 [docs/GPU_BACKEND.md](docs/GPU_BACKEND.md)。

---

## 功能与操作

- **时长拉伸**：倍率>1变长、<1变短；**独立音高**按半音偏移（可小数），与时长互不干扰。
- **输入**：桌面版 WAV、FLAC、MP3、OGG、OPUS、M4A；支持拖放/多文件队列批量处理。命令行版支持 WAV、FLAC、MP3、OGG、OPUS（M4A 用桌面界面）。
- **输出**：FLAC PCM24（默认/无损）；Opus 220kbps VBR（libopus c9，48kHz，仅输入fs<88.2kHz可选）；AAC纯质量VBR q3（FFmpeg原生，实际码率随内容变化）。
- **本地离线**：音频不上传；默认输出到原始音频所在文件夹，源目录不可写时自动回退到可写目录并显示实际路径。开始前有真实可写探针和磁盘空间预估。
- **进度与中断**：真实阶段进度、完成/失败恢复界面；长文件状态栏显示“第 i/n 块处理中”（每块约 35–38 秒，长曲不会秒出）。
- **界面语言**：界面只显示当前语言的一套文案；窗口右下角两个小方块“□ 中文 □ ENGLISH”即时切换中文/英文（默认中文，`NOODLE_STRETCHER_LANG=en` 可指定启动语言）。
- **质量档**：界面下拉只显示“标准 / 快速”（英文界面为“Standard / Fast”，内部对应旧别名 `standard` 与 `fast`；`standard` 经 CLI 归一为默认档 `veryslow`）。CLI 还提供 `ultrafast`（仅 default v2frac）；界面不展示活动带、准入系数、抖动等内部参数。
- **果冻动效**：保留原界面的果冻动效；`NOODLE_STRETCHER_JELLY=0` 可关闭。

### 下载预编译包（Windows x64，免安装）

前往 [GitHub Releases v1.5.0](https://github.com/aestheticses/noodle-stretcher/releases/tag/v1.5.0) 下载 **CPU-only 预编译包**：

`noodle-stretcher_v1.5.0_CPU_win-x64.zip`

解压后运行 `noodle-stretcher_v1.5.0_CPU_win-x64\音乐拉面师傅_CPU.exe`。

1. 解压到有写权限的目录；
2. 保持 `音乐拉面师傅_CPU.exe` 与 `_internal` 同目录；
3. 双击 `音乐拉面师傅_CPU.exe` 打开桌面界面；在终端带参数运行则进入命令行。

下载版**只含CPU路径**：不带PyTorch/CUDA/cuDNN，不需要Python。exe 附带自签开发者签名（见 [packaging/SIGNING.md](packaging/SIGNING.md)），不冒充公共 CA 认证。详细构建/重签/清单见 [packaging/README.md](packaging/README.md)。

压缩包内附逐文件 `SHA256SUMS.txt`；Release 页面另附 zip 与第三方源码归档的总 `SHA256SUMS.txt`。

### 从源码运行

```powershell
git clone https://github.com/aestheticses/noodle-stretcher.git
cd noodle-stretcher

python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -U pip
.\.venv\Scripts\python.exe -m pip install -e ".[ui]"

# 桌面界面
.\.venv\Scripts\python.exe -m noodle_stretcher
# 命令行帮助
.\.venv\Scripts\python.exe -m noodle_stretcher --help
```

默认的 V1 与 V2-frac 仅使用 CPU，无需安装 torch/CUDA。只有显式运行本分支的 `--device gpu` 原型才需要单独准备带 CUDA 的 PyTorch（不写入 CPU 依赖清单、不进入 CPU 预编译包）；GPU 路径的可选 AOT 原生规划 DLL 不会进入 CPU 默认路径或预编译包，缺失时自动回退纯 Python。测试环境为 Windows 10 x64、Python 3.12.14、16 逻辑核；其他系统/版本未实测。

### 命令行

同一个 exe 或源码入口既管理 GUI 也管理 CLI：无参数启动界面，带参数即命令行。`--help` 查看完整参数，详细说明见 [docs/CLI.md](docs/CLI.md)。

```powershell
# 打包 exe：带参数=命令行
.\dist\音乐拉面师傅_CPU\音乐拉面师傅_CPU.exe input.wav output.flac `
  --ratio 1.2 --pitch 0 --profile veryslow --output-format flac

# 源码
.\.venv\Scripts\python.exe -m noodle_stretcher input.wav output.flac `
  --ratio 1.2 --pitch 0 --profile veryslow --output-format flac

# 可选 GPU 速度原型（默认 CPU；仅 veryslow；需可用的 PyTorch+CUDA）
.\.venv\Scripts\python.exe -m noodle_stretcher input.wav output.flac `
  --ratio 1.2 --pitch 0 --profile veryslow --device gpu --output-format flac

# 选项：--profile veryslow|fast|ultrafast（旧名 standard / meticulous 仍兼容）；--output-format flac|opus|aac；--pitch 半音；--ratio 输出/输入时长；--device cpu|gpu
# --version 显示版本（1.5.0）；旧 --backend-v1 兼容入口仍保留
```

### 环境变量（V1专用）

| 变量 | 默认 | 作用 |
|---|---|---|
| `V1_WORKERS` | `8` | 并行 worker 数（两档共用） |
| `V1_TRIGGER_RULE` | `half_period` | 可设 `zero_sign` 用旧零阈值规则；默认半周期阈值 |
| `V1_CORE_ADMISSION_RATIO` | `0.16` | **veryslow** 的六区核心准入系数（V1/V2/V3 旧线路 fast 固定 0.16；V2-frac fast 固定 0.20） |
| `V1_DITHER_MODE` | `off` | **veryslow**：默认无抖动；设 `uniform` 可显式启用旧实验路径 |
| `V1_DITHER_AMPLITUDE` | `0.0` | **veryslow** 的帧误差抖动幅度（默认0；旧实验设 `0.1`） |
| `V1_DITHER_SEED` | `20261227` | 抖动启用时的基准随机种子（每声道=base+ch） |

veryslow 与 fast 现在默认都是 `off / 0.0`（无时间误差抖动）；veryslow 可用上面的环境变量
显式恢复旧的 `uniform` 实验路径，fast 的 `0.16 / off / 0.0` 不受后四个环境变量改写。
旧 V21-free 的 `V21_FREE_*` 在当前 V1 中不再使用。

### 目录结构

```text
src/noodle_stretcher/
  core/v1.py              旧 V1 算法、兼容事件计划与公开 CLI 入口（默认分派 v2frac）
  core/v2_frac.py         当前标准线路 V2-frac：浮点周期 n+k/16 + 分数延迟
  core/v17.py             内部数学库：帧计划、带表/掩膜
  core/v18.py             内部数学库：过零、cleanup、长文件分块
  core/v19.py             内部数学库：逐带/逐区调度
  core/v20.py             内部数学库：87带 / H46 44带表、校准、六区资源
  cli.py                  统一入口：无参数图形界面，带参数命令行
  cli_v1.py               命令行参数入口
  ui/studio.py            PySide6 桌面界面（默认调用标准 V2-frac 线路）
  gpu/gpu2pipe.py         V1 复用的 CPU 数值/带表函数（历史 V17 GPU 实验后端）
  gpu/v2frac_gpu.py       V2-frac 可选 GPU 原型（insert q/fade、sinc 渲染、cleanup FFT；默认不导入）
  gpu/planner_kernel.c    可选 AOT 原生 insert 规划循环（C 源；GPU 路径使用）
  gpu/planner_native.py   ctypes 加载器（无 DLL/不可用时回退纯 Python）
  export/audio.py         Opus/AAC 编码
docs/audio/               试听 Opus（180k VBR）、试听说明、previews.json
docs/images/              V1 自然周期插删示意图（SVG/PNG）
docs/CLI.md               命令行用法
docs/PERFORMANCE.md       性能方法、前后数据、失败尝试与已知限制
packaging/                单一统一 exe 的 PyInstaller spec、签名说明
tests/                    回归、界面与命令行测试
licenses/                 第三方许可全文/SBOM
```

## 已知限制

- **立体声相位/声像**：默认 V2-frac 线路每个频带左右共享同一份时间映射，已解决双声道相位漂移，声像结像准确；仅旧 `--stereo-mode v1` 兼容路径仍左右独立选择周期，输出声像可能散开，保留作对照。
- **默认 CPU；GPU 为可选原型**：v1.5.0 发布包仍为 CPU-only，`gpu2pipe` 只是历史 V17 GPU 实验后端/CPU 数值函数。本分支的 `--device gpu` 仅支持 `v2frac + veryslow` 的速度与资源验证；`fast`/`ultrafast`、旧 `--stereo-mode` 仍走 CPU，不能把该原型当作正式发布功能或 CPU 逐位相同实现。
- GPU 路径的可选 AOT 原生规划器只覆盖 insert 状态机（delete 仍走纯 Python）；需要先在包目录构建 `planner_kernel.dll`（`python tools/build_planner_native.py`，Zig 仅构建期需要且默认不随仓库保留，未安装时需先 `pip install ziglang`），未构建或 ABI 不符会自动回退纯 Python。构建说明、验证与本机数据见 [docs/GPU_BACKEND.md](docs/GPU_BACKEND.md)。
- 性能数字来自本机单次合成 8 s 样本的 5 次中位；其他机器、音频和参数需自行实测。长文件按块处理且可能耗很久，请保留原始文件。
- `veryslow`（旧名 `standard` / `meticulous`）允许通过 `V1_*` 环境变量做对照实验；日常使用保持默认，环境覆盖后的输出不属于 veryslow 档默认结果。
- `R=1.2、pitch=0` 是测试/试听较充分的路径；通用倍率/变调经数值与流程验证，但不对所有素材/参数承诺同等听感优势。
- Opus 只允许输入采样率<88.2kHz；AAC 纯质量 VBR q3 为 FFmpeg 实验性模式，实际码率不固定，请试听验收。试听里的 Opus 180kbps VBR 是有损预览，不能当作无损母版或客观音质评分。
- 试听里的原声与拉伸版本时长不同（原声是输入，拉伸版到同目标帧数）；四版已按共同 RMS 对齐，但原声未拉伸。
- 这是 v1.5.0 正式发布版；原始素材请自行备份。**试听反馈请注明素材、算法对比版和具体时间点。**

## 许可与第三方

**本项目原创源代码与打包配置以 Mozilla Public License 2.0（MPL-2.0）发布**，见[LICENSE](LICENSE)。MPL-2.0是文件级 copyleft：对本项目许可文件上的修改需继续以MPL-2.0公开；它可与许可不同的组件组合，但那些组件仍适用自己的许可。

- 第三方许可通知：[THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)
- 精确版本、源码URL/pin与第三方GPL/LGPL对应源码交付说明：[THIRD_PARTY_SOURCES.md](THIRD_PARTY_SOURCES.md)
- 官方许可全文、Qt/PySide6 SBOM、FFmpeg构建证据、x264/x265/FFmpeg/PyAV说明：[licenses/third_party/](licenses/third_party/)

**MPL-2.0只适用于本项目许可人有权许可的原创部分。** 当前CPU-only发布包同时捆绑PySide6-Essentials/shiboken6、Qt、PyAV、FFmpeg、x264/x265、libsndfile、NumPy、SciPy等第三方组件；具体许可以随附官方文本为准。其中FFmpeg实际DLL自报GPL-3.0-or-later，x264与x265为GPL-2.0-or-later；这些组件仍按各自条款提供，不因本项目源码改用MPL-2.0而变成MPL-2.0。PyTorch/CUDA/cuDNN不属于CPU-only Release。

再次分发CPU-only二进制时，除保留本项目`LICENSE`、第三方通知和`licenses/`外，还必须同时履行随包GPL组件的对应源码等义务：把`THIRD_PARTY_SOURCES.md`列出的精确源码归档放在同一Release，或提供同等有效的源码获取方式。

## 参与/反馈

欢迎在[Issues](https://github.com/aestheticses/noodle-stretcher/issues)反馈。提交请附：版本、输入格式/采样率/声道/时长、复现参数和界面状态；**试听反馈请注明素材、算法对比版和具体时间点**。请勿上传未获授权的音频。

---

**音乐拉面师傅 / NOODLE STRETCHER v1.5.0** · SLCI-TSM V1/V2-frac · 本地处理，不上传音频 · 项目源码许可证 MPL-2.0
