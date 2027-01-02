# 第三方组件与使用范围

**准备分享时仅考虑未使用过的轻量版 ZIP。** 先确认有权提供项目代码、种子词与内置引文，并向接收者说明使用范围。保留全部署名、来源及许可原文，不要将整个安装目录或自用版转给他人。

## 软件与数据

- 轻量版不附词根库，词根资料的署名与许可随相应词书提供。自用版 `data/root_index.json.gz` 的词源事实核验使用 [Kaikki](https://kaikki.org/dictionary/) 抽取的英语、德语、拉丁语和古希腊语数据。感谢 [Wiktionary 贡献者](https://en.wiktionary.org/)。保留词形、用法编号、本机快照行号、构词链和编校取舍；中文拆解与记忆说明由 Engel 重写。各条目以其页面历史及许可说明为准，适用 [CC BY-SA 4.0](https://creativecommons.org/licenses/by-sa/4.0/) 的内容及相应改编保留同许可权利。发布前仍须核对逐项来源。

- `COMPONENTS.txt` 是本次实际随包的 Python 发行包版本及许可位置索引。核心包的许可、NOTICE 和元数据保留在 `runtime/Lib/site-packages`，自用版另有 `runtime/voice`，包括各自 `.dist-info` 目录。没有附带开发环境、安装器、包管理器或其缓存。
- CPython：见 `runtime/LICENSE.txt`。本包取自 uv 管理的 [Python Build Standalone 20260814](https://github.com/astral-sh/python-build-standalone/tree/20260814) 解释器，未修改解释器二进制或标准库代码；只选择运行所需文件、裁去开发工具和 Tk，添加 `python312._pth` 限定相对导入路径。附属组件声明见 `NOTICES.txt`。轻量版使用系统提供的 [Microsoft Visual C++ v14 x64 运行库](https://learn.microsoft.com/cpp/windows/latest-supported-vc-redist)，不捆绑其 DLL 或安装包。
- pywebview 随附 JavaScript 和 [Microsoft WebView2 SDK 1.0.3856.49](https://www.nuget.org/packages/Microsoft.Web.WebView2/1.0.3856.49/License) 的许可另见 `NOTICES.txt`。SDK 和 Loader 不是 Evergreen 浏览器运行时，后者不随包提供。
- proxy_tools 0.1.0 的 METADATA 写 MIT，源码注明 BSD；本包保留两处原始说明，并在 `NOTICES.txt` 补入[上游 BSD 正文](https://github.com/jtushman/proxy_tools/blob/master/LICENSE.txt)、Werkzeug 历史许可及 MIT 声明。不使用贡献者名义背书。
- certifi 的 Python 源码和证书包以原始可读形式保留在 `runtime/Lib/site-packages/certifi/`，按 [MPL 2.0](https://mozilla.org/MPL/2.0/) 使用。上游源码另见 [certifi 2026.11.20](https://pypi.org/project/certifi/2026.11.20/#files)。应用本身的许可不得限制这些文件的原许可权利。
- 扉页中文署名 Engel Byline 取自[霞鹜文楷 GB 1.522](https://github.com/lxgw/LxgwWenKaiGB/tree/v1.522)，中文引文与出处 Engel Folio 取自 [Noto Serif SC 2.02](https://github.com/notofonts/noto-cjk/tree/main/Serif)。两者均按所需字符裁剪、改名、转为 WOFF2，后者固定字重 400。字体子集按 SIL OFL 1.1 分发，版权及许可全文见 `frontend/css/EngelByline-OFL.txt`、`frontend/css/EngelFolio-OFL.txt`。内置西文字体 Gentium Plus 的许可见 `frontend/css/GentiumPlus-OFL.txt`。

## 仅语音自用版

- [kokoro-onnx](https://github.com/thewh1teagle/kokoro-onnx) 0.6.1 为 MIT；[phonemizer](https://github.com/bootphon/phonemizer) 3.6.0 源码声明 GPL-3.0-or-later，完整 GPL v3 文本见 `runtime/voice/phonemizer-3.6.0.dist-info/licenses/LICENSE`。还应查阅 `runtime/voice/onnxruntime/ThirdPartyNotices.txt` 和 NumPy 的嵌入依赖许可。
- `espeakng-loader` 0.2.4 的 Windows wheel 未附独立许可正文；[加载器上游](https://github.com/thewh1teagle/espeakng-loader/blob/main/LICENSE) 的 MIT 声明补入 `NOTICES.txt`。这不涵盖随包的 [eSpeak NG 引擎和数据](https://github.com/espeak-ng/espeak-ng#license-information)（GPL-3.0-or-later）。自用包不提供完整对应源码，未经逐项授权核查和履行许可义务，不得对外分发。
- 英语模型和声线来自 [Kokoro v1.0 FP32](https://github.com/thewh1teagle/kokoro-onnx/releases/tag/model-files-v1.1)，德语来自 [Kokoro German Martin](https://huggingface.co/Godelaune/Kokoro-82M-ONNX-German-Martin)。模型、训练语料及声音权利与引擎许可证分开，SHA-256 只用于文件校验。可选的 Wikimedia 录音不随包分发，使用或分享录音前应核对各文件的来源及许可。
