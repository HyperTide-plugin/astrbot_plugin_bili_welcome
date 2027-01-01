# astrbot_plugin_bili_welcome

AstrBot 多直播间运营插件，面向 B 站直播间提供进房欢迎、互动感谢、模板化文案、AI 欢迎语和开播状态联动。

作者：HyperTide-Plugin

- 适配 AstrBot `>=4.16,<5`
- 单账号多直播间
- 每房间独立模板与运行状态
- WebUI 可视化管理
- 支持扫码登录与自定义 OpenAI 兼容模型

---

## 概述

插件以 AstrBot `Star` 插件形式运行，在插件进程内维护一条或多条 B 站直播间 WebSocket 长连接，并将直播事件归一化为统一事件模型后执行欢迎/感谢策略。

同一 B 站账号可同时服务多个直播间；每个直播间拥有独立的连接、开播检测、冷却表、统计与模板覆盖，互不阻塞。

## 核心能力

### 直播间会话

- 一个账号并发监听多个直播间
- 每个房间独立 `LiveClient`、心跳、重连、开播检测任务
- 单房间异常不影响其他房间
- 旧版单房间配置自动迁移为 `rooms.json`

### 事件处理

- 进房欢迎
- 关注、分享、礼物、上舰/大航海、点赞感谢
- 大航海专属欢迎模板（舰长/提督/总督）
- 按用户冷却
- 同批次礼物去重
- 自身账号事件过滤
- 关键词命中后回复固定模板
- 礼物计费与盲盒个人盈亏统计

### 文案与模板

- 模板变量：`{uname}`、`{uid}`、`{room_id}`、`{guard}`、`{up_name}`、`{gift_name}`、`{gift_num}`、`{price}`、`{time}`
- 普通欢迎支持多行模板随机选择
- 每房间可覆盖欢迎/感谢/AI 配置，未覆盖字段继承全局默认
- 发送前统一清洗、去换行、按字符数截断

### 关键词回复

WebUI「关键词」页开启后，插件会监听弹幕内容并匹配规则，命中后发送固定模板。

「关键词」页提供可视化规则编辑器：点击「添加规则」填写关键词、回复模板和匹配方式，支持逐条删除与保存，无需手写规则文本。底层仍使用相同的多行规则格式，便于在 AstrBot 内置配置页维护。

规则格式（一行一条）：

```text
你好,哈喽 => 你好呀 {uname}
=打卡 => 打卡成功，连续打卡请到后台查看
晚安 => 晚安，明天见~
```

- 逗号分隔多个关键词，命中任意一个即可
- 关键词以 `=` 开头表示**精确匹配**，否则为**包含匹配**
- 长关键词优先匹配，避免短词抢占
- 以 `/`、`#` 开头的指令消息会跳过，不参与关键词回复
- 同一用户命中同一规则后按 `keyword_reply.cooldown` 冷却（默认 30 秒）
- 支持变量：`{uname}`、`{uid}`、`{keyword}`、`{text}`、`{room_id}`、`{time}`

关键词支持全局默认 + 单直播间独立配置：

- 「关键词」页顶部下拉选择「全局默认」或某个直播间；选项会标注「独立 / 继承」
- 页面顶部有醒目的作用域横幅：蓝色表示全局默认，绿色表示房间独立配置，橙色表示房间当前继承全局
- 全局默认作用于未单独配置的房间
- 选中直播间后保存，会把开关、冷却和规则写入该房间的 `overrides.keyword_reply`
- 点击「恢复继承全局」可删除该房间独立关键词配置
- 每个房间的规则只在对应直播间生效，并按各自的冷却独立计算

## UID 定制欢迎

欢迎配置支持全局默认 + 单直播间独立配置：

- WebUI「欢迎」页顶部选择「全局默认」或某个直播间；选项标注「独立 / 继承」
- 作用域横幅：蓝色全局、绿色房间独立、橙色房间继承全局
- 选中直播间保存后，普通欢迎/大航海欢迎/UID 定制欢迎/冷却/忽略 UID 等全部 welcome 配置写入该房间的 `overrides.welcome`
- 点击「恢复继承全局」删除房间欢迎覆盖，重新使用全局配置

