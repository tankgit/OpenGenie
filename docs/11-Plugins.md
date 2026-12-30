# 11 · 插件系统（Plugins）

开发插件时，可以先看[内置示例](../plugins/README.md)，再按需查阅第 3 节的清单格式和第 4 节的接口说明。第 10 节列出了每项功能对应的验收测试。

本文保留了插件系统的设计记录。具体字段和可用权限以[清单校验器](../core/genie_core/plugins/manifest.py)为准。

---

## 0. 一页看懂

- **一句话**：一个插件是一个带清单（`genie-plugin.json`）的文件夹。它通过**贡献点**把工具、技能、提示词片段、卡片、设置、主题、连接器、服务、事件处理等挂进 Genie；安装 / 更新要用户同意，运行时受**权限 + 风险等级**约束。
- **能改什么**：不改安装包、不打补丁。所有改动必须通过下面第 4 节的贡献点声明，核心按固定优先级合并。
- **类原生**：插件工具和内置工具进同一个 `ToolRegistry`，插件卡片用同一个 GenieUI 渲染器，插件设置出现在设置页，插件主题进主题列表——对语音前台 O5、大脑、设置页都是同一套行为。
- **声明式优先**：80% 的插件（工具 + 技能 + 卡片 + 提示词片段 + 设置 + 主题 + 卡片服务）只写 JSON / Markdown，不需要运行时代码；需要逻辑时才写 Python，跑在隔离的 `plugin-host` 进程里。
- **卡片整套变预置插件**：定义**卡片包（Card Pack）**格式——卡片模板（带参数槽位）、整组保存卡片 / 卡片集合、配套卡片服务与工具打成一个插件。官方内置一批（随 App 打包，只读、可停用），以后也可以单独发「预置插件包」。
- **安全**：安装 / 更新按内容哈希审批（复用 `services.py` 的 `.next` 机制）；权限在清单里声明、安装时展示、核心逐项强制；L2 风险确认、提示注入防护、密钥库指纹验证对插件**一视同仁**，插件绕不过去。
- **命名**：设置页新面板叫「插件」（设置 › 插件）；核心模块 `core/genie_core/plugins/`；清单文件 `genie-plugin.json`；插件包 `.genieplugin`（zip）。

---

## 1. 目标与原则

### 1.1 目标

1. 用户能以受控的方式**改变 Genie 本身的功能**：换外观（主题 / 音色 / 灯口小动作）、加规则与提示词、改某类任务的默认做法（例如默认用某工具出图）。
2. 用户 / 第三方能以插件形式**添加类原生新能力**：新工具（前后台都能用）、新卡片与卡片整套、新连接器、新后台服务、定时与事件自动化。
3. **卡片整套**可以做成**预置插件**：官方预置一批、用户也能打包分发；安装后直接在卡片库 / 桌面上可用，且与现有保存卡片、卡片集合、卡片服务无缝配合。
4. 有一份明确的**可改动接口与规范**：哪些地方能被改、怎么声明、冲突怎么裁、升级怎么迁移、权限怎么授予和撤销。

### 1.2 非目标（至少 v1 不做）

- 不允许插件修改 App / genie-core 源码、注入 Swift 代码、劫持进程内对象（没有 monkeypatch，没有任意脚本 hook 核心内部）。
- 不允许插件绕过风险分级与用户确认直接执行 L2 操作。
- v1 不做公开插件商店与自动更新源（先支持本地文件 / 文件夹与官方内置；registry 留到 P3）。
- v1 不支持自定义**原生**卡片块（block 类型）与自定义 App 窗口；富交互用 `canvas` 沙箱块 / 卡片服务实现。
- 不做多用户 / 多设备同步插件。

### 1.3 设计原则

| 原则 | 含义 |
|---|---|
| 声明式优先 | 能用清单 + 静态文件表达的不写代码；代码只在 `runtime` 里出现，且单独进程。 |
| 一切经过贡献点 | 插件只声明「我提供什么」，核心决定怎么合并、怎么展示、按什么顺序。没有隐式全局副作用。 |
| 命名空间隔离 | 工具、技能、设置键、服务名、卡片 id、主题 id 都有插件命名空间，冲突在安装时拒绝而不是运行时覆盖。 |
| 最小权限 + 可感知 | 清单声明权限，安装 / 升级时用大白话展示；核心 API 逐次检查；能随时停用 / 卸载 / 安全模式。 |
| 与内置同权同责 | 插件产物进同一注册表、同一渲染器、同一风险策略；插件写的东西不因为「来自插件」就降低安全要求。 |
| 可回滚、可卸载 | 旧版本在用户批准更新前一直保留；卸载清掉所有贡献，数据保留或按选择删除。 |
| 插件不能伪装 | 卡片 / 通知 / 消息带插件来源；不能冒充系统通知卡、其他连接器或内置工具名。 |

---

## 2. 总体模型与架构

### 2.1 四层对象

| 概念 | 说明 |
|---|---|
| **清单 Manifest** | `genie-plugin.json`：身份、版本、权限、贡献点、设置 Schema、运行时入口。是插件唯一的入口点，核心只信它 + 它指向的文件。 |
| **贡献点 Contribution** | 声明式描述的一项扩展（一个工具、一张卡片模板、一段提示词、一个主题…）。核心把启用插件的贡献聚合进对应子系统。 |
| **运行时 Runtime（可选）** | Python 入口 `main.py`。由 `plugin-host` 进程加载，通过 JSON-RPC 调 `ctx` API 完成工具执行、事件处理、生命周期钩子。没有 `runtime` 的插件完全由核心代跑声明式贡献。 |
| **权限 Capability** | 清单里声明的字符串能力（如 `cards`、`front`、`network:api.weather.example`、`exec:shell`）。安装时用户批准，核心在每次调用时校验。 |

### 2.2 插件来源

| 来源 `source` | 位置 | 可改 | 说明 |
|---|---|---|---|
| `builtin` | 仓库 `plugins/<id>/`（打包后进 App 的 Resources） | 只读，随 App 版本走 | 官方预置插件（含内置卡片包、Pro 功能模块）。可停用，不能删除，不占审批（与 App 同签名 / 哈希）。 |
| `installed` | `~/Library/Application Support/OpenGenie/plugins/<id>/<version>/` | 用户审批后安装 | 从 `.genieplugin` 文件或（P3）registry 安装。 |
| `dev` | 用户指定的本地文件夹（`plugins.dev.json` 登记） | 实时重载 | 开发模式：改文件即重载、带校验器报错，不走审批，仅本机。 |

### 2.3 架构图

```
                 ┌──────────────────── OpenGenie.app（Swift）─────────────────────┐
                 │ 设置 › 插件（列表 / 权限 / 设置表单 / 日志 / 安装）              │
                 │ Theme catalog（内置 + 插件主题）   卡片 / GenieUI（卡片模板槽位） │
                 └───────────────▲───────────────────────────────┬───────────────┘
                    plugins.push │ 主题、插件状态                 │ ui.card / stage.*
                                 │                                ▼
┌────────────────────────────────────────── genie-core ──────────────────────────────────────────┐
│ PluginManager（core/genie_core/plugins/）                                                       │
│   registry（安装 / 版本 / 哈希 / 权限 / 启停 / 数据目录）                                       │
│   manifest（解析 + 校验 + 冲突检测）        contributions（聚合、合并、撤销）                      │
│   ┌──────────┬──────────┬───────────┬───────────┬───────────┬──────────┬───────────┐           │
│   ▼          ▼          ▼           ▼           ▼           ▼          ▼           ▼           │
│ ToolRegistry  Skills   Prompts/Settings  Cards/UI   Theme/Voice  Connectors  Services  Events   │
│ （内置+自定义+插件工具） （brain/front）（片段/规则/设置键）（模板/整套） （推 App）（触发器）  （卡片服务） （automations）│
│                                 │                                                               │
│                 ┌───────────────▼────────────────┐                                              │
│                 │ plugin-host（每个代码插件一进程）│◄── JSON-RPC over stdio（ctx API）             │
│                 │ Python SDK `genie_plugin`       │   只能用 ctx.*；不能 import genie_core      │
│                 └────────────────────────────────┘                                              │
└─────────────────────────────────────────────────────────────────────────────────────────────────┘
```

### 2.4 核心决策：为什么不让插件改核心

核心事件循环、工具注册表、风险策略、存储是共享状态。插件如果直接 import / patch 核心，升级、崩溃隔离、安全和「哪些东西被改动」都无从谈起。因此：

- 所有能力从**贡献点**进入，由 `PluginManager` 统一注册 / 撤销（类似 `Toolbox.dynamic`、`Skills` 的监听器模式）。
- 运行时只拿到 `ctx` 能力对象，能力对象由 core 侧实现 + 进程边界隔开；插件看不到 core 对象、bridge 令牌、App RPC。
- 每个贡献都记录来源 `plugin:<id>`，设置页和日志能查到「这个工具 / 这张卡片 / 这条规则是谁加的」。

---

## 3. 插件包规范

### 3.1 目录结构

```
com.acme.weather/
├── genie-plugin.json          # 清单（必需，唯一入口）
├── README.md                  # 展示给用户（安装页 / 详情页）
├── main.py                    # runtime 入口（可选；声明式插件不需要）
├── tools/                     # 代码工具的源文件（可选）
│   └── weather_now.py
├── skills/                    # 技能（可选，每个子目录一个 SKILL.md）
│   └── forecast/SKILL.md
├── prompts/                   # 较长的提示词片段（可选，清单用 file 引用）
│   └── brain_weather.md
├── cards/                     # GenieUI 卡片模板 / 卡片整套（可选）
│   ├── weather-panel.json
│   └── presets/focus-board.json
├── services/                  # 卡片服务后端（可选，与 Card Services 同构）
│   └── weather/server.py
├── assets/                    # 图标、音色、主题示意等（可选，有大小限制）
│   └── icon.png
└── LICENSE
```

打包为 `.genieplugin`：zip（最大 20 MB，解压后 50 MB；单文件 ≤ 2 MB 除音色 / 图标外；禁止绝对路径、`..`、符号链接、可执行位）。

### 3.2 清单 `genie-plugin.json`

```json
{
  "schemaVersion": 1,
  "apiVersion": 1,
  "id": "com.acme.weather",
  "namespace": "weather",
  "name": "天气助手",
  "version": "1.2.0",
  "description": "查询天气、在桌面上显示天气卡片，并支持说「天气：北京」直接问。",
  "author": {"name": "Acme Labs", "homepage": "https://example.com/weather"},
  "license": "MIT",
  "icon": "assets/icon.png",
  "sigil": "spark",
  "genie": ">=0.4.0",
  "permissions": [
    "tools",
    "front",
    "skills",
    "prompts:append",
    "cards",
    "settings",
    "network:api.weather.example"
  ],
  "contributes": {
    "tools": [
      {
        "name": "weather_now",
        "description": "查询某个城市现在的天气（温度、天气、风速）。用户问天气、或要显示天气卡片时用它。",
        "kind": "http",
        "url": "https://api.weather.example/v1/now?city={{city}}&unit={{unit}}",
        "method": "GET",
        "params": {
          "type": "object",
          "properties": {
            "city": {"type": "string", "description": "城市名，如 北京"},
            "unit": {"type": "string", "enum": ["celsius", "fahrenheit"], "default": "celsius"}
          },
          "required": ["city"]
        },
        "scopes": ["brain", "front"],
        "risk": "L0",
        "category": "天气",
        "timeout": 15
      },
      {
        "name": "weather_show",
        "description": "显示一张天气卡片（未来几天的概览）。",
        "kind": "card",
        "card": "weather-panel",
        "params": {
          "type": "object",
          "properties": {"city": {"type": "string"}, "days": {"type": "integer", "default": 3}},
          "required": ["city"]
        },
        "scopes": ["brain"],
        "risk": "L0"
      }
    ],
    "front": {
      "commands": [
        {"prefix": "天气：", "tool": "weather_now", "arg": "city"}
      ]
    },
    "skills": [
      {"name": "forecast", "path": "skills/forecast", "scope": "brain"}
    ],
    "prompts": {
      "append": [
        {"target": "front_task", "text": "用户说「天气：城市」或问天气时，用天气工具查，不要猜。"},
        {"target": "brain_system", "file": "prompts/brain_weather.md"}
      ],
      "rules": [
        "报天气时说明数据来自天气插件，并给出城市和更新时间。"
      ]
    },
    "cards": [
      {
        "id": "weather-panel",
        "title": "天气",
        "description": "未来几天天气概览",
        "sigil": "spark",
        "file": "cards/weather-panel.json",
        "slots": {
          "city": {"type": "string", "title": "城市", "required": true},
          "days": {"type": "integer", "title": "天数", "default": 3, "min": 1, "max": 7}
        }
      }
    ],
    "cardSets": [
      {
        "id": "weather-board",
        "title": "天气看板",
        "description": "两张常驻天气卡片（北京 / 上海）",
        "file": "cards/presets/weather-board.json"
      }
    ],
    "settings": [
      {"key": "unit", "label": "温度单位", "type": "choice",
       "choices": [["celsius", "摄氏度"], ["fahrenheit", "华氏度"]], "default": "celsius"},
      {"key": "default_city", "label": "默认城市", "type": "string", "default": "北京"}
    ]
  }
}
```

### 3.3 字段说明

