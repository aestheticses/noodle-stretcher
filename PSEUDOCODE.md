# V2-frac 核心算法伪代码

本文描述当前默认线路 **V2-frac** 的核心算法：把每个频带的输入波形按浮点自然周期插入或删除，再用带限分数延迟从同一份源时间映射中读出左右声道。

对应实现见源码 [`src/noodle_stretcher/core/v2_frac.py`](src/noodle_stretcher/core/v2_frac.py)。

阅读约定：

- 下面写的是**算法结构**，不是可执行代码；变量下标和区间均按数学语义书写。
- 参数取默认 **veryslow** 档；本文不写性能优化/工程加速部分（并行、分块、缓存、GPU、分带多速率、低精度或整型坐标快路径等均不展开），它们不应改变这里的事件、共享映射和合成关系。
- 整轨外层复用现有 V20/V19 的分带、cleanup、增益、RMS、静态后 EQ（veryslow 按实际核心倍率选最终多倍率表）和末端重采样框架；本文完整写出 V2-frac 替换的“单带事件核心”，并保留它与外层衔接所需的全部帧数和坐标关系。
- 文件末尾的附录 A、B 是 README 原有 V1 记录的原文存档，只作历史对照，不是当前默认线路的伪代码。

## 0. 记号与默认常量

设输入有 `N` 帧、`C=1` 或 `2` 个声道。一次处理的帧数关系为：

```text
M = round(R * N)                  # 最终输出帧数
S = 2^(p / 12)                    # 目标音高倍率
T = round(M * S)                  # 核心目标帧数（源码中记作 L）
λ = T / N                         # 核心倍率 ≈ R * S
```

`R` 是时长倍率，`p` 是半音数。核心 V2-frac 只负责把 `N` 帧变成 `T` 帧并保持原音高；当 `T != M` 时，外层再用带限多相重采样把 `T` 帧变成 `M` 帧，从而产生独立变调。

单带伪代码中的 `T` 就是这里的核心目标帧数（即源码中的 `L`）。核心使用的默认常量：

| 项目 | 默认值 | 含义 |
|---|---:|---|
| 活动带 | `87` 条 | veryslow；另加 `1` 条极低频支路，左右声道各自分带 |
| 周期网格 | `period_denom = 16` | 零交叉位置和自然周期量化到 1/16 原采样点 |
| 分数延迟 | `taps = 32`、`phases = 16`、`beta = 8.6` | Kaiser 窗 sinc，多相表；32 个抽头 |
| 接缝淡化 | 默认开启，`fade_divisor = 4` | 每段淡化 `F = max(1, round(周期或删除长度 / 4))` 帧 |
| 静音阈值 | `1e-8` 相对带峰值 | 约 −160 dB；低于它的样点视为静音 |
| 事件触发 | `half_period` | 默认无时间误差抖动 |

`round` 表示取最近整数；`floor`、`ceil` 分别是向下、向上取整。`sinc(t) = sin(πt)/(πt)`，`sinc(0)=1`；`I0` 是零阶第一类修正贝塞尔函数。

---

## 1. 整轨流程

外层继续使用 V20 的分带/cleanup/固定增益/RMS/静态后 EQ 框架；veryslow 的最终后EQ表按本次核心实际倍率 `r=T/N` 选表/插值，fast/ultrafast 保留各自原有的单倍率表。V2-frac 只替换每个活动带的伸缩核心。
输入解码、低采样率输入预处理等条件继续沿用外层；下面的 `x` 指进入核心分带前的 `N × C` 声道数据。

```text
PROCESS(x[N, C], fs, R, p):
    M = round(R * N)
    S = 2^(p / 12)
    T = round(M * S)

    if T == N and M == N:
        y = copy(x)
    else:
        if T != N:
            high, low = CORE_AND_SUM(x, fs, T)
        else:
            # 核心倍率恰为 1：不调用周期插删核心。
            # 若还要独立变调（T != M），外层只做低频/高频分路和末端重采样。
            high, low = SPLIT_AT_LOW_EDGE(x, fs)

        if T != M:
            high = BANDLIMITED_RESAMPLE(high, T, M)
            low  = BANDLIMITED_RESAMPLE(low,  T, M)
            for c in 0 .. C-1:
                r_in = RMS(x[:, c])
                r_hi = RMS(high[:, c])
                if r_in > 0 and r_hi > 0:
                    high[:, c] *= r_in / r_hi

        y = high + low

    # 整段所有声道共享同一个峰值保护增益，不做逐声道归一。
    peak = max(abs(y))
    if peak > 1:
        y *= 1 / peak

    return WRITE(y, fs)            # 默认 FLAC PCM24
```

