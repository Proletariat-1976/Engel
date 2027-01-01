# Engel 运行说明

**选择入口**：[Windows 便携版从零安装](docs/从零安装.md) · [本机助手任务单](docs/给本机助手的安装任务单.md) · [自行构建便携包](packaging/README.md)。只想运行发布版，解压后双击 `Start.bat` 即可。下方的 `.venv` 命令用于源码版。

**从 1.0.0 或 1.1.0 升级**：先读[升级指南](docs/升级指南.md)。备份旧档案，将新版放到新目录，恢复并切换档案后再更新词书。

## 源码运行

以下命令在 Windows 10/11 x64 的 PowerShell 中执行，工作目录是完整源码根目录。使用可写的本地文件夹，避免在压缩包内、系统保护目录或其他安装的旧目录上直接运行。桌面窗口使用 [WebView2 Evergreen Runtime](https://developer.microsoft.com/microsoft-edge/webview2/) 和 .NET Framework（建议 4.8）；缺少系统运行库时参照 [便携版环境说明](packaging/PORTABLE.txt)。

安装 [uv](https://docs.astral.sh/uv/) 后，在没有激活其他虚拟环境的新终端执行：

```powershell
Remove-Item Env:UV_PROJECT_ENVIRONMENT -ErrorAction SilentlyContinue
uv sync --frozen --no-install-project
.\.venv\Scripts\python.exe -E -s -B -X utf8 -m app.main
```

第一行仅清除本次终端可能继承的环境路径覆盖，不修改系统设置。项目使用 CPython 3.12 和根目录自己的 `.venv`。`uv.lock` 已随源码提供，无需重新解析依赖。这里直接从源码启动，不要只复制 `app` 或只安装 Python wheel；界面和离线教程还需要相邻的 `frontend` 和 `docs`。

- 双击 `launch_engel.vbs` 静默启动；双击 `launch_engel.bat` 查看控制台。两者只读取项目内的虚拟环境，不自动安装软件。
- 只需本地服务时运行 `.\launch_engel.bat --server-only`，用浏览器打开控制台打印的本机地址，按 Ctrl+C 退出。默认在 `127.0.0.1` 选择空闲端口，请勿转发到公网。不要同时启动多个服务写同一份数据。
- 若启动失败，检查目录写权限和 `data/user/startup_error.log`（如有）。反馈问题前请移除路径、用户名和个人内容。

## 本地数据

首次运行创建 `data/user` 与 `data/lexicons`。前者保存档案和音频缓存，后者存放本地词库数据库。没有种子词、试用词包或引文文件也可启动。请不要将 `data` 加入版本库。

在设置中备份当前档案，恢复时使用新名字并切换核对。`.vprofile` 是未加密的私人档案，不是分享用的 `.vbook`。需要完整迁移时先退出，再单独备份整个 `data` 目录；不要在新机器上直接沿用未检查的外部程序配置。

音频为可选功能。各档案共用本机 `data/audio.json`，音频缓存按档案隔离。未配置时只查本地缓存。可在设置里关闭自动朗读，按键音效独立控制。详见 [音频教程](docs/外部音频生成器下载与导入教程.md) 和 [制书指南](docs/批量制作词包指南.md)。

## 测试与打包

```powershell
.\.venv\Scripts\python.exe -E -s -B -X utf8 -m pytest -q -p no:cacheprovider
.\build_portable.bat --check
.\build_portable.bat --desktop
```

测试使用临时档案，不依赖已安装的语音程序。构建要求与运行源码不同，需匹配 [构建说明](packaging/README.md) 中核过的解释器及运行组件。只分发重新构建的空白 ZIP。第三方声明见 [NOTICE](NOTICE)。

## 词书与可选组件

英语词根随 `.vbook` 导入，保存在各档案的 `roots.db`，备份档案时一并保存。词根资料不改变原有复习排期。导入整册前先结束未交卷的题目并备份。未安装词根资料时正常学习。

首次装每册官方默写词书前，先在「录入新词 → 批量导入」新建对应的主动默写册；更新原册时核对匹配的书名和版号。详见[首次导入](docs/从零安装.md#4-装第一本书再装其余八本)。

| 用途 | 源码版位置和操作 |
|---|---|
| [Kokoro 朗读](docs/语音安装指南.md) | 在项目根下单独建 `speech`，保留项目 `.venv`。用 `data/audio.json` 连接。 |
| [离线词典](docs/离线词典安装指南.md) | 由界面按档案导入。转换 WikDict 时用 `.\.venv\Scripts\python.exe`。 |
| [离线短语翻译](docs/离线翻译安装指南.md) | 退出后将可选依赖装入项目 `.venv`，模型放在 `data/models`。再次 `uv sync` 可能移除未锁定的可选包；重新验收导入和翻译结果。 |

不要共享已使用过的安装目录。模型、引擎和本机命令配置需在新环境重新安装。部署到另一台电脑时，按升级指南迁移个人档案。