| 字段 | 必填 | 说明 |
|---|---|---|
| `schemaVersion` | 是 | 清单格式版本，当前 `1`。 |
| `apiVersion` | 是 | 贡献点 / 运行时 API 版本，当前 `1`。核心拒绝高于自己支持的大版本。 |
| `id` | 是 | 全局唯一。小写字母 / 数字 / `.` / `-`，3–64 字符，推荐反向域名 `com.author.name`。`genie.` / `com.genie.` 前缀保留给随 App 内置的官方插件。 |
| `namespace` | 否 | 工具 / 技能 / 服务命名空间，默认取 `id` 最后一段（`weather`）。小写字母 / 数字，2–16 字符。 |
| `name` / `description` | 是 | 中文优先的展示名与一两句说明。 |
| `version` | 是 | 语义化版本 `MAJOR.MINOR.PATCH`。 |
| `author` / `license` / `icon` / `sigil` | 否 | 展示用。`icon` 为包内 PNG（≤ 128 KB，64×64 建议）；`sigil` 取内置像素印记名之一。 |
| `genie` | 是 | 兼容的 OpenGenie 版本范围（`>=0.4.0` 等）。不满足时安装给出明确提示。 |
| `permissions` | 是 | 能力列表，见第 7 节。可以为空数组（纯卡片 / 提示词插件也需要对应贡献权限）。 |
| `contributes` | 是 | 贡献点，见第 4 节。至少一项。 |
| `defaultEnabled` | 否 | 只对内置插件（仓库 `plugins/`）有效：`true` = 第一次就启用（官方预置，如专注计时、系统状态），不写 = 默认停用（示例）。用户切换过以后以 `registry.json` 为准。 |
| `runtime` | 否 | `{"entry": "main.py", "timeout": 30, "python": ">=3.11"}`。有它才起 `plugin-host`。 |
| `lifecycle` | 否 | `{"activate": "on_activate", "deactivate": "on_deactivate", "migrate": "on_migrate"}`，默认同名函数。 |
| `update` | 否 | P3：`{"channel": "stable", "url": "..."}`，自动更新信息（默认不自动更新）。 |

校验规则（安装 / 开发时跑同一套，CLI `genie plugin validate <dir>` 可离线检查）：

- 清单 JSON 合法、必填字段齐全、id / namespace 合法且不与内置 / 已装插件冲突（同 id 视为升级，需要审批）。
- `contributes` 中引用的每个文件都必须存在于包内，且路径不得越界。
- 每个贡献对应的权限在 `permissions` 里声明了（例如有 `kind: "python"` 的工具必须有 `exec:python`；http 工具的 URL 主机必须在 `network:<host>` 或 `network:*` 里；有 `services` 必须有 `services` 权限）。
- 工具名满足 `^<namespace>_[a-z0-9_]+$` 且不与内置工具、现有自定义工具、其他插件工具重名；技能名建议 `<namespace>-<name>` 且全局唯一。
- 限制：单插件工具 ≤ 20、卡片模板 ≤ 20、设置项 ≤ 20、提示词片段总长（brain ≤ 4000 字，front ≤ 1200 字）、技能正文沿用现有上限。

---

## 4. 贡献点：可被改动的接口

这是插件系统的核心约定。**v1 冻结的贡献点**用 ★ 标出；标 ◐ 的在 P1 补齐；标 ○ 的规划在 P2/P3，先留位不实现。

### 4.1 能力层（模型能用的东西）

#### ★ 工具 `contributes.tools`

与现有自定义工具（docs/07 · 自定义工具）同一模型，新增 `card` 类型与包内文件引用：

| `kind` | 写什么 | 运行方式 | 需要的权限 |
|---|---|---|---|
| `http` | `url` `method` `headers` `body`（`{{参数}}` 模板） | core 内 HTTP 请求，主机限白名单 | `tools` + `network:<host>` |
| `python` | `entry` + `function`（默认 `run`），签名 `def run(args): …` | `plugin-host` 进程内调用，参数 JSON 进、结果 JSON 出 | `tools` + `exec:python`（P2 起） |
| `shell` | `command`（`{{参数}}` 经 shell 转义） | `plugin-host` 里起的子进程（登录 shell） | `tools` + `exec:shell` |
| `card` | `card`（引用本插件卡片模板 id） | 把参数代入槽位后 `ui.card` 显示，返回 `card_id` | `tools` + `cards` |

- 字段沿用：`name` `description` `params`（JSON Schema）`scopes`（`brain` / `front`）`risk`（`L0` / `L1` / `L2`）`category` `timeout`（≤120 秒）。
- **风险等级由核心强制**：插件标 L2 或按现有规则升为 L2 的调用（如发邮件、shell 危险命令）仍走 `ask_user` 确认；插件不能把 L2 标成 L0 来绕过——核心对 `act.*` / `shell` / 卡片 `tool` 动作按内置策略再判一次。
- 前台（O5）使用：`scopes` 含 `front` 的工具列在 O5 提示词的「插件工具」小节，O5 通过 `delegate_task(task="用工具：<name> <输入>")` 调用（沿用现有前缀机制，O5 协议不变）。
- 工具变化即时生效：`Registry.dynamic` 每步重读（沿用 toolbox 设计），无需重启。

#### ★ 前台命令 `contributes.front.commands`

让插件能力像原生快捷指令一样被 O5 直接唤起，而不必靠模型改写成长句：

```json
"front": {"commands": [
  {"prefix": "天气：", "tool": "weather_now", "arg": "city"},
  {"prefix": "查快递 ", "tool": "parcel_track", "arg": "no"}
]}
```

- core 的 `o5/quick.py` 在前缀表里注册它们（现有「查记忆：」「记住：」「用工具：」的前缀机制泛化）。
- 命令和用法写进 O5 提示词的「插件命令」小节（计入 front 提示词长度上限）。
- 前缀冲突（两个插件 / 内置前缀相同）在安装时拒绝；命令只能绑定本插件自己的工具；风险等级不变（L2 命令仍走确认）。

#### ★ 技能 `contributes.skills`

- 把技能目录（Agent Skills 标准的 `SKILL.md` + 附件）打包进插件，安装后并入 `Skills`（来源显示 `plugin:<id>`）。
- `scope`（`brain` / `front` / `both`）沿用现有规则；插件技能只读（不能从设置页单独改，改插件文件即改技能）。
- 名称必须全局唯一，推荐 `<namespace>-<name>`；停用插件时技能一并消失。
- 运行时 `skill_read` 可以读插件技能附带文件（路径限制在插件目录内）。

#### ★ 提示词片段与约定 `contributes.prompts`

- `append`：向 `persona` / `brain_system` / `front_task` 追加一段，渲染为：

  ```
  # 插件 · 天气助手（com.acme.weather）
  …插件文本…
  ```

  多插件按安装顺序追加；`front_task` 总追加长度 ≤ 1200 字（考虑了 O5 上下文和前缀），超出则截断并在插件页报错。
- `rules`：写成 `behavior.rules` 风格的约定，在设置 › 人设与分寸 › 约定里以「来自插件 天气助手」标注，用户可单独关闭某条插件约定（不删插件）。
- **不可触碰的安全段**：docs/04 §5 的风险分级、提示注入、隐私规则由核心提示词固定提供，不参与插件合并；插件文本只是一段普通提示词，不能声称覆盖这些规则。
- ◐ `override`：替换非安全段。需要 `prompts:override` 权限；安装 / 升级时展示 diff；优先级见 4.6（用户手动改过的提示词永远最高）。
  **已实现（P2-4）**：
  ```json
  "prompts": {"override": [{"id": "captain", "target": "persona", "text": "…", "priority": 5},
                           {"target": "front_task", "file": "prompts/task.md"}]}
  ```
  - `target` 只能是 `persona` / `front_task`；`brain_system`（风险分级、提示注入、隐私规则）与 `front_protocol`（O5 协议头）是安全段，校验时直接拒绝。v1 只做整段替换，不做小节替换。
  - `text` 与 `file`（包内 `.md` / `.txt`）二选一、非空、≤ 20000 字；`priority` 为 -100..100 的整数（默认 0）；`id` 可选（`[a-z0-9_-]{1,40}`，默认 = target）；每个插件每个目标最多一条；未知字段拒绝。权限从贡献反推：`prompts:override`，`front_task` 另需 `front`。
  - 生效顺序（`Settings.prompt_effective(name)` → `(text, "user" | "plugin:<id>" | "default")`）：**用户自己改过该提示词**（`prompts/<name>.md` 存在）→ 一律用用户的，忽略全部插件覆盖；否则取启用插件里 `priority` 最高者，**同分取插件 id 字典序最小者**（与安装 / 启用顺序无关，可复现）；都没有则用默认。用户在编辑器里把文本改回默认原文时，若有插件覆盖，仍保存为用户版本（"我就要默认"也是用户的选择）。
  - `brain_prompt()` / `front_prompt()` 用生效文本；插件替换的人设也会作为「人设（以此为准）」进前台。插件启用 / 停用 / 更新 / 卸载使前台文本变化时，照常 `effect: front` 重连 O5。停用或卸载后覆盖立即消失，回到下一个候选或默认；校验失败的插件被跳过（状态 error，带中文原因）。
  - `prompts.list` 每项新增 `effective_text`、`effective_from`、`plugin_overrides`（[{plugin, plugin_name, id, priority, text}]，赢家在前）、`overridable`；`text` 仍是编辑底稿（用户版或默认）。`prompts.reset` 返回恢复后的 `effective_*`（有插件覆盖则回到插件版本）。
  - 审批单 `overrides`：每个目标的优先级、是否生效及原因（用户改过 / 别的插件优先级更高）、生效提示词前后 diff；`overrides_text` 进 hub 审批卡；更新 diff 列出覆盖的增 / 删 / 改与优先级变化。设置页提示词编辑器标明「现在生效的是插件 X 的替换版本」，插件详情标明是否生效。
- 生效方式与现有提示词改法一致：前台提示词变化触发 O5 会话重连（`effect: front`），大脑提示词下一个任务起生效（`hot`）。设置页预览（`prompts.preview`）会把插件段落包含进去。

### 4.2 界面层（用户看到的东西）

#### ★ 卡片模板与卡片整套 `contributes.cards` / `contributes.cardSets`

**卡片模板**：一个带参数槽位的 GenieUI spec（完整 DSL 见 docs/04 §8）。

```json
// cards/weather-panel.json
{
  "kind": "panel",
  "title": "{{$city}} · 天气",
  "sigil": "spark",
  "tone": "neutral",
  "dock": "stay",
  "blocks": [
    {"type": "metric", "label": "现在", "value": "{{$city}}", "unit": "℃"},
    {"type": "text", "md": "未来 {{$days}} 天：…"},
    {"type": "actions", "items": [
      {"label": "刷新", "tool": "weather_now", "args": {"city": "{{$city}}"}},
      {"label": "详细预报", "say": "看看{{$city}}未来几天的天气"}
    ]}
  ],
  "sources": {
    "weather": {"url": "svc://weather-forecast/latest?city={{$city}}", "every": 600}
  }
}
```

规范：

- 槽位语法 `{{$名字}}`（可带路径 `{{$名字.路径}}`）。模板实例化时（`kind: "card"` 工具调用，或用户从插件页打开）由 core 按 `slots` 校验 / 补默认值并替换；之后才交给 App 渲染，与现有 `{{source.path}}` 实时模板互不冲突（`sources` 里也可以是槽位，替换后变成真实 URL）。
- `actions` 里 `tool` 动作只允许本插件工具或 L0/L1 内置工具；`args` 里的 `{{$槽位}}` 同上替换。L2 仍走确认卡。
- 模板里不能写任意 CSS 之外的东西；颜色 / 字号 / 间距仍走设计令牌，渲染器 lint 沿用。
- 模板可绑定本插件卡片服务（`svc://<namespace>-<service>/...`），服务审批与现有卡片服务一致。

**卡片整套（预设卡片 / 集合）**：`cardSets` 条目指向一个 JSON：

```json
// cards/presets/weather-board.json
{
  "kind": "collection",
  "title": "天气看板",
  "cards": [
    {"title": "北京天气", "spec": { …完整 GenieUI spec，已替换好槽位… }, "pinned": true, "size": {"width": 380}},
    {"title": "上海天气", "spec": { … }}
  ]
}
```

安装 / 启用后在「设置 › 卡片 › 预设」里出现，用户可一键「放到桌面」；也可以 `cardSets` 声明 `autoShow: true`（首次安装时桌面弹出集合卡，和连接器卡片一样可收边 / 保存）。用户对卡片的改动（改大小、拖位置、改标题）归用户，升级插件不覆盖；卸载时询问是否一并移除预设及相关保存卡片。

#### ★ 插件设置 `contributes.settings`

- 声明自己的设置项（键名只在插件命名空间内：`plugin.<id>.<key>`），类型沿用现有 Spec：`string` / `text` / `int` / `float` / `bool` / `choice` / `secret` / `list` / `path`。
- 设置页在「插件 › <插件名>」里自动渲染表单；通过 `plugins.settings_get/set` 读写，值落在 `settings.json` 的 `plugin.<id>.*`（密钥类只落钥匙串，见 7.5）。
- `plugin.defaults`（◐）：声明希望改动的**内置设置默认值**（例如 `behavior.rules` 追加、`brain.temperature` 默认 0.5）。必须有 `settings:defaults` 权限；安装时逐项列出，用户同意后写入 settings.json（来源记 `plugin:<id>`）；用户自己在设置页改的永远优先，升级插件不覆盖用户值。
  **已实现（P2-4）**：清单写 `"contributes": {"defaults": {"brain.temperature": 0.5, "behavior.rules": ["回答先说结论"]}}`（对象：内置键 → 默认值，最多 20 项；权限 `settings:defaults` 由校验器反推）。
  - 校验：键必须在 `settings.SCHEMA` 里；拒绝密钥、`url` / `path` 类、`plugin.*`，以及关系到连接 / 命令 / 权限的键（`connectors.*` `shell.*` `claude.*` `feishu.*`、`front.enabled` `front.voice` `front.ref_audio` `tools.self_manage` `settings.self_manage` `vault.enabled` `behavior.act_directly`）；值用该设置自己的 `_coerce` 校验（范围 / 选项 / 类型），错误逐项中文说明。同一个键只能归一个插件：别的启用插件已生效（已批准）的键，预览安装时直接拒绝。
  - 逐项审批：审批单 `defaults` 每项给出 `label`、现值及来源、提议值、`user_set`（你自己设过：继续以你的为准）、`selectable`。`plugins.approve` 收 `defaults: {key: bool}` 或 `approved_defaults: [key]`，不传 = 同意单子上列出的全部（设置页审批单每项一个勾选框，默认全勾，点「允许」只发勾上的；hub 桌面卡片 / 飞书只有允许 / 不允许，卡片上逐项列出并写明「点允许会同意上面每一项，之后可逐项撤销」）。CLI：`plugin install --yes` 默认**一项也不改**，加 `--approve-defaults` 才全部同意；`plugin update <id> --approve [--approve-defaults]` 同理。安装后在插件详情逐项开关（`plugins.defaults {id, approved: {key: bool}}`）。
  - 存储：批准记录在 `registry.json` 的 `defaults_approved`（{key: 批准时的值}）；生效值写在 `settings.json` 的 `_plugin_defaults`（{插件 id: {key: value}}），与用户值（`_user`）分开，永远不写进用户值。
  - 解析顺序：用户在设置页的值 > 环境变量 / `.env` > 已批准且插件启用中的插件默认值（值不再合法则安静回落）> 内置默认。用户把值设成和插件默认一样也算用户值（插件以后停用 / 更新 / 卸载都不影响）；「恢复默认」只删用户值，回到插件默认（若仍批准且启用）。`settings.get` 的 `sources` 对这类键给 `plugin:<id>`，另附 `plugin_defaults`（{key: {plugin, plugin_name, value}}），设置页在该项旁标「插件「X」的默认值」。
  - 生命周期：插件启用时自动套用已批准项；停用 / 卸载 / 报错时立即撤掉；更新时，新版本仍以同样值申请的已批准项自动保留，新增或改了值的项需重新勾选，新版本不再申请的项撤掉；从不改用户值。每次变化都按普通设置改动生效（`settings_rev` 加一、`settings.changed` 事件、前台相关键或提示词变化时重连 O5）。更新 diff 列出默认值的增 / 删 / 改。