UID 定制欢迎卡片：

- 填写 UID 和专属欢迎模板
- 支持逐条添加、删除、保存
- 命中 UID 时优先使用定制模板，不再发送普通欢迎/大航海欢迎
- 仅对进房（含大航海进房）生效，每个用户仍受欢迎冷却限制
- 支持欢迎变量：`{uname}`、`{uid}`、`{room_id}`、`{guard}`、`{up_name}`、`{time}`
- 全局保存在 `welcome.uid_templates`，房间独立保存在该房间 `overrides.welcome.uid_templates`，格式为 `UID => 模板`

## 直播间签到

签到按直播间独立统计，同一用户在不同直播间分别计算今日/连签/累计。

- 观众需佩戴当前直播间主播的粉丝勋章（灯牌），且等级不低于 `checkin.medal_min_level`（默认 1 级）；`checkin.require_medal` 可关闭此限制
- 主播本人（当前直播间配置的主播 UID）不需要灯牌即可自动签到和 `#签到`；可通过 `checkin.allow_anchor` 关闭
- 满足灯牌条件的观众进入直播间自动签到；当天首次自动签到成功回复弹幕，重复进房静默
- 直播间内添加主播粉丝团（获得粉丝勋章）、开通大航海或投喂粉丝团灯牌礼物时直接签到，不受进房自动签到开关限制
- 未佩戴本房间灯牌的用户发送 `#签到` 会收到点亮提示，不记录签到
- 直播弹幕 `#签到`：任何时候都回复今日是否签到、连签天数、累计天数
- 直播弹幕 `#签到榜`：当前直播间排行榜，按累计签到天数优先、连签次级排序；弹幕显示前 3 名
- 每个签到自然日按 `Asia/Shanghai` 的 `checkin.reset_hour`（默认 04:00）切换
- 不发放积分或礼物奖励
- 沿用 `danmaku_commands` 的前缀和冷却配置

默认回复使用短文案「打卡成功！连签X天，累计Y天」/「今日已打卡，连签X天，累计Y天」，避免 B 站直播弹幕拦截“签到”类词语；旧配置中的“签到”在启动时和 WebUI 读取配置时都会自动替换为“打卡”。如仍被过滤，可在「签到」配置里把模板改得更短或换用其他措辞。

礼物账本和签到账本会在用户下次产生对应事件时同步更新该 UID 的历史昵称，排行榜、用户列表和最近记录使用最新昵称。

WebUI「签到」页提供：

- 签到配置（开关、进入自动签到、首次自动回复、刷新小时、榜单数量、回复模板）
- 房间筛选与今日/近 7 天/近 30 天/全部时间查询
- 今日签到人数、记录数、去重用户数、最高连签
- 累计/连签排行榜与签到记录
- 管理员补签（仅最近 7 个自然日）与重置指定用户在该房间的全部签到记录（二次确认）

数据文件：`data/plugin_data/astrbot_plugin_bili_welcome/checkins.db`。

回复模板变量：`{uname}`、`{uid}`、`{room_id}`、`{today}`、`{date}`、`{streak}`、`{total}`。

## 礼物计费与盲盒账本

插件会将 `SEND_GIFT` / `SEND_GIFT_V2` 礼物事件写入 SQLite 账本，记录：

- 房间、用户 UID/昵称、时间
- 礼物 ID/名称/数量、单价、总价值
- 是否盲盒、盲盒名称、盲盒单价、盲盒成本
- 净盈亏（盲盒：礼物价值 − 盲盒成本；普通礼物净盈亏等于礼物价值）

金额按 B 站直播协议字段换算：`price`、`total_coin`、`original_gift_price`、`gift_tip_price` 单位为金瓜子，`1000 金瓜子 = 1 元`。B 站充值侧「10 电池 = 1 元」是另一套展示单位，不要直接套用到协议字段。同一 `batch_combo_id` 的连击/批次会累计数量、价值与成本，避免重复计费或统计偏小。

盲盒的真实价值取 `BlindGift.gift_tip_price`（爆出礼物价格），不会把 `original_gift_price`（盲盒成本）误当成礼物价值；旧协议包缺少该字段时按 `price`、`discount_price`、`total_coin` 依次回退。

