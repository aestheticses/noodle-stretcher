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
  QProcess 端到端测试（FLAC/Opus/AAC、取消失败清理等）；全量 **60 tests OK**。
- 命令行模式与桌面界面合并到**同一个 exe**：无参数/双击=GUI，带参数=命令行
  （`--help`/`--version`/`input output ...`）；入口与用法见 `docs/CLI.md`。双击时隐藏
  控制台窗口；GUI 启动的后端不产生可见控制台。`--help`、`--version`、standard/fast
  FLAC、`.opus` 输入已实跑。
- 输入格式新增 `.opus`（Ogg Opus）：桌面版可拖入/选择并处理，命令行版直接可选。
- 修复默认输出写入受限目录导致点击开始“未响应”：默认输出在源文件旁边，源目录不可写时
  自动回退到 `F:\DSH\default-workspace\output`；启动前真实可写探测并友好报错；长文件
  状态栏显示第 i/n 块处理中。25:40 MP3（standard、1.2×）为36块，首块约38秒，总耗时约
  22分钟。
- 试听更新为 V1 standard：只替换本项目一路，原声/Rubber Band/FFmpeg 保留；试听页文案、
  封面与周期插删示意图同步更新。旧 V20 试听归档仍在仓库外；README 保持 main 的长文结构，
  文首加 V1 更新说明并更新实际改动；`CHANGELOG.md` 与 `docs/PERFORMANCE.md` 已同步。
- 单一 CPU-only onedir 已用 PyInstaller 6.22.3 重建到 `dist\音乐拉面师傅_CPU\`
  （329 文件，280.7 MiB；主 exe 签名前 10,906,150 B，追加 Authenticode 签名后
  10,907,928 B，最终 SHA256
  `74570613c911e987f819a4d9b961a7e837d2f3a7da59cd294b8dd7ef4603b9eb`）。
  无参数模拟双击只打开主窗口、无可见控制台；带参数 `--help`/`--version` 与直达/`--backend-v1`
  的 standard/fast FLAC 与源码 API SHA256 相同；`.opus` 输入可处理；Opus/AAC 输出可解码；
  旧标志返回 2。
- 主 exe 已加**自签名开发者签名**：Subject `CN=赵水六`，
  指纹 `859E6E00156882E3471BF36B6D2B94190B80148E`，Authenticode + SHA-256，无时间戳。
  该证书**不受公共 CA 信任，不会消除 SmartScreen/未知发布者警告**；`Get-AuthenticodeSignature`
  的 `Status` 为 `UnknownError`（证书链终止于不受信任根）但 `SignatureType=Authenticode`
  且 signer 证书可读。仅签自己的主 exe，不签第三方 `_internal` DLL。见 `packaging/SIGNING.md`。

## 发布前仍需完成（不阻塞源码审查）

1. 发布前人工复核新 exe 的第三方许可/源码附件（本轮 `.venv` 未装 PyInstaller；使用本机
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
.\.venv\Scripts\python.exe -m noodle_stretcher <input.wav> <out.flac> `
  --ratio 1.038 --pitch 1 --profile standard --output-format flac
.\dist\音乐拉面师傅_CPU\音乐拉面师傅_CPU.exe --help
git status --short
git diff main...HEAD --stat
```
