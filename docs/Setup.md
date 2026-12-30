# 配置模型

[English](Setup.en.md) · [返回中文首页](../README.zh-CN.md)

只想打字操作电脑，可以先接后台模型。想边说边做，需要再接实时语音。ASR 单独转写原话，默认留空即可。三个服务各自使用自己的地址和密钥。切换服务主机后，请重新填写对应的 Key。

## 后台模型

在引导页或「设置 → 想与做」选择接口协议，填写服务根地址、模型 ID 和该服务的 API Key。原有配置默认使用 Anthropic Messages。实时语音和语音转写各自使用独立的配置。

| 选择 | 服务地址示例 | 实际请求路径 |
|---|---|---|
| OpenAI Responses | `https://api.openai.com/v1` | `/v1/responses` |
| OpenAI Chat Completions | `https://api.openai.com/v1` 或兼容服务的根地址 | `/v1/chat/completions` |
| Anthropic Messages | `https://api.anthropic.com` | `/v1/messages` |

可以填写带路径前缀的网关地址，例如 `https://example.org/gateway/v1`，也可以粘贴上表对应的完整请求地址。切换服务主机后需重新填写 Key。「获取列表」使用 `/v1/models`，若服务不提供列表，直接填模型 ID 即可。使用 OpenAI 官方服务时建议选 Responses。若服务商只提供 Chat Completions，请选择对应的协议。两个选项都设置 `store: false`。同一任务中，Responses 的历史输出随工具回执一起发回当前服务。

电脑操作需要模型支持流式工具调用。启用截图时，模型还需支持图像输入。OpenAI 模式下，截图和工具返回的图片会作为图像输入发送到所配置的后台服务。深思和思考预算仅用于 Anthropic。开发环境也可以用 `.env` 里的 `GENIE_BRAIN_PROTOCOL`（`responses`、`openai` 或 `anthropic`）选择协议。

「测试连接」验证一次文本请求。要验证工具调用，可开启 LivePilot 后打字让助手打开计算器，再让它读出当前窗口标题。如果文本通过而操作失败，请检查图像输入、流式工具调用能力和 macOS 权限。

## 实时语音

OpenGenie 1.0.0 的实时语音前台目前仅适配面壁智能的 [MiniCPM-o 5.5](https://huggingface.co/openbmb/MiniCPM-o-5_5)。模型权重和语音服务需要自行准备。只用文字操作电脑可以跳过此项。

在「设置 → 听与说」中填写已部署服务的实时 WebSocket 地址。服务需要支持 `fc_duplex`、`session.init`、`session.created` 和流式工具调用。只有 HTTP 聊天接口的服务不能直接用于这一栏。

「实时协议」选择**自动**时，带模型 ID 的远程地址使用托管协议，本机地址使用 `map.realtime`。如果在另一台机器上部署了 MAP 服务，手动选择「自部署 MAP」。托管服务使用服务端音色，MAP 语音合成会发送选定的参考录音。旧版网关不带 `model` 参数时使用自动模式。开发者可通过 `O5_REALTIME_PROTOCOL` 指定 `auto`、`hosted` 或 `map`。

1. **远程接入**　复制服务提供的 `wss://` 地址，保留路径和 `?model=` 后的模型 ID。将 API Key 填在独立的密钥框中。不要把密钥写进地址。
2. **自行部署**　先启动兼容的 Realtime Server。使用 `ws://127.0.0.1:8000/v1/realtime?model=YOUR_MODEL_ID` 时，请把端口和 `YOUR_MODEL_ID` 换成实际值。本机服务没有开启鉴权时可以留空密钥。部署在其他机器上时需要 `wss://` 和密钥。请使用有权使用的录音。
3. **测试连接**　点「测试连接」。收到 `session.created` 或已有匹配的在线会话，才算连接通过。随后试着说「帮我打开计算器」，确认麦克风和电脑操作权限也能正常使用。

实时电脑操作模式下语音前台接收音频，后台按「每步截图」策略观察界面。关闭电脑操作后，若只想语音聊天，可将「感知」设为「仅音频」。

## 语音转写 ASR（可选）

「听与说 → 语音转写 ASR」填服务根地址、转写服务的 Bearer Key，并按服务文档选择协议。只填写服务地址和 Key 不足以指定转写模型。

| 协议 | 请求路径 | 表单参数 | 响应 |
|---|---|---|---|
| file + model | `POST /v1/audio/transcriptions` | WAV 文件 `file` 和模型 ID `model` | `{"text":"转写内容"}` |
| audio + service_id | `POST /api/v1/asr/transcriptions` | WAV 文件 `audio` 和服务编号 `service_id` | `{"code":0,"data":{"text":"转写内容"}}` |

测试会发送半秒静音，核对返回的转写字段。清除 ASR 密钥可以停止额外转写。若语音模型在线但转写失败，先检查这两种表单字段是否选对。

## 常见问题

- `401` 或 `403` 通常需要检查服务账号、密钥和模型权限。不要把密钥放在 URL 里。
- `404` 先核对接口路径与模型 ID。调用平台的网页地址不能当作 API 地址。
- 本地设置比开发环境变量优先。第一次从其他签名的版本切换过来，macOS 可能需要你重新授权麦克风、辅助功能或屏幕录制。
- 开启调试台后再复现问题。对外报告时请优先提供错误码、版本和复现步骤，避免上传原始截图、语音和私密信息。
