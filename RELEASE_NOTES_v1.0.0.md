# V1.0.0 发布候选说明（GitHub 发布前）

状态：**发布候选已准备，未 push、未打 tag、未创建 GitHub Release、未上传二进制**。
分支：本地 `release/v1.0.0`（从 `b4fc2a2` 起，未改 `main`，也未重写历史）。

## 本轮交付

- V1 成为 CLI 与桌面界面的唯一算法/入口；旧 `--backend*` 公共标志已移除。
- 档位：standard = 87 带 / 准入 0.11 / ±0.1 帧抖动；fast = 44 带 / 准入 0.16 /
  **关闭时间误差抖动**。两者都保留全部过零候选、正反自然周期、半周期触发、整周期零缩放。
- 性能：同机 C#456 8 s，standard 9.747→5.883 s（−39.6%），fast 6.457→3.992 s（−38.2%）；
  Windows 进程树峰值工作集分别 −29.1%/−29.1%，累计 CPU −27.8%/−30.5%，提交内存
  −13.2%/−12.2%。测量方法/原始表见 `docs/PERFORMANCE.md`。
- 输出 PCM 逐样本不变：standard/test 与 fast/test 每次输出 SHA256 与基线相同（各 9 次）。
- 界面只接 V1 并精简文案（质量只显示“标准/快速”，不展示内部参数与重复脚注）；真实
  QProcess 端到端测试（FLAC/Opus/AAC、取消失败清理等）；全量 **56 tests OK**。
- 新增独立命令行版 `dist\noodle-stretcher-cli\noodle-stretcher-cli.exe`（console，无 Qt），
  入口与用法见 `docs/CLI.md`；`--help`、`--version`、standard/fast FLAC 已实跑。
- 修复默认输出写入受限目录导致点击开始“未响应”：默认输出在源文件旁边，源目录不可写时
  自动回退到 `F:\DSH\default-workspace\output`；启动前真实可写探测并友好报错；长文件
  状态栏显示第 i/n 块处理中。25:40 MP3（standard、1.2×）为36块，首块约38秒，总耗时约
  22分钟。
- 旧 V20 试听 demo（当前工作树 9.6 MiB）与旧 GPU 打包模板移出当前树；README、packaging 说明
  已改为 V1-only；`CHANGELOG.md` 与 `docs/PERFORMANCE.md` 已备齐。
- 两个 CPU-only onedir 已用 PyInstaller 6.22.3 重建：桌面版 `dist\音乐拉面师傅_CPU\`
  （329 文件，280.7 MiB；主 exe SHA256
  `2a34ed8def27ab0bd9f7b0ffa093f00dfb1ae341d4215d9681921a5608d01290`）；命令行版
  `dist\noodle-stretcher-cli\`（189 文件，205.7 MiB；主 exe SHA256
  `82e51f457bcdb923857d5650225173e3bf083fc47587f03bad77e257e05ca07d`）。
  桌面版 `--backend-v1` 及命令行版的 standard/fast FLAC 与源码 API SHA256 相同；Opus/AAC
  可解码；旧标志返回 2；offscreen GUI 启动存活；CLI `--help`/`--version` 正常。

## 发布前仍需完成（不阻塞源码审查）

1. 发布前人工复核两个新 exe 的第三方许可/源码附件（本轮 `.venv` 未装 PyInstaller；使用本机
   已有 PyInstaller 6.22.3 在仓库外工具目录构建，未改共享 venv）。
2. 人工确认后：`git push -u origin release/v1.0.0`（或合并回 main）→ 打 `v1.0.0` tag →
   创建 GitHub Release、附 CPU-only 包和校验和/说明。**这些动作本轮均未执行。**

## 明确未达标/限制

- 运行时临时盘峰值**未**降 25%：长文件仍用单个 float32 spool（52 s 标准档 20,726,784 B，
  正常/取消后零残留）。曾试渐进 FLAC spool，但 pre-normalize peak>1 的音频需二次渲染
  （52 s 58→117 s）已回退，不进入发布。
- 峰值提交/私有内存仅 −12~−13%，未到计划 −20%；工作集已 −29.1%。
- 性能数字来自本机 i5-12600KF 8 s 合成样本的 5 次中位；其他机器/音频需重测。

## 推荐验收命令

```powershell
$env:PYTHONPATH="$PWD\src"
.\.venv\Scripts\python.exe -X utf8 -m unittest discover -s tests -v
.\.venv\Scripts\python.exe -m noodle_stretcher.cli_v1 <input.wav> <out.flac> `
  --ratio 1.038 --pitch 1 --profile standard --output-format flac
.\dist\noodle-stretcher-cli\noodle-stretcher-cli.exe --help
git status --short
git diff main...HEAD --stat
```