查询方式：

- WebUI「礼物」页：通过房间下拉选择单个直播间（或「全部房间」），展示房间收入明细表、礼物总价值、盲盒成本、盲盒净盈亏、盲盒次数、用户排行和最近记录；支持 UID/昵称、时间范围过滤
- `/biliwelcome gift [UID/昵称] [room=房间号]`：个人/房间礼物账本与最近记录
- `/biliwelcome gifts [room=房间号]`：用户盲盒盈亏排行

账本文件：`data/plugin_data/astrbot_plugin_bili_welcome/gifts.db`。

### 弹幕查询

在直播间发送以下弹幕（前缀可在 `danmaku_commands.prefix` 修改）：

- `#礼物` / `#盲盒` / `#记录`：查询当前直播间内自己的礼物价值、盲盒成本、盲盒净盈亏
- `#礼物 UID/昵称`：主播或管理员查询当前直播间内指定用户
- `#礼物榜`：当前直播间的用户盲盒盈亏排行
- `#礼物统计`（别名 `#本房礼物`）：查询当前直播间礼物总收入、盲盒成本、盲盒净盈亏；为适应弹幕字数限制会分成两条短弹幕发送，出站文案使用「本房总计x元 / 盲盒成本x元 亏x元」，避免敏感词和货币符号过滤
- `#今日礼物`（别名 `#今日收入`、`#今日礼物统计`）：只查询当前直播间今天（按 `checkin.reset_hour`，默认 04:00 切换）的礼物收入、盲盒成本和净盈亏，出站文案使用「今日总计x元 / 盲盒成本x元 亏x元」

同一用户查询有冷却，默认 10 秒，避免刷屏。

### 实时礼物价值播报

- 同一用户、同一礼物在 `send.gift_batch_window`（默认 3 秒）内的连续赠送会累计数量与金额
- 窗口结束后只发送一条统计感谢，例如“感谢 小明 的 辣条×5 价值¥5.00”
- 默认礼物感谢模板包含 `{value}`，会显示本次礼物总价值
- 盲盒感谢模板默认包含 `{net_text}`，会显示“赚x.xx元 / 亏x.xx元 / 不赚不亏”
- 同一礼物批次只发送一条消息；旧模板缺少价值占位符时，会自动追加 `（¥{value}）` 或 `（{net_text}）`
- 开启 `gift_notify.enabled` 后由它替代普通礼物感谢，避免重复发送；关闭时使用礼物感谢模板
- 支持变量：`{uname}`、`{gift_name}`、`{gift_num}`、`{value}`、`{value_coin}`、`{box_name}`、`{box_cost}`、`{net}`、`{net_abs}`、`{net_text}`、`{result}`

## AI 欢迎语

支持两种接入方式：

1. **AstrBot 模型提供商**：复用 AstrBot 已配置的对话模型
2. **自定义 OpenAI 兼容 API**：配置 Base URL、API Key、模型、temperature、max_tokens

AI 生成失败、超时或返回空内容时自动回退模板；WebUI 提供不发送的生成测试，以及“AI 生成后真实发送”的测试链路。

### 开播状态联动

按可配置间隔轮询直播间 `live_status`：

- `live_status = 1`：建立该房间弹幕连接，进入直播间
- `live_status = 0`：断开该房间弹幕连接，退出直播间，等待下次开播

B 站未向普通观众提供显式“退出直播间”接口，因此“退出”在协议层的实现是关闭该房间的弹幕 WebSocket；不会发送退出消息，也不影响同账号其他房间。

### 发送控制

- 全局发送队列
- 可配置最小发送间隔：默认 3 秒，运行时强制不低于 2.5 秒，避免触发 B 站账号发言频率限制
- 失败重试
- 超长/重复类错误快速失败
- `dry_run` 模式仅记录日志
- 单条弹幕字符数上限控制

### WebUI

AstrBot 插件可视化视图，包含：

- 概览：连接数、房间数、发送统计、最近事件、最后错误
- 账号：扫码登录、账号状态、发弹幕权限
- 直播间：添加/删除/启停、UID 反查房间号、开播状态
- 模板：每房间独立欢迎/感谢/AI 覆盖
- AI：提供商选择或自定义 API、生成测试
- 测试：模板或 AI 文案真实发送到指定房间