- 插件不能未经同意改内置设置键；`ctx.settings.get_system()` 只读白名单（如 `assistant.name`、`behavior.language`、`behavior.verbosity`）。

#### ★ 主题 `contributes.theme`（P1）

```json
"theme": {"id": "com.acme.forest", "name": "森林",
          "ion": "#6FB88A", "tide": "#7AD9C4", "orchid": "#B79CFF", "ember": "#FFC27A"}
```

- 与内置七个主题同形：四个角色色（body / listening+working / thinking / speaking+confirming），与 `Theme.swift` 的 `Palette` 完全一致；进设置 › 形象 › 颜色主题列表（标注「插件」）。
- 选中后和内置主题一样全局生效（光球、灯晕、灵砂、卡片、字幕、设置页一起换）。核心通过 `plugins.push` 把主题列表推给 App；App 缓存一份以防 core 未连上时失效，回退到默认主题。
- 校验：颜色必须是 `#RRGGBB`，四色齐全；id 不能与内置 / 其他插件冲突。

#### ◐ 音色与形象资产 `contributes.voice` / `contributes.appearance`（P2）

- `voice`：随包附带参考音频（许可 + 来源声明），走现有 `voices.add` 流程注册为预设，出现在音色列表。
  **已实现（P2-4）**：
  ```json
  "voice": [{"id": "calm", "name": "温柔女声 · 森林", "desc": "平稳", "lang": "zh", "file": "assets/calm.wav",
             "license": "CC-BY-4.0", "source": "https://example.org/voices/calm"}]
  ```
  - 校验：最多 10 个；`id` `[a-z0-9_-]{1,32}` 不重复；`name` 1–40 字；`file` 必须在包内 `assets/` 下、`.wav` / `.mp3` / `.m4a`、非空、≤ 10 MB（`MAX_ASSET`），并按文件头确认真是 WAV / MP3 / M4A；`license`、`source` 必填非空；未知字段拒绝。权限 `voice` 由校验器反推。预览安装 / 更新时每段音频都先在临时目录里走一遍音色流水线（`voices.prepare`：afconvert → 16 kHz 单声道 16-bit WAV，已是这种格式就不转；裁静音、均衡音量、要求 ≥ 2.5 秒人声、3–20 秒），过不了就拒绝并说明哪一段、为什么。
  - 注册：启用时转好放在 `Support/plugins/<id>/voices/<voice>.wav`（按内容哈希缓存，只转一次），在 `voices.list` 里以 `plugin:<插件 id>:<音色 id>` 出现（`kind: "plugin"`，带插件名、许可、来源），不会和内置预设或用户自己的声音撞名；`resolve` / `sample` / `label` / `find`（对话里换声音）都认它；`front.voice` 可以设成它（选的时候检查它确实在）。安装插件**不会**自动换当前音色。`voices.remove` 拒绝删插件音色（提示去停用插件）。启用时某段音频转换失败：跳过这一个，在插件页提示，不影响 core。
  - 撤销：停用 / 卸载 / 更新去掉了某个音色时，它从列表消失、转好的文件删掉；如果 `front.voice` 正指着它，回到默认声音（`""`）并按设置改动重连前台。插件只是处于 error（比如文件被改动）时保留用户的选择，期间用默认声音说话（`resolve` 返回 None）。
- `appearance`：灯口小动作（idle act）清单、灵砂皮肤等 App 侧可枚举的视觉资产，必须是纯数据（帧序列 / 参数），App 校验后加入对应列表。不允许执行插件提供的 Swift 代码。
  **已实现（P2-4，v1 只有 `idleActs`）**：
  ```json
  "appearance": {"idleActs": [{"id": "tea", "name": "喝茶", "base": "coffee", "duration": 12, "tint": "#6FB88A"}]}
  ```
  - 每个小动作是某个内置动作（`Ember.Act`：`music` `sing` `read` `game` `juggle` `bubble` `coffee` `stars` `yoyo` `stretch`）的命名变体：`base` 决定姿态和道具（仍由 App 自己的代码画），`duration`（可选，4–120 秒）是它在随机待机里演多久，`tint`（可选，`#RRGGBB`）是道具颜色（App 真的会用它画道具；特效仍用该动作原来的颜色）。`id` `[a-z0-9_-]{1,32}`，全局 id 为 `plugin:<插件 id>:<id>`；`name` 1–24 字；最多 12 个；未知字段（帧序列、代码、皮肤 `skins` 等）一律拒绝，而不是收下却不画。权限 `appearance` 由校验器反推。
  - core：`PluginManager.appearance()` → `{"idleActs": [{id, name, base, base_name, duration?, tint?, plugin, plugin_name}]}`，随 `plugins.push`（和 `themes` 一起）以及 `core.status.plugins.appearance` 发给 App；停用 / 卸载立即重新推送（不再含它的动作）；审批单、插件详情、更新 diff、`genie plugin install` 都列出。
  - App：`PluginActs.swift` 再校验一遍（id 形状、名字长度、`base` 必须是已知动作、时长范围、颜色格式、不认识的字段 → 丢弃该条），缓存最后一份列表（core 未连上时也能演），插件动作和内置动作一起进待机随机轮换（不会连着演同一个）；设置 › 性格 › 待机小动作 ›「试一下」列出插件动作（标「插件」），插件详情里也能试；`app.act` / `show.act` 认 `plugin:<id>:<act>`。插件的 Swift 代码永远不会被执行（插件也提供不了）。灵砂皮肤 / 帧序列留到以后。

#### ◐ 自定义块 / 设置面板 `contributes.ui`（设置面板 P2 已实现；自定义块 P3）

- 自定义 GenieUI 块类型：P3 再评估——先用 `canvas` 沙箱块（现有逃生舱）覆盖富交互需求，避免渲染器被不可信组件拖垮。
- 设置页富面板：声明式表单覆盖 90% 需求；确需自定义 UI 时提供 `panel.html`，在沙箱 iframe 里通过 `GenieSettings.get/set` 桥访问**本插件设置**（不能调 App 方法、不能读其他插件 / 系统敏感设置）。
  **已实现（P2-4）**：
  ```json
  "ui": {"settings": {"panel": "panel.html", "title": "天气"}}
  ```
  - 校验：v1 只有 `settings`（自定义 GenieUI 块仍是 P3，`ui` 里其他键一律拒绝）；`panel` 是包内一个 `.html` / `.htm` 文件（`_file` 规则：相对路径、不含 `..`、不是符号链接、必须存在），非空、≤ 200 KB（`MAX_PANEL`）、UTF-8；`title` 可选 1–40 字；未知字段拒绝。权限 `ui:settings` 由校验器反推。校验时记下面板的 sha256。
  - core：`plugins.panel {id}` → `{html, title, sha256}`：只给**启用中**的插件，路径只取已校验清单里的那一个（调用方传的 path 一律不看），读之前再查一遍不是符号链接、在包内、不超限，内容哈希必须仍是批准时的（`dev` 来源的插件除外，它的文件本来就会改）；停用 / 卸载 / 没有面板 / id 不对都报错。`plugins.get` 只带元数据 `ui: {settings: {panel: true, title}}`，从不带 HTML。审批单、插件详情、`genie plugin install`、更新 diff（`+ / - / ~ 自定义设置面板`，内容哈希变了就算改动）都列出。
  - 设置页：插件启用时，在 设置 › 插件 › <插件> 里放 `<iframe sandbox="allow-scripts" referrerpolicy="no-referrer">`（**没有** `allow-same-origin` / `allow-popups` / `allow-forms` / `allow-top-navigation`：不透明源，碰不到父页面、弹不出窗口、提交不了表单、跳不走顶层）。`srcdoc` 由设置页拼：先是 CSP meta `default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src data: blob:; font-src data:; media-src data: blob:; connect-src 'none'; frame-src 'none'; …; form-action 'none'; base-uri 'none'`（不允许任何远程源：fetch / XHR / WebSocket / 外链图片、字体、脚本全部拦下；插件自己的 CSP 只能更严），再是桥接 prelude，最后才是插件的 HTML。面板如果把自己导航到别的页面（iframe 第二次 `load`），设置页直接关掉它并提示。
  - 桥：面板里是 `window.GenieSettings`（冻结、不可替换）：`get()` / `all()` → `{values, secrets: {key: 已填?}}`；`get(key)` → 值（密钥项只给 `{filled}`）；`set(key, value)`；`schema()`；`resize(px)`（80–1200）。实现只有 `postMessage`，每次渲染一个 128 位随机 token。设置页的监听器只接受 `event.source === 这个 iframe 的 contentWindow`、token 对、`op` 在固定白名单（get / set / schema / resize）里的消息；key 必须是 `[a-z][a-z0-9_]{0,31}`，值只能是文字 / 数字 / 开关 / null 及其列表、序列化后 ≤ 20000 字符；每个面板 10 秒最多 40 次。它只调用 `plugins.settings_get` / `plugins.settings_set`，插件 id 固定是面板所属的那个——消息里带的 plugin id、方法名一律丢弃；没声明的 key core 也会拒绝。密钥项可以写（直接进钥匙串），但任何答复里都没有密钥的值。错误以带中文说明的 rejected Promise 返回。焦点在面板里时，插件列表的刷新不重建 iframe（否则每次保存都会重新加载面板）。
  - 验证范围：core 侧 `core/tests/plugins_p24b_e2e.py`；桥的纯函数（srcdoc 拼法、消息过滤、`get` 不带密钥、限流、prelude 行为）`node core/tests/settings_panel_bridge_test.js`；另用 mock 设置页在无头 Chrome 里实测过沙箱 iframe（CSP 拦 fetch 和外链图片、`window.open` 被拦、读不到 `window.top`、伪造 token 不回、非白名单 op 被拒、get / set 往返正常）。App 里的 WKWebView 还没有人工实机点过。

### 4.3 事件与自动化（P2）

#### ○ 事件订阅 `contributes.events`

代码插件可以订阅核心事件总线（只读、按权限过滤）：

| 事件 | 触发时机 | 权限 |
|---|---|---|
| `task.finished` | 大脑任务结束（含 status / say / task_id） | `events:tasks` |
| `card.action` | 用户点了插件自己卡片上的动作 | `cards`（自动） |
| `connector.message` / `connector.reply` | 连接器来信 / 用户回答 | `events:connectors` |
| `settings.changed` | 内置设置变更（键 + 新值；不含密钥值） | `events:settings` |
| `sense.changed` | 听 / 说 / 看 / 做 开关变化 | `events:senses` |
| `schedule` | 插件自己声明的定时 | `automations` |
| `lifecycle.startup` / `shutdown` | core 启动就绪 / 退出前 | — |

`main.py` 用 `@plugin.event("task.finished")` 注册；事件按到达顺序投递，处理失败只记日志不反噬核心。不开放原始音频 / 屏幕帧（`senses` 权限留到更后面评估）。

#### ○ 自动化 `contributes.automations`

定时或条件触发的声明式动作（不写代码也能做「每天早上 8:30 显示天气卡片」）：

```json
"automations": [
  {"id": "morning-weather", "title": "早间天气",
   "every": "day", "at": "08:30",
   "run": {"tool": "weather_show", "args": {"city": "{{settings.default_city}}"}},
   "condition": {"when": "idle", "skip_if": ["muted", "meeting"]}}
]
```

- 支持 `every`（`minute` / `hour` / `day` / `week` / 秒数）、`cron`（简单 5 段）、`at`；执行时仍在现有注意力 / 静默规则下（静默模式只记不弹）。
- 定时器由 core 统一调度（`plugins/schedule.py`），不依赖插件进程常驻；触发时再唤醒 `plugin-host` 或直接执行声明式动作。

实现约定（P2-3 落地，`plugins/events.py` · `plugins/schedule.py`）：

