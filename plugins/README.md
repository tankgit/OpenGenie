# 内置插件（docs/11 §5）

这个目录里的每个子文件夹是一个**随 App 内置**的插件（`source: builtin`）：开发时从这里直接读，发行版由
`scripts/package.sh` 打进 `OpenGenie.app/Contents/Resources/genie/plugins/`（`core/genie_core/plugins/manager.py`
的 `_builtin_dir()` 两种布局都能找到）。内置插件只读、免安装审批（随 App 签名）、可以在 设置 › 插件 里停用、
不能卸载；它们和第三方插件走**同一个校验器**（`python -m genie_core plugin validate plugins/<id>`，
`scripts/build.sh` 构建时也会全部校验一遍）。

| 插件 | 类型 | 默认 | 说明 |
|---|---|---|---|
| `com.genie.focus` 专注计时 | 纯卡片包（零代码） | 启用 | 卡片模板 + `kind: "card"` 工具 + 卡片整套 + 语音命令「专注：25」+ 设置 |
| `com.genie.sysmon` 系统状态 | 卡片 + 卡片服务 | 启用 | 插件自带的 Python 标准库小服务 `svc://sysmon-stats/`，卡片 `sources` 轮询；服务第一次运行前要你允许 |
| `com.example.weather` 天气（示例） | 工具 + 卡片 + 技能 + 提示词 + 设置 | 停用 | 示例插件：http 工具用的是虚构域名 `api.weather.example`，所以默认不启用 |
| `com.example.pulse` 任务脉搏（示例） | **代码插件**：工具 + 事件 + 自动化 + 设置 | 停用 | `main.py` 用 SDK：`task.finished` 按天计数、`pulse_stats` 工具（可放到桌面卡片）、每天 `summary_at` 一句小结（`announce` 开着才说出来） |

**默认启停**：清单里写 `"defaultEnabled": true` 的内置插件第一次就是启用的（官方预置）；不写的默认停用（示例）。
用户切换过一次以后，以 `Support/plugins/registry.json` 里记下的为准。`defaultEnabled` 对安装的第三方插件没有意义
（它们经用户批准安装后本来就是启用的）。`genie.` / `com.genie.` 开头的 id 只留给这里的官方内置插件。

## 事件与自动化（P2-3，docs/11 §4.3）

代码插件（有 `runtime`）在清单里列出要收的事件，代码里用 `@plugin.on(topic)` 处理；没列出的 topic 不会投递。
定时用 `contributes.automations`：`run.tool` 由 core 直接执行（没有 runtime 的声明式插件也能用），不写 `run`
就把 `schedule` 事件交给插件代码。静默模式下自动化只记日志，不弹卡、不出声。

```json
"permissions": ["tools", "exec:python", "events:tasks", "automations", "settings"],
"contributes": {
  "events": ["task.finished", "schedule"],
  "automations": [
    {"id": "morning", "title": "早间天气", "every": "day", "at": "08:30",
     "run": {"tool": "weather_show", "args": {"city": "{{settings.default_city}}"}},
     "condition": {"when": "idle", "skip_if": ["muted", "meeting"]}},
    {"id": "sync", "every": 900}
  ]
}
```

```python
from genie_plugin import plugin

@plugin.on("task.finished")
def after_task(ctx, e):            # {task_id, status, say, origin, at, topic}
    ctx.log.info("任务 %s：%s", e["task_id"], e["status"])

@plugin.on("schedule")
def tick(ctx, e):                  # {automation, title, at, scheduled_for}
    if e["automation"] == "sync":
        ctx.storage.set("synced_at", e["at"])
```

压力 / 稳定性：`core/.venv/bin/python scripts/plugin_soak.py --duration 30s`（冒烟）；验收跑 `--duration 24h`。

## 设置面板与连接器模板（P2-4，docs/11 §4.2 / §4.4）