### 1.1 `CORE_AND_SUM`：分带、逐带 V2-frac、cleanup 与相加

```text
CORE_AND_SUM(x[N, C], fs, T):
    > 1) 每个声道独立分带；分带使用 V20 的固定边界和互补高通掩码。
    >    对声道 c，记 X = rfft(x[:, c])，h_k 是第 k 个边界的高通掩码，
    >    z_k = irfft(X * h_k)。相邻两带共用同一个 z_k：
    >        band_k = z_k - z_{k+1}，k = 1 .. 86
    >        band_87 = z_87
    >    这样分带是互补的，活动带之和加低频支路恢复原声道。
    for c in 0 .. C-1:
        X = RFFT(x[:, c])
        for k in 1 .. 87:
            Z[k] = IRFFT(X * HIGHPASS_MASK(edge[k]))
        low[:, c] = x[:, c] - Z[1]              # 极低频支路
        low_out[:, c] = LINEAR_TIME_RESAMPLE(low[:, c], T)
        for k in 1 .. 87:
            if k < 87:
                bands[k][:, c] = Z[k] - Z[k + 1]
            else:
                bands[k][:, c] = Z[k]

    > 2) 每个活动带分别调用 V2-frac 单带核心。
    high = zeros(T, C)
    for k in 1 .. 87:
        y_band = V2FRAC_BAND(bands[k], fs, T)
        for c in 0 .. C-1:
            pin = MEAN(bands[k][:, c]^2)
            z = ZERO_PHASE_CLEANUP(y_band[:, c], edge[k], edge[k+1], fs)
            pout = MEAN(z^2)

            g = 1
            if pin > 0 and pout > 0:
                g = sqrt(pin / pout)
                g = CLAMP(g, 10^(-12/20), 10^(+12/20))
            high[:, c] += g * z

    > 3) 每个声道的活动带合成结果恢复到输入该声道整段的 RMS，
    >    再做零相位静态后 EQ（veryslow 用最终多倍率表并按 r=T/N 选表/插值；
    >    fast/ultrafast 用原有单倍率表）；EQ 后保持 RMS。
    for c in 0 .. C-1:
        r_in = RMS(x[:, c])
        r_hi = RMS(high[:, c])
        if r_in > 0 and r_hi > 0:
            high[:, c] *= r_in / r_hi
        high[:, c] = STATIC_POST_EQ(
            high[:, c], fs, veryslow_EQ_TABLE_FOR_RATIO(T / N))

    return high, low_out
```

备注：

- `low` 是 0–约 28.3 Hz 的极低频支路，只做线性时间重采样，不做周期插删、cleanup、单带增益或后 EQ；它与活动带相加恢复原声道。
- 活动带 `band_k` 的每个声道各自 cleanup 和增益校正，但事件规划只在 V2-frac 单带入口里做一次，时间映射由左右声道共享（见后文）。
- 活动带合成的 RMS 校正目标是输入该声道整段的 RMS；之后静态后 EQ 保持校正后的 RMS，最后再叠加低频支路。

### 1.2 外层复用的两个滤波器

```text
ZERO_PHASE_CLEANUP(b, lo, hi, fs):
    # 4 阶 Butterworth cleanup，幅频响应平方后做零相位频域处理。
    # 对有限 [lo, hi]，设计带通；最高带用高通；边界按原带宽向外扩 0.25 倍，
    # 截到 [0, Nyquist]。过短或不用滤波时原样返回。
    H = 4TH_ORDER_BUTTERWORTH_BANDPASS_OR_HIGHPASS(lo, hi, fs)
    gain(ω) = |H(e^(jω))|^2
    return IRFFT(RFFT(b) * gain)

STATIC_POST_EQ(y, fs, table):
    # 频率-增益表（veryslow 按实际核心倍率选取），按频率线性插值出 dB 值，
    # 零相位频域幅度均衡。
    gain_db(f) = INTERP(table.freq, table.gain_db, f)
    out = IRFFT(RFFT(y) * 10^(gain_db(f) / 20))
    r0 = RMS(y)
    r1 = RMS(out)
    if r0 > 0 and r1 > 0:
        out *= r0 / r1
    return out
```

