# AGENTS.md · hust-tools

<!-- profile
repo: M1zukiri/m1zukiri-profiles-md
modes: engineering
stacks: python
platforms: windows
domains: -
contexts: -
-->

日常 Python 小工具集合（公开仓库：`M1zukiri/hust-tools`）。每个工具一个目录、一个独立入口
脚本、一份自己的 `README.md`；根 `README.md` 是索引表。没有公共包、没有服务、没有 CI。

全局基线见 `global/AGENTS.md`；Python 约定在 `stacks/python`，Windows 约定在
`platforms/windows`。本文件只记工具集的维护规则与坑。

## 开工前必读

| profile | 什么时候必须读 |
| --- | --- |
| `modes/engineering` | 每次动手改代码前 |
| `stacks/python` | 动依赖、路径、日志、错误处理前 |
| `platforms/windows` | 动控制台输出、编码、路径、`.bat` 前 |

## 工具集结构与登记规则

| 路径 | 作用 | 规则 |
| --- | --- | --- |
| 根 `README.md` | 工具索引表（工具名 / 一句话用途 / 调用命令）+ 详细文档链接 | 新增或改名工具必须同时登记两处 |
| `<工具>/README.md` | 该工具的用法、参数、示例 | 改行为必须同步改它 |
| `setup_env.bat` | 依赖安装的唯一入口（按工具分组装包，`chcp 65001` 且带 UTF-8 BOM） | 新增第三方依赖改这里 |
| `docs/superpowers/` | 长任务的过程文档（`plans/`、`specs/`） | 不是交付物，不进索引表 |
| `downloads/`、`**/converted_*`、`output.gif` | 运行产物 | 已在 `.gitignore`，不要提交 |

- 工具之间**不共享代码**：各自的依赖、路径、参数写在自己目录里；需要复用就复制，
  不要把公共模块塞进仓库根目录（会破坏「一条命令跑单个工具」的定位）。
- 新增工具的顺序：建目录 → 写入口脚本 → 写 `README.md` → 加进根索引表 → 在 `setup_env.bat`
  补依赖。

## 硬约束

- **依赖声明的唯一全局入口是 `setup_env.bat`**：`File_2_md`、`Pdf_Tool`、`bilidown` 另有自己的
  `requirements.txt`，这是历史遗留；新依赖两边都要考虑，别只改一处（见待决）。
- **控制台输出必须 GBK 安全**：中文 Windows 控制台是 GBK，UTF-8 符号（`✗`、半块字符等）会糊掉
  或抛异常。有 Unicode 图形输出（如二维码）时提供 ASCII 回退（提交 `bb8dcab`、`5c5067d`）。
- **密钥不进仓库**：`Location` 的高德 Key 目前硬编码在 `Location/main.py:252`，这是待修项；
  新增需要 Key 的工具**不要照抄这个做法**，也不要把它写进文档、日志或提交信息。
- 提交前逐文件检查：不得出现 API key、token、真实 `settings.json`、含用户名的绝对路径。

## 开发与测试

- 运行方式不统一：多数是 `python <入口>.py`，部分要求先改脚本内路径（如 `Png_2_Gif`），
  部分接受命令行参数（如 `File_2_md`、`Pdf_Tool`）。改入口前先读该工具的 `README.md`。
- 测试：只有 `bilidown/` 有测试（`test_*.py`，用 **unittest**，不是 pytest）。改 `bilidown`
  必须跑 `python -m unittest discover -s bilidown`；其他工具没有测试，改动靠手工跑一遍并
  在回复里写清验证步骤。
- 格式化/静态检查按 `stacks/python`；本仓库没有统一配置，**不要顺手给全仓库加新工具配置**。

## 项目特有的坑

- **`Gal_Extractor` 已迁出**（2026-08）：原 .NET 项目独立为 `M1zukiri/Gal-Extractor`，
  本仓库 README 只留迁移说明；不要在本仓库继续改它，也不要把它加回索引表。
- **`.gitignore` 忽略 `*.bak`**：备份文件不进 git，这是有意的；但 `File_converter` 里现存
  未跟踪的 `.bak` 与未提交改动是历史遗留，**不要顺手提交或清理**。
- **文件系统大小写不敏感**：目录名与实际拼写（如 `bilidown`）在 Windows 上不敏感，
  但 GitHub 与 Linux 敏感；重命名目录要连 README 链接与 `setup_env.bat` 一起改。

## 其他文档

| 文档 | 读取时机 |
| --- | --- |
| 根 `README.md` | 找工具、确认调用命令时 |
| `<工具>/README.md` | 改该工具前 |
| `NOTES.md` | 接手前必读：工具清单、仓库身份、最近提交、待决 |
