[← 返回演示首页](../../README.zh-CN.md#演示) · [English](en/connector.md)　·　[下一段　表情与动作 →](expressions.md)

# 连接其他 AI 与服务　00:12

本地服务把进度推到桌面。点「导出原图」，选择会传回服务，处理结果再写回同一张卡。

https://github.com/user-attachments/assets/f0d0c9ab-fac4-40c7-8972-ca5fab8e5698

本片用本机示例服务 Frame Lab 发送演示数据。卡片经 `POST /v1/card` 创建和更新，按钮触发的 `card_action` 由服务通过 `GET /v1/inbox` 读回。画面中的渲染任务和进度为示例，没有调用第三方 AI 或导出真实照片。