- **订阅要声明**：`contributes.events` 是 topic 列表，只能是上表 9 个（未知 / 重复 / 非列表直接拒绝），且**必须有 `runtime`**。校验器按 topic 反推权限：`task.finished`→`events:tasks`，`connector.*`→`events:connectors`，`settings.changed`→`events:settings`，`sense.changed`→`events:senses`，`card.action`→`cards`，`schedule`→`automations`，`lifecycle.*` 不需要；`events:*` 覆盖所有 `events:<类>`（不覆盖 `cards` / `automations`）。投递只给**启用中的代码插件 + 清单列了该 topic + 权限满足**；代码里 `@plugin.on(topic)` / `ctx.events.on` 了但清单没列的，不投递（插件日志写原因，`ctx.events.on` 直接拒绝）。
- **总线**：core 各处调 `events.emit(topic, data)`，fire-and-forget、从不阻塞或抛错；每个插件仍走自己 host 的顺序队列（按到达顺序），处理函数出错 / 超时只记插件日志，不算工具失败，也不影响其他插件。负载统一做 JSON 安全与限长（字符串 ≤ 4000 字、列表 ≤ 50 项、嵌套 ≤ 5 层），都带 `topic` 与 `at`（epoch 秒；`schedule` 事件的 `at` / `scheduled_for` 是本机时间 ISO 字符串）。
- **各事件的来源与负载**：
  - `task.finished`（`conductor._finish`，每个任务一次）：`{task_id, status, say, origin}`。
  - `card.action`（`conductor.on_ui_action`）：卡片 origin 是 `plugin:<id>:…` 时**只给这个插件**：`{card_id, origin, action, tool?, args?, status?}`；工具按钮带结果 `ran / failed / brain / refused / disabled`，其他动作（open / insert / say / 表单）只带 action，动作本身照常执行；每次点击只发一次。
  - `connector.message`（`Hub.receive`，处理成功后）：`notify / ask / status / task / result / card / context / sync` 这几类（不含 `ping`、`triggers`、`secret` 等）：`{connector_id, connector, kind, trigger, text}`，不含 token。
  - `connector.reply`（`Hub.reply`）：`{ask_id, connector, connector_id?, choice, label, text, by}`；Genie 自己的提问（含插件 `ctx.ask`）的回答**不广播**，Claude Code 授权这类内部提问有 `connector` 无 `connector_id`。
  - `settings.changed`（`SettingsRPC._apply`，设置页 / 对话改设置 / 重置）：`{keys, values, source: settings|conversation|reset, scope: "genie"}`，只含内置非密钥键；什么都没变、或只有密钥 / `plugin.*` 键时不发。插件**自己的**设置仍是原来的 `settings.changed` 钩子，负载 `{keys, scope: "plugin"}`——两者进同一个处理函数，用 `scope` 区分。
  - `sense.changed`（bridge 的 `sense.changed`，`journal.attach`）：`{sense, on, by, until}`，只认 听 / 说 / 看 / 做，不带任何音频 / 画面。
  - `lifecycle.startup`：每次 genie-core 启动后、App 第一次连上时发一次（App 断开重连不重发）；`lifecycle.shutdown`：SIGTERM 时只发给**正在运行**的插件进程（不为告别专门拉起进程），最多等约 1.2 秒，然后停 host（跑 deactivate），整个退出 ≤ 3.5 秒，第二次 SIGTERM 立即退出。
- **自动化清单**：`{id, title?, every | cron | at, weekday?, run?, condition?}`，一个插件最多 10 个，未知字段拒绝。`id` 为 `[a-z][a-z0-9_-]{0,47}`、插件内唯一。三选一：
  - `every`：`"minute"`（下一个整分钟起每分钟）/ `"hour"`（整点）/ `"day"` / `"week"`，或秒数（≥ 30，从上次运行起按间隔网格）；`day` / `week` 配 `at: "HH:MM"`（24 小时制本机时间，默认 `09:00`，也可写 `"{{settings.<键>}}"` 引用本插件 string / choice 设置，改设置即重新排期），`week` 配 `weekday` 0–6（**0 = 周一**，默认 0）。
  - `cron`：标准 5 段 `分 时 日 月 星期`，支持 `*`、数字、列表、范围、`*/n`、`a-b/n`；星期 0–7（**0 和 7 = 周日**，cron 惯例），日和星期都限定时任一满足即可；最小粒度 1 分钟；永远不会触发的表达式（如 2 月 30 日）拒绝。
  - `at`：一次性 `"YYYY-MM-DD HH:MM"` 或 `"YYYY-MM-DDTHH:MM"`（本机时间）；安装 / `genie plugin validate` 时已过去直接拒绝（加载已安装插件时不报错）。
  - `run`：`{"tool": "<本插件工具>", "args": {…}}`——工具必须是本插件自己的、有效风险不能是 L2（自动化没人确认）；args 里的字符串可以用 `{{settings.<键>}}`（不能是密钥类，整串引用时保留原类型）、`{{date}}` / `{{time}}` / `{{datetime}}`；执行时照常走 `prepare_args` 与风险复核，按参数算出 L2、或「动手前都先确认」开着时的动手类工具（python / shell / 非 GET http）记为 `skipped: needs confirmation`，不执行。`{"event": true}` 或不写 `run`：只给代码插件，需要 `events` 里有 `schedule`，触发时把 `schedule` 事件 `{automation, title, at, scheduled_for}` 交给插件代码。
  - `condition`：`when: "idle"`（大脑没有进行中的任务）；`skip_if: ["muted", "meeting"]`——`muted` = 「说」关着或静默模式；`meeting` 目前 core 没有会议信号，默认视为不在会议（调度器留了 `meeting` 探针，以后 App 给出会议状态再接上）。
- **调度器**（`plugins/schedule.py`，`__main__.serve` 里随插件管理器启动）：不依赖插件进程常驻——`run.tool` 由 core 直接执行（声明式插件也行，代码插件的 python 工具按需拉起 host），代码自动化经事件唤醒 host。监听插件管理器的变化（启用 / 停用 / 更新 / 卸载 / 设置），停用即停表，卸载连状态一起删。状态存 `Support/plugins/automations.json`（0600、原子写；上次运行、下次时间、一次性是否已触发），同一支持目录用 `automations.lock` 文件锁保证只有一个调度器在触发。**不补跑**：重启后常规定时从下一个未来时间点开始；core 没运行时错过的一次性任务标记 `expired` 并记日志；运行中发现某次已晚 10 分钟以上（例如 Mac 睡眠）记 `skipped: late`（一次性记 `expired`），从现在重新排期。
- **静默模式只记不弹**：系统处在静默模式（四个感官全关，hub `_senses()["silent"]`）时，任何自动化不论写没写 `skip_if` 都只记一行 `skipped: silent`，不弹卡、不出声、不通知、不调工具。每次结果（`ran` / `skipped: …` / `failed: …` / `expired`）都写一行插件日志 + journal（kind `plugin`），不含参数与密钥。
- **管理页 / CLI**：`manifest.summary()` 增加 `events` 与 `automations`（含中文的时间描述），`plugins.get` 的 `contributes` 里列出事件和自动化（含 `next` / `last` / `outcome` / `runs`），更新 diff 也显示事件与自动化的增删改。
- **稳定性脚本**：`scripts/plugin_soak.py`（标准库、无界面、临时支持目录 + 假 bridge）反复调用工具、发 `task.finished`、跑自动化（调度时钟可加速），统计调用 / 事件 / 自动化 / host 重启 / 内存；`--duration 30s` 冒烟，验收 `--duration 24h`，`--chaos N` 每 N 秒杀一次 host 验证恢复。

#### ○ 中间件钩子（P3，谨慎）

`before_tool_call` / `after_tool_call` 这类拦截扩展点先不做。它让插件能改变核心工具行为，与「不劫持核心」的原则冲突；等插件权限体系和审核经验成熟后再按白名单（例如只允许拦截某前缀工具、失败即放行）评估。

### 4.4 服务与数据

#### ★ 卡片服务 / 后台服务 `contributes.services`

与现有 `services.py` 完全同构（docs/02 §7.13）：

```json
"services": [
  {"name": "forecast", "title": "天气数据服务",
   "cmd": "python3 server.py", "health": "/health",
   "files": "services/weather"}
]
```

- 注册名自动带上命名空间：`<namespace>-<name>`（如 `weather-forecast`），卡片用 `svc://weather-forecast/latest` 访问。
- 审批：插件安装审批时一并展示服务命令与文件哈希；**装完后仍受现有服务审批闸门约束**（第一次运行前、代码 / 命令 / 环境变量变化后要用户允许；未批准不运行）。升级插件时新版本服务走 `.next` 等待机制，旧版继续跑。
- 权限 `services`；进程管理、健康检查、日志、空闲停止全部复用现有实现。

#### ★ 存储 `storage`

- 每个插件自动拥有（无需声明）：`support/plugins/<id>/data/`，包含 KV（`storage.json`，≤ 1 MB）和自由文件（≤ 50 MB）。升级保留，卸载时问用户「同时删除数据？」。
- `ctx.storage.get/set/delete/list` 与文件漂移由 SDK 提供；插件不能读写其他插件或 core 的数据目录（API 层禁止，路径一律由 core 解析）。

#### ○ 密钥 `secrets`

- 插件在设置项里声明的 `type: "secret"` 键存进钥匙串（服务名 `co.opengenie.vault`，账号 `p_<id>_<key>`），值不进 `settings.json`、不进模型上下文。
- 使用：插件运行时通过 `ctx.secrets.get("unit")` 拿自己声明的密钥；每次 `plugin-host` 启动 / 重载时用户验证一次（Touch ID / Mac 密码），之后值只留在该进程内存，不写日志、不落盘。
- 访问用户共享密钥库里其他条目（非自己声明的键）：需要 `secrets:<name>` 权限，每次调用都弹现有验证对话框（复用 `vault_give` / 连接器密钥流程），框里写明是哪个插件、要哪条、做什么。

#### ○ 信息库 / 记忆 / 连接器

- 通过 `ctx.tools.call` 调用现有工具（`info_*`、`remember` 等）或 `ctx.connectors.*`，不直接碰存储文件；需要权限 `library` / `memory` / `connectors`。
- 插件可以声明的连接器（`contributes.connectors`，P2）：本质是一份连接器模板（名称、颜色、触发器、默认权限、可选回调 / MCP 端点），安装后由用户点「允许配对」创建连接器；后续行为与手动创建的连接器完全一致（限流、权限、审计）。
  **已实现（P2-4）**：
  ```json
  "connectors": [{"id": "ci", "name": "构建机器人", "description": "CI 跑完告诉你结果", "color": "#3A7BD5",
                  "triggers": [{"name": "build.done", "kind": "in", "description": "构建结束", "level": "speak"},
                               {"name": "rerun", "kind": "action", "description": "重跑一次"}],
                  "perms": {"task": false, "secret": false}, "callback_url": "https://ci.example.org/genie"}]
  ```
  - 校验：非空列表、最多 5 个；`id` `[a-z][a-z0-9_-]{0,31}` 不重复；`name` 1–40 字；`description` ≤ 200 字；`color` 可选 `#RRGGBB`；`triggers` ≤ 10 个，每个 `{name, kind?, description?, level?}`，name 规则与 `connectors/store._trigger` 一致（1–48 字符，字母、数字、汉字和 `_ . - : /`），`kind` 只能 `in` / `action`，`level` 只能 `silent` / `notify` / `speak` / `ask`（不写：in → notify、action → silent），不重复；`perms` 只能是连接器已有权限（`speak` `wake` `ask` `card` `task` `secret`）的 true / false，没写的取连接器默认值；`callback_url` 可选 http(s)、≤ 500 字符。**不能写 token、密钥或任何未知字段**（一律拒绝）。MCP 端点暂不支持。权限 `connectors` 由校验器反推。
  - 列出：`connectors.list` 多一个 `templates`（原有键不变）：`[{key: "<插件>:<模板>", plugin_id, plugin_name, plugin_version, plugin_enabled, id, name, description, color, triggers, perms, perms_text, callback_url, created}]`，只含**启用中**插件的模板（`created`：已经用它建了几个）；`plugins.get` 的 `contributes.connectors` 同样列出。审批单 / 详情 / `genie plugin install` 用人话列出每个模板的触发器、能做什么、回调；更新 diff 有 `+ / - / ~ 连接器模板 <id>`（改模板只影响以后添加的连接器）。
  - 创建：只有用户点「添加连接器」（设置 › 连接 › 脚本与程序 ›「插件连接器模板」，先弹确认列出权限和回调）才调 `connectors.create_from_template {plugin, template}`；插件代码没有设置 RPC，调不到它；安装 / 启用 / 更新都不会自动创建。core 当场重新取模板（插件已停用 / 卸载 / 模板没了 → 清楚报错），然后走现有 `Store.create`：自己的新 token、`MAX_CONNECTORS` 上限、重名自动加序号；记录 `origin: "plugin"` 和来源 `plugin` / `template` / `plugin_version`（`connectors.list` 里能看到，卡片上标「来自插件模板」），活动日志写「用插件「X」的模板新建」，插件日志也记一行。
  - 之后：它就是一个普通连接器——鉴权、限流、权限检查（例如模板说 `task: false` 时 `/v1/task` 返回 403）、触发器级别、回调、改名、改权限、重置 token、删除都和手动 / 配对的一样。插件停用 / 卸载只让模板消失，已经建好的连接器保留并照常工作（要删由用户自己删）；插件更新也不改动已建好的连接器。

### 4.5 运行时 API（代码插件，P2）

只在需要逻辑时使用：`main.py` + 清单里 `runtime`。

```python
# main.py
from genie_plugin import plugin

@plugin.tool("weather_now")
async def weather_now(ctx, args):
    data = await ctx.net.get("https://api.weather.example/v1/now",
                             params={"city": args["city"], "unit": ctx.settings.get("unit")})
    ctx.storage.set("last_city", args["city"])
    return {"city": args["city"], "temp": data["temp"], "weather": data["weather"]}

@plugin.on("task.finished")
async def after_task(ctx, ev):
    if ev.get("status") == "done" and "天气" in (ev.get("say") or ""):
        ctx.log.info("天气任务完成：%s", ev["task_id"])

@plugin.on("activate")
async def start(ctx):
    ctx.log.info("天气助手已启用")

@plugin.migrate
async def migrate(ctx, from_version):
    if from_version < "1.2.0":
        ctx.storage.rename("city", "last_city")
```

`ctx` 对象（由 core 经 JSON-RPC 提供，插件不能绕过）：

