# Genie 卡片：怎么做（给 AI 看）

卡片是用户桌面上的一张毛玻璃小窗。用 `genie_show`（MCP）或 `POST /v1/card` 显示。它可以只是一段要读的内容，也可以是一个
**会自己更新的小应用**：卡片里的数据源由 Genie 定时去取，卡片里的代码可以访问这台 Mac 上的服务，还可以带上 Genie 帮你托管的后端服务。

## 1. 两种卡片

| | 什么时候 | 去哪 |
|---|---|---|
| 要读的 | 只有 markdown，或只有文字 / 表格 / 列表这类静态块 | 进「通知」卡，成为其中一条 |
| 自己一张 | 有按钮 / 输入框 / 清单 / canvas，或有 `sources`、`services`，或 `dock: "stay"`，或 `standalone: true` | 桌面上单独一张 |

想让它单独一张留在桌面上（看板、进度），就写 `dock: "stay"`（或 `standalone: true`）——否则静态内容会进「通知」卡。
markdown 会照常排版：标题、列表（可嵌套、`- [ ]` 任务）、表格、代码块、引用、链接都能显示。

## 2. 显示、更新、检查

- `genie_show({card, id, quiet, alert, standalone})`
  - **`id`**：你自己起的名字（比如 `"build-dashboard"`）。同一个 `id` 再发一次 = **原地更新那张卡**，不会多出一张。
  - 第一次显示会从屏幕边上弹出来；之后同一 `id` 的更新**不会**再弹出（`alert: true` 才弹，`quiet: true` 永远不弹）。
- 单独的卡片显示后约 2 秒，`genie_show` 会回报它的状态：画出来没有、里面的报错、本机请求成功 / 失败几次、每个数据源通不通。
  **有问题就照着改，再用同一个 `id` 发一次。**
- `genie_card_status({id, snapshot: true})`：任何时候查一张卡的状态，`snapshot` 附一张卡片截图——你看得到它实际长什么样。

## 3. spec 结构

```json
{"kind": "panel", "title": "构建状态", "sigil": "chart", "tone": "neutral",
 "dock": "tuck", "tuck_after": 8, "style": {"width": 420},
 "sources": {...}, "services": [...], "store": {...},
 "blocks": [ ... 最多 12 块 ... ]}
```
- `kind`：`glimpse`（窄）· `panel`（默认）· `canvas`（宽）· `stage`（大）· `widget`（无边框小控件，常驻）。
- `dock`：`tuck`（默认：展示 `tuck_after` 秒后收进屏幕边，悬停弹出；**收起时照样在更新**）· `stay`（常驻）· `discard`（到点关闭）。
- `tone`：`neutral` / `ok` / `warn` / `danger`。`sigil`：spark chart doc code link file check alert clock search mail user window task stack。
- `style`：`width` `height` `max_height` `scroll` `background` `accent`… 用户也可以自己拖边改大小，内容会自己重排、放不下就滚动。

### 内容块

| 块 | 属性 |
|---|---|
| `heading` | `text` |
| `text` | `md`：markdown（标题、列表、表格、代码块、引用、粗体、链接） |
| `metric` | `label` `value` `unit` `delta` `trend: up\|down` `spark: [数字…]` |
| `kv` | `items: [{k, v}]`（也可以 `{名字: 值}` 或 `[[名字, 值]]`） |
| `list` | `items: [文字…]` `ordered` |
| `table` | `columns: [...]` `rows: [[...]]`；`rows` 也可以是对象数组 `[{name, state}…]`（按 `columns` 的名字取，或直接用对象的键当列） `max_rows` |
| `chart` | `mark: bar\|line\|area\|pie` `x`（字段名，默认 x）`y`（默认 y）`data: [{x, y}…]`（也可以 `[[x, y]…]`、`{x: y}`；`"82%"` 这样的字符串也算数）`height` |
| `progress` | `value`（0–1，或 0–100，或 `"37%"`，或配 `max`）`label`（写了就在条上方显示名字和百分比） |
| `steps` | `items: [{label, state: done\|active\|failed\|todo}]`（也可以直接是文字） |
| `callout` / `quote` | `text` `tone` |
| `code` / `diff` | `text` / `before` `after` |
| `image` | `src`（https / data: / 本机服务的图） |
| `link` / `file` | `url` `title` / `path` |
| `input` | `field: text\|textarea\|date\|choice` `name` `label` `options` |
| `checklist` | `items: [{text, done}]` |
| `actions` | `items: [{label, say\|open\|copy\|…}]`，`chips: false` 时画在卡片里 |
| `stack` / `columns` | `blocks: [...]` |
| `canvas` | `html` `height` —— 完整 HTML+CSS+JS，见第 5 节 |

## 4. 实时数据：`sources`（不用写代码）

```json
"sources": {
  "stats": {"url": "http://127.0.0.1:8000/stats", "every": 5},
  "logs":  {"url": "svc://my-dashboard/events", "stream": true}
}
```
- Genie（App 本身，不是卡片里的网页）按 `every` 秒去取（最少 1 秒，默认 5）；卡片收在屏幕边上时也照样取。
  `stream: true` 是服务器推送事件（SSE，`text/event-stream`），每条事件立刻送到卡片。
- 只能是这台 Mac 上的地址：`http://127.0.0.1:端口`、`http://localhost:端口`，或 `svc://服务名/路径`（第 6 节）。
  可选 `method` `headers` `body`（POST 时）、`path`（只取 JSON 里的一段，比如 `"data.items"`）。
