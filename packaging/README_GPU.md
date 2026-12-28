# GPU 版本地自用 exe（2026-12-28）

`noodle_stretcher_gpu.spec` 是 GPU 版的 PyInstaller onedir 配置：入口 `src/noodle_stretcher/cli.py`，包含 torch/CUDA 依赖和独立 GPU 界面。它只用于本机自用，不进入 Release、不上传 Release；仓库和分支仍只有源码。

## 构建

工具为归档目录 `F:\DSH\default-workspace\stretch_design_notes\_pyi_tool` 的 PyInstaller 6.22.3，复用主仓库 `.venv`（Python 3.12.14、torch 2.11.0+cu128、CUDA 12.8）。

```powershell
$wt = 'F:\DSH\default-workspace\noodle-stretcher-gpu'
$build = 'F:\DSH\default-workspace\_work\gpu_exe_build_20261228'
$py = 'F:\DSH\default-workspace\noodle-stretcher\.venv\Scripts\python.exe'
$env:PYTHONPATH = "$wt\src;F:\DSH\default-workspace\stretch_design_notes\_pyi_tool"
Set-Location $wt
& $py -m PyInstaller --noconfirm --clean `
  --distpath "$build\dist" --workpath "$build\build" `
  'packaging\noodle_stretcher_gpu.spec'
```

产物：

- 构建目录：`_work\gpu_exe_build_20261228\dist\音乐拉面师傅_GPU\`
- 本地自用副本：`F:\DSH\publish\noodle-stretcher_GPU_v1.5.0_20261228\音乐拉面师傅_GPU\`
- `音乐拉面师傅_GPU.exe` + `_internal/`，共 **2,556 文件 / 4,607,357,440 B（4,393.9 MiB，4.29 GiB）**
- exe：**39,587,687 B**，SHA256 `2e2f76174e8f4086793a8e5142ca5c8f9e52f3b84ab94813946cd9e656871591`
- 未签名（本地自用，没有做自签 Authenticode，也没有 Release）。

## 冻结入口

- 无参数 / 双击：启动 `ui.studio_gpu` 的 GPU 界面（标题“音乐拉面师傅 GPU  v1.5.0”）。
- 界面启动子进程时，冻结 exe 走内部标志 `--gpu-backend`，再由 `core.v1` 进入 GPU 核心；子进程带 `NOODLE_STRETCHER_HIDDEN_CHILD=1`，隐藏自己独占的控制台。`--gpu-backend` 不在公开帮助里。
- 带参数：走 `cli_gpu.py`，固定 GPU + V2-frac + veryslow；`--version` 输出 `NOODLE STRETCHER GPU CLI 1.5.0`；`--device cpu`、`--profile fast`、`--stereo-mode v1` 返回参数错误。
- 本 spec 不包含已移除的 AOT 原生规划器/DLL；torch 的 CUDA 运行库来自主 `.venv` 的 torch 包，PyInstaller 打包进 `_internal`。

## 冻结冒烟结果

- `音乐拉面师傅_GPU.exe --version` → `NOODLE STRETCHER GPU CLI 1.5.0`，exit 0。
- 1 s / 44.1 kHz / 双声道、R=1.2：GPU CLI exit 0，输出 FLAC 52,920 帧；内部 `--gpu-backend` 路径 exit 0。
- 10 s 玉兰操切片：exit 0，输出 529,200 帧；`CUDA_VISIBLE_DEVICES=-1` 时 exit 1 并报“GPU 版不提供 CPU 回退”，不会静默回退 CPU。
- 真实 GUI：启动后 6 s 仍存活，窗口标题 `音乐拉面师傅 GPU  v1.5.0 - 音乐拉面师傅 GPU`；offscreen 启动 8 s 仍存活。
- 源码全量测试：**124 项，117 通过、6 项既有失败、1 跳过**；日志 `stretch_design_notes\V1.5.0_GPU加速_20261228\logs\gpu_exe_final_tests_20261228.log`。
