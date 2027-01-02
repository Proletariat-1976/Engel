# Engel 运行说明

**选择入口**：[首页说明](README.md) · [升级与迁移指南](docs/升级指南.md) · [自行构建安装包与便携包](packaging/README.md) · [手工安装参考](docs/advanced/从零安装.md)。只想使用发行版，推荐直接运行 `Engel-Setup-x64.exe` 安装，或解压 `Engel-Portable-x64.zip` 后双击 `Start.bat`。下方的 `.venv` 命令仅用于源码版。

## 发行包与数据目录

Engel 1.2.0 的安装版与便携版共享同一套运行代码，均内置官方九册词书（英语 A1–C2 为 2.6.5，德语 A1–B1 为 2.6.4，共 13,482 张词卡）：

- **安装版（`Engel-Setup-x64.exe`）**：默认用户级安装至 `%LOCALAPPDATA%\Programs\Engel\`，无需管理员权限；用户数据独立保存在 `%LOCALAPPDATA%\Engel\`（包含 `profiles/`、`components/`、`recordings/`、`cache/`、`backups/`、`logs/`）。覆盖升级与卸载默认保留用户数据。
- **便携版（`Engel-Portable-x64.zip`）**：所有运行数据保存在解压目录的 `data/` 下。

可选的高清语音（Kokoro）、离线词典（ECDICT、WikDict `sqlite/2` 精简版）与离线划词翻译（Argos）优先通过软件内「设置 → 扩展组件中心」按需安装或导入本地文件。详见 [升级指南](docs/升级指南.md) 与 [高级文档](docs/advanced/)。

## 源码运行

以下命令在 Windows 10/11 x64 的 PowerShell 中执行，工作目录是完整源码根目录。使用可写的本地文件夹，避免在压缩包内、系统保护目录或其他安装的旧目录上直接运行。桌面窗口使用 [WebView2 Evergreen Runtime](https://developer.microsoft.com/microsoft-edge/webview2/) 和 .NET Framework（建议 4.8）；缺少系统运行库时参照 [便携版环境说明](packaging/PORTABLE.txt)。

安装 [uv](https://docs.astral.sh/uv/) 后，在没有激活其他虚拟环境的新终端执行：

```powershell
Remove-Item Env:UV_PROJECT_ENVIRONMENT -ErrorAction SilentlyContinue
uv sync --frozen --no-install-project
.\.venv\Scripts\python.exe -E -s -B -X utf8 -m app.main
```

第一行仅清除本次终端可能继承的环境路径覆盖，不修改系统设置。项目使用 CPython 3.12 和根目录自己的 `.venv`。`uv.lock` 已随源码提供，无需重新解析依赖。这里直接从源码启动，不要只复制 `app` 或只安装 Python wheel；界面、词书和文档还需要相邻的 `frontend`、`wordbooks` 和 `docs`。

- 双击 `launch_engel.vbs` 静默启动；双击 `launch_engel.bat` 查看控制台。可通过环境变量 `ENGEL_VENV` 指定其他 CPython 3.12 虚拟环境，未设置时默认使用项目内的 `.venv`。
- 只需本地服务时运行 `.\launch_engel.bat --server-only`，用浏览器打开控制台打印的本机地址，按 Ctrl+C 退出。默认在 `127.0.0.1` 选择空闲端口，请勿转发到公网。不要同时启动多个服务写同一份数据。
- 若启动失败，检查目录写权限和日志目录中的 `startup_error.log`（如有）。反馈问题前请移除路径、用户名和个人内容。

## 本地数据与音频

- `.vprofile` 是未加密的个人学习档案备份，包含已装词书、个人词条、复习记录、排期与词根数据，不是用来分享词书的 `.vbook`。
- 英语、德语支持各自独立选择朗读方式：`自动选择` / `Kokoro` / `Windows 本地语音` / `外部生成器` / `关闭`。用户自录音保存在 `recordings/`，可重建的合成音频保存在 `cache/audio/`；清理缓存不会删除自录音。
- 若需手工配置外部音频命令或离线词典/翻译，参考 [外部音频生成器教程](docs/advanced/外部音频生成器下载与导入教程.md)、[语音安装指南](docs/advanced/语音安装指南.md)、[离线词典安装指南](docs/advanced/离线词典安装指南.md)、[离线翻译安装指南](docs/advanced/离线翻译安装指南.md) 与 [批量制作词包指南](docs/advanced/批量制作词包指南.md)。

## 测试与打包

```powershell
.\.venv\Scripts\python.exe -E -s -B -X utf8 -m pytest -q -p no:cacheprovider
.\build_portable.bat --check
.\build_portable.bat --release
```

测试使用临时隔离目录，不依赖已安装的语音模型。打包要求与运行源码不同，详见 [构建说明](packaging/README.md)；构建安装包需本机安装 Inno Setup 6。公开发行包不含 GPL 语音依赖或模型，第三方声明见 [NOTICE](NOTICE) 与 [THIRD_PARTY.md](packaging/THIRD_PARTY.md)。