**自定义设置面板**（权限 `ui:settings`，校验器自动反推）：包里放一个自带样式和脚本的 HTML（≤ 200 KB，UTF-8），
在 设置 › 插件 › <插件> 里显示在沙箱 iframe 中。面板**不能联网**（CSP `default-src 'none'`，图片 / 字体只能用
`data:`），不能弹窗、不能跳转、不能提交表单，也碰不到 App；它唯一能做的就是通过 `GenieSettings` 读写**这个插件自己
在 `contributes.settings` 里声明的设置**。密钥类设置可以写（存进钥匙串），但读回来只有「填了没有」。

```json
"permissions": ["settings", "ui:settings"],
"contributes": {
  "settings": [{"key": "city", "type": "string", "label": "城市", "default": "北京"}],
  "ui": {"settings": {"panel": "panel.html", "title": "天气"}}
}
```

```html
<!doctype html>
<html><head><style>body { font: 13px system-ui; } input { width: 12em; }</style></head>
<body>
  <label>城市 <input id="city"></label> <span id="msg"></span>
  <script>
    GenieSettings.get().then((s) => { city.value = s.values.city; });   // {values, secrets: {key: 已填?}}
    city.onchange = () => GenieSettings.set('city', city.value)
      .then(() => { msg.textContent = '已保存'; }, (e) => { msg.textContent = e.message; });
    GenieSettings.resize(document.body.scrollHeight + 24);              // 80–1200 px
  </script>
</body></html>
```

`GenieSettings`：`get()` / `all()` → `{values, secrets}`；`get(key)` → 值（密钥项 → `{filled}`）；
`set(key, value)` → `{changed, value}`（密钥项 → `{saved: true}`）；`schema()` → 设置项说明；`resize(px)`。
都返回 Promise，出错时 reject 一个带中文说明的 Error。

**连接器模板**（权限 `connectors`，自动反推）：纯声明，装好、启用都**不会**创建连接器；用户在 设置 › 连接 ›
脚本与程序 ›「插件连接器模板」里点「添加连接器」，才按模板建一个普通连接器（自己的 token、限流、权限、审计，之后
可以随便改）。停用 / 卸载插件只会让模板消失，已经建好的连接器保留。模板里不能写 token 或密钥。

```json
"permissions": ["connectors"],
"contributes": {
  "connectors": [{
    "id": "ci", "name": "构建机器人", "description": "CI 跑完告诉你结果", "color": "#3A7BD5",
    "triggers": [{"name": "build.done", "kind": "in", "description": "构建结束", "level": "speak"},
                 {"name": "rerun", "kind": "action", "description": "重跑一次"}],
    "perms": {"task": false, "secret": false},
    "callback_url": "https://ci.example.org/genie"
  }]
}
```

## 开发、打包、导出、安全模式（P2-5，docs/11 §6.6 / §7.6）

```bash
cd core
.venv/bin/python -m genie_core plugin dev ~/code/com.me.hello        # 开发模式：直接用这个文件夹，改文件自动重载（跟着看日志，Ctrl-C 结束跟随）
.venv/bin/python -m genie_core plugin pack ~/code/com.me.hello       # → ./com.me.hello-0.1.0.genieplugin + sha256（已存在要 --force）
.venv/bin/python -m genie_core plugin export ~/code/com.me.kit --id com.me.kit --name 我的工具包 \
    --tools weather_api,greet --skills weekly-report --theme aurora --pack   # 把自己的工具 / 技能 / 主题导出成插件（不含密钥）
.venv/bin/python -m genie_core plugin safe-mode on                    # 停用所有第三方插件（内置照常）；GENIE_SAFE_MODE=1 同理
```

- 开发模式下改坏了文件，Genie 继续用上一个好的版本，错误显示在 设置 › 插件 › 插件详情 里；只有开发插件会热重载。
- 一个第三方插件连续失败 10 次（工具、事件处理、自动化、进程崩溃 / 超时；参数不对、没权限、等你确认不算），Genie 会自动停用它并告诉你；内置插件不会被自动停用。重新启用即清零。
- 全部插件测试 + §10 对照：`core/.venv/bin/python scripts/plugin_acceptance.py`。
