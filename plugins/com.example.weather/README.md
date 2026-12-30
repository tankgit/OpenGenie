# 天气助手（示例插件）

OpenGenie 插件系统（docs/11）P0 的示例：一个只靠清单的声明式插件。

- **工具** `weather_now`：HTTP 查询天气，前台和大脑都能用（L0 只读）。
- **语音命令** `天气：北京`：O5 直接执行，不经过大脑；不说城市就查设置里的默认城市。
- **技能** `forecast`：给大脑看的「怎么报天气」。
- **提示词**：给前台加一句「问天气用工具，不要猜」，给大脑加一段说明；**约定**：报天气要说明数据来源。
- **设置**：温度单位、默认城市（设置 › 插件 › 天气助手）。

> `api.weather.example` 是示意用的虚构域名（`.example` 不会解析），这个插件装上后工具会报「请求失败」。
> 把 `url` 换成真实的天气接口、并在 `permissions` 里写上对应的 `network:<主机>` 就能真的用。
> 自动化测试（`core/tests/plugins_e2e.py`）会把这个域名指向本机的假天气服务。

检查：`cd core && .venv/bin/python -m genie_core plugin validate ../plugins/com.example.weather`
