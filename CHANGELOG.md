# Changelog

本项目的所有重要变更记录于此文件。

格式参考 [Keep a Changelog](https://keepachangelog.com/zh-CN/1.1.0/)，版本号遵循语义化版本。

## [Unreleased]

## [1.5.0] - 2026-11-28

### Added

- 关键词回复：监听弹幕内容，命中规则后发送固定模板。
- 规则支持多关键词、包含匹配、`=` 前缀精确匹配、长关键词优先。
- 同一用户同一规则冷却，默认 30 秒。
- 关键词模板变量：`{uname}`、`{uid}`、`{keyword}`、`{text}`、`{room_id}`、`{time}`。
- WebUI 新增「关键词」配置页。
- `DANMU_MSG` 事件解析与关键词统计。

### Changed

- `/`、`#`、`＃` 开头的指令消息不参与关键词回复，避免指令冲突。

## [1.4.0] - 2026-11-27

### Added

- 直播间开播状态轮询：按 `connection.live_check_interval` 检测 `live_status`。
- 开播自动进入：`live_status=1` 时建立该房间弹幕 WebSocket。
- 下播/未开播自动退出：`live_status=0` 时关闭该房间弹幕连接并进入等待开播状态。
- WebUI 房间卡片显示「直播中 / 等待开播 / 未开播」。
- 全局配置新增 `connection.live_check_interval`，默认 60 秒，最小 15 秒。

### Changed

- 房间启动流程拆分为「启动监听守护任务」与「按开播状态建立/关闭 LiveClient」。
- `/biliwelcome status` 增加「等待开播」状态展示。

## [1.3.2] - 2026-11-27

### Fixed

- 修复测试页「使用 AI 生成」及房间模板开关文字被通用开关监听器改写为“开启/关闭”的问题。
- 通用开关自动标签仅作用于 `_conf_schema.json` 生成的布尔字段。

## [1.3.1] - 2026-11-27

### Added

- 测试页新增「使用 AI 生成」开关，支持 AI 生成后真实发送到指定直播间。
- 测试接口返回 `ai` 标记、生成文本和发送结果。

### Changed

- AI 生成失败时测试链路直接返回错误，不静默回退模板；正式欢迎流程仍保留模板回退。

## [1.3.0] - 2026-11-27

### Added

- AI 欢迎语支持两种接入方式：
  - AstrBot 对话模型提供商
  - 自定义 OpenAI 兼容 API（Base URL、API Key、模型、temperature、max_tokens、timeout）
- AI 配置新增 `mode`、`base_url`、`api_key`、`model`、`temperature`、`max_tokens`。
- WebUI 新增 AI 生成测试（不发送到直播间）。
- `POST /ai/test` 接口。

### Security

- `api_key` 使用 secret 配置项，WebUI 不回显，留空保持原值。

## [1.2.1] - 2026-11-27

### Fixed

- 修复插件视图 sandbox iframe 中 `window.confirm()` 被拦截导致删除按钮无响应的问题。
- 删除房间改为页面内二次确认弹窗。

## [1.2.0] - 2026-11-27

### Added

- 多直播间支持：单账号并发监听多个 B 站直播间。
- 新增 `rooms.json` 房间配置存储。
- 每房间独立的房间号、主播 UID、启停、统计、冷却、最近事件。
- 每房间可覆盖欢迎/感谢/AI 配置。
- WebUI 房间管理：添加、删除、启停、模板编辑。
- 新增接口：`/rooms`、`/rooms/add`、`/rooms/update`、`/rooms/remove`、`/rooms/control`、`/rooms/config`、`/rooms/config/save`。
- 旧单房间配置自动迁移。

### Changed

- 发送队列改为携带房间上下文，使用共享账号级发送限流。
- 指令支持指定房间或 `all`。

## [1.1.1] - 2026-11-27

### Fixed

- 修复插件 Web API 路由前缀多一层 `/page` 导致扫码等接口 404 的问题。
- 统一 WebUI bridge endpoint 与 `/<plugin_name>` 路由前缀。

## [1.1.0] - 2026-11-27

### Added

- AstrBot 插件可视化视图「B站欢迎配置」。
- 扫码登录、运行概览、配置保存、测试发送。
- 主播 UID 反查直播间号。
- `POST /login/start`、`GET /login/poll`、`POST /resolve-uid` 等 Web API。

## [1.0.0] - 2026-11-27

### Added

- 首次发布。
- 单直播间进房欢迎。
- 关注、分享、礼物、上舰、点赞感谢。
- 模板变量、冷却、去重、发送队列、dry-run。
- 扫码登录、WebSocket 重连、WBI 签名、protobuf 事件解码。
- `/biliwelcome` 指令集。
