<h1 align="center"><a href="https://tankgit.github.io/OpenGenie/"><img src="docs/art/opengenie.png" width="100%" alt="OpenGenie"></a></h1>

<p align="center"><b>English</b> · <a href="README.zh-CN.md">简体中文</a></p>

<p align="center"><strong>A full-duplex desktop assistant for macOS.</strong><br>
Start a task out loud. Keep talking while OpenGenie works, or point to the next thing on your screen.</p>

<p align="center">
  <a href="https://github.com/tankgit/OpenGenie/releases/tag/v1.0.0"><img src="docs/art/release.svg" alt="Release v1.0.0"></a>
  <a href="LICENSE"><img src="docs/art/license.svg" alt="MIT License"></a>
  <a href="#quickstart"><img src="docs/art/macos.svg" alt="macOS 14+"></a>
  <a href="#quickstart"><img src="docs/art/chip.svg" alt="Apple Silicon"></a>
  <a href="apps/macos/Sources/OpenGenie"><img src="docs/art/swift.svg" alt="Swift · AppKit"></a>
  <a href="core/pyproject.toml"><img src="docs/art/python.svg" alt="Python 3.12"></a>
</p>

<p align="center"><a href="https://tankgit.github.io/OpenGenie/">Website</a> · <a href="https://github.com/tankgit/OpenGenie/releases/download/v1.0.0/OpenGenie-1.0.0.dmg">Download for Mac</a> · <a href="#quickstart">Quickstart</a> · <a href="#features">Features</a> · <a href="#demos">Demos</a> · <a href="docs/Setup.en.md">Model setup</a></p>

**Just One Little Thing · 01:00**　How many times can you say “and then” in one request? [English subtitles (.srt)](docs/demos/en/trailer.srt)

https://github.com/user-attachments/assets/f77128be-61ec-49df-b178-0ebffbf831c7