`SPLIT_AT_LOW_EDGE` 是核心倍率为 1 时的外层分路：只用第一个高通边界把声道拆成高频支路和低频支路，高频支路不经过 cleanup、单带增益或后 EQ；若还需要独立变调，两支路在末端分别带限重采样到 `M`。

---

## 2. 单带入口：由左声道规划，左右共享映射

```text
V2FRAC_BAND(X[N, C], fs, T):
    if T == N:
        return copy(X)

    L = X[:, 0]
    R = X[:, 1] if C == 2 else NULL

    # 左声道全零时没有可用的左侧提案。
    if all(L == 0):
        if C == 1 or all(R == 0):
            return zeros(T, C)
        else:
            # 左全静音、右有声：保留旧 V2 行为（逐声道 V1 fallback）。
            return V2_OLD_JOINT(X, fs, T)

    # 立体声的静音必须左右同时成立；单声道由 planner 自己从 L 计算静音。
    quiet_mask = NULL
    if C == 2:
        quiet_mask = QUIET(L) AND QUIET(R)

    plan = PLAN_EVENTS_FRAC(L, T, quiet_mask, period_denom=16)

    switch plan.kind:
        case "identity":
            return copy(X)
        case "fallback_endpoint":
            # 没有完整自然周期：每个声道只在末端裁切/补零，不重采样。
            return STACK(ENDPOINT_FIT(X[:, c], T) for c in 0 .. C-1)
        case "silence_all", other:
            return V2_OLD_JOINT(X, fs, T)
        case "insert":
            q, fades = BUILD_INSERT_MAPPING(plan, fade=TRUE)
            return RENDER_SINC([L, R] 或 [L], q, fades)
        case "delete":
            q, fades = BUILD_DELETE_MAPPING(plan, fade=TRUE)
            return RENDER_SINC([L, R] 或 [L], q, fades)
```

要点：

- **事件只由左声道提出**，规划时使用的静音掩膜在立体声下是 `quiet(L) AND quiet(R)`。
- 一旦事件计划成立，左右声道共用同一份源时间坐标 `q` 和同一组接缝淡化；右声道不再独立挑选周期。
- 正常路径只有 `insert` 和 `delete` 两种。`identity`、`fallback_endpoint`、`silence_all` 以及旧 V2 回退都是边界情况。

辅助函数：

```text
QUIET(x):
    s = max(abs(x))
    if s == 0: return all_true(len(x))
    return abs(x) <= s * 1e-8

ENDPOINT_FIT(x, T):
    if len(x) > T: return x[:T]
    if len(x) < T: return CONCAT(x, zeros(T - len(x)))
    return copy(x)
```

---

## 3. 浮点零交叉、自然周期与静音平台

### 3.1 浮点零交叉

```text
FRACTIONAL_ZERO_CROSSINGS(x, scale):
    N = len(x)
    nz = [i for i in 0 .. N-1 if abs(x[i]) > scale * 1e-12]
    if len(nz) < 2: return empty, empty, empty

    pos = [x[i] > 0 for i in nz]
    changes = [j for j in 0 .. len(nz)-2 if pos[j+1] != pos[j]]
    if changes is empty: return empty, empty, empty

    z = []
    up = []
    near = []
    for j in changes:
        i0 = nz[j]
        i1 = nz[j+1]
        x0 = x[i0]
        x1 = x[i1]
        # 异号直线插值：x(i0 + d) = 0
        d = x0 / (x0 - x1)
        z.append(i0 + d * (i1 - i0))
        up.append(pos[j+1])          # 后一个非零样本为正 → 上升过零
        near.append((i1 - i0) > 1)   # 诊断标志：两非零样点是否跨过了间隔
    return z, up, near
```

`scale` 默认取 `max(abs(x))`。`FRACTIONAL_ZERO_CROSSINGS` 忽略绝对值不超过 `scale * 1e-12` 的样点，只在相邻的非零样点之间找符号变化，所以静音段不会产生大量假过零点。

### 3.2 事件规划