| 成员 | 说明 | 需要的权限 |
|---|---|---|
| `ctx.plugin` | `{id, namespace, version, data_dir}` | — |
| `ctx.args` / 工具入参 | 本次调用参数（已按 `params` 校验 / 补默认值） | — |
| `ctx.storage` | `get/set/delete/list/clear`（KV）+ `path(name)`（自己的 data 目录内） | — |
| `ctx.files` | 读插件包内只读文件（如模板） | — |
| `ctx.settings` | `get(key)` / `set(key, value)`（自己的设置）；`get_system(key)` 白名单只读 | `settings` |
| `ctx.secrets` | `get(key)` 取自己声明的密钥 | `secrets` |
| `ctx.cards` | `show(spec)` / `patch(id, ops)` / `close(id)`（只能操作本插件创建的卡片；spec 来源标 `plugin:<id>`） | `cards` |
| `ctx.ask` | `question, options?, risk?` → 用户回答（阻塞，遵守现有超时） | 自动 |
| `ctx.notify` | `say(text)` / `notify(text, level?)` 经连接器 hub 的反应等级；静默模式下只记 | `notify` |
| `ctx.tools` | `call(name, args)`：自己的工具 + L0 / L1 内置工具（L2 需走 `ask` 再由 .大脑调用） | `tools` |
| `ctx.events` | `on(topic, handler)`（也提供装饰器） | `events:*` |
| `ctx.connectors` | `send(to, text)` / `invoke(to, trigger, args)` | `connectors` |
| `ctx.net` | `get/post/request(url, …)`，只允许清单里 `network:` 列出的主机，10 秒超时、响应 ≤ 200 KB；每次调用记审计 | `network:<host>` |
| `ctx.log` | 写插件日志（轮转，最近 400 行在设置页查看） | — |

进程与通信：

- `plugin-host` 是 core 里的一个 stdlib 脚本（`core/genie_core/plugins/host.py`），用随 App 的 Python 启动，**不把 core 目录加入 `sys.path`**，只加一个极小的 `genie_plugin` SDK 包。
- JSON-RPC 2.0 over stdio：core → host（`activate` / `deactivate` / `call_tool` / `dispatch_event` / `migrate` / `settings_changed` / `shutdown`），host → core（`ctx.*` 请求 + 日志 + 完成响应）。
- 每个启用的代码插件一个进程；空闲 5 分钟自动退出（下次调用按需拉起）；崩溃按 1、2、4…30 秒退避重启，120 秒内崩 5 次进入 `error` 状态并在插件页显示原因（复用 services.py 的监督模式）。
- 并发：工具调用最多 4 个并行；事件顺序投递；单次工具调用沿用 `timeout`（≤ 120 秒），超时杀进程并重启。
- 说明：进程隔离在 v1 是**稳定性 + 接口隔离**，不是恶意代码沙箱。恶意原生代码在用户批准之后仍有本机用户权限（这一点与现有自定义 python 工具 / 卡片服务一致）。需要更强隔离时（P3）可给 `plugin-host` 加 macOS `sandbox-exec` 配置文件，限制文件系统与网络。

实现约定（P2-1 落地，`plugins/runtime.py` · `plugins/host.py` · `plugins/sdk/genie_plugin/`）：

- **`kind: "python"` 工具与 `runtime`**：没有 `runtime` 的插件保持 P1 行为（每次调用起一个一次性子进程跑 `entry` 里的 `run(args)`，`entry` 必填）。有 `runtime` 时该插件所有 python 工具都进它的 plugin-host：默认由 `@plugin.tool("<name>")` 注册的 handler（`(ctx, args)`，同步或 async）处理，不用写 `entry`；写了 `entry` 的工具在 host 里加载该文件调用 `function`（`run(args)` 或 `run(ctx, args)`）。工具名 / 参数校验 / 风险分级 / L2 / `behavior.confirm_all` / 飞书只看模式全部沿用 `contributions.py`，结果同样包成 `<untrusted source="plugin:<id>">`。
- **启动与生命周期**：按需启动（第一次工具调用 / 事件，或刚启用时）；`activate` 在**每次进程启动**时跑（每次都是新进程），`deactivate` 在有意停止前跑（空闲、停用、卸载、更新、Genie 退出），崩溃后不跑。`lifecycle` 里的函数名（默认 `on_activate` 等）与 SDK 装饰器 `@plugin.on("activate")` / `@plugin.migrate` 等价。
- **更新**：批准后先礼貌停掉旧进程，再切换文件，跑新版本代码的 `migrate(ctx, from_version)`（迁移时只能用 storage / files / settings / log）；失败则文件、设置与 `storage.json` 一并回滚到旧版本。
- **隔离细节**：`python -I -B`，环境变量只保留 PATH / HOME / LANG 等基础项（Genie 的 API key、token 不会传进去），cwd = 插件 data 目录，sys.path 只加 SDK 目录与插件包目录；插件的 stdout/print 改道到 stderr 并进插件日志（协议只走原始 stdout）；超时 / 熔断时整个进程组一起杀掉。

- **ctx 边界（P2-2，`plugins/ctx.py`，全部在 core 侧检查）**：`storage` 只写本插件 `data/storage.json`（键 ≤ 200 字、总量 ≤ 1 MB、原子写）；`files` 只读批准时哈希过的包内文件（拒绝 `..` / 符号链接）；`settings.set` 走 `manager.settings_set` 校验，密钥类拒读写，`get_system` 白名单为 `assistant.name` / `behavior.language` / `behavior.verbosity`；`secrets.get` 只给声明过的 `type: "secret"` 键（钥匙串账号 `p_<id>_<key>`），每个进程首次使用时一次验证解锁全部、只存在 host 内存，拒绝后 30 秒冷却，卸载时删除钥匙串条目；`secrets.shared(name)` 需 `secrets:<name>`，复用 `vault.hand_over` 每次验证；`cards` 强制 `origin: plugin:<id>:ctx`，只能 patch / close 本插件卡片，不能改 origin；`ask` 走 hub 询问通道（L2 自动给「允许 / 不允许」）；`notify` 走 hub 反应等级（静默只记，每分钟 ≤ 10 条）；`tools.call` 只允许本插件工具（L2 与「动手前确认」拒绝）和白名单内置工具（`info_*` 需 `library`、`remember` / `update_memory` 需 `memory`、`skill_list` / `skill_read` / `voice_list`），内置工具在独立任务里跑、没有 L2 授权；`net` 逐跳校验重定向主机，`network:*` 不含本机地址（localhost / 127.x 要显式列出），10 秒、≤ 200 KB，审计只记主机与路径（不记 query）。插件动作写插件日志与 journal（kind `plugin`），密钥值不落盘不进日志；host 内 SDK 对已拿到的密钥值在日志、print 与工具结果里统一替换为 `***`。

### 4.6 合并优先级与冲突规则

| 对象 | 规则 |
|---|---|
| 工具 | 全局唯一名。内置工具、用户自定义工具（`tools/*.json`）优先占用名字，插件必须在命名空间内且不能重名；冲突在安装 / 启用时拒绝并把 `error` 写进插件状态，不静默覆盖。 |
| 工具风险 | `max(插件声明, 核心按策略重判)`；核心策略优先，插件只能调高不能调低实际执行门槛。 |
| 前台命令 | 前缀全局唯一，内置前缀（查记忆 / 记住 / 改记忆 / 忘掉 / 用工具 / 静默 / 查信息库 / 存信息库）不可占用。 |
| 技能 | 全局唯一；内置 / 用户技能优先占用；插件只能声明新名字。 |
| 提示词 | 顺序：内置默认 → 内置插件追加 → 用户插件追加（按安装顺序）→ **用户自己的提示词修改**（`prompts/<name>.md`）→ 用户约定。插件 `override` 只能覆盖到「用户编辑之前」一层；长度超限截断并提示。 |
| 行为约定 | 插件 `rules` 与用户 `behavior.rules` 分区存放，设置页标注来源；用户可单独移除。 |
| 设置键 | 插件只能写 `plugin.<id>.*`；改内置键必须走 `plugin.defaults` 且用户批准，用户值永远赢。 |
| 卡片模板 / 卡片整套 / 主题 / 服务 | id / 名称带命名空间或全局唯一；与内置或已装冲突则安装失败并说明。 |
| 卡片 id | 运行时由 App 分配（现有 `c_N`），spec 里带 `origin: "plugin:<id>"`；插件只能 patch / close 自己 origin 的卡片。 |
| 连接器 | 插件创建自己的连接器 id / token；不能修改其他连接器。 |

---

## 5. 预置插件与卡片包

### 5.1 两级预置

| 级别 | 位置 | 形式 | 升级 |
|---|---|---|---|
| **内置预置插件** | 仓库 `plugins/<id>/`（App 打包带进去，`source: builtin`） | 官方卡片包 / 官方功能模块（如「通知」、「专注计时」、「系统状态」） | 随 App 版本发布；只读、可停用、不能删 |
| **官方预置包**（可选） | 官网 / GitHub Releases 下载的 `.genieplugin` | 同一份规范，官方签名 | 用户手动安装 / 升级；以后可接 registry |

两者用**同一套格式与校验**：内置插件也必须通过 manifest 校验，只是免审批；这样「把内置能力拆成插件」和「做新预置插件」走同一条路。

### 5.2 卡片包规范（Card Pack）

卡片包是插件的一种常见子类型——可以没有任何代码、权限最小：

- `contributes.cards`：卡片模板（4.2 节格式，带 `slots`）。
- `contributes.cardSets`：整套卡片 / 集合（预设卡片），装完出现在卡片预设里。
- 可选 `contributes.tools`（`kind: "card"` 或调用自家服务）、`contributes.services`、`settings`、`theme`。
- 可选 `cards/guide.md`：给大脑看的卡片使用说明（自动并入 brain 上下文——等价于一条 brain 技能，由核心自动生成 ~150 字的工具使用说明）。

最小示例（纯卡片包，零代码）：

```
com.genie.focus/
├── genie-plugin.json
├── README.md
└── cards/
    ├── focus-timer.json
    └── presets/focus-set.json
```

```json
// genie-plugin.json（节选）
{
  "schemaVersion": 1, "apiVersion": 1,
  "id": "com.genie.focus", "namespace": "focus",
  "name": "专注计时", "version": "1.0.0",
  "description": "一套专注 / 番茄钟卡片：倒计时、今日清单。",
  "genie": ">=0.4.0",
  "permissions": ["cards", "tools"],
  "contributes": {
    "cards": [{
      "id": "focus-timer", "title": "专注计时", "sigil": "clock",
      "file": "cards/focus-timer.json",
      "slots": {"minutes": {"type": "integer", "title": "分钟", "default": 25}}
    }],
    "cardSets": [{
      "id": "focus-set", "title": "专注套装",
      "description": "番茄钟 + 今日清单，两张一起放到桌面",
      "file": "cards/presets/focus-set.json",
      "autoShow": false
    }],
    "tools": [{
      "name": "focus_timer", "kind": "card", "card": "focus-timer",
      "description": "显示一个专注倒计时卡片（默认 25 分钟）。用户要开始专注 / 番茄钟 / 倒计时时用它。",
      "params": {"type": "object", "properties": {"minutes": {"type": "integer", "default": 25, "minimum": 1, "maximum": 180}}},
      "scopes": ["brain", "front"], "risk": "L0"
    }]
  }
}
```

```json
// cards/focus-timer.json
{
  "kind": "glimpse", "title": "专注计时", "sigil": "clock", "dock": "stay",
  "blocks": [
    {"type": "metric", "label": "专注", "value": "{{$minutes}}", "unit": "分钟"},
    {"type": "progress", "value": 0, "label": "{{$minutes}}:00"},
    {"type": "actions", "items": [
      {"label": "开始", "say": "开始 {{$minutes}} 分钟专注"},
      {"label": "结束", "say": "结束专注计时"}
    ]}
  ],
  "store": {"remaining": "{{$minutes}}"}
}
```

（真正的倒计时由 canvas 块或插件服务实现；上面只示意模板与槽位。）

### 5.3 安装后的体验

1. 用户在 设置 › 插件 › 安装… 选 `.genieplugin`，看到审批页：名称、作者、版本、权限（大白话）、「将出现在：1 个工具 · 1 张卡片模板 · 1 套卡片 · 2 条设置」。
2. 允许后：卡片整套进入 设置 › 卡片 › **预设**；用户点「放到桌面」或 `autoShow` 的提前弹出集合卡；卡片模板可通过大脑 / 前台调用 `focus_timer` 弹出。
3. 语音说「开始一个 25 分钟专注」→ O5 委派大脑 → 大脑调 `focus_timer {"minutes":25}` → 卡片出现，互动按钮回到大脑（沿用 `ui.action` 卡片互动闭环，docs/04 §8.5）。
4. 在 设置 › 插件 › 专注计时 里：开关、设置、包含的卡片 / 预设、日志、卸载。
5. 升级只替换插件文件；用户改过的卡片大小 / 位置 / 标题、canvas `store` 都保留（现有卡片会话与 `store` 机制）。

### 5.4 可以首批预置的候选

不急着塞很多，先把格式跑通。建议候选项（供主人挑）：

| 预置插件 | 类型 | 说明 |
|---|---|---|
| 专注计时 / 番茄钟 | 纯卡片包 + 工具 | 展示卡片模板 + `card` 工具 + 预设集合，零代码 |
| 系统状态 | 卡片包 + 卡片服务 | 示例：`services` 提供一个本地 JSON 接口，卡片 `sources` 轮询显示 CPU / 内存 / 电量 |
| 每日一文 / 天气 | 模板 + http 工具 + 设置 | 示例：设置项、网络白名单、前台命令前缀 |
| 通知（收件箱） | 卡片集合 | 把现有 `cx.notices` 以官方预置插件的形式示范（只读演示，不急着搬实现） |
| 森林 / 季节主题包 | 主题 + 音色 | 示例：零代码改外观 |

---

## 6. 生命周期与管理

### 6.1 状态机

```
discovered ──安装审批──▶ installed（disabled / enabled）
                              │  ▲
                       停用 / 启用 │  │
                              ▼  │
                          enabled ──崩溃/校验失败──▶ error（保留配置，可重试）
                              │
                  新版本文件就绪（.next）──▶ update_pending
                              │ 用户批准
                              ▼
                           enabled（新版本，旧版本删除；失败自动回滚）
                              │
                           卸载（确认 + 选择是否删数据）
                              ▼
                          removed
```

### 6.2 安装