---

## 架构

```text
AstrBot Star Plugin
├── RoomRuntime × N
│   ├── LiveClient (WebSocket)
│   ├── Watchdog (live_status polling)
│   ├── cooldown / stats / recent events
│   └── per-room overrides
├── Shared BiliApi (HTTP session, credential)
├── Shared Sender Queue
├── Page API (AstrBot plugin view bridge)
└── rooms.json / credential.json
```

数据流：

```text
Bilibili Live WebSocket
  -> packet framing (16-byte header, protover)
  -> zlib decompress
  -> JSON / protobuf decode
  -> event normalization
  -> room policy (enabled / cooldown / overrides)
  -> template or AI generation
  -> shared send queue
  -> POST /msg/send
```

协议层覆盖：

- `INTERACT_WORD`（JSON）与 `INTERACT_WORD_V2`（protobuf wire format）
- `SEND_GIFT` 与 `SEND_GIFT_V2`
- `GUARD_BUY`、`WELCOME_GUARD`
- `LIKE_INFO_V3_CLICK`
- WBI 签名获取 `getDanmuInfo`
- 心跳、断线重连、风控与登录态错误分类

---

## 环境要求

- AstrBot `>=4.16,<5`（当前验证版本：4.29.4）
- Python 3.10+
- AstrBot 已内置：`aiohttp`、`qrcode`、`Pillow`

无需额外 Python 依赖。

---

## 安装

1. 将本仓库打包为 zip，确保 `metadata.yaml` 位于 zip 根目录。
2. 打开 AstrBot Dashboard -> 插件 -> 安装插件 -> 从文件安装。
3. 启用插件。
4. 进入插件详情页，打开「B站欢迎配置」可视化视图。

> 升级同目录插件时，建议先卸载旧版本，并在卸载对话框中保留配置与数据，再安装新版本。

---

## 快速开始

1. 在 WebUI「账号」页点击「扫码登录」，使用 B 站 App 扫码。
2. 在「直播间」页填写主播 UID，点击「自动获取房间号」，再点击「添加房间」。
3. 点击「全部启动」。
4. 房间卡片显示「已连接」后，在「测试」页发送一条测试欢迎。
5. 如需 AI 欢迎，先在「AI」页配置模型并生成测试，再开启「用大模型生成欢迎语」。

---

## 配置

配置分为全局默认与房间覆盖两层：

```text
effective = global_default <- room.overrides
```

### 全局配置

| 分组 | 说明 |
|---|---|
| `enabled` | 插件总开关 |
| `connection` | 自动启动、调试日志、重连上限、开播检测间隔 |
| `account.cookie` | 兼容手动 Cookie；推荐扫码登录 |
| `welcome` | 欢迎开关、模板、冷却、大航海模板、UID 定制欢迎、忽略 UID；支持每房间 `overrides.welcome` 覆盖 |
| `thanks` | 关注/分享/礼物/上舰/点赞开关与模板 |
| `keyword_reply` | 关键词回复开关、冷却、规则文本；支持每房间 `overrides.keyword_reply` 覆盖 |
| `checkin` | 签到开关、自动签到、首次自动回复、灯牌要求与最低等级、主播免灯牌、刷新小时、榜单数量、回复模板 |
| `gift_notify` | 礼物价值播报开关、阈值、普通/盲盒模板；开启后替代普通礼物感谢 |
| `danmaku_commands` | 弹幕查询开关、前缀、冷却 |
| `ai` | AI 接入方式、提供商、Base URL、API Key、模型、提示词、字数、超时 |
| `send` | 发送间隔、礼物批量聚合窗口、最大字数、重试、dry-run、队列上限 |
| `commands.admin_uids` | 额外指令管理员 |

### 房间配置

`rooms.json` 保存每个房间的：

- `id`：稳定内部标识
- `room_id`：真实/短房间号
- `anchor_uid`：主播 UID
- `anchor_name`：主播昵称，用于默认显示名
- `enabled`：是否启用
- `note`：用户自定义备注/显示名
- `overrides`：`welcome` / `thanks` / `ai` / `keyword_reply` 覆盖项

