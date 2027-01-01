[中文](README.md)

# Noodle Stretcher (音乐拉面师傅)

**An open-source audio pitch shifter and pitch-preserving time-stretch tool (time-stretch & pitch-shift): lengthen or shorten music while changing its pitch as little as possible, and shift pitch independently; supports a Windows desktop GUI and a command-line interface.**

This is an **algorithm-first** audio time-scale workbench. Its core is **SLCI-TSM (Subband Local-Cycle Interpolation Time-Scale Modification)** — a pitch-preserving time-stretch approach that differs from the phase vocoder, WSOLA, and PSOLA. **The current default path is V2-frac** (floating-point natural period n+k/16 + fractional delay; the default in the CLI and UI); the legacy V1 path remains available as `--stereo-mode v1`. Many parameters and formulas below are still documented against the old V1 baseline; see the update notes below for the essentials of the standard path.

> **Keywords**: audio pitch-shifter algorithm · time-stretch without pitch change · pitch-preserving time-stretching · audio time-stretch · independent pitch shift · pitch shifter · pitch shifting · time-stretch algorithm · time-scale modification · TSM · SLCI-TSM

Current version: **v1.5.0** · Project source license: **MPL-2.0** · [Download the v1.5.0 prebuilt package](https://github.com/aestheticses/noodle-stretcher/releases/tag/v1.5.0)

> **Included in the v1.5.0 CPU prebuilt package rebuilt on 2027-01-01 (the version number remains 1.5.0)**
> - **Inter-band transition width now tracks the stretch ratio**: at an actual core ratio of `r=T/N≤1`, it stays at 0.02× the narrower adjacent bandwidth; for `r>1`, it widens along a smooth curve — 0.03 at 1.25×, 0.08 at 2×, then slowly approaches about 0.0843 — while still constrained by the `4df` lower bound.
> - **The veryslow default post-EQ now uses the final multi-ratio table `posteq5_tables_final.npz`**: it selects a row or interpolates in `log2(r)` between 0.5/0.8/1.0 (zero table)/1.038/1.1/1.25 (the halved dB-gain version)/2.0 according to the actual core ratio `r=T/N`; for `1<r≤1.038`, it uses the 1.038 table directly to bridge the discontinuity at the 1× bypass. The final table is calibrated at 44.1 kHz for the veryslow default core; fast and ultrafast still use their original single-ratio post-EQ tables.
> - **The prebuilt package has been rebuilt and replaced in place**: the single unified CPU exe was rebuilt, re-signed, and repackaged as `noodle-stretcher_v1.5.0_CPU_win-x64.zip`; the zip and overall checksum attachment of the same `v1.5.0` Release were updated. The package now adds the final post-EQ table, `README_en.md`, `PSEUDOCODE.md`, and the bilingual listening pages (40 Opus previews at about 220 kbps; the old eight top-level 180 kbps Opus previews remain). The final zip size and SHA256 are those in the Release body and the overall `SHA256SUMS.txt`.
>
> See [CHANGELOG.md](CHANGELOG.md) for the full record.

> **V1.5.0 (2026-12-28) update notes**
> - **The focus of this release: eliminate inter-channel phase drift and stabilize stereo imaging.** On the default V2-frac path, each band first builds a time map from the left channel's floating-point zero crossings, and **the right channel shares that same time map** (output metadata `stereo_mode="per_band_left_fractional_plan_shared_by_right"`), so the two channels no longer choose periods independently and drift apart in the output; stereo localization and imaging are correspondingly stable. The legacy `--stereo-mode v1` compatibility path still uses independent left/right events and is kept as a comparison.
> - **Quality profiles**: the default profile is renamed **`veryslow`** (the old names `standard` and the briefly used `meticulous` remain compatible aliases and are normalized to `veryslow`; the algorithm and output are unchanged: 87 bands / 0.16 admission / 1/16-sample grid / 32-tap / 16 phases / always fade); `fast` is upgraded to 44 bands / 0.20 admission / 1/4-sample grid with q4 integer coordinates / 16-tap Kaiser (β=5.50) / fade off; **`ultrafast`** is added (v2frac only) — 32-band U32 table, admission 0.24, an added 2/3×fs large region in the seven-region layout, input decoded and immediately converted to FP16 with audio buffers kept in FP16 afterward, and cleanup kept at order 4. The fast parameters for legacy V1/V2/V3 are unchanged.
> - **Desktop GUI**: the bilingual interface is simplified to a **single-language display**; two small boxes at the bottom-right of the window, **“□ 中文　□ ENGLISH”**, switch the entire UI language instantly when clicked (Chinese by default; `NOODLE_STRETCHER_LANG=en` selects the startup language). The quality dropdown still has only two entries (Chinese “标准 / 快速”, English “Standard / Fast”), and the existing layout and functions are unchanged; the UI's “Standard” still passes the old name `standard` underneath, which the CLI normalizes to the default profile `veryslow`.
> - **Version number**: the GUI and CLI are unified at **v1.5.0** (`python -m noodle_stretcher --version` outputs `NOODLE STRETCHER CLI 1.5.0`).
> - **Windows x64 prebuilt package**: a CPU-only package, `noodle-stretcher_v1.5.0_CPU_win-x64.zip` (a single exe containing the GUI, CLI, documentation, and licenses; the package rebuilt on 2027-01-01 replaced it in place, as noted above), is available at the [v1.5.0 Release](https://github.com/aestheticses/noodle-stretcher/releases/tag/v1.5.0).
> - **Listening update (2026-12-28)**: all of `docs/audio` was replaced with **180 kbps VBR Opus** (libopus complexity 9, 48 kHz); this project's own render path changed from V1 standard to **V1.5.0 fast (V2-frac, left/right shared time map)**, while the original / Rubber Band R3 / FFmpeg atempo paths were retained, and all four versions were realigned to the same RMS (Pop 0.150501, ambient vocal 0.164888).
> - **Measured on the same machine (ratio 1.2, pitch 0, FLAC PCM24, single wall-clock run)**: `test.wav` (48 kHz, 26.39 s) took `ultrafast` **6.63 s / 0.869 GB** (fast 9.56 s, veryslow 37.69 s); the first 40 s of a third ethnic symphony (44.1 kHz) took **9.69 s / 1.199 GB** (fast 13.11 s, veryslow 52.98 s); a 20–30 s excerpt from 幽兰操 took **2.20 s / 0.392 GB** (fast 3.18 s, veryslow 13.23 s). `ultrafast` has not been subjectively evaluated by listening; on `test.wav`, its RMS is about 1.13 dB lower than fast and about 1.68 dB lower than veryslow (the other two cases differ by <0.001 dB RMS). See [CHANGELOG.md](CHANGELOG.md) and [RELEASE_NOTES_v1.5.0.md](RELEASE_NOTES_v1.5.0.md) for details.
> - **Long-file chunking**: outer segmentation now uses a **nominal 40 s chunk, searches within ±5 s at 10 ms hops for a 0.2 s minimum-RMS cut, and overlaps by 0.2 s**; the search remains bounded by the `V18_CHUNK_WORK_FRAMES` work-frame budget.
> - Experimental environment variables tunable for fast: `V2_FRAC_FAST_TAPS`, `V2_FRAC_FAST_BETA`, `V2_FRAC_FAST_FADE`, `V2_FRAC_FAST_FADE_DIVISOR`, `V2_FRAC_FAST_CLEANUP_ORDER`, `V20_FAST_WORKERS`; their defaults are the product definition.

> **2026-12-27 update notes**
> - **V2-frac becomes the standard path**: the default is `--stereo-mode v2frac` (the CLI/UI dispatch through `v1.main` uses V2-frac); left-channel floating zero crossings/periods (1/16-sample grid), with both channels sharing one floating-point source time map and a 32-tap Kaiser-windowed-sinc fractional delay; T>N insertion and T<N deletion use the same floating-point algorithm; time-error dithering is off by default.
> - Desktop GUI, command line, and packaging now share one entry point: the two are merged into a single exe; no arguments or a double-click opens the GUI, while arguments invoke the CLI. Legacy V1 can be selected explicitly with `--stereo-mode v1`.
> - The V1 event algorithm was changed to **all zero-crossing candidates and whole-natural-period scaling by zero**; `veryslow` (then called `standard`) uses 87 bands / 0.16 admission / **time-error dithering off**, and `fast` uses 44 bands / 0.16 admission / dithering off; the six target sample rates scale with the input sample rate (48k reference ratios 1/6, 1/5, 1/4, 1/3, 1/2, 1).
> - UI text was simplified (quality shows only “标准 / 快速”); **Opus input** was added, and output defaults to the original folder.
> - The listening comparison had already been regenerated with V1 standard at that time; it was later changed to fast + Opus 180k VBR, and on 2027-01-01 updated again to the bilingual three-algorithm × four-source Opus listening set at about 220 kbps (see “Listening” below). See [CHANGELOG.md](CHANGELOG.md) for all changes.

---

## Algorithm: SLCI-TSM

### 0. In one sentence, and the core intuition

SLCI-TSM does something straightforward: **lengthen or shorten music while preserving its original pitch as much as possible.**

V1 first splits each channel into many narrow bands via **FFT** (veryslow: 87 active bands + 1 very-low-frequency branch; fast: 44 active bands + 1 branch). Each active band can be viewed as a waveform that varies over time. V1 defines natural periods using **zero crossings**: for each zero crossing `cz[i]`, the waveform between it and the next same-direction zero crossing `cz[i+2]` is one complete natural period; both rising and falling zero crossings are candidate anchors.

- **To lengthen**: keep all original periods; when the output time falls behind by more than **half** of the current natural period, **copy that period exactly** and insert the copy.
- **To shorten**: when the output time runs ahead by more than **half** of the current natural period, **skip** that entire natural period.
- Insertions and deletions work in whole natural periods; **the period itself is never resampled or scaled**; any integer-rounding difference is handled only by trimming or zero-padding at the end of the output.
- **The left and right channels are fully independent**: every band and every channel uses its own zero crossings, natural periods, and events, with no shared anchors, averaged periods, or shared time map.

```text
Lengthen: … orig. period  orig. period  orig. period [exact copy] orig. period …
Shorten:  … orig. period  orig. period  orig. period  orig. period …
                   └── skip the entire natural period ──┘
```

### Listening

The new listening pack (4 original files × 3 algorithms × 3 conditions, 40 files in total) is available in two pages, Chinese and English. Both share the same set of Opus VBR ~220 kbps listening files:

- [Chinese listening page](https://aestheticses.github.io/noodle-stretcher/listening.html)
- [English listening page](https://aestheticses.github.io/noodle-stretcher/listening_en.html)

The listening audio consists of lossy Ogg Opus previews (48 kHz stereo, measured average about 219 kbps) transcoded directly from loudness-aligned FLAC masters; objective readings apply only to the FLAC masters. The pages have no blind listening and label every item explicitly; objective readings are not listening conclusions.

### Natural-period insertion/deletion illustration

![V1: after splitting the original audio into bands, the selected band feeds natural-period insertion/deletion](docs/images/slci_cycle_insert_delete.svg)

*Top: the original audio is split by FFT into many bands, and the selected band feeds the “original” waveform below. Lower left: for λ>1, one complete natural period is copied unchanged after a zero crossing; lower right: for λ<1, one complete natural period is skipped. This is a structural diagram, not a recording of a real waveform; a PNG version is [here](docs/images/slci_cycle_insert_delete.png).*

### 1. First choose the “core ratio” λ: how duration R and pitch p work together

The user provides two independent parameters:

- `R`: final duration ratio (output duration ÷ input duration; `>1` lengthens, `<1` shortens), default `1.20`;
- `p`: pitch shift in semitones, default `0`; target pitch ratio `S = 2^(p/12)`.

The SLCI-TSM core itself **only performs pitch-preserving time-scaling**. Let the input length be `N` frames:

```text
Final output frames   M = round(R × N)
Core target frames    L = round(M × S)
Core ratio            λ = L / N ≈ R × S
```

The core first turns `N` frames into `L` frames (pitch-preserving SLCI-TSM); a final **band-limited polyphase resampling** stage then turns `L` frames back into `M` frames. The resampling speed is about `L/M ≈ S`, which introduces the pitch change while bringing the duration back to exactly `R`. When `p=0` (`L=M`), the final resampling stage is skipped automatically.

A few examples:

| User intent | R | p | S | Core λ | What happens |
|---|---:|---:|---:|---:|---|
| Lengthen 1.5×, no pitch change | 1.5 | 0 | 1.0 | 1.50 | The core inserts periods to reach 1.5N frames; done |
| Duration unchanged, up one octave | 1.0 | +12 | 2.0 | 2.00 | The core first stretches 2× → band-limited resampling compresses back to N frames |
| Lengthen 2×, down one octave | 2.0 | −12 | 0.5 | 1.00 | The core does nothing → band-limited resampling turns N frames into 2N frames |
| Lengthen 1.5×, up 3.2 semitones | 1.5 | +3.2 | ≈1.203 | ≈1.805 | The core stretches 1.805× → resampling lands on 1.5N frames |

V1 reuses V20's fixed band edges and frame-count control (veryslow: 87 active bands; fast: 44 bands); the cleanup and post-EQ filters are still computed at the actual `fs`.

### 2. Band splitting: veryslow 87 bands / fast 44 bands and complementary high-pass decomposition

V1 does not introduce another band table; it directly reuses V20's two fixed tables and performs the full band split independently for each channel:

- **veryslow (default; old names standard / meticulous)**: 1 very-low-frequency branch + 87 active bands. Active band 1 is approximately 28.3058–35.656 Hz, followed by 2-semitone bands and 1-semitone bands; the upper bound of the topmost band is infinite, effectively reaching the input Nyquist frequency.
- **fast**: the H46 merged table, 1 very-low-frequency branch + 44 active bands. Low and mid frequencies are more sparsely spaced, while high frequencies are denser.
- **The very-low-frequency branch** performs only linear time interpolation: no periodic insertion/deletion, cleanup, per-band RMS, or post-EQ. Summed with all active bands, it still reconstructs the original signal.

Let the complete channel signal undergo one `X = rfft(x)`. For each band boundary, define a smooth complementary high-pass mask `h_k(f)`; band `k` in the frequency domain is `m_k = h_k − h_{k+1}`. By linearity of the FFT, this becomes a telescoping sum:

```text
z_k = irfft(X · h_k)
band_k = irfft(X · (h_k − h_{k+1})) = z_k − z_{k+1}
```

Therefore, when sweeping in order, **`z_k` at each shared boundary is computed only once and shared by the two adjacent bands**. Across its six core sample-rate regions, V1 continues to use V20's admission rule: a band enters a lower-rate region only if its upper bound is `≤ admission factor × target core sample rate`; otherwise it is promoted to a higher rate. The default admission factor is `0.16` for both veryslow and fast (veryslow can override it with `V1_CORE_ADMISSION_RATIO`). The six target sample rates are no longer fixed absolute values anchored at 48k; they use the 48k values `8000/9600/12000/16000/24000/48000` as reference ratios and **scale with the input sample rate**: 48k→original table, 44.1k→`7350/8820/11025/14700/22050/44100`, 96k→`16000/19200/24000/32000/48000/96000`.

### 3. How each sub-band finds local periods

For each channel and each active band's time-domain signal `x_k[n]`:

1. Find all **rising and falling zero crossings** `cz[0], cz[1], …` in that band;
2. The candidate natural period for each zero crossing `cz[i]` runs from it to the next **same-direction** zero crossing: `cz[i+2] − cz[i]`; a rising crossing starts a positive period and a falling crossing starts a negative period; events may alternate between the two directions and are not restricted to even/odd indices;
3. Each channel independently computes its zero crossings, periods, and events; it does not read the other channel or average the two channels;
4. A long silent plateau below −160 dB relative to the band peak and at least one typical natural period long does not participate in period events; it is handled only by zero-padding at its start (R>1) or removing silence from its end (R<1);
5. When there are too few zero crossings (`<4`) or no usable natural periods, the whole band is not resampled; the original band is only trimmed or zero-padded at the end to the target frame count.

So a “period” is always a real, complete natural period of some sub-band — not a fixed window function and not a beat unit.

### 4. Lengthening λ > 1: copying whole periods with zero scaling

V1 decides when to insert based on the cumulative time error at each anchor. Let the anchor's original position be `a`, the period `period = cz[i+2]−cz[i]`, and `delta` the cumulative number of output samples already inserted:

```text
err_num = T*a − N*(a + delta)
Default half_period rule: 2*err_num > N*period  →  after this period, copy period frames exactly as-is
```

After insertion, `delta` increases by `period`, and the current anchor is tested again to see whether more copies are needed; the same anchor can insert multiple consecutive copies. **The entire inserted segment `x[a:a+period]` is sample-for-sample identical to the source period; no band-limited/linear resampling is applied, and no two-channel averaging is done.** The old rules (“insert the third period's copy every 5 periods” and “largest remainder allocation”) are no longer used.

**Time-error dithering (off by default)**: neither veryslow nor fast adds time-error dithering by default. The legacy `uniform` mode (`d ∈ (−0.1,+0.1)`, comparing `err_num + N*d`) remains only as an experimental path: enable it explicitly with `V1_DITHER_MODE=uniform` and `V1_DITHER_AMPLITUDE=0.1`; the seed is fixed at `20261227`, with an independent stream per channel (seed + channel number). `V1_TRIGGER_RULE=zero_sign` and `V1_DITHER_SEED` are still available for controlled experiments.

After all events are complete, any small integer-frame difference between the natural length and the target is handled only at **the end of the output** by trimming or zero-padding; adjacent periods or the whole band must never be resampled.

### 5. Shortening λ < 1: directly skipping whole natural periods

Shortening is an independent branch, not a negation of the lengthening formula:

1. For each anchor, compute `err_num = T*a − N*(a + delta)` in the same way;
2. Under the default rule `2*err_num < −N*period`, **skip the entire current natural period**;
3. Deletion also uses the half-period trigger (no time-error dithering by default); skipped periods do not overlap, and processing continues after the end of that period;
4. If a band has too few zero crossings (`<4`), do not force deletion; keep the original band and trim/pad at the output end to the target frame count;
5. For a long silent plateau, remove silent samples only from the end of the plateau; do not touch adjacent voiced periods or select natural periods across silence.

The old hierarchical random period selection, equal-length exchange fine-tuning, and post-deletion remainder band-limited resampling are no longer used for V1 period events.

### 6. After period operations: cleanup, summation, RMS, and static post-EQ

Local insertion/removal of periods causes out-of-band leakage and period-boundary artifacts in sub-band waveforms, so each band is finalized in its original order:

- **Per-band zero-phase cleanup**: magnitude-squared response of a 4th-order Butterworth `|H_sos(e^jw)|²`, applied as zero-phase frequency-domain processing; veryslow's 87 active bands and fast's 44 active bands both take this step; the very-low-frequency linear branch is not cleaned up.
- **Per-band energy correction**: each active band records its input mean square `pin` before stretching; after cleanup, `pout` is computed, and `sqrt(pin/pout)` is applied as gain, limited to ±12 dB.
- **Summation and RMS restoration**: the channel's active bands are aligned to the same target frame count, summed, and then restored to the RMS of the input channel's active-band sum branch.
- **Static post-EQ**: veryslow selects a row or interpolates in `log2(r)` from the final multi-ratio table `posteq5_tables_final.npz` according to this core run's actual ratio `r=T/N` (the `1.25×` row is the halved dB-gain version); fast and ultrafast still use their own original single-ratio tables. Then zero-phase frequency-domain magnitude equalization recovers the small dips at band edges; RMS is preserved after this step. The final multi-ratio table is calibrated at 44.1 kHz for the veryslow default core, with a frequency axis of 0–22050 Hz.
- **Peak protection**: if the overall peak is `> 1`, all samples in all channels are multiplied by the same gain to normalize to 0 dBFS, then written as FLAC PCM24; otherwise the original level is kept and inter-channel proportions remain unchanged.

So the final output is not the “sound” of any single band, but the coherent superposition of multiple processed bands: **each channel has a complete set of active bands (veryslow 87 / fast 44) plus one very-low-frequency linear time-interpolation branch**. `cleanup/EQ` determines how the bands are recombined after time-scaling.

### 7. How it differs from other time-stretch methods

| Method | Core operation | Typical characteristics |
|---|---|---|
| Ordinary resampling / speed change | Change playback rate | Duration and pitch are coupled; pitch cannot be shifted or preserved independently |
| STFT phase vocoder | Advance phase between frames, rearrange spectral frames | Mature and pitch-preserving; transients smear easily, and sustained tones may sound phasey/“underwater” |
| WSOLA/OLA family | Find similar frames in the waveform and overlap-add them | Common for speech; fixed windows and similarity search determine the trade-off; large stretches may repeat or trail |
| **SLCI-TSM / V1 (this project)** | **For every channel and sub-band, find natural periods from all zero crossings; copy or skip whole periods according to half-period time error; never resample periods; per-band cleanup/EQ** | Original period samples are not resampled; periods adapt to the local waveform; the cost is per-band zero finding and filtering plus relatively high computation; strongly aperiodic signals fall back to end-only trimming/padding |

SLCI-TSM is not a “just stretch the waveform” idea. Its trade-off is explicit: **preserve the samples of existing natural periods as much as possible, concentrate duration changes into exact copies or whole-period skips, and then repay the frequency-domain cost with band-level cleanup and calibrated EQ**.

### 8. Design trade-offs and validation status (do not ignore)

- V1's `veryslow` and `fast` both pass automated tests (frame counts, per-sample checks, profile defaults, long-file streaming, UI/CLI end-to-end); the `0.16 / 0.16` admission, half-period threshold, and **time-error dithering off by default** are V1's locked definition, and the six target rates scale with the input fs.
- The general `λ>1`, `λ<1` branches and independent pitch shift use the same family of insertion/deletion mechanisms, and have passed numeric, frame-plan, multi-sample-rate, and UI/packaging workflow validation; however, **it is not a validated claim that “all ratios, all pitches, and all music styles are better than other algorithms”**. Different algorithms have different trade-offs; judge with the listening material below and your own material.
- “Preserving the samples” of original periods is not mathematical losslessness: cleanup, post-EQ, and final peak normalization still change the waveform; for strongly aperiodic/transient signals, the meaning of period peaks weakens, and keeping the original band with end trimming/padding is a deliberate fallback.
- The algorithm is deterministic (no random dithering by default; if the legacy dithering path is explicitly enabled, it still uses a fixed seed); no machine-learning models or external cloud services are used. Input audio is processed locally only.

### 9. Pseudocode

The complete core pseudocode for the current default path **V2-frac** is in [PSEUDOCODE.md](PSEUDOCODE.md). That file also keeps the original V1 high-level overview and numerical walkthrough from this README as a historical appendix.

### 10. Where to start reading or modifying the code

The V1 entry point is [`src/noodle_stretcher/core/v1.py`](src/noodle_stretcher/core/v1.py). It replaces only event planning/assembly; the outer band splitting, six-region rendering, cleanup, RMS, post-EQ, and file IO reuse V20's CPU flow; v17–v20 are internal math libraries. To read or modify V1, use this table:

| Step you want to inspect | Function / constant | Purpose |
|---|---|---|
| Duration/pitch → frame plan | `v17.plan_controls()` | `M`, `L`, `S`, `λ`, and actual pitch |
| Band tables | `v20.V20_BAND_EDGES`, `v20.V20_FAST_BAND_EDGES` | veryslow 87 active bands / fast 44 active bands |
| Zero crossings | `v18.zero_crossings()` | Rising/falling zero crossings within one channel and one band |
| V1 event plan | `v1.plan_events_v1()` | All zero-crossing candidates, half-period threshold, silent plateaus; no time-error dithering by default |
| Whole-period assembly | `v1._assemble_plan_v1()` / `v1.stretch_band_v1()` | Copy/skip whole periods exactly; end trimming/padding only |
| Independent-channel entry | `v1.stretch_band_v1_joint()` | Independent events per channel; no dithering by default |
| V1 whole file | `v1.stretch_signal_v1_components()` / `v1.process_wav()` | Switch to the V1 core; whole-file output/return metadata |
| Outer layer | `v20.stretch_signal_v20_components()` | Band splitting, six-region rendering, cleanup, RMS, post-EQ |

The legacy serial/experimental functions in `v18`–`v20` remain for historical use but are no longer selectable public versions. `ui/studio.py` only collects parameters and displays status and progress; it does not change the algorithm.

### 11. Default algorithm parameters quick reference (V1, 48 kHz)

| Parameter | Default | Meaning / effect |
|---|---|---|
| Active bands | veryslow `87` / fast `44` | Each adds 1 very-low-frequency linear-interpolation branch; left and right channels are split independently |
| Candidate anchors | All rising/falling zero crossings | Period for `cz[i]` runs to the next same-direction zero crossing `cz[i+2]`; no fixed parity |
| Lengthen/shorten trigger | `half_period` | `2*err_num > N*period` inserts, `2*err_num < −N*period` deletes; `V1_TRIGGER_RULE=zero_sign` is optional |
| Six-region core admission | V1/V2/V3: veryslow `0.16` / fast `0.16`; **V2-frac fast `0.20`** | A band enters a lower-rate region only if its upper bound is `≤ factor × target core sample rate`; otherwise it is promoted to a higher rate; the six core target sample rates scale with input fs |
| Time-error dithering | **Off by default** (veryslow / fast) | The legacy experiment can explicitly set `V1_DITHER_MODE=uniform` + `V1_DITHER_AMPLITUDE=0.1`; seed `20261227`, independent stream per channel |
| Whole-period scaling | **Off** | Inserted periods are copied exactly; deletion does not resample adjacent periods; end trimming/padding only |
| cleanup | 4th-order Butterworth magnitude squared, zero phase | Per active band; not applied to the very-low-frequency linear branch |
| Per-band energy correction | `sqrt(pin/pout)`, limited to ±12 dB | Restores input band power after cleanup |
| Post-EQ | veryslow: final multi-ratio table selected/interpolated by actual core ratio `T/N`; fast/ultrafast: original single-ratio tables | Zero-phase frequency domain; RMS preserved after equalization |
| Output/peak | FLAC PCM24; if `pre_peak>1`, whole-segment normalization to 0 dBFS | All channels share the same gain; OPUS/AAC are optional lossy outputs |

These constants are concentrated in `v1.py`, `v20.py`, `v19.py`, `v18.py`, and the calibration tables; `v20_posteq_table_for_ratio()` in `v20.py` handles final post-EQ table selection/interpolation; `posteq5_tables_final.npz` has SHA-256 `3cb3ea29bb22db24857c577ce9f4de000822fb2d2baa53b324cc56e81da92117`. Before changing band tables, thresholds, dithering, or cleanup, rerun the numeric/UI/packaging tests and listen again.

---

## Speed optimizations (secondary: engineering that makes the algorithm run)

Same machine: i5-12600KF (10 physical / 16 logical cores), 32 GiB, Windows 10 x64; C#456 8-second 48 kHz stereo input, `--ratio 1.038 --pitch 1 --output-format flac`; after 1 warm-up per profile, the median of 5 fresh-process runs (whole process-tree sampling). **Full method, raw data, and targets not met are in [docs/PERFORMANCE.md](docs/PERFORMANCE.md).**

| profile | Metric | Before optimization | After optimization | Change |
|---|---:|---:|---:|---:|
| veryslow | End-to-end wall time | 9.747 s | **5.883 s** | −39.6% |
| veryslow | Cumulative process-tree CPU | 15.344 s | **11.078 s** | −27.8% |
| veryslow | Peak working set | 502.6 MiB | **356.4 MiB** | −29.1% |
| veryslow | Peak commit | 1498.6 MiB | 1300.9 MiB | −13.2% |
| fast | End-to-end wall time | 6.457 s | **3.992 s** | −38.2% |
| fast | Cumulative process-tree CPU | 9.266 s | **6.438 s** | −30.5% |
| fast | Peak working set | 449.6 MiB | **318.7 MiB** | −29.1% |
| fast | Peak commit | 1446.4 MiB | 1270.2 MiB | −12.2% |

Before and after optimization, the veryslow and fast outputs are sample-identical PCM (9 output hashes identical for each profile). This round's optimizations include scalar loops and chunked memory for V1 event planning, chunked in-place Horner evaluation for cleanup gain, elimination of whole-band copies, shared large-region accumulation, and streaming output for long files; no locked veryslow/fast parameters were changed.

Current V1 is **CPU-only**: the old GPU path, PyTorch/CUDA specifics, and “CPU/GPU switching” are not in this version. The 8-second reference sample takes about 4–6 seconds per run on this machine; long tracks are processed in chunks, and speed depends on the CPU and the material.

---

## Features and usage

- **Time stretching**: ratios >1 lengthen and <1 shorten; **independent pitch** shifts in semitones (including fractional values), without interfering with duration.
- **Input**: the desktop version supports WAV, FLAC, MP3, OGG, OPUS, and M4A, with drag-and-drop/multi-file batch queueing. The command-line version supports WAV, FLAC, MP3, OGG, and OPUS (use the desktop GUI for M4A).
- **Output**: FLAC PCM24 (default/lossless); Opus 220 kbps VBR (libopus c9, 48 kHz; selectable only for input fs<88.2 kHz); AAC pure-quality VBR q3 (FFmpeg native; actual bitrate varies with content).
- **Local and offline**: audio is never uploaded; output defaults to the folder containing the source audio, and if the source folder is not writable it automatically falls back to a writable folder and shows the actual path. Before starting, it runs a real writability probe and estimates disk space.
- **Progress and interruption**: real stage progress plus completion/failure recovery UI; the long-file status bar shows “processing chunk i/n” (each chunk about 35–38 seconds, so long tracks will not finish in seconds).
- **UI language**: the GUI shows text in only the current language; two small boxes at the bottom-right of the window, “□ 中文 □ ENGLISH”, switch between Chinese and English instantly (Chinese by default; `NOODLE_STRETCHER_LANG=en` selects the startup language).
- **Quality profiles**: the GUI dropdown shows only “标准 / 快速” (Chinese) or “Standard / Fast” (English), which map internally to the legacy aliases `standard` and `fast`; `standard` is normalized by the CLI to the default profile `veryslow`. The CLI also provides `ultrafast` (default v2frac only); the GUI does not expose active bands, admission factors, dithering, or other internal parameters.
- **Jelly animation**: the original window's jelly animation is retained; disable it with `NOODLE_STRETCHER_JELLY=0`.

### Download the prebuilt package (Windows x64, no installation)

Go to [GitHub Releases v1.5.0](https://github.com/aestheticses/noodle-stretcher/releases/tag/v1.5.0) to download the **CPU-only prebuilt package**:

`noodle-stretcher_v1.5.0_CPU_win-x64.zip`

After extracting, run `noodle-stretcher_v1.5.0_CPU_win-x64\音乐拉面师傅_CPU.exe`.

1. Extract it to a directory where you have write permission;
2. Keep `音乐拉面师傅_CPU.exe` and `_internal` in the same directory;
3. Double-click `音乐拉面师傅_CPU.exe` to open the desktop GUI; run it from a terminal with arguments to use the CLI.

The downloaded build **contains only the CPU path**: no PyTorch/CUDA/cuDNN, and no Python required. The exe carries a self-signed developer signature (see [packaging/SIGNING.md](packaging/SIGNING.md)) and does not claim public CA certification. See [packaging/README.md](packaging/README.md) for detailed building, re-signing, and manifests.

The zip includes a per-file `SHA256SUMS.txt`; the Release page also provides an overall `SHA256SUMS.txt` for the zip and the third-party source archives.

### Run from source

```powershell
git clone https://github.com/aestheticses/noodle-stretcher.git
cd noodle-stretcher

python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -U pip
.\.venv\Scripts\python.exe -m pip install -e ".[ui]"

# Desktop GUI
.\.venv\Scripts\python.exe -m noodle_stretcher
# Command-line help
.\.venv\Scripts\python.exe -m noodle_stretcher --help
```

V1 uses only the CPU; there is no need to install torch/CUDA. The test environment is Windows 10 x64, Python 3.12.14, 16 logical cores; other systems/versions have not been tested.

### Command line

The same exe or source entry point handles both the GUI and the CLI: no arguments launch the GUI, while arguments invoke the CLI. Use `--help` for all options; see [docs/CLI.md](docs/CLI.md) for details.

```powershell
# Packaged exe: arguments = command line
.\dist\音乐拉面师傅_CPU\音乐拉面师傅_CPU.exe input.wav output.flac `
  --ratio 1.2 --pitch 0 --profile veryslow --output-format flac

# From source
.\.venv\Scripts\python.exe -m noodle_stretcher input.wav output.flac `
  --ratio 1.2 --pitch 0 --profile veryslow --output-format flac

# Options: --profile veryslow|fast|ultrafast (legacy names standard / meticulous are still accepted); --output-format flac|opus|aac; --pitch in semitones; --ratio = output/input duration
# --version prints the version (1.5.0); the legacy --backend-v1 compatibility entry remains available
```

### Environment variables (V1-specific)

| Variable | Default | Purpose |
|---|---|---|
| `V1_WORKERS` | `8` | Number of parallel workers (shared by both profiles) |
| `V1_TRIGGER_RULE` | `half_period` | Can be set to `zero_sign` for the legacy zero-threshold rule; the default is the half-period threshold |
| `V1_CORE_ADMISSION_RATIO` | `0.16` | Six-region core admission factor for **veryslow** (legacy V1/V2/V3 fast is fixed at 0.16; V2-frac fast is fixed at 0.20) |
| `V1_DITHER_MODE` | `off` | **veryslow**: no dithering by default; set `uniform` to explicitly enable the legacy experimental path |
| `V1_DITHER_AMPLITUDE` | `0.0` | Frame-error dithering amplitude for **veryslow** (default 0; the legacy experiment uses `0.1`) |
| `V1_DITHER_SEED` | `20261227` | Base random seed when dithering is enabled (each channel = base+ch) |

veryslow and fast now both default to `off / 0.0` (no time-error dithering); veryslow can use the environment variables above to explicitly restore the legacy `uniform` experimental path, while fast's `0.16 / off / 0.0` is not overridden by the last four environment variables.
The legacy V21-free `V21_FREE_*` variables are no longer used in the current V1.

### Directory structure

```text
src/noodle_stretcher/
  core/v1.py              Legacy V1 algorithm, compatibility event plan, public CLI entry (dispatches to v2frac by default)
  core/v2_frac.py         Current standard path V2-frac: floating-point period n+k/16 + fractional delay
  core/v17.py             Internal math library: frame plan, band tables/masks
  core/v18.py             Internal math library: zero crossings, cleanup, long-file chunking
  core/v19.py             Internal math library: per-band/per-region scheduling
  core/v20.py             Internal math library: 87-band / H46 44-band tables, calibration, six-region resources
  cli.py                  Unified entry: GUI with no arguments, command line with arguments
  cli_v1.py               Command-line argument entry
  ui/studio.py            PySide6 desktop GUI (uses the standard V2-frac path by default)
  gpu/gpu2pipe.py         CPU numerical/band-table functions reused by V1 (not a GPU backend)
  export/audio.py         Opus/AAC encoding
docs/audio/               Listening Opus (new listening pack in 220k VBR subdirectories; legacy top-level 180k comparison retained), old notes and previews.json
docs/images/              V1 natural-period insertion/deletion illustration (SVG/PNG)
docs/CLI.md               Command-line usage
docs/PERFORMANCE.md       Performance method, before/after data, failed attempts, and known limitations
packaging/                PyInstaller spec for the single unified exe, signing notes
tests/                    Regression, GUI, and command-line tests
licenses/                 Third-party license texts / SBOM
```

## Known limitations

- **Stereo phase/imaging**: the default V2-frac path shares a single time map between left and right within each band, resolving inter-channel phase drift and providing accurate stereo imaging; only the legacy `--stereo-mode v1` compatibility path still selects periods independently for left and right, so its output image may spread; it is kept for comparison.
- **CPU only**: V1 offers no GPU path; `gpu2pipe` is only reused pure-CPU numerical functions. Legacy GPU features and PyTorch/CUDA are outside this version's scope.
- Performance figures come from the median of 5 runs on one locally synthesized 8 s sample; other machines, audio, and parameters need their own measurements. Long files are processed in chunks and may take a long time; keep your original files.
- `veryslow` (old names `standard` / `meticulous`) allows controlled experiments through `V1_*` environment variables; for everyday use keep the defaults, since output after environment overrides is not the default veryslow result.
- `R=1.2, pitch=0` is the most thoroughly tested and auditioned path; general ratios and pitch shifts have passed numerical and workflow validation, but no equally strong listening advantage is promised for every piece of material or every parameter.
- Opus accepts only input sample rates <88.2 kHz; AAC pure-quality VBR q3 is an experimental FFmpeg mode and its actual bitrate is not fixed, so evaluate it by listening. The listening page's Opus VBR ~220 kbps is a lossy preview and must not be treated as a lossless master or an objective quality score.
- On the listening page, originals keep their original duration and stretched versions reach their own target frame counts; loudness alignment and objective readings apply only to the FLAC masters and are not used to score Opus previews.
- This is the v1.5.0 release; back up your original material yourself. **For listening feedback, identify the source material, algorithm variant, and exact time point.**

## License and third parties

**This project's original source code and packaging configuration are released under the Mozilla Public License 2.0 (MPL-2.0)**; see [LICENSE](LICENSE). MPL-2.0 is file-level copyleft: modifications to files licensed by this project must continue to be made available under MPL-2.0; it can be combined with components under different licenses, but those components remain under their own licenses.

- Third-party license notices: [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)
- Exact versions, source URLs/pins, and corresponding-source delivery notes for third-party GPL/LGPL components: [THIRD_PARTY_SOURCES.md](THIRD_PARTY_SOURCES.md)
- Official license texts, Qt/PySide6 SBOM, FFmpeg build evidence, and x264/x265/FFmpeg/PyAV notes: [licenses/third_party/](licenses/third_party/)

**MPL-2.0 applies only to original parts that this project's licensors have the right to license.** The current CPU-only release also bundles third-party components including PySide6-Essentials/shiboken6, Qt, PyAV, FFmpeg, x264/x265, libsndfile, NumPy, and SciPy; specific licenses are governed by the accompanying official texts. In particular, the FFmpeg DLL bundled here reports GPL-3.0-or-later, and x264 and x265 are GPL-2.0-or-later; these components are provided under their own terms and do not become MPL-2.0 merely because this project's source code moved to MPL-2.0. PyTorch/CUDA/cuDNN are not part of the CPU-only Release.

When redistributing CPU-only binaries, in addition to keeping this project's `LICENSE`, third-party notices, and `licenses/`, you must also fulfill the corresponding source obligations for the GPL components in the package: place the exact source archives listed in `THIRD_PARTY_SOURCES.md` in the same Release, or provide an equally effective way to obtain the source.

## Contributing / feedback

Feedback is welcome through [Issues](https://github.com/aestheticses/noodle-stretcher/issues). When submitting, include: version, input format/sample rate/channels/duration, reproduction parameters, and UI state; **for listening feedback, identify the source material, algorithm variant, and exact time point**. Do not upload audio you are not authorized to share.

---

**Noodle Stretcher / 音乐拉面师傅 v1.5.0** · SLCI-TSM V1/V2-frac · Processed locally; audio is not uploaded · Project source license MPL-2.0