1. 来源：`.genieplugin` 文件 / 文件夹；解压到临时目录（防穿越、限制大小 / 文件数）。
2. 校验：`manifest.validate`（同 `genie plugin validate`）→ 检查 id 版本、兼容范围、权限是否覆盖贡献、冲突检测（工具名 / 技能 / 前缀 / 主题 / 服务）。
3. 生成**审批单**：用大白话列出插件要做什么、要哪些权限（高风险标红：shell、写操作、网络、密钥、服务命令）、包内文件哈希（清单 + 代码 + 服务）与可选签名。
4. 用户在桌面 / 设置页点「允许」——复用连接器 hub 的询问通道（桌面卡片 + O5 说出 + 飞书，不在电脑时也能答）；拒绝则什么也不写。
5. 原子落盘：解压到 `plugins/<id>/<version>/`，更新 `registry.json`（0600：id、version、source、hash、permissions、enabled、installed_at、updated_at、contributions 摘要）。
6. 激活：注册贡献 → 推送 `plugins.push` 给 App（主题、设置页、插件列表）→ 必要时重连前台（提示词变化）/ 重启受影响的卡片服务（沿用 `.next` 审批）。
7. 给一次可关闭的欢迎卡片（`contributes.onboarding`，可选）：插件自己的一张介绍卡（仍走 GenieUI，带插件标识）。

### 6.3 启用 / 停用

- 停用：撤销全部贡献（工具从 `Registry` 消失、技能隐藏、提示词片段移除、前台命令失效、主题若正在使用则回退到默认主题、定时任务停跑、服务停止、卡片动作变为不可用并在标题旁显示「插件已停用」）。数据保留。
- 启用 / 停用对前台的影响与现有设置生效一致：`effect: front` 时重连 O5；`hot` 则下个任务起生效。

### 6.4 更新

- 复用 `services.py` 的 `.next` 思路：新包先校验、冲突预检，然后放进待批准区；**旧版本继续运行**，同时设置页 / 通知卡展示「版本变化 + 权限变化 + 提示词 diff + 服务 diff」。
- 不涉及新权限的补丁版本可以配置为「小版本自动允许」？默认**全部要用户同意**（与 card service 一致）；P3 再提供每插件「自动更新」开关。
- 批准后：跑 `migrate(from_version)`（若有 runtime；失败则保留旧版并报错）→ 切换文件 → 重新注册贡献 → 删旧版本。任何一步失败自动回滚旧版本并记录 `error`。
- P1 已实现的部分（还没有 runtime 时）：更新审批单带 **diff**（新增 / 去掉的权限、每个提示词目标的逐行 diff、约定、工具 / 语音命令 / 卡片模板 / 卡片整套 / 设置的增删改、服务的命令 / 环境变量 / 健康检查 / 文件哈希变化、主题），设置页详情、hub 审批卡和 `genie plugin update <id>` 都能看到；**声明式迁移** `"migrate": {"settings": {"rename": {"旧键": "新键"}, "drop": ["旧键"]}}`（清单顶层）：改名的值必须放得进新类型，否则整个更新回滚（文件、记录、设置都回到旧版本）；新版本不再接受的旧值回到默认并在插件页提示。切换前再做一次兼容检查（`genie` / `apiVersion` / 名字是否在等待期间被占用），不通过就留在旧版本并给出原因。
- 兼容：`apiVersion` 大版本不符、`genie` 范围不满足时拒绝激活并明确提示需要升级谁。

### 6.5 卸载

- 需要用户确认；如果插件创建了 Card Set 预设 / 保存卡片，询问「同时删除这些卡片预设？」（不删用户自己保存的普通卡片）。
- 删除贡献、停服务、移除主题 / 设置键（`plugin.<id>.*`）、移出 `registry.json`；数据目录默认保留并在插件页提供「彻底删除数据」；密钥类条目随卸载一并从钥匙串删除。

### 6.6 开发模式与工具

- `genie plugin validate <dir>`：离线校验清单与冲突（不装任何东西）。
- `genie plugin dev <dir>`：登记为 `dev` 插件，核心监听文件变化（清单 / 卡片 / 技能 / 运行时），`plugins.push` 实时刷新；日志 `journalctl` 式查看；适合边做边试。
- `genie plugin pack <dir> [--out x.genieplugin]`：生成可分发 zip 并给出 sha256。
- 设置 › 插件 › 开发者：从文件夹加载、重载、查看校验错误堆栈。
- 与现有「工具与技能」的关系：单文件自定义工具 / 技能继续可用，是轻量扩展；设置页提供「导出为插件」，把现有工具 + 技能 + 主题打包进一个插件目录（迁移路径）。

**P2-5 已实现**（`plugins/dev.py`、`plugins/pack.py`、`plugins/export.py`，测试 `core/tests/plugins_p25_e2e.py`）：

- **开发模式**：`genie plugin dev <dir> [--no-follow]` / `plugins.dev_link {path}` 把文件夹登记为 `source: "dev"`（`registry.json` 里记绝对路径，**不复制、不出审批单**——这是你自己指给 Genie 的文件夹），立即启用；之后 CLI 跟着打印插件日志，并在每次改文件时重新校验一遍（Genie 没在运行时也能看到改动过没过；Ctrl-C 只是不再跟随）。genie-core 里的 `DevWatcher` 每 0.8 秒给每个 dev 插件文件夹取一次指纹（每个打包文件的路径 / 大小 / mtime），变了就 `dev_reload`：
  - 通过校验 → 贡献整体换新、正在运行的 `plugin-host` 用新代码重启（`activate` 再跑一次）、`plugins.push` + rev，插件日志记 `dev: reloaded <版本>`；屏幕上的卡片不动。
  - 没通过 → **上一个好的版本继续运行**，错误列在插件详情（`dev_errors`）和日志里，core 不受影响；改好后自动干净重载。
  - 文件夹被删 → 插件停下、状态 error「开发文件夹不见了」；文件夹回来自动恢复。清单里改了 id → 以新 id 重新登记、旧记录删除（不留孤儿）；同一 id 换了文件夹 → 记录指向新文件夹。已安装插件的 id 不能被开发文件夹占用（先卸载）。
  - 只有 `source == "dev"` 会热重载；内置和已安装插件是批准过的不可变副本，永远不会。
  - `plugins.dev_reload {id}` 立即重载（`{ok, errors, kept_last_good}`）；`plugin logs <id> --follow` 跟随日志。设置 › 插件 › 开发者：从文件夹加载、重载、打包、看校验错误；开发插件详情显示文件夹和上次载入时间。
- **打包**：`genie plugin pack <dir> [--out x.genieplugin] [--force] [--json]` / `plugins.pack`。先把要打包的文件复制到临时目录（去掉 `.git`、`.venv`、`__pycache__`、`node_modules`、编辑器目录、`*.pyc`、`*.swp`、`*~`、其他 `.genieplugin` 等），**对这份副本**严格校验（不检查与本机已装插件的重名——那是安装时的事），通过后写 zip：路径排序、固定时间戳 1980-01-01、模式 0644（不保留执行位）、无目录项、deflate 9——同样的文件两次打包字节完全一致；再按安装的方式解一遍、比对内容哈希，不超过 20 MB。输出：`--out` 指定的文件（或文件夹 → `<id>-<version>.genieplugin`）直接覆盖；默认 `<当前目录>/<id>-<version>.genieplugin`，已存在时**不覆盖**、要 `--force`（脚本不会卡在交互提问上）；输出不能放在插件文件夹里面。打印路径、大小、sha256 和审批单上的内容哈希；校验不过退出码 1、列出全部错误、不写任何文件。
- **导出为插件**：`genie plugin export <dir> --id com.me.kit --name 名字 [--tools a,b] [--skills x,y] [--theme aurora | name=…,ion=#…,tide=#…,orchid=#…,ember=#…] [--namespace ns] [--pack] [--force]` / `plugins.export`；设置 › 工具与技能 › 「导出为插件」抽屉（勾选工具 / 技能 / 主题、导出位置、同时打包、导出后「用开发模式试用」）。
  - 自定义工具 → `contributes.tools`，改名为 `<命名空间>_<原名>`（原工具保留，两者可并存）；kind / 描述 / 参数 / scopes / risk / timeout / 分类照搬。python：代码写到 `tools/<名>.py`，只有 `main(args)` 或 `result = …` 的补一个 `run()`；shell：命令照搬，个人文件夹路径改成 `$HOME`；http：url / method / headers / body 照搬。
  - 你的技能 → `skills/<命名空间>-<原名>/`（整个文件夹；frontmatter 的 name 改新名、去掉 author），scope 不变。主题：内置七个调色板之一（颜色从 `Theme.swift` 照抄）或你给的四个颜色，id `<插件 id>.theme`。（App 当前选的主题存在 App 的偏好里，core 读不到，所以要显式选一个。）
  - **绝不导出**：`settings.json`、钥匙串 / 密钥库的值、API Key、环境变量的值、用户名、个人文件夹路径。名字像密钥的请求头 / 网址参数（authorization、token、key、secret、password、cookie…）的字面值被去掉，换成 `{{settings.<键>}}` 和一个空的插件设置，安装后重新填写（结果和 README 里列出）；代码 / 命令 / 技能正文里像是直接写着密钥的（`api_key = "…"`、`Bearer …`、`sk-…`、`ghp_…`、`AKIA…`、`TOKEN=…`、私钥头）整项**不导出**并说明原因；python 代码或 http 网址里有个人文件夹路径也不导出。内置 / 插件的工具和技能不能导出。
  - 生成的清单：新 id、0.1.0、`genie: ">=当前版本"`、apiVersion 1、恰好需要的权限、没有 author；写盘前先用同一个校验器校验；README 说明导出了什么、要填什么、哪些没导出。已有的非空文件夹不覆盖（`--force` 只覆盖之前导出的插件文件夹）。

### 6.7 管理页面（设置 › 插件）

- 顶部：安装插件…（文件 / 文件夹）、开发模式、所有第三方插件总开关 / 安全模式。
- 列表：图标 / 名称 / 版本 / 来源（内置 / 已安装 / 开发）/ 状态（启用 / 停用 / 错误 / 待批准更新）。
- 详情：README、权限清单（可单独关掉可选权限）、设置表单、贡献列表（工具、技能、卡片模板、卡片整套、提示词片段、主题、服务、自动化）、服务状态与日志、插件日志、更新、卸载、彻底删除数据。
- 状态与现有 `settings_rev` / `toolbox.rev` 一样通过 `core.status` + 推送刷新，设置页原地更新。
- core 方法：`plugins.list` · `plugins.get` · `plugins.install` · `plugins.preview_install` · `plugins.approve` · `plugins.enable` · `plugins.disable` · `plugins.uninstall` · `plugins.purge_data` · `plugins.update` · `plugins.settings_get/set` · `plugins.logs` · `plugins.validate` · `plugins.dev_link` · `plugins.dev_reload`。

---

## 7. 权限、安全与隔离

### 7.1 权限（capability）清单

| 权限 | 允许什么 | 高风险？ |
|---|---|---|
| `tools` | 注册工具（具体执行方式另需 `exec:*` / `network:*`） | 中 |
| `front` | 向 O5 提示词追加片段 / 技能 / 命令前缀 | 中 |
| `skills` | 注册技能 | 低 |
| `prompts:append` | 追加提示词片段、约定 | 中 |
| `prompts:override` | 覆盖非安全段提示词（P1 后） | 高 |
| `cards` | 卡片模板、卡片整套、显示 / 更新自己的卡片 | 低 |
| `settings` | 声明自己的设置项；读系统设置白名单 | 低 |
| `settings:defaults` | 申请改内置设置默认值（需逐项同意） | 中 |
| `events:<topic>` | 订阅指定类别核心事件 | 中 |
| `automations` | 注册定时 / 条件动作 | 中 |
| `services` | 随包卡片服务 / 后台服务（命令运行仍需服务审批） | 高 |
| `connectors` | 声明连接器模板、收发连接器消息 | 中 |
| `network:<host>` | `ctx.net` 只访问列出的主机（`network:*` 表示任意） | 高 |
| `exec:python` | 运行包内 Python（`plugin-host`） | 高 |
| `exec:shell` | 运行 shell 工具 / 命令 | 极高 |
| `secrets` | 使用插件自己的密钥（启动时验证一次） | 高 |
| `secrets:<name>` | 访问用户共享密钥库指定条目（每次验证） | 极高 |
| `library` / `memory` | 经工具 API 读写信息库 / 记忆 | 中 |
| `notify` | 经 hub 反应等级主动说话 / 通知 | 中 |
| `ui:settings` | 设置页富面板 iframe（P2） | 中 |
| `theme` / `voice` / `appearance` | 注册主题 / 音色 / 视觉资产 | 低 |
| `mcp` | 接入 MCP 服务器（P3） | 高 |

规则：

- **贡献与权限一致性校验**：校验器从 `contributes` 反推最低权限集，缺少声明直接拒绝安装。
- **权限只能收紧不能放宽**：安装后用户可在插件详情逐项关掉「可选权限」（关掉后相关贡献报错并禁用，不静默降级），但升级插件若申请新权限必须重新审批。
- **协作用户可见**：审批单把权限翻译成一句话（「可以运行你电脑上的命令」「可以访问 api.weather.example」「可以在桌面上显示卡片」），不直接甩英文 token。

### 7.2 风险与确认一视同仁

- 插件工具声明 `risk`，但核心在 `ToolRegistry` / `Toolbox` 执行路径上仍按现有规则复核（`act.*`、`shell`、卡片 `tool` 动作的预授权范围、`behavior.confirm_all`、L2 = `ask_user`）。插件没有「内部 API 跳过确认」的通道。
- 插件卡片上的 `tool` 动作默认只允许 L0 / L1；L2 仍出现确认卡。插件卡片不能调用 `ask_user` 以外的方式伪造确认界面（确认卡由 core 生成，不由插件渲染）。
- 注入防护沿用：屏幕 / 网页 / 连接器内容进大脑时包装为 `<untrusted>`；插件工具返回值进大脑时同样包装（`source="plugin:<id>"`，模型知道这是外部数据，不是用户指令）。

### 7.3 提示词与行为边界

- 插件追加的提示词段落带插件署名；不能注入到系统安全段；`prompts:override` 的修改在设置页提示词 diff 里可见、可一键恢复。
- 插件 `defaults` 改设置必须经过安装批准，且用户手动修改过的键不会被插件更新覆盖；设置页显示「此项默认值由插件 X 设置」。

### 7.4 进程与资源隔离