```text
PLAN_EVENTS_FRAC(x[N], T, quiet_mask, period_denom):
    if T == N:
        return plan(kind="identity", natural_len=N)

    scale = max(abs(x))
    if scale == 0:
        return plan(kind="silence_all", natural_len=N)

    if quiet_mask is NULL:
        quiet = abs(x) <= scale * 1e-8
    else:
        quiet = quiet_mask

    x_clean = [0 if quiet[i] else x[i] for i in 0 .. N-1]

    z, up, _ = FRACTIONAL_ZERO_CROSSINGS(x_clean, scale)
    z = [round(v * period_denom) / period_denom for v in z]     # 1/16 采样网格
    if len(z) < 4:
        return plan(kind="fallback_endpoint", natural_len=N)

    all_periods = [z[i+2] - z[i] for i in 0 .. len(z)-3]
    typical_period = MEDIAN(all_periods)
    gap_min = max(4, ceil(typical_period))
    gap_starts, gap_ends = QUIET_RUNS_AT_LEAST(quiet, gap_min)

    if len(gap_starts) > 0:
        # 长静音平台把信号切成若干活动岛：取相邻平台之间的区间。
        islands = COMPLEMENT_REGIONS(gap_starts, gap_ends, N)
        anchors = []
        ends = []
        for [rs, re) in islands:
            if re - rs < 2: continue
            seg = x_clean[rs:re]
            sc = max(abs(seg))
            if sc == 0: continue
            zl, _, _ = FRACTIONAL_ZERO_CROSSINGS(seg, sc)
            zl = [round(v * period_denom) / period_denom for v in zl]
            if len(zl) < 4: continue
            anchors.append(rs + zl[:-2])
            ends.append(rs + zl[2:])
        if anchors is empty:
            return plan(kind="fallback_endpoint", natural_len=N)
        anchors = CONCAT(anchors)
        ends = CONCAT(ends)
    else:
        # 没有长静音平台：全带过零点直接构成候选。
        anchors = z[:-2]
        ends = z[2:]

    periods = ends - anchors                # 浮点自然周期（1/16 网格）
    m = len(anchors)

    # 默认 half_period，时间误差抖动关闭。
    dither = [0, 0, ..., 0]  (长度 m)

    if T > N:
        return PLAN_INSERT(anchors, periods, gap_starts, gap_ends, dither)
    else:
        return PLAN_DELETE(anchors, periods, gap_starts, gap_ends, dither)
```

辅助函数：

```text
QUIET_RUNS_AT_LEAST(mask, min_len):
    # 返回所有长度 >= min_len 的极大连续 true 区间 [start, end)。
    return every maximal interval [s, e)
           such that mask[s:e] is all true and (e - s) >= min_len

COMPLEMENT_REGIONS(gap_starts, gap_ends, N):
    # 按静音平台把 [0, N) 切成平台之间的活动区间。
    pos = 0
    regions = []
    for g in 0 .. len(gap_starts)-1:
        if gap_starts[g] > pos:
            regions.append((pos, gap_starts[g]))
        pos = gap_ends[g]
    if pos < N:
        regions.append((pos, N))
    return regions
```

说明：

- 每个候选周期是 `periods[i] = ends[i] - anchors[i] = z[i+2] - z[i]`，即同一方向相邻两个过零点之间的距离；上升和下降锚点都保留，不固定奇偶。
- 典型周期取所有候选周期的中位数，`gap_min = max(4, ceil(typical_period))`。只有连续静音达到 `gap_min` 才算长静音平台。
- 存在长静音平台时，先在每个活动岛内部重新找过零点，再构造 `anchors = rs + zl[:-2]`、`ends = rs + zl[2:]`；活动岛不足两个样点、全零、或过零点不足四个时跳过该岛。
- 过零点位置统一量化到 `1/16` 采样网格（默认档），所以后续周期 `n + k/16` 和源时间坐标 `q` 都在这个网格上。

### 3.3 拉长：`T > N` 的浮点插入计划

`extra` 是“当前已经比原时间线多出来的输出帧数”，包含插入的周期副本和静音段补零；`inserted` 只累计周期副本的帧数。默认 `dither[i] = 0`。