房间显示名优先级：`note`（备注）> `主播名的直播间` > `房间 {房间号}`。添加房间或启动房间时会自动获取主播昵称；已有房间可在「设置」弹窗中修改备注或自定义显示名。

### 扫码登录

聊天指令：

```text
/biliwelcome login
```

WebUI 内也提供扫码入口。登录成功后凭据保存到：

```text
data/plugin_data/astrbot_plugin_bili_welcome/credential.json
```

并自动补 `buvid3`、校验 `nav`、重启房间监听。

---

## 指令

| 指令 | 说明 |
|---|---|
| `/biliwelcome status` | 所有房间状态与统计 |
| `/biliwelcome rooms` | 房间列表 |
| `/biliwelcome start [房间号\|all]` | 启动全部或指定房间 |
| `/biliwelcome stop [房间号\|all]` | 停止全部或指定房间 |
| `/biliwelcome restart [房间号\|all]` | 重启全部或指定房间 |
| `/biliwelcome test [房间号] [昵称]` | 发送测试欢迎 |
| `/biliwelcome gift [UID/昵称] [room=房间号]` | 礼物/盲盒账本（默认全部房间） |
| `/biliwelcome gifts [room=房间号]` | 用户盲盒盈亏排行（默认全部房间） |
| `/biliwelcome login` | 扫码登录 |
| `/biliwelcome recent [n]` | 最近事件 |
| `/biliwelcome help` | 帮助 |

指令默认仅 AstrBot 管理员、WebChat 或 `commands.admin_uids` 可用。

---

## 数据与安全

| 文件 | 说明 |
|---|---|
| `rooms.json` | 多房间配置与模板覆盖 |
| `credential.json` | B 站登录凭据，权限尽量 600 |
| `gifts.db` | 礼物计费与盲盒盈亏 SQLite 账本 |
| `checkins.db` | 直播间签到记录 SQLite 账本 |
| `qr.png` | 临时登录二维码 |

安全约束：

- Cookie/API Key 不写入运行日志
- WebUI secret 字段不回显
- 扫码登录指令仅管理员可用
- 数据中心 IP 可能触发 B 站风控（`-352`），需更新凭据或更换网络环境

---

## 兼容性与限制

- B 站直播协议可能随平台更新变化；插件兼容 `INTERACT_WORD` 与 `INTERACT_WORD_V2`，未知事件会记录调试日志。
- 普通账号单条弹幕通常限制 20 字，超长会被 B 站拒绝（`1003212`）；插件默认截断。
- 未开播/下播的“退出直播间”实现为断开弹幕 WebSocket，而非平台级退出接口。
- 发送频率受 B 站账号级限制，队列间隔为全局配置。

---

## 开发

运行离线单元测试：

```bash
python -m unittest discover -s tests -v
```

语法检查：

```bash
python -m py_compile main.py page_api.py rooms_store.py keywords.py gift_ledger.py checkin_ledger.py bili_client.py bili_auth.py bili_proto.py templates.py
node --check views/dashboard/app.js
```

仓库结构：

```text
.
├── main.py
├── page_api.py
├── rooms_store.py
├── keywords.py
├── gift_ledger.py
├── checkin_ledger.py
├── bili_client.py
├── bili_auth.py
├── bili_proto.py
├── templates.py
├── _conf_schema.json
├── metadata.yaml
├── views/dashboard/
├── .astrbot-plugin/i18n/
├── tests/
├── CHANGELOG.md
├── THIRD_PARTY_NOTICES.md
└── LICENSE
```

---

## 更新日志

见 [CHANGELOG.md](CHANGELOG.md)。

## 许可证

MIT License，见 [LICENSE](LICENSE)。

## 致谢

B 站直播 WebSocket 协议实现参考了 MIT 许可的
[astrbot_plugin_live_stream_companion](https://github.com/menglimi/astrbot_plugin_live_stream_companion)
中的协议处理思路；具体授权信息见 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)。

本项目为独立实现，不包含其他 B 站直播机器人项目的源代码。
