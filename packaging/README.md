# Windows 双轨打包构建

在项目根目录运行，默认双击 `build_portable.bat` 即可，或直接使用虚拟环境解释器调用 `packaging/build.py`。构建脚本优先查找环境变量 `ENGEL_VENV`，其次使用当前激活的虚拟环境或项目根目录下的 `.venv`。仅支持 Windows x64 CPython 3.12 和与 `uv.lock` 匹配的依赖，详见项目 `RUNTIME.md`。不调用在线包安装器，也不联网获取组件。**只使用可信的源码、基础解释器与虚拟环境。**

```bat
build_portable.bat --check
build_portable.bat --verify-only
build_portable.bat --bundle-wordbooks
build_portable.bat --wordbooks-zip
build_portable.bat --installer
build_portable.bat --release
build_portable.bat --release --desktop
```

## 参数说明

- `--check`：只读，检查输入、版本、安装记录 SHA-256、数据指纹、源码语法并统计解压体积，不生成产物或启动应用。
- `--verify-only`：在临时目录生成 ZIP 并解压验收，结束后清理，不创建或替换 `dist/` 中的发行包；与 `--check` 互斥，可追加 `--desktop`。语音自用版做临时验收建议预留 2 GiB 临时空间。
- `--bundle-wordbooks`：生成内置已核验官方 `wordbooks/` 与 `catalog.json` 清单的绿色便携包 `dist/Engel-Portable-x64.zip`（不含该参数时默认输出轻量版 `dist/Engel-win-x64.zip`）。
- `--wordbooks-zip`：单独生成官方词书包 `dist/Engel-Wordbooks.zip`。
- `--installer`：调用本机已安装的 Inno Setup 6（`ISCC.exe`）与 `packaging/installer.iss` 生成用户级安装程序 `dist/Engel-Setup-x64.exe`（默认安装到 `%LOCALAPPDATA%\Programs\Engel\`，无需管理员权限，覆盖升级与卸载默认保留 `%LOCALAPPDATA%\Engel\` 中的用户数据）。
- `--release`：一次性构建并验收公开三件套：`dist/Engel-Portable-x64.zip`、`dist/Engel-Wordbooks.zip`、`dist/Engel-Setup-x64.exe`，并写出 `dist/SHA256SUMS.txt`。
- `--desktop`：在构建或 `--verify-only` 时额外验证本机 WebView2 与 .NET 绑定，不弹窗（不与 `--check` 共用）。
- `--audio`：**仅供自用**，输出 `dist/Engel-win-x64-audio-private.zip`，要求 `voice` 依赖组、原始语录和 `app/audio/kokoro.py` 的 `ASSETS` 列出的四个文件都已就绪，仅收录 `data/models/` 下名称与 SHA-256 匹配的模型和声线。公开发行包不含 GPL 语音引擎或模型，脚本禁止将 `--audio` 与 `--release` 或 `--installer` 组合使用。

## 隔离与验收提示

- 所有公开发行包均不含个人数据库、下载缓存、扩展词典、调试日志、测试文件夹或旧 LLM 模块。便携版和安装版的 `python312._pth` 在核心库和程序目录之后查找可选运行依赖目录；轻量版与公开三件套不附带语音引擎、模型或在线安装器。详见 `THIRD_PARTY.md`。
- 构建先在临时目录写出候选产物，在系统临时目录解压并用随包 Python 校验导入隔离、全新实验档案、首页及本机回环 API；全部通过后才原子替换 `dist/` 中同名文件并打印 SHA-256。测试数据仅写入临时目录，不会回写发行包。构建安装包或语音版建议系统临时盘和输出盘各留 1 GiB 以上。
- 最终仍需在目标机器把安装包或便携包放到独立可信短路径（避开被 Windows 标记为 Internet 区域的目录），断网后启动应用，验证窗口、学习与退出重开后的进度，以及安装包升级/卸载是否保留用户数据。不要在开发目录或已有学习目录中解压。
- 更新应用时，显式维护 `packaging/build.py` 的项目文件和运行包清单；确认数据来源、授权及不含用户内容后更新相应指纹。
- 分享前请审阅 `THIRD_PARTY.md`、`LICENSE` 与 `NOTICE`。轻量版依赖接收方的 Microsoft Visual C++ v14 x64 运行库，不捆绑其 DLL。更新 CPython、pywebview 或原生组件时，须重新核对 `packaging/NOTICES.txt` 对应版本。
