# 打包（V1.0.0，CPU-only）

本目录只有一个 PyInstaller onedir 模板：`noodle_stretcher_cpu.spec`，入口是
`src/noodle_stretcher/cli.py`。打包后的界面与 `--backend-v1` 都只走 **V1 CPU 后端**，
没有 CPU/GPU 切换、没有旧 V20/GPU 模板、没有 UI FLAC 母版转码。

需要先安装构建依赖（本机开发 `.venv` 本轮未能安装 PyInstaller，故未重建二进制）：

```powershell
.\.venv\Scripts\python.exe -m pip install pyinstaller
.\.venv\Scripts\python.exe -m PyInstaller --noconfirm --clean --distpath dist --workpath build packaging\noodle_stretcher_cpu.spec
```

生成 `dist\音乐拉面师傅_CPU\音乐拉面师傅_CPU.exe` 与 `_internal\`。生成物在 `.gitignore` 的
`dist/`/`build/`，不提交 Git；发布时上传到 GitHub Release 并附下列文件：

- 根目录 `LICENSE`（原创源码 MPL-2.0）；
- `THIRD_PARTY_NOTICES.md`、`THIRD_PARTY_SOURCES.md` 与 `licenses/third_party/`（原有 GPL/LGPL
  组件的许可证/源码获取说明保持不变，二进制发布前需按通知履行对应义务）；
- 源码/构建信息与本次 Release 说明。

Spec 已含：`noodle_stretcher.ui.studio`、`core.v1` 及 v17–v20 内部数学库、`gpu.gpu2pipe`
（V1 借用的 CPU 数值函数，不是 GPU 后端）、`export.audio`、`av`、三份核心数据文件；排除
`torch`/CUDA/GPU 子包。V1 依赖 `numpy`/`scipy`/`soundfile`，界面另需 `PySide6-Essentials`/`av`。

## 构建后必做冒烟（发布门）

本机本轮无 PyInstaller，未执行；发布前在有构建依赖的机器补做：

1. 在干净目录启动 exe，确认窗口无 CPU/GPU/旧版本控件，质量选项为 standard/fast。
2. `exe --backend-v1 <wav> <out> --ratio 1.2 --pitch 0 --profile fast --output-format flac`
   生成 FLAC 可解码，且与源码 `v1.process_wav` 解码 PCM 一致。
3. Opus/AAC 各跑一次，确认直接输出、无额外 `.flac` 母版。
4. 50 s 输入在 chunked 阶段取消，确认本次 `.noodle_*` spool 全部清理、预置旧文件保留。
5. 旧 `--backend-v20`/`--backend` 返回 2，不打开 GUI。
