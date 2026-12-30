# Model setup

[简体中文](Setup.md) · [Back to OpenGenie](../README.md)

To control your Mac by typing, configure the **planner**. To give spoken instructions, add the **real-time voice model**. A separate transcription service is optional. OpenGenie ships without credentials or model weights. Providers may charge for usage.

The app uses Chinese labels. Right-click the orb and choose **设置** (Settings). You can also reopen **欢迎引导** (Setup) from the menu bar.

## Planner

In **想与做** (Planning and actions), choose a protocol, then enter your provider’s base URL, model ID and API key. If **获取列表** cannot list models, enter the model ID manually.

| Protocol | Example base URL | Request path |
| --- | --- | --- |
| OpenAI Responses | `https://api.openai.com/v1` | `/v1/responses` |
| OpenAI Chat Completions | `https://api.openai.com/v1` or a compatible gateway | `/v1/chat/completions` |
| Anthropic Messages | `https://api.anthropic.com` | `/v1/messages` |

The base URL can include a gateway prefix. The app also accepts the complete request URL. When you change the service host, enter the new host’s key in the dedicated key field. Keep credentials out of URLs.

Choose a model with **streaming tool calls**. If you enable screenshots, it also needs image input. Both OpenAI protocols send `store: false`. The Responses client sends prior outputs with their tool results during a task. Thinking budgets apply to Anthropic only.

**测试连接** (Test connection) checks a text request. For a tool test, enable **听与说 → 电脑操作 → LivePilot**, click the orb and type “Open Calculator.” Then ask for the title of the active window. If the text test works but the app cannot act, check tool support, image support and macOS permissions.

## Real-time voice

OpenGenie 1.0.0 currently supports only **[MiniCPM-o 5.5](https://huggingface.co/openbmb/MiniCPM-o-5_5) by ModelBest** for full-duplex voice. You need a running service that supports `fc_duplex`, `session.init`, `session.created` and streaming tool calls. A model download alone does not start a server.

In **听与说** (Listening and speaking), enter the service’s real-time WebSocket URL. Keep `?model=` and its actual model ID. Supply the key separately. The planner’s HTTP endpoint belongs in **想与做**.

| Deployment | Protocol setting | Voice |
| --- | --- | --- |
| Hosted endpoint with a model ID | Auto or Hosted | Server default |
| Local MAP server with a model ID | Auto or MAP | Selected reference clip |
| MAP server on a different host | MAP | Selected reference clip |

For a local server, replace both the port and `YOUR_MODEL_ID` in `ws://127.0.0.1:8000/v1/realtime?model=YOUR_MODEL_ID`. A local server with authentication disabled can use an empty key. Remote services require `wss://` and a key. MAP sends the selected voice sample to the server. Only use recordings you have permission to use.

For legacy gateways without a `model` parameter, leave the protocol on Auto. A successful connection test requires `session.created` or a matching live session. After connecting, grant microphone access and try a spoken command.

## Optional transcription

Under **听与说 → 语音转写 ASR**, enter the service root, key, and either a model ID or service ID. The connectivity test sends half a second of silence.

| Format | Request | Multipart fields | Expected response |
| --- | --- | --- | --- |
| `file + model` | `POST /v1/audio/transcriptions` | WAV `file`, `model` | `{"text":"hello"}` |
| `audio + service_id` | `POST /api/v1/asr/transcriptions` | WAV `audio`, `service_id` | `{"code":0,"data":{"text":"hello"}}` |

## Troubleshooting

- A `401` or `403` usually calls for checking credentials, account access and model permissions. For `404`, check the exact API path and model ID.
- macOS may request permissions again after you change signing identities. Open **System Settings → Privacy & Security** and check Accessibility, Screen Recording and Microphone as needed.
- For development, copy [`.env.example`](../.env.example) to `.env`. Saved app settings take precedence over process environment variables and `.env`.
- Open **调试台** (Debug Console) before reproducing an issue. Share an error code and the smallest set of steps you can reproduce. Debug exports may contain private audio, text and screenshots.