> [!IMPORTANT]
> **Real-time voice currently supports only [MiniCPM-o 5.5](https://huggingface.co/openbmb/MiniCPM-o-5_5).** You can start with typed commands using a separate planner via OpenAI Responses, Chat Completions or Anthropic Messages.

## Quickstart

**Apple Silicon · macOS 14 or later.** The signed, notarized app includes Python. Bring your own model service and API key. Usage charges may apply.

1. [Download the DMG](https://github.com/tankgit/OpenGenie/releases/download/v1.0.0/OpenGenie-1.0.0.dmg), drag OpenGenie into Applications and launch it. The orb appears on your desktop.
2. In the setup wizard or **设置 → 想与做** (Planning), select a protocol, enter your base URL, model ID and key, then click **测试连接**. Choose a model with streaming tool calls and image input for screenshots.
3. Grant **Accessibility** to control apps and **Screen Recording** to see windows. Select **听与说 → 电脑操作 → LivePilot**. Click the orb and type **“Open Calculator and work out 5 × 4 − 2 + 1.”** Look for **19**.
4. **Optional voice setup.** In **听与说** (Voice), enter your MiniCPM-o 5.5 real-time WebSocket URL with `?model=YOUR_MODEL_ID`, replacing the placeholder. Add your key, test the connection and allow microphone access. Separate transcription (ASR) is optional.

[Model setup](docs/Setup.en.md) · [Settings video](docs/demos/en/guide.md) · [Build from source](#build-from-source)

## Features

- [x] **Full-duplex voice**　Speak over a reply, add a step or change your mind while work is in progress.
- [x] **Pointing**　Hold Option over a window, control or card. Add more targets with Shift and refer to them in order.
- [x] **Desktop control**　Use macOS Accessibility (AX) and screenshots to find controls, click, type, drag and tile windows.
- [x] **Batched actions**　Run 2–16 predictable steps with optional delays in one observed window using `ops_group`.
- [x] **Recovery**　Compare the screen and AX data before and after an action, wait for a page, or ask for guidance.
- [x] **Cards and canvas**　Keep interactive checklists and charts on the desktop, or draw with HTML and JavaScript.
- [x] **Connectors and plugins**　Connect a local service, receive actions from a card or add a tool.
- [x] **Personalization**　Choose from seven themes, adjust speech preferences and preview idle gestures.
- [x] **Debugging**　Inspect the timeline, compare screenshots and replay logs offline with ZIP or JSON.

## Demos

These three Mac recordings play at their original speed. Click a cover and turn on the sound to hear the Mandarin instructions as OpenGenie works.

[![Talk and act · 00:46](docs/demos/en/voice.webp)](docs/demos/en/voice.md)

[**Talk and act · 00:46**](docs/demos/en/voice.md)　While the speaker is still describing an image, OpenGenie saves the calculation and the result, 19, in Notes. Then it finds the image, reads the words on it and sketches the scene.

<table>
<tr>
<td width="50%" valign="top">
<a href="docs/demos/en/research.md"><img src="docs/demos/en/research.jpg" alt="From the web to Notes · 01:18" width="100%"></a>
<br><a href="docs/demos/en/research.md"><strong>From the web to Notes · 01:18</strong></a>
<br>Follow a Google Research article to arXiv and save the paper and a Chinese summary in one note.
</td>
<td width="50%" valign="top">
<a href="docs/demos/en/point.md"><img src="docs/demos/en/point.jpg" alt="Point and ask · 00:53" width="100%"></a>
<br><a href="docs/demos/en/point.md"><strong>Point and ask · 00:53</strong></a>
<br>Select two passages with Option and Shift. Ask for an explanation, then a translation.
</td>
</tr>
</table>

### On the desktop

These five silent clips use scripts to drive the app’s own components. Tide and rendering data are examples. The connector sends and receives real card events.

[![Desktop canvas · 00:12](docs/demos/en/canvas.jpg)](docs/demos/en/canvas.md)

[**Desktop canvas · 00:12**](docs/demos/en/canvas.md)　A few lines of HTML and JavaScript turn the desktop into a seascape. Watch the rays glide across the screen.

<table>
<tr>
<td width="50%" valign="top">
<a href="docs/demos/en/cards.md"><img src="docs/demos/en/cards.jpg" alt="Desktop cards · 00:10" width="100%"></a>
<br><a href="docs/demos/en/cards.md"><strong>Desktop cards · 00:10</strong></a>
<br>Check off items on a packing list while a tide chart stays in view.
</td>
<td width="50%" valign="top">
<a href="docs/demos/en/connector.md"><img src="docs/demos/en/connector.jpg" alt="Connect a service · 00:12" width="100%"></a>
<br><a href="docs/demos/en/connector.md"><strong>Connect a service · 00:12</strong></a>
<br>A local service receives a button click and updates the same card with the result.
</td>
</tr>
</table>

<table>
<tr>
<td width="50%" valign="top">
<a href="docs/demos/en/expressions.md"><img src="docs/demos/en/expressions.jpg" alt="Expressions · 00:20" width="100%"></a>
<br><a href="docs/demos/en/expressions.md"><strong>Expressions · 00:20</strong></a>
<br>The orb reaches for a magnifier when it looks and blows bubbles while idle.
</td>
<td width="50%" valign="top">
<a href="docs/demos/en/themes.md"><img src="docs/demos/en/themes.jpg" alt="Color themes · 00:12" width="100%"></a>
<br><a href="docs/demos/en/themes.md"><strong>Color themes · 00:12</strong></a>
<br>Compare the same gesture in all seven color palettes.
</td>
</tr>
</table>

### Settings walkthrough

[![Settings tour · 01:08](docs/demos/en/guide.jpg)](docs/demos/en/guide.md)

[**Settings tour · 01:08**](docs/demos/en/guide.md)　Adjust spoken replies, choose a theme and pin a card. An English subtitle file is available on the video page.

## How it works

When the voice model hears an actionable step, it can call `delegate_task` before the sentence ends. The queue immediately acknowledges the step so the voice session can keep listening. LivePilot checks the current window, chooses an action and inspects the result before deciding what to do next.

For example, “Open Calculator” can start the app while you say the expression. Once the window is ready, `ops_group` can enter a sequence of keys. Switching to Notes requires a fresh look at the screen. If a choice is ambiguous, the assistant can ask you to clarify.

| Component | Source |
| --- | --- |
| Native audio, overlays and Accessibility | [Swift app](apps/macos/Sources/OpenGenie) |
| Full-duplex voice and tool calls | [Voice client](core/genie_core/o5) |
| Scheduling, observations and actions | [Queue](core/genie_core/skydive/action_queue.py) · [LivePilot](core/genie_core/skydive/livepilot_backend) · [Prompts](prompts) |
| Integrations and diagnostics | [Plugin examples](plugins/README.md) · [Plugin reference in Chinese](docs/11-Plugins.md) · [Debug Console](docs/Debug.md) |

## Controls

| Gesture | Action |
| --- | --- |
| Click / right-click the orb | Type a request / open the menu |
| Hold <kbd>⌥ Option</kbd> | Point to a control, card or window |
| Press <kbd>⇧ Shift</kbd> while holding <kbd>⌥</kbd> | Add another target in order |
| <kbd>⌥</kbd> + click or <kbd>⌥</kbd> + <kbd>Space</kbd> | Ask about the object under the pointer |
| Double-tap <kbd>⌥</kbd> or press <kbd>⌃</kbd> + <kbd>⌥</kbd> + <kbd>Space</kbd> | Lock the selection and type a request |
| Move the mouse / press <kbd>Esc</kbd> | Take over the current action / cancel tasks |
| <kbd>⌘</kbd> + <kbd>,</kbd> / <kbd>⇧</kbd> + <kbd>⌘</kbd> + <kbd>D</kbd> | Settings / Debug Console when OpenGenie is active |

**Chat only.** Choose **听与说 → 电脑操作 → 关** to remove desktop and terminal tools. Switching modes restarts the core and stops current tasks. Screen input has its own controls under **感知** and **看**. Esc cannot undo actions already sent to macOS.

## Build from source

Install Apple Command Line Tools and `uv`. Quit any running OpenGenie instance before opening the development build. The app manages its own Python process.

```sh
git clone https://github.com/tankgit/OpenGenie.git
cd OpenGenie
uv venv --python 3.12 core/.venv
uv pip install --python core/.venv/bin/python -r core/pyproject.toml
OPENGENIE_DEV_LIVEPILOT=1 scripts/build.sh debug
scripts/skydive-cua.command
```

Run `scripts/skydive-cua.command --status` to check which build is connected. `GENIE_SKYDIVE=off` selects the legacy development path. Use the in-app **关** switch for chat only.

<details>
<summary>Run isolated checks without a paid model service</summary>

```sh
cd core
.venv/bin/python tests/public_setup_test.py
.venv/bin/python tests/skydive_o5_gateway_test.py
.venv/bin/python tests/skydive_livepilot_test.py
.venv/bin/python tests/skydive_connection_test.py
.venv/bin/python tests/skydive_pointing_test.py
```

</details>

## Privacy and feedback

The services you configure can receive microphone audio, selected text, window titles, screenshots and tool results. Optional ASR sends speech clips to a separate endpoint. A self-hosted MAP voice service can also receive the selected voice sample. Close sensitive windows and use providers you trust.

Model keys are stored in `~/Library/Application Support/OpenGenie/settings.json` under your user account without additional encryption. The separate secrets vault uses macOS Keychain. Never share your settings file or `.env`.

[Report an issue](https://github.com/tankgit/OpenGenie/issues) with the app version, macOS version, model protocol and steps to reproduce. Review [debug exports](docs/Debug.md) for private content before sharing them.

## License

An independent project by [Tank (@tankgit)](https://github.com/tankgit). Copyright © 2026 Yao Liu. OpenGenie is released under the [MIT License](LICENSE).

[Freefall](core/genie_core/skydive/_freefall/LICENSE) retains its MIT notice. [Voice samples](assets/voices/VOICES-NOTICE.txt) have their own attribution and [license](assets/voices/Apache-2.0.txt). External models and services are subject to their respective terms.
