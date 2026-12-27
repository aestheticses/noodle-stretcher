# 音乐拉面师傅 · NOODLE STRETCHER

一个 Windows 上的 CPU 音频时间伸缩工具：左右声道各自按自然周期原样插入/删除，全程不重采样
周期；可调时长倍率与音高。V1 是唯一对外算法版本，桌面界面与命令行共用一个程序。

![音乐拉面师傅主界面](docs/ui.png)

## 使用

发布包只有一个 `音乐拉面师傅_CPU.exe`：

- **双击（无参数）**：打开桌面界面，可拖入多个文件、批量处理。
- **带参数**：作为命令行程序运行；`--help` 查看用法。

```powershell
.\音乐拉面师傅_CPU\音乐拉面师傅_CPU.exe --help
.\音乐拉面师傅_CPU\音乐拉面师傅_CPU.exe input.wav output.flac `
  --ratio 1.2 --pitch 0 --profile standard --output-format flac
```

完整参数见 [命令行用法](docs/CLI.md)。

- 输入：桌面版支持 WAV / MP3 / OGG / OPUS / FLAC / M4A；命令行支持 WAV / MP3 / OGG / OPUS / FLAC。
- 输出：FLAC（默认，无损 PCM24）、Opus（有损）、AAC（有损）。
- 完全本地处理，不上传音频。

### 输出位置与长文件

默认输出到原始音频所在的文件夹；该目录不可写时会自动改到可写回退目录，并在状态栏显示
实际路径。点击开始前会检查输出目录是否可写。长文件会按分块处理，状态栏显示
“第 i/n 块处理中”（每块约 35–38 秒），不会秒出。

### 关于 Windows 提示

发布 exe 使用自签的开发者 Authenticode 签名，签名名称 **赵水六**。该证书没有公共 CA
信任链，因此 Windows 仍可能显示“未知发布者”或 SmartScreen 提示；这不等同于病毒检测。
确认来源后可以选择“更多信息 → 仍要运行”。详见 [签名说明](packaging/SIGNING.md)。

## 质量档

| 界面选项 | profile | 质量定义 |
|---|---|---|
| 标准 | `standard` | 质量优先（默认）：87 个活动带，核心准入 0.11，时间误差抖动 ±0.1 帧 |
| 快速 | `fast` | 速度优先：44 个活动带，核心准入 0.16，关闭时间误差抖动 |

详细算法、Python API 与环境变量见 [V1 算法与 API](docs/ALGORITHM.md)。

## 性能

同机、同一 8 秒 48 kHz 双声道输入、同一命令行；每档预热 1 次后取 5 次新进程的中位数。
完整方法、原始数据与未达标项见 [性能报告](docs/PERFORMANCE.md)。

| profile | 端到端耗时（优化前 → 后） | 峰值工作集（前 → 后） |
|---|---:|---:|
| standard | 9.747 → **5.883 s（−39.6%）** | 502.6 → **356.4 MiB（−29.1%）** |
| fast | 6.457 → **3.992 s（−38.2%）** | 449.6 → **318.7 MiB（−29.1%）** |

standard/fast 的输出 PCM 与优化前逐样本相同；固定档位定义与算法规则没有变。

## 验证

- 60 项自动测试通过（含界面端到端、命令行入口、统一分发和 Opus 输入）。
- 实测：单一 exe 的 GUI/命令行两种入口；standard/fast FLAC 与源码 API 参考逐字节相同；
  Opus 输入、Opus/AAC 输出可解码；旧标志返回 2。
- 构建、重新签名与发布检查见 [packaging](packaging/README.md)。

## 从源码运行

环境：Windows 10/11 x64，Python 3.12（其他版本未实测）。

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[ui]"
.\.venv\Scripts\python.exe -m noodle_stretcher              # 桌面界面
.\.venv\Scripts\python.exe -m noodle_stretcher --help       # 命令行
.\.venv\Scripts\python.exe -X utf8 -m unittest discover -s tests -v
```

也可以在当前仓库的 `.venv` 中设置 `$env:PYTHONPATH = "$PWD\src"` 后直接运行。构建发布包用
PyInstaller 按 [packaging/README.md](packaging/README.md) 的说明进行。

## 文档

- [命令行用法](docs/CLI.md)
- [V1 算法与 API](docs/ALGORITHM.md)
- [性能报告](docs/PERFORMANCE.md)
- [更新记录](CHANGELOG.md) · [V1.0.0 发布说明](RELEASE_NOTES_v1.0.0.md)
- [打包与签名](packaging/README.md) · [签名说明](packaging/SIGNING.md)

## 许可

原创源码采用 MPL-2.0；第三方组件保留各自许可证。详见 `LICENSE`、
`THIRD_PARTY_NOTICES.md`、`THIRD_PARTY_SOURCES.md` 与 `licenses/third_party/`。