```text
PLAN_INSERT(anchors, periods, gap_starts, gap_ends, dither):
    ng = len(gap_starts)
    gap_zero = [0, ..., 0]  (长度 ng)
    counts = [0, ..., 0]    (长度 m)
    extra = 0
    inserted = 0
    gi = 0

    for i in 0 .. m-1:
        a = anchors[i]
        p = periods[i]

        # 处理起点严格在当前锚点之前的静音平台。
        while gi < ng and gap_starts[gi] < a:
            err_end = ((T - N) / N) * gap_ends[gi] - extra
            if err_end > 0:
                zc = ceil(err_end)          # 静音补零仍是整数帧
                gap_zero[gi] = zc
                extra += zc
            gi += 1

        err = (T / N) * a - a - extra + dither[i]
        k = 0
        while 2 * err > p:                  # half_period 规则
            k += 1
            extra += p
            inserted += p
            err -= p
        counts[i] = k
        # 同一锚点可以连续插入多份，直到误差回到半周期以内。

    # 最后一个锚点之后仍可能剩有静音平台。
    while gi < ng:
        err_end = ((T - N) / N) * gap_ends[gi] - extra
        if err_end > 0:
            zc = ceil(err_end)
            gap_zero[gi] = zc
            extra += zc
        gi += 1

    natural_len = N + inserted + SUM(gap_zero)
    return plan(kind="insert", anchors, ends=anchors+periods, periods,
                counts, gap_zero, gap_starts, gap_ends,
                inserted, natural_len)
```

### 3.4 缩短：`T < N` 的浮点删除计划

```text
PLAN_DELETE(anchors, periods, gap_starts, gap_ends, dither):
    ng = len(gap_starts)
    gap_delete_start = [-1, ..., -1]   (长度 ng)
    gap_delete_len   = [0,  ..., 0]    (长度 ng)
    skip = [FALSE, ..., FALSE]        (长度 m)
    removed_total = 0                   # 周期删除 + 静音删零的累计
    skip_count = 0
    i = 0
    gi = 0

    while i < m:
        a = anchors[i]
        p = periods[i]

        while gi < ng and gap_starts[gi] < a:
            err_end = ((T - N) / N) * gap_ends[gi] + removed_total
            if err_end < 0:
                # 只从静音平台末尾删除整数帧；round = floor(x + 0.5)
                dlen = floor(-err_end + 0.5)
                dlen = min(gap_ends[gi] - gap_starts[gi], dlen)
                if dlen > 0:
                    gap_delete_start[gi] = gap_ends[gi] - dlen
                    gap_delete_len[gi] = dlen
                    removed_total += dlen
            gi += 1

        err = ((T - N) / N) * a + removed_total + dither[i]
        if 2 * err < -p:                # 跳过当前完整自然周期
            skip[i] = TRUE
            skip_count += 1
            removed_total += p
            i += 2                      # 下一个锚点是本周期终点，不能重叠删除
        else:
            i += 1

    # 处理末尾仍剩余的静音平台，规则同上。
    while gi < ng:
        err_end = ((T - N) / N) * gap_ends[gi] + removed_total
        if err_end < 0:
            dlen = floor(-err_end + 0.5)
            dlen = min(gap_ends[gi] - gap_starts[gi], dlen)
            if dlen > 0:
                gap_delete_start[gi] = gap_ends[gi] - dlen
                gap_delete_len[gi] = dlen
                removed_total += dlen
        gi += 1

    removed = SUM(periods[i] for i where skip[i])
    raw_deleted = SUM(gap_delete_len)
    natural_len = N - removed - raw_deleted
    return plan(kind="delete", anchors, ends=anchors+periods, periods,
                skip, gap_delete_start, gap_delete_len,
                removed, raw_deleted, natural_len)
```

要点：

- 插入判据是 `2 * err > p`，删除判据是 `2 * err < -p`；两者累计误差的单位都是输出帧。
- 删除跳过当前周期后 `i += 2`，即直接从该周期终点后的下一个锚点继续，避免相邻周期重叠删除。
- 静音平台在插入时从平台起点补整数个零，在删除时只从平台末尾删整数个零；周期长度 `p` 本身不取整。
- 默认无时间误差抖动；`dither` 全零。源码保留的旧触发规则/抖动实验路径不属于本文范围。

---

## 4. 构造共享源时间映射 `q`

`q` 长度固定为 `T`，每个元素表示输出帧 `n` 应读取的源时间坐标。`q[n] = NaN` 表示该帧补零。`q` 一旦构造完成，左右声道都从同一份 `q` 读取。

通用的“复制自然段”写入规则：

```text
COPY_NATURAL(q, out_pos, src_pos, length):
    o0 = out_pos
    o1 = out_pos + length
    for n in ceil(o0) .. min(T, ceil(o1)) - 1:
        q[n] = n - o0 + src_pos
    return o1
```

