<h1 align="center"><a href="https://tankgit.github.io/OpenGenie/"><img src="docs/art/opengenie.png" width="100%" alt="OpenGenie"></a></h1>

<p align="center"><a href="README.md">English</a> · <b>简体中文</b></p>

<p align="center"><strong>一款能边听边操作的 macOS 全双工桌面助手。</strong><br>
说完第一步，OpenGenie 就能动手。你可以接着说，也可以指着屏幕告诉它下一步做什么。</p>

<p align="center">
  <a href="https://github.com/tankgit/OpenGenie/releases/tag/v1.0.0"><img src="docs/art/release.svg" alt="Release v1.0.0"></a>
  <a href="LICENSE"><img src="docs/art/license.svg" alt="MIT License"></a>
  <a href="#快速开始"><img src="docs/art/macos.svg" alt="macOS 14+"></a>
  <a href="#快速开始"><img src="docs/art/chip.svg" alt="Apple Silicon"></a>
  <a href="apps/macos/Sources/OpenGenie"><img src="docs/art/swift.svg" alt="Swift · AppKit"></a>
  <a href="core/pyproject.toml"><img src="docs/art/python.svg" alt="Python 3.12"></a>
</p>

<p align="center"><a href="https://tankgit.github.io/OpenGenie/">官网</a> · <a href="https://github.com/tankgit/OpenGenie/releases/download/v1.0.0/OpenGenie-1.0.0.dmg">下载 macOS 版</a> · <a href="#快速开始">快速开始</a> · <a href="#功能清单">功能清单</a> · <a href="#演示">演示</a> · <a href="docs/Setup.md">模型配置</a></p>

**《就一个小要求》 · 01:00**　打开声音，数数我说了几次「然后」。

https://github.com/user-attachments/assets/f77128be-61ec-49df-b178-0ebffbf831c7

