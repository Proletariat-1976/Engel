# Windows 便携构建

已经下载便携包的用户直接看[从零安装](../docs/从零安装.md)。本文面向从源码制作空白 ZIP 的维护者。构建前请备份已有的 `dist/Engel-win-x64.zip`；默认构建和 `--desktop` 验证成功后都会替换它。

在 Windows x64 的项目根目录打开命令提示符。使用 uv 管理的 CPython 3.12 x64，在项目内的 `.venv` 安装锁定依赖，无需安装项目本身。首次同步可能联网；构建脚本不下载组件。仅使用可信源码、解释器和虚拟环境。

```bat
uv sync --frozen --no-install-project
build_portable.bat --check
build_portable.bat
```

- `--check` 只核验输入，检查 Python 源码语法、依赖位置、锁定版本、安装记录 SHA-256 和许可文件，并统计解压大小。
- 默认构建在 `dist` 创建临时 ZIP，在系统临时目录解压，使用随包 Python 检查导入隔离、初始空词库、首页、本机回环 API 和档案备份恢复。通过后才替换 `dist/Engel-win-x64.zip`，并打印 SHA-256。测试数据只写到临时解压目录。
- `build_portable.bat --desktop` 还会检查 .NET 和 WebView2 绑定，不弹窗。它与 `--check` 互斥，不能替代目标机上实际打开窗口、导入内容和退出重开的测试。
- 便携版提供制书和本地音频导入命令，构建时用随包解释器验证两个模块的 `--help`。仅附带接口，不打包语音引擎、模型或音频文件。交付前解压检查 `README.txt`、许可与 `docs/`：人类版、助手任务单、升级、离线词典、语音、外部录音、翻译、批量制书、词根九份说明应齐全。程序 ZIP 与词书 ZIP 分开发放。
- 应用文件和运行依赖只取 `packaging/build.py` 的白名单，不打包 `data/`。新增应用模块或前端资源时同步维护清单。更新依赖时用 `uv tree --frozen --no-dev` 对照运行包，并核实许可。
- 构建时核对 `THIRD_PARTY.md` 和 `NOTICES.txt` 所列版本。当前声明对应 uv 管理的 CPython 3.12.14（20260814）及当前锁定依赖。更新基础解释器、原生库或依赖时须复核声明。目标机环境要求见 `PORTABLE.txt`。只分享未使用过的 ZIP，保留全部声明。