### 4.1 插入映射

事件来自 `counts[i] > 0` 的周期事件和 `gap_zero[gi] > 0` 的静音补零事件；按位置升序排列，同一位置时静音事件（`kind=0`）排在周期事件（`kind=1`）之前。

```text
BUILD_INSERT_MAPPING(plan, fade):
    events = []
    for i in 0 .. m-1:
        if plan.counts[i] > 0:
            events.append((plan.anchors[i], 1, plan.periods[i], plan.counts[i]))
    for gi in 0 .. ng-1:
        if plan.gap_zero[gi] > 0:
            events.append((plan.gap_starts[gi], 0, 0, plan.gap_zero[gi]))
    events.sort(by (pos, kind))

    q = [NaN, ..., NaN]  (长度 T)
    out_pos = 0
    src_pos = 0
    fades = []

    for idx in 0 .. len(events)-1:
        (pos, kind, p, count) = events[idx]

        # 先把两个事件之间没被改动的自然源段原样映射过来。
        if pos > src_pos:
            out_pos = COPY_NATURAL(q, out_pos, src_pos, pos - src_pos)
        src_pos = pos

        if kind == 0:
            # 静音补零：输出推进 count 帧，q 保持 NaN。
            out_pos += count
            continue

        # kind == 1：在当前锚点复制 count 份周期。
        if idx + 1 < len(events):
            next_pos = events[idx + 1].pos
        else:
            next_pos = N

        for j in 0 .. count-1:
            o0 = out_pos
            o1 = o0 + p
            for n in ceil(o0) .. min(T, ceil(o1)) - 1:
                q[n] = n - o0 + pos
            out_pos = o1

            if fade:
                F = max(1, round(p / 4))
                if F >= 2:
                    # 淡化窗口允许覆盖到的源坐标上界：
                    # 非最后一份到 pos + p，最后一份到下一个事件位置（或带尾 N）。
                    fade_limit = pos + p if j < count - 1 else next_pos
                    fades.append((ceil(o0), F, +p, fade_limit))

    if src_pos < N:
        out_pos = COPY_NATURAL(q, out_pos, src_pos, N - src_pos)

    return q, fades
```

### 4.2 删除映射

删除区间由被跳过的完整周期和静音段末尾的删零区间组成；排序后合并重叠或相接的区间。

```text
BUILD_DELETE_MAPPING(plan, fade):
    spans = []
    for i in 0 .. m-1:
        if plan.skip[i]:
            spans.append((plan.anchors[i], plan.ends[i]))
    for gi in 0 .. ng-1:
        if plan.gap_delete_len[gi] > 0:
            s0 = plan.gap_delete_start[gi]
            spans.append((s0, s0 + plan.gap_delete_len[gi]))
    spans.sort(by start)

    merged = []
    for (z, e) in spans:
        if e <= z: continue
        if merged not empty and z <= merged[-1].end:
            merged[-1].end = max(merged[-1].end, e)
        else:
            merged.append((z, e))

    q = [NaN, ..., NaN]  (长度 T)
    out_pos = 0
    src_pos = 0
    fades = []

    for idx in 0 .. len(merged)-1:
        (z, e) = merged[idx]

        # 保留区间 [src_pos, z) 紧接排在当前输出位置上。
        if z > src_pos:
            out_pos = COPY_NATURAL(q, out_pos, src_pos, z - src_pos)

        del_len = e - z
        if fade and e < N:
            F = max(1, round(del_len / 4))
            if F >= 2:
                if idx + 1 < len(merged):
                    next_bound = merged[idx + 1].start
                else:
                    next_bound = N
                fades.append((ceil(out_pos), F, -del_len, next_bound))

        # 源位置直接跳过 [z, e)；输出位置不变。
        src_pos = e

    if src_pos < N:
        out_pos = COPY_NATURAL(q, out_pos, src_pos, N - src_pos)

    return q, fades
```

删除映射的 `q` 不包含被删区间。淡化记录的 `delta = -del_len` 表示“如果这段没有被删，原本会继续读到哪”，它与实际 `q` 的差正好是被删长度。

---

## 5. 带限分数延迟读取

### 5.1 Kaiser 窗 sinc 相位表

