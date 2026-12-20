# 第三方组件与使用范围

项目声明见 `NOTICE`。请保留随包的署名、来源及许可原文。只分享新构建的 ZIP，不要发送已运行过的目录或个人档案。

## 软件与字体

- `COMPONENTS.txt` 是本次实际随包的 Python 发行包版本及许可位置索引。许可、NOTICE 和元数据保留在 `runtime/Lib/site-packages`，包括各自 `.dist-info` 目录。没有附带开发环境、安装器、包管理器或其缓存。
- CPython：见 `runtime/LICENSE.txt`。本包取自 uv 管理的 [Python Build Standalone 20260814](https://github.com/astral-sh/python-build-standalone/tree/20260814) 解释器，未修改解释器二进制或标准库代码；只选择运行所需文件、裁去开发工具和 Tk，添加 `python312._pth` 限定相对导入路径。附属组件声明见 `NOTICES.txt`。使用系统提供的 [Microsoft Visual C++ v14 x64 运行库](https://learn.microsoft.com/cpp/windows/latest-supported-vc-redist)，不捆绑其 DLL 或安装包。
- pywebview 随附 JavaScript 和 [Microsoft WebView2 SDK 1.0.3856.49](https://www.nuget.org/packages/Microsoft.Web.WebView2/1.0.3856.49/License) 的许可另见 `NOTICES.txt`。SDK 和 Loader 不是 Evergreen 浏览器运行时，后者不随包提供。
- proxy_tools 0.1.0 的 METADATA 写 MIT，源码注明 BSD；本包保留两处原始说明，并在 `NOTICES.txt` 补入[上游 BSD 正文](https://github.com/jtushman/proxy_tools/blob/master/LICENSE.txt)、Werkzeug 历史许可及 MIT 声明。不使用贡献者名义背书。
- certifi 的 Python 源码和证书包以原始可读形式保留在 `runtime/Lib/site-packages/certifi/`，按 [MPL 2.0](https://mozilla.org/MPL/2.0/) 使用。上游源码另见 [certifi 2026.11.20](https://pypi.org/project/certifi/2026.11.20/#files)。应用本身的许可不得限制这些文件的原许可权利。
- Gentium Plus 字体的版权及 SIL Open Font License 见 `frontend/css/GentiumPlus-OFL.txt`。