- 返回 JSON 就按 JSON 用，否则是文本。
- **任何块的任何字符串里**写 `{{名字.路径}}` 就显示那个值（名字、键可以是中文），数据一到只重画用到它的块：
  `{"type": "metric", "label": "在线", "value": "{{stats.online}}"}`；
  整个字段只有一个模板时直接换成值本身：`{"type": "chart", "data": "{{stats.history}}"}`、`{"type": "table", "rows": "{{stats.rows}}"}`。
- 卡片标题旁边有个小点：收到数据闪一下，取不到变成琥珀色（鼠标停上去看原因）；`genie_show` / `genie_card_status` 也会告诉你哪个源出错。

## 5. canvas：卡片里的小网页

- 完整 HTML / CSS / JS，跑在沙箱里。背景保持透明；可用 CSS 变量 `--ion --tide --orchid --ember --fg --fg2 --fg3 --line --fill2` 配色。
- **网络**：普通的 `fetch()` 只能访问本机（`http://127.0.0.1:端口`、`http://localhost:端口`、`svc://服务名/路径`），由 Genie 代发（不需要 CORS），
  10 秒超时，响应 ≤200KB、按文本返回。**外网、WebSocket、EventSource、XHR、`<script src>`（CDN 库）都会被拒绝**——
  要实时推送就用 `sources` 的 `stream: true`，再在 canvas 里 `Genie.on('data', …)` 接收；图表自己用 SVG / canvas 画。
- `Genie.data` / `Genie.on('data', (name, value) => …)`：卡片 `sources` 的最新值，每来一次调用一次。
- `Genie.store.get(key, 默认值)` / `.set(key, value)` / `.remove(key)` / `.all()`：这张卡自己的小存储，**跟着卡片保存，重启后还在**。
  （浏览器的 localStorage / cookie 在沙箱里用不了。）
- `Genie.send({...})`：把一个事件交给 Genie 的大脑（比如“用户点了重试”）。
- `Genie.services` / `Genie.api("服务名")`：托管服务的地址。
- 自己轮询时 `setInterval` 不要快于 1 秒；请求失败要在卡片里显示出来（别一直停在“加载中”）。
- 报错（`console.error`、未捕获的异常、被拒的请求）会自动回报给你。
- **高度跟着内容走**：不写 `height` 时 canvas 跟内容一样高；写了 `height` 就是起始 / 最小高度，内容更高时自己长高（最多 1200），
  列表变长不会被截掉。要固定高度（内容在里面滚动）写 `fit: false`。别用 `100vh` 撑满再加 padding。

## 6. 服务：卡片自带后端（`genie_service`）

卡片需要的接口这台 Mac 上还没有？写一个，交给 Genie 托管：
```json
genie_service({"action": "create", "name": "visit-counter", "title": "访问计数",
  "files": {"server.py": "...标准库写的 HTTP 服务，监听 os.environ['PORT']..."},
  "cmd": "python3 server.py", "health": "/health"})
```
- Genie 分配端口（环境变量 `PORT`，并有 `HOST=127.0.0.1`；只能监听 127.0.0.1），在 `~/Library/Application Support/OpenGenie/services/<name>/` 里运行，
  日志留着，崩了自动重启；**用户第一次（以及代码改了以后）要在桌面上点“允许”才会运行**。
- 卡片里用 `svc://visit-counter/路径` 访问它（`sources` 的 `url`、canvas 的 `fetch`、`<img src>` 都行）——端口变了也不用改卡片。
  卡片 spec 里写 `"services": ["visit-counter"]`：有用到它的卡片在桌面上时它才运行（刚建好时也会先跑一阵，方便你测试），
  没有卡片用了一会儿（默认 10 分钟）就停掉；重启后卡片恢复回来，会把它重新带起来。
- `genie_service({"action": "status" | "logs" | "restart" | "stop" | "delete", "name": ...})`：看状态、看日志排错、重启、停掉、删除。
- `update`（改文件 / 命令）要用户再确认一次：用户看到的是**改了什么**（diff）；在他点「允许」之前，**之前的版本照常运行**，卡片不断。
  `genie_service` 最多等约 90 秒就回答你；用户还没回答时状态里会写 `update: waiting_approval`，他之后点了允许，新版本会自动换上——
  不用重发。只改了 `title` / `health`、代码没变的，不用再确认。
- Python 用标准库（`http.server`）最省事；也可以用这台 Mac 上装了的 node 等（命令在用户的登录 shell 里跑）。

## 7. 例子

**不写代码的实时指标**（本机已有接口 `GET /stats` → `{"online": 12, "history": [{"x":"10:00","y":8}, …]}`）：
```json
{"id": "online", "card": {"kind": "panel", "title": "在线人数", "sigil": "chart", "dock": "stay",
  "sources": {"s": {"url": "http://127.0.0.1:8000/stats", "every": 5}},
  "blocks": [{"type": "metric", "label": "现在", "value": "{{s.online}}", "unit": "人"},
             {"type": "chart", "mark": "area", "data": "{{s.history}}"}]}}
```

**带后端的小应用**：先 `genie_service` 建好 `visit-counter`（`GET /count` → `{"n": 41}`，`POST /hit` 加一），再
```json
{"id": "visits", "card": {"kind": "glimpse", "title": "访问计数", "services": ["visit-counter"],
  "sources": {"c": {"url": "svc://visit-counter/count", "every": 2}},
  "blocks": [{"type": "metric", "label": "/visit", "value": "{{c.n}}"},
             {"type": "canvas", "height": 44, "html": "<button id=b>+1</button><script>b.onclick=()=>fetch('svc://visit-counter/hit',{method:'POST'}).catch(e=>console.error(e))</script>"}]}}
```
然后看 `genie_show` 回报的状态；不对就 `genie_card_status({id: "visits", snapshot: true})` 看截图和报错，`genie_service({action: "logs"})` 看服务日志。
