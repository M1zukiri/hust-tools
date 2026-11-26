# QMC 音频转换器

把 QQ 音乐下载的 `.mflac` / `.mgg` 加密文件转换为标准的 **FLAC / OGG**，可在任意播放器中播放。

纯 Python 实现，解密只做 XOR / RC4 还原，不重新编码，音质与源文件完全一致。

## 使用方法

### 命令行

```
python qmc_tool.py <文件或文件夹>                    # 输出到源文件同目录
python qmc_tool.py D:\音乐\下载目录 -o D:\输出目录    # 指定输出目录
python qmc_tool.py D:\音乐\下载目录 --info            # 只查看格式，不解密
```

常用参数：

| 参数 | 说明 |
| --- | --- |
| `-o, --out` | 输出目录（默认与源文件同目录） |
| `--jobs N` | 离线解密并行进程数（默认 4） |
| `--overwrite` | 覆盖已存在的输出 |
| `--dry-run` | 只检测不写盘 |
| `--no-fetch` | 禁用 musicex 的 ekey 自动获取 |
| `--ekey B64` | 手动指定单个 ekey |
| `--ekey-file F` | `mid<TAB>ekey` 映射文件 |
| `--info` | 仅打印格式与 songmid |

输出扩展名按**解密后的真实文件头**判定（`fLaC` → `.flac`，`OggS` → `.ogg`，`ID3`/帧同步 → `.mp3`），不依赖源扩展名。

### 支持的文件

| 格式 | 扩展名 | 说明 |
| --- | --- | --- |
| QMC1 | `.qmc0` `.qmc2` `.qmc3` `.qmcflac` `.qmcogg` | 旧格式，固定密钥，完全离线 |
| QMC2（EncV2 尾部） | `.mflac` `.mgg` 等 | ekey 内嵌于文件尾部，**离线可解** |
| QMC2（QTag / V1 尾部） | `.mflac` `.mgg` 等 | ekey 内嵌，离线可解 |
| QMC2（musicex 尾部） | `.mflac` `.mgg` 等 | QQ 音乐 ≥ 19.57，**ekey 不在文件内**，需联网获取 |

### musicex 格式的 ekey 从哪来

新版 QQ 音乐（≥ 19.57）下载的文件尾部只有元数据（songmid、文件名），不含密钥。程序会自动：

1. 扫描正在运行的 `QQMusic.exe` 进程内存，提取登录凭据 `authst`；
2. 从 `%APPDATA%\Tencent\QQMusic\QQMusicServiceConfig.ini` 读取 `Uin`；
3. 调用官方 `music.vkey.GetEVkey` 接口取得 ekey 后解密。

因此需要：**QQ 音乐正在运行且已登录**，且账号拥有该歌曲的播放权限。

没有登录环境时可以用 `--no-fetch` 只处理离线可解的文件，或用 `--ekey-file` 手工提供密钥。

## 输出说明

- 转换无损：只做解密还原，输出与 QQ 音乐原始文件比特级一致。
- 不做标签刮削：输出文件不带内嵌标签与封面，需要时用 Mp3tag 等工具补全。
- 采样率 / 位深 / 声道数保持源文件原样（包括 96 kHz Hi-Res）。

## 常见问题

- **提示 `need_ekey`**：文件是 musicex 尾部，且没有拿到 ekey。确认 QQ 音乐已登录并有该歌曲权限。
- **提示 `bad magic`（解密后头部非法）**：文件对应的歌曲在服务器端已换源或重新上架，旧 songmid 失效，原文件的加密密钥无法再通过 API 取得。在 QQ 音乐里重新下载该歌曲即可。
- **控制台乱码或报错**：文件名可能含日文等本地编码不支持的字符，程序已用替换字符兜底；建议使用 Windows Terminal + UTF-8。
- **速度慢**：安装 `numpy`（Map 模式）与 `numba`（RC4 模式）可显著加速；缺失时自动回退纯 Python。

## 依赖

- 必需：Python 3.8+，标准库即可运行
- 加速（可选）：`numpy`、`numba`
- 仅 Windows 支持 musicex 的自动取密钥（依赖进程内存读取）

## 文件结构

| 文件 | 作用 |
| --- | --- |
| `qmc_tool.py` | 命令行入口：扫描目录、分类、并行解密、自动取 ekey |
| `qmc_decrypt.py` | 解密核心：TC-TEA、ekey 解析、Map / RC4、QMC1、尾部检测 |
| `ekey_fetch.py` | musicex 专用：进程内存取 authst + 调用官方 API |

自检：

```
python qmc_decrypt.py selftest
```

覆盖 `simple_make_key`、`derive_tea_key`、`parse_ekey`、Map cipher、RC4 首段、hash base 等 8 项测试。
