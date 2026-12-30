# Debug Console

[简体中文](Debug.zh-CN.md) · [Back to OpenGenie](../README.md)

Open **调试台** from the orb menu or press **⇧⌘D** when OpenGenie is active. Open it **before** reproducing the issue. Capture starts when the window opens. Use the toolbar to pause, control audio recording, filter events, and switch between the timeline and event stream.

## Follow a request

The timeline separates microphone input, audio output, voice model events, the protocol and the queue. The task tree links planner calls to observations and actions. Expand an `ops_group` to see the order, duration and waits of individual steps. Select an event for its inputs and results. Hover to highlight related events and hold Option to hide the tooltip.

Click a screenshot to enlarge it. Use the arrow keys to compare the before and after images, click again for original size, or press Escape to close. Save preserves the captured bytes. Audio lanes can be replayed and downloaded as WAV.

## Export and import

- **导出完整包 ZIP** saves the entire captured session up to the capture limits, including records that have left the live view. `manifest.json` links events, screenshots in `images/` and WAV files in `audio/`.
- **导出 JSON** saves the current buffer with inline images and audio. The format is `opengenie.debug-log` v2. Version 1 imports are supported.
- **导入 ZIP / JSON** loads a file into a fresh offline view. Import pauses live capture and replaces the current view. Export your own recording first if you want to keep it.

The live view holds up to 4,000 events and 240 audio clips, subject to size limits. Capture pauses at about 112 MiB, 30,000 events or 2,000 clips, whichever comes first. Both the input file and restored session are limited to 160 MiB. Clearing or closing the console discards the in-memory history.

**Check before sharing.** Exports can contain voices, private screenshots, prompts, selected text, Accessibility data and tool results. A recording cannot reconstruct media that was never captured or data that was already redacted.
