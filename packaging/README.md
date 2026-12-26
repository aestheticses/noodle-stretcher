# 打包

本目录有两个独立的 PyInstaller onedir 模板，入口均为 `src/noodle_stretcher/cli.py`：

- `noodle_stretcher_cpu.spec`：**CPU-only 发布包**（当前 Release 唯一预编译版本）。排除
  `torch`/CUDA/GPU子包，运行时钩子 `cpu_only_runtime_hook.py` 设置
  `NOODLE_STRETCHER_CPU_ONLY=1`，界面默认 CPU 并禁用 GPU 选项。
  CPU路径使用 **V20**（V19重建版周期核心 + 87带标准/44带Fast两档）；界面“质量”
  下拉框和CLI `--profile standard|fast` 可选。两档固定逐带增益/后EQ校准表
  `v20_calibration.npz` 与 `v20_fast_calibration.npz` 随 `noodle_stretcher/core` 打包。
  同一个exe内部用 `--backend-v20` 作为队列子进程（V17旧接口 `--backend` 保留兼容）。
- `noodle_stretcher.spec`：**GPU 全量包**模板，在安装了 CUDA 版 PyTorch 的开发环境中
  自行构建（约4.3GB，不提供预编译下载）。

```powershell
# CPU-only 发布包
python -m PyInstaller --noconfirm --clean --distpath dist --workpath build packaging\noodle_stretcher_cpu.spec
# GPU 全量包（自行使用）
python -m PyInstaller --noconfirm --clean --distpath dist --workpath build packaging\noodle_stretcher.spec
```

生成的可执行文件不纳入 Git，应上传到 Release。发布包必须保留 `_internal` 整目录，并附：

- 根目录 `LICENSE`（本项目原创源码采用MPL-2.0）与对应源码/构建信息；
- `THIRD_PARTY_NOTICES.md`、`licenses/third_party/` 的完整许可证与通知；
- FFmpeg/x264/x265 等第三方GPL组件的对应源码及其各自许可（不因本项目采用MPL-2.0而改变）；NVIDIA/CUDA/cuDNN 与 Microsoft VC++ 运行库的另行适用条款。