- `plugin-host` 独立进程、独立 cwd（插件 data 目录）、无 core 导入路径、只能经 stdio JSON-RPC 说话；超时 / 内存 / 输出大小限制沿用工具和服务的上限（输出 ≤ 12 KB 截断、响应 ≤ 200 KB）。
- 插件崩溃不拖垮 core（监督重启 + 熔断）；manifest / 贡献注册失败不影响 Genie 启动（启动时跳过出错插件并在设置页标红）。
- 正在运行的插件卡片 / 服务在停用、卸载、core 退出时按现有逻辑停止；App 端卡片标 `origin`，插件停用后动作按钮置灰并提示原因。

### 7.5 密钥与隐私

- 插件声明的密钥条目写入钥匙串（不写 `settings.json`、不进日志、不进模型上下文、不进 brain 上下文）。
- 每次 `plugin-host` 启动 / 重载弹一次系统验证（Touch ID / Mac 密码）；之后仅该进程内存持有，退出即丢。
- 共享密钥库访问每次单独验证（复用现有 `vault_give` 流程与弹窗文案）；拒绝后 30 秒内同插件不可再要。
- 插件日志不得自动包含工具参数里的密钥；SDK 提供 `ctx.log.redact()` 并在示例中强调。

### 7.6 审计与撤销

- 所有插件动作进现有 `journal` / 操作日志：安装、审批、启停、每次工具调用（插件 id、工具名、耗时、结果状态）、卡片显示、服务启动、密钥访问（不含值）。
- 全局「安全模式」：设置页一键停用所有第三方插件（内置保留）；启动参数 / 环境变量 `GENIE_SAFE_MODE=1` 同理。适合怀疑插件把 Genie 搞坏时使用。
- 紧急情况：插件导致前台反复重连或工具循环时，监督器自动停用该插件并提示用户（连续失败阈值）。

**P2-5 已实现**（`manager.apply_safe_mode` / `manager.report`，测试 `core/tests/plugins_p25_e2e.py`）：

- **安全模式**：设置 `plugins.safe_mode`（设置 › 插件 顶部「安全模式 · 停用所有第三方插件」、`plugins.safe_mode {on}`、`settings.set`、`genie plugin safe-mode on|off`）或环境变量 `GENIE_SAFE_MODE=1`（1 / true / yes / on；**环境变量总是强制打开**，设置页显示原因、不能关）。打开后所有非内置插件（已安装 + 开发）在加载、安装、启用、更新时都不激活；运行中切换**立即生效**：它们的工具、技能、提示词、前台命令、主题、服务、卡片按钮、`plugin-host`、事件和自动化全部撤下，关掉后**正好恢复原来启用的那些**——每个插件自己的 `enabled` 不被改动（安全模式期间点「启用」只记下选择）。内置插件不受影响。`plugins.list` 里被挡住的插件 `state: disabled` + `safe_mode: true`；`core.status.plugins.safe_mode = {on, env, setting}`；日志与 journal 记一笔。插件的 `defaults` 不能碰 `plugins.*`。
- **自动停用**：监督器按插件数「连续失败」——工具调用（含 python / shell 子进程非零退出）、事件处理函数、自动化运行、`plugin-host` 崩溃 / 超时（每次只算一次）；**任何一次成功清零**。不算失败的：参数不对、没有权限（`PluginRefused`）、「动手前都先确认」/ L2 未确认、App 不在显示不了卡片、`ctx` 被拒（denied / forbidden）、Genie 正在退出、已经在崩溃熔断状态。连续 **10 次**（`FAIL_LIMIT`）→ 第三方插件被停用：`enabled: false` + `auto_disabled {at, reason, count}`、贡献全部撤下、进程停、自动化取消、卡片标「插件已停用」、日志 + journal、经 hub 发一条通知（尽力而为，静默模式只记，没有 App 时什么也不做）。**内置插件永不自动停用**，只在详情页加一条提示。用户手动重新启用会清掉 `auto_disabled` 和计数；还坏的话会再次被停用。原有的崩溃熔断（120 秒内 5 次崩溃 → 状态 error）不变，两者并存。

---

## 8. 与现有代码的映射

### 8.1 新增模块（`core/genie_core/plugins/`）

| 文件 | 职责 |
|---|---|
| `manifest.py` | 清单解析、Schema 校验、权限 / 贡献一致性、冲突检测、包解压安全检查；CLI `validate` 复用。 |
| `registry.py` | `registry.json`（0600）读写；安装目录 / 数据目录 / 日志目录管理；哈希与审批记录；状态机。 |
| `manager.py` | `PluginManager`：发现、安装、审批、启停、更新等待（`.next`）、卸载、贡献聚合与撤销、监听器（rev / listeners）；对外提供 `plugins.*` 数据。 |
| `contributions.py` | 各贡献点的注册 / 注销适配器（调用 Toolbox、Skills、Prompts、Settings、Connectors、Services、Theme、Schedule）。 |
| `runtime.py` | `plugin-host` 进程管理、JSON-RPC、超时 / 重启 / 熔断、`ctx` 能力实现。 |
| `host.py` | 子进程侧入口（仅 stdlib + SDK），加载 `main.py`，处理 JSON-RPC。 |
| `sdk/genie_plugin/` | 给插件作者的 Python SDK（`plugin.tool` / `plugin.on` / `plugin.migrate` 装饰器，`Context` 代理）。 |
| `schedule.py` | automations 定时器（P2-3）：5 段 cron / every / at 计算、条件与静默规则、`automations.json` 状态、文件锁。 |
| `events.py` | 核心事件总线（P2-3）：`emit(topic, data)`、负载限长、`card.action` 只给卡片主人、退出时的 `lifecycle.shutdown`。 |
| `cards.py` | 卡片模板槽位校验 / 替换、cardSets 预设安装为保存卡片 / 集合。 |
| `dev.py` | 开发模式（P2-5）：`DevWatcher` 轮询 dev 插件文件夹指纹，变了就 `manager.dev_reload`。 |
| `pack.py` | `genie plugin pack`（P2-5）：清理 + 校验副本 + 确定性 zip + sha256。 |
| `export.py` | 导出为插件（P2-5）：自定义工具 / 技能 / 主题 → 插件文件夹，去掉密钥。 |

### 8.2 对现有模块的改动（均为加法）

| 模块 | 改动 |
|---|---|
| `tools/registry.py` / `toolbox.py` | `Toolbox.dynamic` 已支持动态工具；插件工具通过同一工厂构造 `Tool`（新增 `kind: card` 与 `plugin` 归属字段）；冲突与 protected 规则不变。 |
| `skills.py` | 增加第三个来源 `plugin:<id>` 只读目录列表（`_dirs()` 扩展），启停由插件状态决定。 |
| `settings.py` / `prompts` 渲染 | `plugin.*` 键动态加入（不在静态 `_SPECS`，由插件声明生成 Spec）；`brain_prompt()` / `front_prompt()` 合并插件片段；`render` 支持插件段落与长度上限；`prompts.preview` 包含插件。 |
| `rpc.py` | 注册 `plugins.*` 方法；`describe` / `core.status` 增加 `plugins` 摘要；设置页 `settings.get` 不直接暴露 `plugin.*`（走插件表单）。 |
| `o5/quick.py`（前台前缀） | 前缀表动态合并插件 `front.commands`；`front_prompt` 注入「插件命令」小节。 |
| `services.py` | 复用审批 / 进程管理；服务名支持 `<namespace>-<name>` 前缀；插件卸载时联动停止 / 删除。 |
| `connectors/hub.py` | 审批询问通道复用（安装 / 更新审批卡 + 飞书）；owner 记为 `plugin:<id>`；通知来源标注插件名。 |
| `conductor.py` | 任务结束时发 `task.finished` 内部事件（给事件总线）；卡片动作路由带 `origin` 校验（插件只能操作自己的卡片）。 |
| `vault` / `library` | 钥匙串账号 `p_<id>_<key>`；密钥访问经插件审批流程；信息库经工具 API 不直连。 |
| `apps/macos/Sources/.../Theme.swift` | 主题列表合并 `plugins.push` 的插件主题；颜色校验。 |
| `apps/macos/web/genie-ui.js` | 卡片模板槽位在 core 已替换好，渲染器基本不用改；增加 `origin` 标记与「插件已停用」态；`fold` / collection 支持预设集合（已有集合卡，只需 core 下发）。 |
| `apps/macos/web/settings.*` | 新增「插件」面板（列表 / 详情 / 安装 / 权限 / 动态设置表单 / 日志）；Dock 新入口。 |
| `prompts/brain_system.md` / `o5_task.md` | 少量补充：说明插件工具与内置工具一样调用、插件内容同样遵守风险与不可信数据规则（具体插件段落由代码注入，不写死为人设）。 |
| CLI | `genie`（core 入口 `python -m genie_core plugin …`）新增 `plugin validate / pack / dev / list / install`。 |

### 8.3 存储位置

```
~/Library/Application Support/OpenGenie/
├── plugins/
│   ├── registry.json                 0600：安装记录、版本、哈希、权限、启停、来源
│   ├── <id>/
│   │   ├── <version>/                已批准版本的只读文件
│   │   ├── next/                     待批准的新版本（审批前不生效）
│   │   ├── data/                     插件自己的 KV + 文件
│   │   └── logs/plugin.log           轮转日志
└── plugins.dev.json                  dev 模式登记的本地文件夹（路径 + id）
```

（实现：dev 插件没有单独的 `plugins.dev.json`，而是 `registry.json` 里 `source: "dev"` + `path`（绝对路径）的记录；它的数据 / 日志目录与其他插件一样在 `plugins/<id>/`，你的文件夹本身从不被写入或删除。）

- 设置值仍在 `settings.json`（`plugin.<id>.<key>`），密钥在钥匙串，卡片预设进入现有 `saved-cards/`（带 `origin: plugin:<id>:<setId>` 标记），供现有保存 / 恢复 / 集合逻辑直接使用。

---

## 9. 实施路线与工作拆分

> **v1 范围（2026-12-15 主人拍板）**：P0–P2 全量；P3 留作后续。下面每个工作包可单独交给一个 worker / 一次提交，按编号顺序做，后面的包依赖前面的。

### 9.1 P0 · 规范与声明式骨架

目标：一个声明式插件（工具 + 技能 + 提示词 + 设置 + 前台命令）能安装、审批、使用、停用、卸载，且不改核心文件。

| 编号 | 工作包 | 主要产出 | 验收 |
|---|---|---|---|
| P0-1 | 清单与校验器 | `plugins/manifest.py`、`genie plugin validate`；JSON Schema、路径安全、权限↔贡献一致性、工具 / 技能 / 前缀冲突检测 | 坏包全被拒且报错可读；`core/tests/plugins_manifest_test.py` |
| P0-2 | 注册表与生命周期 | `plugins/registry.py`、`plugins/manager.py`；`registry.json`、安装审批（复用 hub 询问 + 文件哈希）、启停、卸载、坏插件隔离 | 未批准零落盘；停用后贡献全部消失；坏清单不影响启动 |
| P0-3 | 声明式贡献接入 | `plugins/contributions.py` 适配 `Toolbox`（http / python / shell）、`Skills`、`prompts.append/rules`、插件 `settings`、`front.commands`（`o5/quick.py` 前缀泛化） | 示例天气插件：大脑 / 语音可用、`天气：北京` 直通、设置可改、提示词出现段落 |
| P0-4 | 接口与管理页 | `rpc.py` `plugins.*` 方法、`core.status.plugins`、`plugins.push`；设置 › 插件面板（列表 / 安装 / 权限 / 详情 / 卸载）；`plugins` CLI | 设置页可完成安装→使用→停用→卸载全流程 |
| P0-5 | 集成测试 | `core/tests/plugins_e2e.py`（§10 的 1–4、8–10）；仓库 `plugins/com.example.weather/` 示例 | 测试全过，示例通过 `validate` |

退出标准：上述验收全部满足；一个只靠清单的插件在语音和大脑两条路径都可用；`effect: front` 正确处理前台重连。

### 9.2 P1 · 卡片包、主题与内置预置

目标：卡片整套可以打包成插件（Card Pack），主题可插件化，官方预置插件跑通。

| 编号 | 工作包 | 主要产出 | 验收 |
|---|---|---|---|
| P1-1 | 卡片模板与槽位 | `plugins/cards.py` 槽位校验 / 替换（`{{$槽位}}`）；`kind: "card"` 工具；卡片 `actions` 绑定插件工具 + origin 校验 | `weather_show` 返回 `card_id`；按钮回调到插件工具；L2 仍确认 |
| P1-2 | 卡片整套预设 | `contributes.cardSets` → 预设在 设置 › 卡片 › 预设；一键放到桌面 / 集合卡；卸载清理询问；`store` 与用户布局保留 | 专注计时套装可装、可显示、重启恢复、升级不覆盖布局 |
| P1-3 | 插件服务打包 | `contributes.services` → 命名空间 `svc://<namespace>-<name>/`；安装审批含服务命令 / 哈希；更新走 `.next`；审批闸门不绕过 | 服务插件与现有 `services.py` 行为一致；未批准不运行 |
| P1-4 | 主题与 App 联动 | `contributes.theme` 校验；`plugins.push` 主题目录；`Theme.swift` 合并 / 回退；设置 › 形象列表标注插件 | 主题全局生效、停用回退、非法颜色拒绝 |
| P1-5 | 内置预置与目录 | 仓库 `plugins/` 内置加载（只读、可停用、随 App 打包）；首批预置 demo：`com.genie.focus`（纯卡片包）、`com.genie.sysmon`（卡片 + 服务）；资源打包进 App | 内置插件随 App 出现、可停用；预置集合可用 |
| P1-6 | 更新 `.next` 与插件详情页 | 版本更新审批（权限 / 提示词 / 服务 diff）、旧版继续运行、失败回滚；详情页补卡片预设、服务状态、日志 | 升级需批准、拒绝保留旧版、迁移失败回滚 |

退出标准：卡片整套作为插件安装 → 桌面可用 → 按钮回调 → 升级保留用户数据；主题切换全局生效；内置预置包随构建产出（`scripts/build.sh`）。

### 9.3 P2 · 运行时、事件与自动化

