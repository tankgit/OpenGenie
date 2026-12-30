# OpenGenie

在 Mac 上，边说边做。听清第一步，OpenGenie 就开始操作。你可以接着说下一步、指着屏幕补充要求，或按 <kbd>Esc</kbd> 叫停。

由 [Tank (@tankgit)](https://github.com/tankgit) 个人开发。实时对话使用面壁智能（ModelBest）的 [MiniCPM-o 5.5](https://huggingface.co/openbmb/MiniCPM-o-5_5)。

## 看它操作 Mac

点击封面进入播放页。前三段是带原声的 Mac 实录，底部的波形和字幕方便对照说话与操作的时机。

[![边说边做 · 00:46](docs/demos/voice.webp)](docs/demos/voice.md)

[**边说边做 · 00:46**](docs/demos/voice.md)　一口气交代好几件事。你还在说怎么处理图片，它已经算出 5 × 4 − 2 + 1，把 19 记进了备忘录。

<table>
<tr>
<td width="50%" valign="top">
<a href="docs/demos/research.md"><img src="docs/demos/research.jpg" alt="跨应用调研 · 01:18" width="100%"></a>
<br><a href="docs/demos/research.md"><strong>跨应用调研 · 01:18</strong></a>
<br>从 Google Research 的文章追到 arXiv，下载论文，把中文摘要和 PDF 放进同一条备忘录。
</td>
<td width="50%" valign="top">
<a href="docs/demos/point.md"><img src="docs/demos/point.jpg" alt="指着屏幕追问 · 00:53" width="100%"></a>
<br><a href="docs/demos/point.md"><strong>指着屏幕追问 · 00:53</strong></a>
<br>按住 ⌥ Option 指向英文段落，用 ⇧ Shift 追加第二段。先问「这几段在讲什么」，再让它翻译并存进备忘录。
</td>
</tr>
</table>

## 让结果留在桌面上

[![桌面即画布 · 00:12](docs/demos/canvas.jpg)](docs/demos/canvas.md)

[**桌面即画布 · 00:12**](docs/demos/canvas.md)　一小段 HTML 和 JavaScript 就能把桌面变成一片海。鳐鱼展开双翼，游过波浪和流星。

<table>
<tr>
<td width="50%" valign="top">
<a href="docs/demos/cards.md"><img src="docs/demos/cards.jpg" alt="桌面卡片 · 00:10" width="100%"></a>
<br><a href="docs/demos/cards.md"><strong>桌面卡片 · 00:10</strong></a>
<br>出发清单和潮汐图并排放在桌面上。勾掉一项，旁边的进度条也跟着动。
</td>
<td width="50%" valign="top">
<a href="docs/demos/connector.md"><img src="docs/demos/connector.jpg" alt="连接其他 AI 与服务 · 00:12" width="100%"></a>
<br><a href="docs/demos/connector.md"><strong>连接其他 AI 与服务 · 00:12</strong></a>
<br>本地服务把进度推到桌面。点「导出原图」，选择会传回服务，处理结果再写回同一张卡。
</td>
</tr>
</table>

## 认识这颗光球

<table>
<tr>
<td width="50%" valign="top">
<a href="docs/demos/expressions.md"><img src="docs/demos/expressions.jpg" alt="表情与动作 · 00:20" width="100%"></a>
<br><a href="docs/demos/expressions.md"><strong>表情与动作 · 00:20</strong></a>
<br>听你说话时，光环跟着起伏。看屏幕时，它举起放大镜。空下来还会看书、抛球、吹泡泡。
</td>
<td width="50%" valign="top">
<a href="docs/demos/themes.md"><img src="docs/demos/themes.jpg" alt="个性配色 · 00:12" width="100%"></a>
<br><a href="docs/demos/themes.md"><strong>个性配色 · 00:12</strong></a>
<br>星光、极光、樱花、琥珀、深海、霓虹、月白。换个主题，光球和小道具一起换色。
</td>
</tr>
</table>

后五段是静音功能特写，由脚本驱动 OpenGenie 的动画和卡片组件录制。清单、潮汐和渲染任务使用示例数据，连接器演示实际收发了卡片和按钮事件。