> [!IMPORTANT]
> **实时语音目前仅适配 [MiniCPM-o 5.5](https://huggingface.co/openbmb/MiniCPM-o-5_5)。** 打字操作电脑只需配置后台规划模型，支持 OpenAI Responses、Chat Completions 和 Anthropic Messages。

## 快速开始

**需要 Apple 芯片和 macOS 14 或更高版本。** 安装包已签名并通过 Apple 公证，内置 Python 运行环境。请准备自己的模型服务和密钥，服务商可能按量收费。

1. [下载 DMG](https://github.com/tankgit/OpenGenie/releases/download/v1.0.0/OpenGenie-1.0.0.dmg)，把 OpenGenie 拖入「应用程序」并打开。桌面上会出现一个光球。
2. 在引导页或「设置 → 想与做」选择协议，填写服务根地址、模型 ID 和密钥，点击「测试连接」。电脑操作需要流式工具调用，使用截图时还需要图像输入。
3. 在系统设置中授予「辅助功能」和「屏幕录制」权限。在「听与说 → 电脑操作」选择 **LivePilot**。点一下光球，输入 **“打开计算器，算一下 5 × 4 − 2 + 1”**，看看结果是不是 **19**。
4. **想用语音时**，在「听与说」填入 MiniCPM-o 5.5 的实时 WebSocket 地址，把 `?model=YOUR_MODEL_ID` 中的占位符换成实际模型 ID。按需填入密钥，测试连接并授权麦克风。额外的语音转写服务（ASR）可以先留空。

[模型配置详解](docs/Setup.md) · [设置视频](docs/demos/guide.md) · [从源码构建](#从源码构建)

## 功能清单

- [x] **全双工语音**　说话时就能开始执行。助手回复时，你也可以插话、追加步骤或改口。
- [x] **屏幕指认**　用 Option 指向窗口、控件或卡片，按 Shift 追加多个对象，再按顺序提问。
- [x] **电脑操作**　结合辅助功能（AX）和截图定位控件，点击、输入、拖拽或排列窗口。
- [x] **批量动作**　在同一窗口把 2–16 个确定的步骤交给 `ops_group` 顺序执行，每步可设置等待时间。
- [x] **结果核验与恢复**　对比操作前后的画面和 AX 信息。页面没加载完可以等，遇到阻碍可以向你提问。
- [x] **卡片与绘制**　把可交互的图表、清单留在桌面，也能用 HTML 和 JavaScript 做全屏绘制。
- [x] **连接器和插件**　接入本地服务，让按钮把操作传回服务，或用插件扩展工具。
- [x] **个性化**　选择七套主题色，设置说话偏好，预览待机动作。
- [x] **调试回放**　在多轨时间轴上核对委派、工具调用和截图，通过 ZIP 或 JSON 离线回放。

## 演示

下面三段 Mac 实录保留了原声和实际操作速度。点击封面，看看我还在说下一步时，OpenGenie 已经做了什么。

[![边说边做 · 00:46](docs/demos/voice.webp)](docs/demos/voice.md)

[**边说边做 · 00:46**](docs/demos/voice.md)　你还在说怎么处理图片，OpenGenie 已经把算式和结果 19 记进了备忘录。接着，它在访达里找到图片，读出图上的字，写诗，再画成简笔画。

<table>
<tr>
<td width="50%" valign="top">
<a href="docs/demos/research.md"><img src="docs/demos/research.jpg" alt="跨应用调研 · 01:18" width="100%"></a>
<br><a href="docs/demos/research.md"><strong>跨应用调研 · 01:18</strong></a>
<br>从 Google Research 的文章找到 arXiv 论文，把 PDF 和中文摘要放进同一条备忘录。
</td>
<td width="50%" valign="top">
<a href="docs/demos/point.md"><img src="docs/demos/point.jpg" alt="指着屏幕追问 · 00:53" width="100%"></a>
<br><a href="docs/demos/point.md"><strong>指着屏幕追问 · 00:53</strong></a>
<br>用 Option 和 Shift 指认两段原文，先问它们在讲什么，再让助手翻译并保存。
</td>
</tr>
</table>

### 桌面上的作品和交互

下面五段静音特写由脚本驱动 App 组件录制。潮汐和渲染进度使用示例数据，连接器实际收发了卡片和按钮事件。

[![桌面即画布 · 00:12](docs/demos/canvas.jpg)](docs/demos/canvas.md)

[**桌面即画布 · 00:12**](docs/demos/canvas.md)　让助手用 HTML 和 JavaScript 在桌面上画一片海，看鳐鱼游过晚霞和流星。

<table>
<tr>
<td width="50%" valign="top">
<a href="docs/demos/cards.md"><img src="docs/demos/cards.jpg" alt="桌面卡片 · 00:10" width="100%"></a>
<br><a href="docs/demos/cards.md"><strong>桌面卡片 · 00:10</strong></a>
<br>把出发清单放在潮汐图旁边。每勾掉一项，进度条就往前走一点。
</td>
<td width="50%" valign="top">
<a href="docs/demos/connector.md"><img src="docs/demos/connector.jpg" alt="连接其他服务 · 00:12" width="100%"></a>
<br><a href="docs/demos/connector.md"><strong>连接其他服务 · 00:12</strong></a>
<br>点击「导出原图」，本地服务收到选择，把处理进度写回同一张卡片。
</td>
</tr>
</table>

<table>
<tr>
<td width="50%" valign="top">
<a href="docs/demos/expressions.md"><img src="docs/demos/expressions.jpg" alt="表情与动作 · 00:20" width="100%"></a>
<br><a href="docs/demos/expressions.md"><strong>表情与动作 · 00:20</strong></a>
<br>看屏幕时，光球会拿起放大镜。闲下来时，它也会看书、吹泡泡。
</td>
<td width="50%" valign="top">
<a href="docs/demos/themes.md"><img src="docs/demos/themes.jpg" alt="个性配色 · 00:12" width="100%"></a>
<br><a href="docs/demos/themes.md"><strong>个性配色 · 00:12</strong></a>
<br>让光球用同一个动作展示七套配色，连随身的小道具也一起换色。
</td>
</tr>
</table>

### 设置导览

[![设置指南 · 01:08](docs/demos/guide.jpg)](docs/demos/guide.md)

[**设置指南 · 01:08**](docs/demos/guide.md)　从「感官」开始，看看怎样控制语音回复、切换主题、固定卡片，以及连接其他工具。

## 为什么能边说边做

语音模型听清一个可以执行的步骤，就能在整句话结束前调用 `delegate_task`。队列收到任务立即回执，前台继续听你说话。后台的 LivePilot 观察当前窗口，执行操作，再根据结果判断下一步。

比如你说「打开计算器」时，助手就能启动应用。你接着说算式，等窗口就绪，后台可以用 `ops_group` 一次安排连续按键。接下来如果要把结果写进备忘录，它会在切换应用后重新观察。目标不明确时，助手可以停下来向你确认。

| 模块 | 代码与文档 |
| --- | --- |
| 原生音频、桌面渲染与辅助功能 | [Swift 客户端](apps/macos/Sources/OpenGenie) |
| 全双工语音与工具委派 | [语音前台](core/genie_core/o5) |
| 任务调度、观察与执行 | [任务队列](core/genie_core/skydive/action_queue.py) · [LivePilot](core/genie_core/skydive/livepilot_backend) · [提示词](prompts) |
| 扩展与调试 | [插件示例](plugins/README.md) · [插件开发](docs/11-Plugins.md) · [调试台](docs/Debug.zh-CN.md) |

## 快捷操作

| 操作 | 效果 |
| --- | --- |
| 单击 / 右键点击光球 | 输入指令 / 打开菜单 |
| 按住 <kbd>⌥ Option</kbd> | 指认鼠标下的控件、卡片或窗口 |
| 按住 <kbd>⌥</kbd> 时按 <kbd>⇧ Shift</kbd> | 按顺序追加指认对象 |
| <kbd>⌥</kbd> + 单击，或 <kbd>⌥</kbd> + <kbd>Space</kbd> | 在指针旁打开输入框，直接提问 |
| 双击 <kbd>⌥</kbd> 或按 <kbd>⌃</kbd> + <kbd>⌥</kbd> + <kbd>Space</kbd> | 锁定指认对象，输入要做的事 |
| 移动鼠标 / 按 <kbd>Esc</kbd> | 接管当前操作 / 取消任务 |
| <kbd>⌘</kbd> + <kbd>,</kbd> / <kbd>⇧</kbd> + <kbd>⌘</kbd> + <kbd>D</kbd> | OpenGenie 在前台时打开设置 / 调试台 |

**只想聊天时**，在「听与说 → 电脑操作」选择「关」，模型将无法使用桌面操作和终端工具。切换会重启后台，停止当前任务。语音画面输入另由「感知」和「看」控制。按 Esc 无法撤销已经发送给 macOS 的操作。

## 从源码构建

安装 Apple Command Line Tools 和 `uv`。启动开发版前，请先从菜单退出其他 OpenGenie 实例。App 会自行启动和管理 Python 进程。

```sh
git clone https://github.com/tankgit/OpenGenie.git
cd OpenGenie
uv venv --python 3.12 core/.venv
uv pip install --python core/.venv/bin/python -r core/pyproject.toml
OPENGENIE_DEV_LIVEPILOT=1 scripts/build.sh debug
scripts/skydive-cua.command
```

运行 `scripts/skydive-cua.command --status` 可以核对当前连接的版本。`GENIE_SKYDIVE=off` 用于进入旧开发模式。只想聊天请使用应用内的「关」。

<details>
<summary>运行隔离测试，无需付费模型服务</summary>

```sh
cd core
.venv/bin/python tests/public_setup_test.py
.venv/bin/python tests/skydive_o5_gateway_test.py
.venv/bin/python tests/skydive_livepilot_test.py
.venv/bin/python tests/skydive_connection_test.py
.venv/bin/python tests/skydive_pointing_test.py
```

</details>

## 隐私与反馈

语音服务会收到麦克风音频。开启画面输入时，它还可能收到屏幕图像。启用 ASR 后，转写服务会另外收到语音片段。使用自部署 MAP 的参考音色时，语音服务还会收到所选的参考录音。

用 ⌥ 指认时，语音前台和后台可能收到所选文字、控件名称和窗口标题。后台也可能收到截图、界面文字、指令和工具结果。请先关闭含有敏感信息的窗口，只连接你信任的服务。

模型密钥保存在 `~/Library/Application Support/OpenGenie/settings.json`，按当前用户权限写入，没有额外加密。信息库的密钥库另用 macOS 钥匙串。不要分享设置文件或 `.env`。

[提交问题](https://github.com/tankgit/OpenGenie/issues)时，请提供应用版本、macOS 版本、模型协议和复现步骤。分享前请检查[调试记录](docs/Debug.zh-CN.md)中的私人内容。

## 许可协议

OpenGenie 由 [Tank (@tankgit)](https://github.com/tankgit) 个人开发，采用 [MIT 许可证](LICENSE)。Copyright © 2026 Yao Liu。

[Freefall](core/genie_core/skydive/_freefall/LICENSE) 保留原 MIT 声明。[参考音色](assets/voices/VOICES-NOTICE.txt)保留各自的来源说明和[许可](assets/voices/Apache-2.0.txt)。外部模型与服务适用各自的条款。