目标：代码插件跑在隔离进程里，能订阅事件、跑自动化、访问受控的存储 / 网络 / 密钥。

| 编号 | 工作包 | 主要产出 | 验收 |
|---|---|---|---|
| P2-1 | `plugin-host` 与 SDK | `plugins/runtime.py`、`plugins/host.py`、`sdk/genie_plugin/`；JSON-RPC over stdio、超时、空闲退出、崩溃退避 / 熔断 | 启动 / 调用 / 超时杀进程 / 崩溃重启；core 不中断 |
| P2-2 | `ctx` 能力 | `ctx.storage` / `files` / `settings` / `secrets`（启动验证）/ `cards` / `ask` / `notify` / `tools` / `net`（主机白名单）/ `log` | 白名单外请求被拒；密钥不进日志与 settings；卡片 origin 限制有效 |
| P2-3 | 事件与自动化 | 内部事件总线（`task.finished` 等）、`contributes.events`、`plugins/schedule.py` + `contributes.automations`（静默 / 会议下遵守规则） | 定时 / 事件插件跑通；静默模式只记不弹；24h 稳定性脚本 |
| P2-4 | 更多贡献点 | `prompts.override`（非安全段、diff、优先级）、`plugin.defaults`、`voice`、`appearance`、`ui:settings` 富面板、`connectors` 模板 | 覆盖不压用户编辑；defaults 不覆盖用户值；面板只能改本插件设置 |
| P2-5 | 开发与管理工具 | `genie plugin dev` 热重载、`genie plugin pack`、导出为插件、安全模式（设置 + `GENIE_SAFE_MODE=1`）、自动停用连续失败插件 | 改文件生效；安全模式停全部第三方；导出插件可被重新安装 |

P2-4 进度：已实现——`prompts.override`、插件 `defaults`、`voice`、`appearance`（v1：idleActs），测试 `core/tests/plugins_p24_e2e.py`；`ui:settings` 富面板（沙箱 iframe + `GenieSettings` 桥）与 `connectors` 模板（用户点了才创建），测试 `core/tests/plugins_p24b_e2e.py` 与 `node core/tests/settings_panel_bridge_test.js`。面板 iframe 已在无头 Chrome 中验证沙箱与 CSP，App 的 WKWebView 里尚待人工实机确认。

P2-5 进度：已实现——`genie plugin dev` 热重载、`genie plugin pack`、导出为插件、安全模式（设置 + `GENIE_SAFE_MODE=1`）、连续失败自动停用（见 §6.6、§7.6），示例代码插件 `plugins/com.example.pulse`（工具 `pulse_stats` + `task.finished` 处理 + 每日自动化 + 设置，默认停用），测试 `core/tests/plugins_p25_e2e.py`；§10 对照见 §10 末尾。

退出标准：§10 全部 10 条通过 + 24h 运行测试；一个带工具、事件、自动化的示例插件（可把天气 / 系统状态升级为代码插件）稳定工作。

### 9.4 P3 · 生态（不在本次 v1）

- 官方 prebuilt 包分发（GitHub Releases / 官网下载 + 签名校验）；registry manifest 与一键更新（用户可选自动更新）。
- MCP 服务器贡献 `mcp`、自定义块类型评估、钩子白名单评估、`sandbox-exec` 更强隔离。
- 大脑自己创建 / 修改插件（`plugin_*` 管理工具，需 `ask_user` L2 确认，类似 `tool_create`）。

### 9.5 下一步（从 P0 开始）

1. **P0-1 + P0-2**：先做清单校验器、注册表与生命周期（含安装审批通道）——后面所有包的地基。
2. **P0-3**：接入五个声明式贡献点（tools / skills / prompts / settings / front.commands）。
3. **P0-4**：`plugins.*` RPC 与设置 › 插件面板；**P0-5**：e2e + 仓库示例插件。
4. P0 跑通后按 P1-1 → P1-2 → P1-3 → P1-4 → P1-5 → P1-6 推进卡片包与主题；再进入 P2。
5. 每个工作包一个独立提交（或 worker 工作区）；改完跑 `core/tests/plugins_e2e.py` 与已有 `toolbox_test.py` / `connectors_e2e.py` 防回归。

---

## 10. 验证与验收

`core/tests/plugins_e2e.py`（临时支持目录、假 bridge、假 runtime，不出声不弹窗）至少覆盖：

1. 清单校验：缺权限、重名工具、路径穿越、超大包、坏 JSON、不兼容 `genie` / `apiVersion` 一律拒绝并给出可读错误。
2. 安装审批：未批准不落任何贡献；拒绝后无残留；批准后工具 / 技能 / 提示词 / 设置 / 卡片全部可见，`plugins.push` 触发设置页刷新。
3. 声明式工具：http 工具主机白名单（非白名单主机拒绝并在审批单里不可声明）；python / shell 工具沿用风险分级，L2 走 `ask_user`；输出截断上限。
4. 前台：`front.commands` 前缀命中 O5 `delegate_task` 直接执行；提示词变化触发 `effect: front` 重连；冲突前缀被拒。
5. 卡片包：槽位校验与默认值；`kind: "card"` 工具返回 `card_id`，动作回调到插件工具；预设集合出现在保存卡片并可在桌面显示 / 收边 / 重启恢复；卸载时卡片清理确认逻辑。
6. 主题：非法颜色拒绝；主题出现在 App 目录并持久化；停用插件回退默认主题。
7. 更新：新版本进 `next/` 旧版继续工作；无新权限也需批准（默认）；批准后跑 migrate、失败回滚；新增权限必须重新审批。
8. 停用 / 卸载：贡献完全撤销，工具不存在于 `Registry.definitions()`，技能不可见，服务停止，设置键与主题清理；数据按选择保留或删除。
9. 安全：插件不能 patch / 关闭他人的卡片；`ctx.net` 只能打白名单主机；`ctx.secrets` 值不进日志与 `settings.json`；坏插件不影响 core 启动与工具调用；安全模式停用全部第三方插件。
10. 文档与示例：仓库 `plugins/` 至少一个内置示例插件，`genie plugin validate` 通过。

行为评测集（docs/04 §9）补两条：插件工具被合理调用不抢内置工具；插件来源的内容仍被当作不可信数据处理。

### §10 验收对照（P2-5）

实际测试分在几个文件里（都无头：临时支持目录、假 bridge，不出声、不弹窗）。`core/tests/plugins_p25_e2e.py` 的 `map_checks` 会核对下表引用的小节都还在；`scripts/plugin_acceptance.py` 一次跑完全部套件并按这十条打勾。

| # | 验收项 | 覆盖的测试（文件 · 小节） |
|---|---|---|
| 1 | 清单校验 | `plugins_manifest_test.py`（全文）· `plugins_e2e.py`「1 · 清单校验」；各贡献点的坏清单在 `plugins_p1/p23/p24/p24b_e2e.py` 的「清单校验」小节 |
| 2 | 安装审批 | `plugins_e2e.py`「2 · 安装审批」（未批准零落盘、拒绝无残留、批准后全部可见、`plugins.push`） |
| 3 | 声明式工具 | `plugins_e2e.py`「3 · 声明式工具」（主机白名单、风险分级、L2 走 `ask_user`、输出截断）· `plugins_p2_e2e.py`「P2-2 · ctx.net（主机白名单）」 |
| 4 | 前台 | `plugins_e2e.py`「4 · 前台命令与提示词」（前缀直通、`effect: front` 重连、冲突前缀被拒） |
| 5 | 卡片包 | `plugins_p1_e2e.py`「P1-1 · 卡片模板与槽位」「P1-2 · 卡片整套（预设）」（槽位、`card_id`、动作回调、预设 / 收边 / 恢复、卸载清理） |
| 6 | 主题 | `plugins_p1_e2e.py`「P1-4 · 主题」 |
| 7 | 更新 | `plugins_e2e.py`「更新需要重新批准」· `plugins_p1_e2e.py`「P1-6 · 更新 .next、diff、迁移与回滚」· `plugins_p2_e2e.py`「P2-1 · 更新时的 migrate 钩子」 |
| 8 | 停用 / 卸载 | `plugins_e2e.py`「8 · 停用 / 卸载」· `plugins_p1_e2e.py`「P1-3 · 插件服务」· `plugins_p23_e2e.py`「停用 / 卸载 撤掉定时」 |
| 9 | 安全 | `plugins_p2_e2e.py`「P2-2 · ctx.cards（只能动自己的卡片）」「ctx.net」「ctx.secrets」「坏插件不影响 core 与其他插件」· `plugins_e2e.py`「9 · 坏插件不拖垮核心」· `plugins_p25_e2e.py`「safe mode」「auto-disable」 |
| 10 | 文档与示例 | `plugins_e2e.py`「10 · 内置示例插件全链路」· `plugins_p25_e2e.py`「example code plugin」（`plugins/` 下全部内置插件通过 `validate`，`com.example.pulse` 工具 / 事件 / 自动化 / 设置跑通） |

```bash
core/.venv/bin/python scripts/plugin_acceptance.py               # 全部插件测试套件 + 十条对照
core/.venv/bin/python scripts/plugin_acceptance.py --soak 60s    # 再加一次 60 秒稳定性冒烟（示例插件 + 每 20 秒杀一次进程）
core/.venv/bin/python scripts/plugin_soak.py --example           # 24h 验收（§9.3 退出标准），单独跑；加 --chaos 600 同时每 10 分钟杀一次进程
```

尚待：24h 运行测试（命令如上，没有在开发机上跑）；设置面板 iframe 在 App 的 WKWebView 里的人工实机确认（P2-4b 遗留）。

---

## 11. 决策记录与默认执行

| # | 问题 | 结论 / 默认执行 | 状态 |
|---|---|---|---|
| 1 | v1 做到哪一步 | **P0–P2 全量**（2026-12-15 主人拍板，item 19） | ✅ 已定 |
| 2 | 代码插件语言 | v1 运行时只支持 Python（复用内置解释器，和现有自定义 python 工具一致），不做 JS 运行时 | 默认执行（如需 JS 以后再议） |
| 3 | 提示词可改程度 | v1 先只允许**追加片段 + 插件约定 + 卡片 / 工具 / 技能**；`prompts.override` 按 P2 做且只限非安全段，用户自己改过的提示词永远优先 | 默认执行 |
| 4 | 预置插件怎么发 | 内置一批卡片包随 App 打包（仓库 `plugins/`，只读、可停用、跟版本走）；官方可下载 `.genieplugin` 包之后再做（P3） | 默认执行 |
| 5 | 插件商店 / 远程安装 | P0–P2 只支持本地 `.genieplugin` 文件 / 文件夹 + 内置；registry / 一键安装放 P3 | 默认执行 |
| 6 | 命名与位置 | 文档 `docs/11-Plugins.md`；设置页「插件」；核心 `core/genie_core/plugins/`；支持目录 `Support/plugins/` | 默认执行（已落盘） |

以上 2–6 项按默认建议推进、不阻塞开工；主人若想改，随时在 item 19 说一声即可调整文档与实现。

---

## 附录 A · 贡献点与权限速查

| 贡献点 | 阶段 | 权限 | 产物 |
|---|---|---|---|
| `contributes.tools` | ★ P0 | `tools` + `exec:*` / `network:*` / `cards` | 工具（大脑 / 前台） |
| `contributes.front.commands` | ★ P0 | `front` | O5 命令前缀 |
| `contributes.skills` | ★ P0 | `skills` | 技能（brain / front） |
| `contributes.prompts.append` / `rules` | ★ P0 | `prompts:append`（+`front` 用于前台目标） | 提示词片段 / 约定 |
| `contributes.prompts.override` | ◐ P2 | `prompts:override` | 提示词段替换 |
| `contributes.settings` / `defaults` | ★ P0 / ◐ P2 | `settings` / `settings:defaults` | 插件设置表单 |
| `contributes.cards` | ◐ P1 | `cards` | 卡片模板（槽位） |
| `contributes.cardSets` | ◐ P1 | `cards` | 预设卡片 / 集合 |
| `contributes.theme` | ◐ P1 | `theme` | 配色主题 |
| `contributes.services` | ◐ P1 | `services` | 卡片服务（svc://） |
| `contributes.voice` / `appearance` | ○ P2 | `voice` / `appearance` | 音色 / 视觉资产 |
| `contributes.events` | ○ P2 | `events:<topic>` | 事件处理 |
| `contributes.automations` | ○ P2 | `automations` | 定时 / 条件动作 |
| `contributes.connectors` | ◐ P2 | `connectors` | 连接器模板（用户点「添加」才创建） |
| `contributes.ui` 富面板 | ◐ P2 | `ui:settings` | 设置页沙箱 iframe + `GenieSettings` 桥 |
| `contributes.mcp` | ○ P3 | `mcp` | 导入 MCP 工具 |

## 附录 B · 与现有扩展机制的关系

| 现有能力 | 插件系统里的位置 |
|---|---|
| 自定义工具 `tools/*.json`（python / shell / http） | 保持原样；插件工具走同一执行器，多了包内文件与 `card` 类型；可「导出为插件」。 |
| 技能 `skills/<name>/SKILL.md` | 保持原样；插件技能是只读内置来源，来源标 `plugin:<id>`。 |
| 设置页改提示词 / 约定 | 保持原样且优先级最高；插件只能追加或（P2）覆盖到用户编辑之前。 |
| 保存的卡片 / 卡片集合 / 重启恢复 / `store` | 卡片套装的落地点：预设就是带 `origin` 的保存卡片与集合，复用全部现有行为。 |
| 卡片服务 `services.py` + `svc://` | 插件 `contributes.services` 的运行时；审批、`.next`、健康检查、空闲停止全部复用。 |
| 连接器 + 连接器审批 / 通知卡 / 飞书 | 插件审批复用询问通道；`ctx.notify` / `ctx.connectors` 走同一 hub。 |
| 密钥库（钥匙串 + Touch ID） | 插件密钥命名空间 + 共享条目访问验证。 |
| 主题 / 音色（App 侧） | 插件以数据形式注册新条目，App 只认校验后的清单，不执行插件代码。 |
| MCP 桥（Genie → 别的 AI） | 不变；P3 再反向支持插件消费 MCP 服务器。 |