```text
PHASE_TABLE(taps, phases, beta):
    half = taps / 2
    for p in 0 .. phases:
        frac = p / phases
        for k in -half+1 .. half:
            t = k - frac
            w = sinc(t)
                * I0(beta * sqrt(max(0, 1 - (t / half)^2))) / I0(beta)
            W[p, k] = w
        W[p, :] = W[p, :] / SUM(W[p, :])     # 每行归一化到和为 1
    return W
```

默认 `taps=32`、`phases=16`、`beta=8.6`，所以：

- `half = 16`；
- 抽头偏移 `k = -15, -14, ..., 16`，共 32 个；
- 相位表共 `17` 行，`p = 0..16`，对应 `frac = p/16`；第 16 行用于分数相位插值的上端。

`k` 为整数、`frac=0` 时，`sinc(k - frac)` 只在 `k=0` 为 1，其余为 0，因此 `frac=0` 是精确的采样点读取。

### 5.2 分数延迟读取

```text
SINC_READ(channels, q):
    N = len(channels[0])
    T = len(q)
    C = len(channels)
    ys = zeros(T, C)
    W = PHASE_TABLE(taps=32, phases=16, beta=8.6)

    for n in 0 .. T-1:
        v = q[n]
        if not IS_FINITE(v) or v < 0 or v > N - 1:
            ys[n, :] = 0
            continue

        i0 = floor(v)
        phase = (v - i0) * 16
        p0 = CLAMP(floor(phase), 0, 15)
        tau = phase - p0

        for k in -15 .. 16:
            weight = (1 - tau) * W[p0, k] + tau * W[p0 + 1, k]
            idx = i0 + k
            for c in 0 .. C-1:
                if 0 <= idx < N:
                    ys[n, c] += weight * channels[c][idx]
                # idx 越界时补零
    return ys
```

`q` 的小数部分被拆成“相位表行号 `p0` + 行内分数 `tau`”，对相邻两行权重做线性插值；随后在源信号上按抽头偏移加权求和。左右声道共用同一个 `q`、同一个 `i0/p0/tau` 和同一组权重，只把权重分别乘到各自声道的源样点上。

---

## 6. 接缝升余弦淡化

默认在每条插入副本的起始帧（`ceil(o0)` 起）、每次删除之后恢复流的起始帧（`ceil(out_pos)` 起），都做互补升余弦淡化。V2-frac **不检查**值/斜率是否闭合，所有满足长度条件的接缝都会淡化。

```text
RENDER_SINC(channels, q, fades):
    N = len(channels[0])
    T = len(q)
    ys = SINC_READ(channels, q)          # 按实际 q 读出的新流

    for (n0, F, delta, next_pos) in fades:
        if n0 < 0 or n0 >= T: continue
        F_eff = min(F, T - n0)
        if F_eff < 2: continue

        seg = q[n0 : n0 + F_eff]
        if delta >= 0:
            # 插入：延续坐标 q + p，不能越过带尾。
            ok = IS_FINITE(seg) AND (seg < next_pos)
                 AND (seg + delta <= N - 1)
        else:
            # 删除：延续坐标 q - 被删长度，不能越过源开头。
            ok = IS_FINITE(seg) AND (seg < next_pos)
                 AND (seg + delta >= 0)

        # 只取开头连续有效的帧；遇到第一帧无效就截断。
        F_eff = length of longest valid prefix of ok
        if F_eff < 2: continue

        seg = seg[:F_eff]
        contq = seg + delta              # 如果没插入/没删除，原本会读到这里
        cont = SINC_READ(channels, contq)

        for k in 0 .. F_eff-1:
            w = 0.5 * (1 - cos(pi * k / (F_eff - 1)))   # 0 → 1
            ys[n0+k, :] = (1 - w) * cont[k, :] + w * ys[n0+k, :]

    return ys
```

参数含义：

| 路径 | 淡化位置 | `delta` | 混合关系 |
|---|---|---:|---|
| 插入 | 每份副本起始帧起的 `F` 帧（`o0 = out_pos`） | `+p` | `q + p`（副本周期之后的源延续） → `q`（当前副本读取） |
| 删除 | 删除后恢复流的开头 `F` 帧 | `-del_len` | `q - del_len`（若没删的延续） → `q`（实际恢复流） |

