# Changelog

本项目的所有重要变更记录于此文件。

格式参考 [Keep a Changelog](https://keepachangelog.com/zh-CN/1.1.0/)，版本号遵循语义化版本。

## [Unreleased]

## [1.10.1] - 2027-01-01

### Fixed

- 修复 WebUI 签到配置仍显示旧“签到成功/今日已签到”模板的问题：启动时和读取配置时统一迁移为“打卡”短文案。
- 修复用户修改昵称后统计表仍显示旧昵称的问题：礼物/签到账本收到新的用户事件时同步更新该 UID 的历史记录昵称。
- 礼物账本与签到账本的排行榜、用户列表、最近记录使用最新昵称。

### Changed

- 补充 `normalize_checkin_template()`，供运行时、启动配置和 WebUI 读取共用。

## [1.10.0] - 2027-01-01

### Added

- 签到灯牌门槛：默认要求佩戴当前主播粉丝勋章（灯牌）且等级 ≥1；可通过 `checkin.require_medal`、`checkin.medal_min_level` 配置。
- 解析 `INTERACT_WORD` / `INTERACT_WORD_V2` 的粉丝勋章目标 UID 与等级，以及 `DANMU_MSG` 的灯牌信息。
- 新增 `MESSAGEBOX_USER_GAIN_MEDAL` 事件：用户在直播间获得主播粉丝勋章时直接签到。
- 开通大航海、投喂粉丝团灯牌礼物时直接签到。
- 无灯牌用户发送 `#签到` 回复点亮提示但不记录签到。
- 签到记录来源新增 `medal_join`（灯牌加入）。

### Changed

- 自动签到由“所有观众”改为“满足本直播间灯牌条件的观众”。
- 未满足灯牌条件时，进房自动签到静默不记录。

## [1.9.1] - 2027-01-01

### Fixed

- 签到回复弹幕改为短文案并避开“签到”敏感词，默认改为“打卡成功！连签X天，累计Y天 / 今日已打卡，连签X天，累计Y天”。
- 旧配置中含“签到”的回复模板自动迁移/替换为“打卡”，避免被 B 站直播弹幕过滤。
- `{today}` 变量值改为“已打卡 / 未打卡”；`#签到榜` 输出改为“打卡榜”。
- 默认回复控制在 20 字以内，降低长度被截断风险。

## [1.9.0] - 2027-01-01

### Added

- 直播间签到系统（按房间独立）：进入直播间自动签到 + 弹幕 `#签到`。
- 每天 04:00（Asia/Shanghai）切换签到自然日；记录今日/连签/累计。
- 弹幕 `#签到榜`：当前房间排行榜，累计签到天数优先、连签次级。
- WebUI「签到」页：配置、房间筛选、统计卡片、排行榜、签到记录。
- WebUI 管理员补签（最近 7 个自然日）与重置指定用户签到记录（二次确认）。
- 新增 `checkin_ledger.py` 与 `checkins.db`。
- 新增 `GET /checkin/overview`、`POST /checkin/backfill`、`POST /checkin/reset`。
- 新增 `checkin` 配置组与回复模板。
- 新增 `tests/test_checkin_ledger.py`。

### Changed

- 自动签到所有观众进房触发；当天首次成功回复，重复进房静默。
- `#签到` 任何时候都回复今日状态；`#签到榜` 只统计当前直播间。

## [1.8.6] - 2026-12-31

### Added

- 礼物统计按直播间拆分：WebUI「礼物」页新增房间下拉与「房间收入」明细表（礼物收入、盲盒成本、净盈亏、盲盒次数、记录数）。
- 支持「全部房间」与单个直播间切换，房间明细行可点击筛选。
- 账本新增 `room_summary()`，按房间分组汇总；`users()` 支持按 UID 过滤。
- `/biliwelcome gift`、`/biliwelcome gifts` 支持 `room=房间号` 参数。
- 直播间内 `#礼物`、`#礼物榜` 仅统计当前直播间。

### Fixed

- 修复 WebUI 礼物页默认混合全部直播间、无法查看单房间收入的问题。
- 修复 `room_id=0`（未关联房间）被当成未过滤的问题。
- 修复礼物页用户筛选未应用到用户列表的问题。

### Changed

- WebUI 首次进入礼物页默认选中第一个配置房间；仍可手动切换「全部房间」。
- 历史礼物记录保留，缺失房间号的记录归入「未关联房间」。

## [1.8.5] - 2026-12-21

### Changed

- 统一盈亏文案：盈利显示「赚x.xx元」，亏损显示「亏x.xx元」，零盈亏显示「不赚不亏」。
- 覆盖盲盒感谢、礼物价值播报、WebUI 账本、`#礼物`/`#礼物榜` 查询。

## [1.8.4] - 2026-12-21

### Added

- UID 定制欢迎：进房/大航海进房时优先匹配指定 UID 的专属欢迎模板。
- WebUI「欢迎」页新增 UID 规则卡片编辑器：添加/删除/编辑/保存。
- 新增 `GET /uid-welcome` 与 `POST /uid-welcome/save` 接口。
- 新增 `uid_welcome.py`：规则解析、序列化、UID 匹配与校验。
- 配置新增 `welcome.uid_welcome_enabled`、`welcome.uid_templates`。

### Changed

- UID 定制模板优先于普通欢迎和大航海模板，只发送一条欢迎消息。

## [1.8.3] - 2026-12-17

### Added

- WebUI 关键词回复可视化编辑器：规则卡片、添加/删除、关键词、回复模板、包含/精确匹配方式。
- 新增 `GET /keywords` 与 `POST /keywords/save` 接口，支持规则校验、结构化读写与持久化。
- 新增 `group_keyword_rules`、`serialize_keyword_rules` 规则转换函数。

### Changed

- 插件作者更新为 `HyperTide-Plugin`（元数据、注册信息、LICENSE、README 同步）。
- 关键词页不再暴露原始多行文本输入框，改由规则卡片编辑；底层仍保持 `keyword_reply.rules` 兼容格式。

## [1.8.2] - 2026-12-10

### Fixed

- 修复 1.8.1 将礼物金额按 `10 = 1 元` 换算导致的 100 倍膨胀。
- B 站直播协议字段 `price`、`total_coin`、`original_gift_price`、`gift_tip_price` 单位为金瓜子，恢复按 `1000 金瓜子 = 1 元` 换算。
- 恢复 `LiveEvent.price`、批量感谢、盲盒成本/净盈亏、WebUI 账本、`#礼物` 查询的金额显示。
- 账本保存的原始协议值不变，升级后历史记录同步恢复正常显示。

### Changed

- README 明确区分协议金瓜子与充值侧电池：协议字段按 1000/元，电池展示按 10/元，二者不可混用。

## [1.8.1] - 2026-12-10

### Fixed

- 修正 B 站礼物金额单位：礼物值按电池计算，`10 电池 = 1 元`，不再按 `1000 = 1 元` 换算。（该换算导致 100 倍膨胀，已在 1.8.2 回退为协议金瓜子 1000/元）
- 修复礼物价值、盲盒成本、净盈亏、批量感谢、WebUI 账本、`#礼物` 查询中的金额放大 100 倍问题。
- `LiveEvent.price`、`gift_notify.min_value`、`thanks.gift_min_price`、`send` 汇总统一按元展示。
- 账本历史记录保存的原始电池值无需迁移，升级后展示自动按 10 电池/元换算。

## [1.8.0] - 2026-12-09

### Added

- 礼物批量聚合：同一用户/同一礼物在 `send.gift_batch_window`（默认 3 秒）内连续赠送时，累计数量与金额，窗口结束后发送一条统计感谢。
- 支持同一 `batch_combo_id` 与无 `batch_combo_id` 的连续赠送聚合。
- 新增 `send.gift_batch_window` 配置项。
- 聚合消息使用总数量、总价值、盲盒总成本与净盈亏渲染。

### Fixed

- 修复礼物感谢未累计数量/金额的问题。
- 修复账本批次更新覆盖原数量/金额的问题，改为批次内数量、价值、盲盒成本、净盈亏求和。
- 修复同一批次只记录最后一次赠送、导致统计偏小的问题。

### Changed

- 礼物消息改为聚合窗口结束后统一发送，避免连击过程中逐条刷屏。
- 房间停止时取消所有待发送的礼物聚合任务。

## [1.7.2] - 2026-12-09

### Fixed

- 修复同一礼物批次同时触发“普通感谢”和“价值播报”导致的重复弹幕。
- 礼物消息统一为单一路径：`gift_notify` 开启时替代普通礼物感谢，只发送一条价值播报；关闭时只发送礼物感谢。
- 两条路径统一使用 `last_gift_batch` 去重，移除独立的 `last_gift_notify`。
- 旧礼物/盲盒模板不含价值占位符时自动追加：普通礼物 `（¥{value}）`，盲盒 `（{net_text}）`。
- 新增强制价值模板逻辑，覆盖 `{value}`、`{value_coin}`、`{net}`、`{net_abs}`、`{net_text}`、`{box_cost}`。

### Changed

- `gift_notify` 开启后不再与普通礼物感谢同时发送，避免重复。
- 更新 `gift_notify` 配置说明与 README。

## [1.7.1] - 2026-12-04

### Fixed

- 盲盒礼物价值改为优先使用 `BlindGift.gift_tip_price`（爆出礼物价格），不再把 `original_gift_price`（盲盒成本）或可能为 0 的 `total_coin` 当作真实价值。
- 兼容 `SEND_GIFT` JSON 与 `SEND_GIFT_V2` protobuf 的 `gift_tip_price` 字段。
- 礼物价值回退顺序：`gift_tip_price` → `price` → `discount_price` → `total_coin` / `combo_total_coin`。
- 账本 `unit_price` 字段在盲盒场景下记录爆出礼物单价，便于核对真实价值。

## [1.7.0] - 2026-12-03

### Added

- 弹幕查询指令：`#礼物`、`#盲盒`、`#记录`、`#礼物榜`，支持前缀与冷却配置。
- 主播/管理员可通过 `#礼物 UID/昵称` 查询指定用户。
- 礼物价值实时播报：`gift_notify` 独立开关、最低价值阈值、普通/盲盒模板。
- 盲盒感谢/播报模板新增 `{value}`、`{box_cost}`、`{net}`、`{net_abs}`、`{net_text}`、`{result}` 变量，直接显示“赚/亏”金额。
- 默认普通礼物感谢模板带 `{value}`，默认盲盒感谢模板带 `{net_text}`。
- WebUI「礼物」页新增播报模板配置；「关键词」页新增弹幕查询指令配置。

### Changed

- 弹幕命令与关键词回复共用同一 `DANMU_MSG` 事件流；未开启关键词时仅处理命令前缀消息。

## [1.6.0] - 2026-12-03

### Added

- 礼物计费与盲盒账本（SQLite）。
- 记录房间、用户、礼物、数量、总价值、盲盒名称/单价/成本、净盈亏。
- 盲盒 `BlindGift` protobuf 字段解析（`SEND_GIFT_V2`）及 JSON `blind_gift` 兼容。
- 同一 `batch_combo_id` 批次更新原记录，避免重复计费。
- WebUI 新增「礼物」页：按用户/房间/时间查询，展示总价值、盲盒成本、净盈亏、用户排行与最近记录。
- 指令 `/biliwelcome gift [UID/昵称]`、`/biliwelcome gifts`。
- 新增 `gift_ledger.py` 与账本单元测试。

### Changed

- 礼物/上舰事件在感谢开关关闭时仍会写入账本。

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
