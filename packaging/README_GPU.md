# GPU 版本地自用 exe（2026-12-30 修复版）

`noodle_stretcher_gpu.spec` 是 GPU 版的 PyInstaller onedir 配置：入口 `src/noodle_stretcher/cli.py`，包含 torch/CUDA 依赖和独立 GPU 界面。它只用于本机自用，不进入 Release、不上传 Release；仓库和分支仍只有源码。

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

- 无参数 / 双击：启动 `ui.studio_gpu` 的 GPU 界面（标题“音乐拉面师傅 GPU  v1.5.0”）。
- 界面启动子进程时，冻结 exe 走内部标志 `--gpu-backend`，再由 `core.v1` 进入 GPU 核心；子进程带 `NOODLE_STRETCHER_HIDDEN_CHILD=1`，隐藏自己独占的控制台。`--gpu-backend` 不在公开帮助里。
- 带参数：走 `cli_gpu.py`，固定 GPU + V2-frac + veryslow；`--version` 输出 `NOODLE STRETCHER GPU CLI 1.5.0`；`--device cpu`、`--profile fast`、`--stereo-mode v1` 返回参数错误。
- 本 spec 不包含已移除的 AOT 原生规划器/DLL；torch 的 CUDA 运行库来自主 `.venv` 的 torch 包，PyInstaller 打包进 `_internal`。

## 验证结果（2026-12-30 修复版）

- `音乐拉面师傅_GPU.exe --version` → `NOODLE STRETCHER GPU CLI 1.5.0`，exit 0。
- 30 s / 44.1 kHz / 双声道切片，`R=0.921、pitch=-1`：`--gpu-backend` exit 0，输出 1,218,483 帧。
- 整首《第三云南膨胀.flac》（44.1 kHz、双声道、24-bit、83:04.105）：`R=0.921、pitch=-1`，127 个流式块全部完成，**exit 0，3260.46 s**；输出 202,434,912 帧（1:16:30.361），742,338,769 B，SHA256 `7b22342ac0305d717eb3fc8652d34ca6eb8f3cb2b2d9c6be045e584026e1863e`。成品在 `F:\第三云南膨胀_GPU_x0.921_p-1st.flac`。此次成功运行期间没有新的 `nvlddmkm` 事件。
- 真实 GUI：启动 7 s 仍存活，窗口标题 `音乐拉面师傅 GPU  v1.5.0 - 音乐拉面师傅 GPU`。
- GPU 测试文件 `tests.test_v2_frac_gpu`：**9/9 通过**，含新增尾部零长度 fade 回归测试。
- 源码全量测试：**125 项，118 通过、6 项既有失败、1 跳过**；6 项失败与修改前基线相同（5 项 `test_ui_v1_integration` + 1 项 `test_v21_tiled`）。日志 `stretch_design_notes\V1.5.0_GPU加速_20261228\logs\gpu_exe_fix_tests_20261230.log`。