- `F = max(1, round(p / 4))`（插入）或 `max(1, round(del_len / 4))`（删除）。
- `F < 2` 时不淡化；接缝后面没有足够的有效源段，或插入续读越过 `N-1`、删除续读小于 `0` 时，只淡化开头连续有效的部分；不足 2 帧则跳过。
- 权重恒为 `w(0)=0`、`w(F_eff-1)=1`，两边权重之和恒为 1。
- 插入时，非最后一份副本的 `next_pos = pos + p`，最后一份副本的 `next_pos` 是下一个事件的位置（没有则 `N`）；删除时，`next_pos` 是下一个被删区间的源起点（没有则 `N`）。这些上界用来防止淡化窗口越过当前可用的源段。

---

## 7. 边界与结果约定

1. **输出帧数固定为 `T`**。`natural_len` 是计划阶段的自然长度（浮点），只用于记录/校验；映射数组 `q` 只有 `T` 项。写入时超过 `T` 的部分截断，`q` 未覆盖到的尾部是 `NaN`，读取为零。
2. **`T == N`** 时 `V2FRAC_BAND` 原样返回输入，不调用事件规划；整轨层面仍可能因为独立变调而走外层末端重采样。
3. **没有完整自然周期**（量化后过零点少于 4 个，或长静音平台把信号切完后没有活动岛能提供至少 4 个过零点）时返回 `fallback_endpoint`：每个声道只在输出末端裁切或补零到 `T`，不做整带重采样。
4. **左声道全零**：单声道或右声道也全零时输出全零；左全静音而右有声时，回退旧 V2 的逐声道 V1 路径。这是为了保留“没有左侧提案”的明确边界行为。
5. **左右共享**只发生在单带内部：同一个带、同一份左声道事件计划、同一份 `q` 和同一组 `fades`，分别读左右声道的源波形。不同频带、不同活动岛之间不共享事件。
6. **不进行闭合检查**：fade 是 always-on 的互补升余弦混合，不判断接缝处波形值和斜率是否闭合；这保留了 V2-frac 的默认行为。
7. **确定性**：默认事件计划不使用随机抖动，所以给定输入、`R`、`p` 和默认参数时，计划、映射与输出是确定的。

### 与源码的对应关系

| 本文步骤 | 源码 |
|---|---|
| 整轨分带/cleanup/增益/RMS/后 EQ | [`v19.py`](src/noodle_stretcher/core/v19.py) 的 `stretch_signal_v19_components`，由 [`v20.py`](src/noodle_stretcher/core/v20.py) 与 `v2_frac._frac_core` 调用 |
| 单带入口 | `v2_frac.stretch_band_v2_frac_joint` |
| 浮点零交叉 | `v2_frac.fractional_zero_crossings` |
| 事件规划 | `v2_frac.plan_events_frac_v2` |
| 插入/删除映射 | `v2_frac._build_mapping`、`v2_frac._build_delete_mapping` |
| Kaiser-sinc 相位表和读取 | `v2_frac._phase_table`、`v2_frac._interpolate_fractional_channels` |
| 接缝淡化 | `v2_frac._render_channels` |
| 整文件入口 | `v2_frac.process_wav`，仍复用 [`v18.py`](src/noodle_stretcher/core/v18.py) 的文件级流程 |

---

## 附录 A　README 原有的 V1 高层概览（历史）

以下原文移自 README §9，仅作为旧 V1 基线的历史记录；它不是当前默认 V2-frac 的伪代码。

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

## 附录 B　README 原有的数值走例（V1 历史）

以下原文同样移自 README §9，保留当时的 V1 数值走例；当前 V2-frac 的帧数关系仍先用同一组 `M/S/T` 公式，但每带事件由左声道浮点规划、左右共享 `q`，并按本文第 2–6 节处理。

拿试听里的《氛围人声》做一次数字走例：输入是 `N=1,266,728` 帧、48,000Hz、双声道、26.390s；要 `R=1.2、p=0`，于是

```text
M = round(1.2 × 1,266,728) = round(1,520,073.6) = 1,520,074 帧
S = 1，L = M，λ = 1.2
```

在 V1 veryslow 下，每个声道是 87 条活动带加 1 条极低频支路；左右声道各自找过零点、各自按半周期误差决定复制/跳过完整自然周期（默认无时间误差抖动）。最终两个声道都精确对齐到 1,520,074 帧（31.668s）；再逐带 cleanup/能量校正、相加、RMS恢复、静态后EQ，与低频支路相加；整段峰值超过 1 时按所有声道共享的增益归一到 0 dBFS 并写 FLAC PCM24。
