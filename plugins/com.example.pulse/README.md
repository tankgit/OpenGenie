# 任务脉搏（示例代码插件）

OpenGenie 插件系统 P2 的**代码插件**示例（docs/11 §4.5、§9.3 P2-5）：`main.py` 跑在独立的 `plugin-host` 进程里，
只用 `genie_plugin` SDK 和标准库，一切能力都经 `ctx` 向 Genie 要、由 Genie 按权限检查。

它做三件事：

| 贡献 | 做什么 |
|---|---|
| 事件 `task.finished` | 每个任务做完，按天记一笔（做完 / 失败 / 其他），只保留最近 14 天，外加最后一个任务的一句话（≤ 80 字） |
| 工具 `pulse_stats` | 大脑可以问「今天做了多少事？」——返回最近 N 天的计数、最后一个任务、上次小结；`show: true` 时用 `ctx.cards.show` 把结果放到桌面卡片上（再问一次就更新同一张） |
| 自动化 `daily` | 每天 `summary_at`（默认 18:00）给一句小结；设置 `announce` 开着时经通知说出来（静默模式只记不说） |

权限：`tools`、`exec:python`（运行包内 Python）、`events:tasks`（知道每个任务的结果）、`automations`、
`settings`、`notify`、`cards`。不联网、不读文件、不碰密钥。

默认**停用**（示例）。试一试：

```bash
cd core
.venv/bin/python -m genie_core plugin validate ../plugins/com.example.pulse
.venv/bin/python -m genie_core plugin enable com.example.pulse      # 或 设置 › 插件 里打开
```

或者复制一份当起点做自己的插件：

```bash
cp -R plugins/com.example.pulse ~/code/com.me.pulse      # 改 id（com.example. 之外的）/ namespace / 工具名
cd core
.venv/bin/python -m genie_core plugin dev ~/code/com.me.pulse      # 开发模式：改文件自动重载
.venv/bin/python -m genie_core plugin pack ~/code/com.me.pulse     # 打包成 .genieplugin（输出到当前目录）
```
