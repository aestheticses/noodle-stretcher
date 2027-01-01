# GPU 版本地自用 exe（2026-12-30 修复版）

`noodle_stretcher_gpu.spec` 是 GPU 版的 PyInstaller onedir 配置：入口 `src/noodle_stretcher/cli.py`，包含 torch/CUDA 依赖和独立 GPU 界面。它只用于本机自用，不进入 Release、不上传 Release；仓库和分支仍只有源码。

## 1.5.1（2026-12-31）本地构建

仅 GPU 分支 `perf/gpu-chunk-processes`（`main` 仍为 1.5.0）。本版默认长文件自动多进程（`B=ceil(N/8)`、`P=ceil(N/B)`、`W=min(4,ceil(9/P))`），并把 AOT 原生内核打入 exe。

> **2027-01-01 源码修复（版本号仍为 1.5.1）**：新增最终多倍率后EQ表
> `core/posteq5_tables_final.npz` 与联动过渡带；`noodle_stretcher_gpu.spec` 已把该表加入
> `datas`。**下列 2026-12-31 构建的 1.5.1 exe 未重建，不含本次修复**；下次同版本重建时
> 会一并打入。仓库仍只提交源码，不发布 exe。

- 构建目录：`_work\gpu_v151_build_20261231\dist\音乐拉面师傅_GPU\`
- 本地自用副本：`F:\DSH\publish\noodle-stretcher_GPU_v1.5.1_20261231\音乐拉面师傅_GPU\`
- 共 **2,557 文件 / 4,607,612,312 B（约 4,393.9 MiB）**；exe **39,616,255 B**，SHA256
  `cf8868d2dbdae8b63e49063caeb2d5c088552b34c3700695d6d0ea506a232805`
- 包含 `_internal/noodle_stretcher/gpu/planner_kernel.dll`：**226,304 B**，SHA256
  `816d5ee4021ab9e551f6ff0ac71433c49edfd034e0669cbc226e826ee8c9116e`，ABI 3。
- 构建命令与下面相同，仅把 `$build` 换成 `F:\DSH\default-workspace\_work\gpu_v151_build_20261231`。
- **未签名、未做 Release、未上传 exe**；发布目录仅是本机副本。

### 1.5.1 冻结 exe 验证

- `音乐拉面师傅_GPU.exe --version` → `NOODLE STRETCHER GPU CLI 1.5.1`，exit 0。
- 真实 GUI 启动：窗口标题 `音乐拉面师傅 GPU  v1.5.1 - 音乐拉面师傅 GPU`，`WM_CLOSE` 后 exit 0。
- 8 块（5 分钟切片，SHA256 `07384d1ae44b18501d447de4cf9a81821f93cde95ed9d9553f9e79e1c09e14c9`）
  自动并行实测：**不设置** `NOODLE_CHUNK_PROCESSES` / `V20_WORKERS` / `NOODLE_CHUNK_STAGGER_S`，只设 `NOODLE_CHUNK_TRACE_DIR`；`--ratio 0.921 --pitch -1 --output-format flac`。`exit=0`、**56.93 s**；trace 中 `processes_requested=8`、`processes_actual=8`、`inner_workers=2`、`dispatch=dynamic`、`stagger_s=2.0`，8 个 worker、8 个块全部完成，worker 退出码全 0。
- 输出 12,184,830 帧 PCM24 FLAC，42,766,386 B，SHA256 `ffc367b0ae1f19a0cf457611dc1ea42dc2b0a03e36aa005b905cb299ce679efa`。
- 冻结 worker trace 汇总：`native_delete_calls=696`、`native_delete_mapping_calls=696`、`gpu_render_calls=696`、`gpu_cleanup_calls=1392`，render/cleanup fallback 均为 0，确认冻结 exe 实际使用 AOT 原生规划与 delete 映射内核（每进程 2 线程）。
- 全量测试 **148 项：141 通过、6 项既有失败、1 跳过**；既有失败为 5 项 `test_ui_v1_integration` + 1 项 `test_v21_tiled`，与改前基线相同。日志 `logs\gpu_v151_tests_20261231.log`。

> 以下 2026-12-30 的修复版与实验版记录保留为历史：当时的冻结 exe 不含原生 DLL 与 trace 代码。

2026-12-30 修复：`_apply_fades_cuda` 对尾部 `n0 >= T` 的零长度 fade 记录，其 `start` 会等于 `total`；原实现仍用 `cs_prev[starts]` 索引，触发 CUDA `index out of bounds` / device-side assert。现把 `starts` 夹到 `total - 1`，并新增回归测试 `test_render_channels_skips_tail_fade_starting_at_output_end`。

## 构建

工具为归档目录 `F:\DSH\default-workspace\stretch_design_notes\_pyi_tool` 的 PyInstaller 6.22.3，复用主仓库 `.venv`（Python 3.12.14、torch 2.11.0+cu128、CUDA 12.8）。

```powershell
$wt = 'F:\DSH\default-workspace\noodle-stretcher-gpu'
$build = 'F:\DSH\default-workspace\_work\gpu_exe_fix_build_20261230'
$py = 'F:\DSH\default-workspace\noodle-stretcher\.venv\Scripts\python.exe'
$env:PYTHONPATH = "$wt\src;F:\DSH\default-workspace\stretch_design_notes\_pyi_tool"
Set-Location $wt
& $py -m PyInstaller --noconfirm --clean `
  --distpath "$build\dist" --workpath "$build\build" `
  'packaging\noodle_stretcher_gpu.spec'
```

产物：

- 构建目录：`_work\gpu_exe_fix_build_20261230\dist\音乐拉面师傅_GPU\`
- 本地自用副本：`F:\DSH\publish\noodle-stretcher_GPU_v1.5.0_20261228\音乐拉面师傅_GPU\`
- `音乐拉面师傅_GPU.exe` + `_internal/`，共 **2,556 文件 / 4,607,357,480 B（4,393.9 MiB，4.29 GiB）**
- exe：**39,587,727 B**，SHA256 `069f7c723cf50d092114911d434168f6e1f1da9bf8d0634b534621ee64768378`
- 2026-12-28 旧版 exe（39,587,687 B，SHA256 `2e2f7617…1591`）已备份为 `F:\DSH\backupfiles\音乐拉面师傅_GPU_before_fade_oob_fix_20261230.exe`
- 未签名（本地自用，没有做自签 Authenticode，也没有 Release）。

## 冻结入口

- 无参数 / 双击：启动 `ui.studio_gpu` 的 GPU 界面（1.5.1 标题“音乐拉面师傅 GPU  v1.5.1”）。
- 界面启动子进程时，冻结 exe 走内部标志 `--gpu-backend`，再由 `core.v1` 进入 GPU 核心；子进程带 `NOODLE_STRETCHER_HIDDEN_CHILD=1`，隐藏自己独占的控制台。`--gpu-backend` 不在公开帮助里。
- 带参数：走 `cli_gpu.py`，固定 GPU + V2-frac + veryslow；1.5.1 的 `--version` 输出 `NOODLE STRETCHER GPU CLI 1.5.1`；`--device cpu`、`--profile fast`、`--stereo-mode v1` 返回参数错误。
- 2026-12-30 的冻结 exe 未包含 AOT 原生规划器/DLL（历史记录）；1.5.1 起 spec 已加入 DLL，冻结 exe 验证见上。DLL 本身被 `.gitignore` 忽略，不随源码提交。torch 的 CUDA 运行库来自主 `.venv` 的 torch 包，PyInstaller 打包进 `_internal`。

## 验证结果（2026-12-30 修复版）

- `音乐拉面师傅_GPU.exe --version` → `NOODLE STRETCHER GPU CLI 1.5.0`，exit 0。
- 30 s / 44.1 kHz / 双声道切片，`R=0.921、pitch=-1`：`--gpu-backend` exit 0，输出 1,218,483 帧。
- 整首《第三云南膨胀.flac》（44.1 kHz、双声道、24-bit、83:04.105）：`R=0.921、pitch=-1`，127 个流式块全部完成，**exit 0，3260.46 s**；输出 202,434,912 帧（1:16:30.361），742,338,769 B，SHA256 `7b22342ac0305d717eb3fc8652d34ca6eb8f3cb2b2d9c6be045e584026e1863e`。成品在 `F:\第三云南膨胀_GPU_x0.921_p-1st.flac`。此次成功运行期间没有新的 `nvlddmkm` 事件。
- 真实 GUI：启动 7 s 仍存活，窗口标题 `音乐拉面师傅 GPU  v1.5.0 - 音乐拉面师傅 GPU`。
- GPU 测试文件 `tests.test_v2_frac_gpu`：**9/9 通过**，含新增尾部零长度 fade 回归测试。
- 源码全量测试：**125 项，118 通过、6 项既有失败、1 跳过**；6 项失败与修改前基线相同（5 项 `test_ui_v1_integration` + 1 项 `test_v21_tiled`）。日志 `stretch_design_notes\V1.5.0_GPU加速_20261228\logs\gpu_exe_fix_tests_20261230.log`。

## 长文件块级多进程实验版（2026-12-30，独立目录）

分支 `perf/gpu-chunk-processes`（功能提交 `7dea661`）在默认单进程 GPU 修复版之上增加实验开关
`NOODLE_CHUNK_PROCESSES`：长文件的 GPU veryslow float32 流式路径可把外层约 40 秒块交给
最多 3 个持久工作进程渲染，另有 1 个父进程负责合并/归一化/写出。默认不设置时为原单进程
路径；内部线程默认 `max(2, min(4, CPU 逻辑核数 / worker 数))`，也可用 `V20_WORKERS` 覆盖。

本次实验版单独构建，不覆盖上面的稳定修复版：

- 构建目录：`_work\gpu_chunkproc_exe_build_20261230\dist\音乐拉面师傅_GPU\`
- 实验发布目录：`F:\DSH\publish\noodle-stretcher_GPU_v1.5.0_chunkproc_exp_20261230\`
- exe：`音乐拉面师傅_GPU\音乐拉面师傅_GPU.exe`，**39,598,753 B**，SHA256
  `cb11240f01dcd12269e88aaecb23248ebaf022afd018ce268629b8849ab58656`
- 共 **2,556 文件 / 4,607,368,506 B（4,393.9 MiB）**；未签名、未做 Release。
- 发布目录含 `启动_3进程实验.cmd`（设置开关后启动 GUI）和 `使用说明.txt`。
- 隐藏入口：源码用 `python -m noodle_stretcher --chunk-worker <job.json>`，
  冻结 exe 用 `音乐拉面师傅_GPU.exe --chunk-worker <job.json>`；`--chunk-worker`
  需要恰好一个 job JSON，否则返回 2，不进入公开帮助。父进程内部用
  `NOODLE_STRETCHER_HIDDEN_CHILD=1` 隐藏子进程自己独占的控制台。

### 实验版验证（2026-12-30）

- 120 s 切片（44.1 kHz / 双声道，3 个外层块）：同一冻结 exe 默认单进程
  **61.34 s**；`NOODLE_CHUNK_PROCESSES=3`、未设置 `V20_WORKERS`（默认每 worker 4 线程）
  **38.87 s / exit 0**，约 1.58×；日志确认 3 个 worker 均完成、`workers/process=4`。
- 冻结 exe 多进程输出与源码串行参考同为 4,873,932 帧 PCM24 FLAC；解码最大绝对差
  `3.58e-7`、SNR `123.10 dB`（非逐位一致，来自并行线程数/浮点累加顺序）。
- 6 分钟切片（10 个外层块）：串行 166.93 s → 3 进程×4 线程 79.98 s，约 **2.09×**；
  系统显存峰值 1910 → 2722 MiB，进程树内存合计峰值 2.18 → 4.72 GiB；两版同为
  14,621,796 帧 PCM24 FLAC，解码最大差 `4.77e-7`、SNR `121.93 dB`。
- 强制结束源码运行父进程后 4 s 内 3 个实际 worker 均已消失（Windows job object 生效），
  但 `.noodle_chunks_*` 临时目录会残留，需确认无转换进程后手动清理；正常完成和
  模拟 worker exit 7 时临时目录均自动清理。
- `启动_3进程实验.cmd` 实测可在 7 s 内打开 GPU GUI 窗口（空工程，随后关闭）。
- 最终测试：`128 项，121 通过、6 项既有失败、1 跳过`；较基线新增 3 项多进程测试
  （环境变量默认/上限与命令、CPU 路径禁用、worker 失败传播与清理）。
- 尚未用多进程模式跑整首《第三云南膨胀》（83:04 输入 / 127 块），也未设为默认；
  上面的 6 分钟数字是本轮实测上限，不能当作整首精确耗时。

### 后续（2026-12-31）：trace 仅源码有效，冻结 exe 未重打

- 2026-12-31 提交 `58508c6` 新增 `NOODLE_CHUNK_TRACE_DIR` 可选块级 trace（默认关闭，不设置时不建目录/文件/日志）。该功能**仅在源码运行中有效**；上面的冻结 exe 仍是 2026-12-30 构建，未重新打包，不包含这份 trace 代码，设置该环境变量不会产生 trace 文件。
- 同日的 8×2 delete 映射 A/B 验证只用于评估，**未修改默认配置、未重打 exe、未推送**；结果未通过预注册门槛（两对方向相反、共享桌面噪声），未进入并行形状调参。详见归档报告 `F:\DSH\default-workspace\stretch_design_notes\V1.5.0_GPU加速_20261228\GPU加速delete映射并行验证报告_20261231.md`。
