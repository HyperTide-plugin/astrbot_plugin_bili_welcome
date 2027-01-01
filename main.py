"""AstrBot 插件：B 站多直播间自动欢迎 / 感谢。

同一个 B 站账号可以同时监听多个直播间；每个房间独立 UID/房间号/启停/
状态/统计/冷却，并可以覆盖欢迎、感谢、AI 文案。全局配置作为默认值。
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import time
from collections import deque
from pathlib import Path
from typing import Any

import aiohttp

from astrbot.api import AstrBotConfig, logger
from astrbot.api.event import AstrMessageEvent, MessageChain, filter
from astrbot.api.star import Context, Star, register
from astrbot.core.utils.astrbot_path import get_astrbot_data_path

from .bili_client import (
    BiliApi,
    BiliAuthError,
    BiliError,
    BiliQrLogin,
    BiliRiskControlError,
    BiliSendError,
    Credential,
    LiveClient,
    LiveEvent,
)
from .page_api import BiliWelcomePageApi
from .keywords import match_keyword_rule, parse_keyword_rules
from .gift_ledger import GiftLedger, gift_value_coin
from .checkin_ledger import CheckinLedger, checkin_day_start, normalize_checkin_template
from .uid_welcome import match_uid_welcome, parse_uid_welcome
from .rooms_store import (
    OVERRIDE_GROUPS,
    deep_merge,
    duplicate_room,
    load_rooms,
    new_room,
    save_rooms,
)
from .templates import clamp_text, pick_template, render_template, split_templates

PLUGIN_NAME = "astrbot_plugin_bili_welcome"
GUARD_NAMES = {1: "总督", 2: "提督", 3: "舰长"}

DEFAULT_WELCOME = "欢迎 {uname} 来到直播间~"
DEFAULT_GUARD_TEMPLATES = {
    "captain": "欢迎舰长 {uname} 回家！",
    "commander": "欢迎提督 {uname} 回家！",
    "governor": "欢迎总督 {uname} 回家！",
}
DEFAULT_FOLLOW = "感谢 {uname} 的关注~"
DEFAULT_SHARE = "感谢分享直播间~"
DEFAULT_GIFT = "感谢 {uname} 送出的 {gift_name} ×{gift_num}（{value}元）！"
DEFAULT_BLIND_GIFT = "盲盒 {box_name}：{uname} 开出 {gift_name}×{gift_num}，{net_text}"
DEFAULT_GUARD_BUY = "感谢 {uname} 开通{guard}！"
DEFAULT_LIKE = "感谢 {uname} 的点赞~"


class RoomRuntime:
    """一个直播间的运行态。"""

    def __init__(self, config: dict[str, Any]):
        self.config = config
        self.client: LiveClient | None = None
        self.task: asyncio.Task | None = None
        self.watch_task: asyncio.Task | None = None
        self.last_live_status = -1
        self.live_lock = asyncio.Lock()
        self.stats = {
            "welcomed": 0,
            "thanks": 0,
            "sent_ok": 0,
            "send_fail": 0,
            "dropped": 0,
            "ai_ok": 0,
            "ai_fail": 0,
            "events": 0,
            "keywords": 0,
        }
        self.recent: deque[dict[str, Any]] = deque(maxlen=50)
        self.last_welcome: dict[int, float] = {}
        self.last_like: dict[int, float] = {}
        self.pending_gifts: dict[str, dict[str, Any]] = {}
        self.last_keyword: dict[tuple, float] = {}
        self.last_danmaku_cmd: dict[tuple, float] = {}
        self.last_error = ""

    @property
    def key(self) -> str:
        return str(self.config.get("id") or "")

    @property
    def room_id(self) -> int:
        return int(self.config.get("room_id") or 0)

    @property
    def anchor_uid(self) -> int:
        return int(self.config.get("anchor_uid") or 0)

    @property
    def enabled(self) -> bool:
        return bool(self.config.get("enabled", True))

    @property
    def note(self) -> str:
        return str(self.config.get("note") or "")

    @property
    def anchor_name(self) -> str:
        return str(self.config.get("anchor_name") or "").strip()

    @property
    def display_name(self) -> str:
        if self.note:
            return self.note
        if self.anchor_name:
            return f"{self.anchor_name}的直播间"
        return f"房间 {self.room_id}"

    @property
    def real_room_id(self) -> int:
        return int(self.client.real_room_id) if self.client else self.room_id

    @property
    def connected(self) -> bool:
        return bool(self.client and self.client.connected and self.client.auth_ok)

    @property
    def auth_ok(self) -> bool:
        return bool(self.client and self.client.auth_ok)

    @property
    def live_status(self) -> int:
        return int(self.client.live_status) if self.client else int(self.last_live_status)

    @property
    def waiting_live(self) -> bool:
        return bool(
            self.enabled
            and self.watch_task
            and not self.watch_task.done()
            and int(self.last_live_status) != 1
        )

    @property
    def reconnects(self) -> int:
        return int(self.client.reconnects) if self.client else 0

    def public_dict(self) -> dict[str, Any]:
        return {
            "id": self.key,
            "room_id": self.room_id,
            "real_room_id": self.real_room_id,
            "anchor_uid": self.anchor_uid,
            "enabled": self.enabled,
            "note": self.note,
            "anchor_name": self.anchor_name,
            "display_name": self.display_name,
            "connected": self.connected,
            "auth_ok": self.auth_ok,
            "live_status": self.live_status,
            "last_live_status": int(self.last_live_status),
            "waiting_live": self.waiting_live,
            "reconnects": self.reconnects,
            "last_error": self.last_error or (self.client.last_error if self.client else ""),
            "stats": dict(self.stats),
            "recent": list(self.recent)[:10],
        }


@register(
    PLUGIN_NAME,
    "HyperTide-Plugin",
    "B站多直播间自动欢迎/感谢：UID 反查房间号、扫码登录、模板与 AI 文案",
    "1.12.8",
)
class BiliWelcomePlugin(Star):
    def __init__(self, context: Context, config: AstrBotConfig | None = None):
        super().__init__(context)
        self.config: dict[str, Any] = config or {}
        self._migrate_checkin_config()
        self._data_dir = Path(get_astrbot_data_path()) / "plugin_data" / PLUGIN_NAME
        self._data_dir.mkdir(parents=True, exist_ok=True)
        self._cred_path = self._data_dir / "credential.json"
        self._rooms_path = self._data_dir / "rooms.json"
        self._ledger = GiftLedger(self._data_dir / "gifts.db")
        try:
            self._ledger.init()
        except Exception as exc:  # noqa: BLE001
            logger.warning("[BiliWelcome] 初始化礼物账本失败: %s", exc)
        self._checkins = CheckinLedger(self._data_dir / "checkins.db")
        try:
            self._checkins.init()
        except Exception as exc:  # noqa: BLE001
            logger.warning("[BiliWelcome] 初始化签到账本失败: %s", exc)

        self._credential = self._load_credential()
        self._account_name = ""
        self._account_uid = ""
        self._api: BiliApi | None = None
        self._rooms: dict[str, RoomRuntime] = {}
        self._sender_task: asyncio.Task | None = None
        self._login_task: asyncio.Task | None = None
        self._qr: BiliQrLogin | None = None
        self._event_tasks: set[asyncio.Task] = set()
        self._closed = False
        self._last_error = ""
        self._started_at = time.time()
        self._global_recent: deque[dict[str, Any]] = deque(maxlen=100)

        queue_size = max(10, int(self._cfg("send.queue_size", 50) or 50))
        self._queue: asyncio.Queue = asyncio.Queue(maxsize=queue_size)
        self._ai_sem = asyncio.Semaphore(2)
        self._event_sem = asyncio.Semaphore(30)

        self._load_room_configs()

        self._sender_task = self._spawn(self._sender_loop())
        self._boot_task = self._spawn(self._boot())

        self.page_api: BiliWelcomePageApi | None = None
        try:
            self.page_api = BiliWelcomePageApi(self)
            self.page_api.register_routes()
        except Exception as exc:  # noqa: BLE001
            logger.warning("[BiliWelcome] WebUI 接口注册失败: %s", exc)

    # ------------------------------------------------------------------ 配置
    def _migrate_checkin_config(self) -> None:
        checkin = self.config.get("checkin") if isinstance(self.config, dict) else None
        if not isinstance(checkin, dict):
            return
        for key in ("success_template", "already_template"):
            value = checkin.get(key)
            if isinstance(value, str):
                normalized = normalize_checkin_template(value)
                if normalized != value:
                    checkin[key] = normalized

    def _cfg(self, path: str, default: Any = None) -> Any:
        current: Any = self.config
        for key in path.split("."):
            if not isinstance(current, dict):
                return default
            if key not in current:
                return default
            current = current[key]
        return default if current is None else current

    def _cfg_bool(self, path: str, default: bool = False) -> bool:
        value = self._cfg(path, default)
        if isinstance(value, bool):
            return value
        return str(value).strip().lower() in ("1", "true", "yes", "on")

    def _cfg_int(self, path: str, default: int = 0) -> int:
        try:
            return int(self._cfg(path, default))
        except (TypeError, ValueError):
            return default

    def _cfg_float(self, path: str, default: float = 0.0) -> float:
        try:
            return float(self._cfg(path, default))
        except (TypeError, ValueError):
            return default

    def _room_cfg(self, room: RoomRuntime, group: str, key: str, default: Any = None) -> Any:
        base = self._cfg(group, {})
        base = base if isinstance(base, dict) else {}
        overrides = room.config.get("overrides")
        override = overrides.get(group) if isinstance(overrides, dict) else {}
        merged = deep_merge(base, override if isinstance(override, dict) else {})
        value = merged.get(key, default)
        return default if value is None else value

    def _spawn(self, coro) -> asyncio.Task:
        task = asyncio.create_task(coro)
        self._event_tasks.add(task)
        task.add_done_callback(self._event_tasks.discard)
        return task

    # ------------------------------------------------------------------ 房间存储
    def _load_room_configs(self) -> None:
        legacy_room = self._cfg_int("connection.room_id", 0)
        legacy_anchor = self._cfg_int("connection.anchor_uid", 0)
        rooms, migrated = load_rooms(self._rooms_path, legacy_room, legacy_anchor)
        self._rooms = {str(item["id"]): RoomRuntime(item) for item in rooms}
        if migrated:
            self._save_room_configs()
            logger.info("[BiliWelcome] 已把旧单房间配置迁移为多房间 rooms.json")
        logger.info("[BiliWelcome] 加载 %s 个直播间", len(self._rooms))

    def _save_room_configs(self) -> None:
        try:
            save_rooms(self._rooms_path, [room.config for room in self._rooms.values()])
        except Exception as exc:  # noqa: BLE001
            logger.warning("[BiliWelcome] 保存 rooms.json 失败: %s", exc)

    def _get_room(self, key: str) -> RoomRuntime | None:
        return self._rooms.get(str(key))

    def _new_room_runtime(self, config: dict[str, Any]) -> RoomRuntime:
        return RoomRuntime(config)

    def _find_room(self, text: str) -> RoomRuntime | None:
        text = str(text or "").strip()
        if not text:
            return None
        if text in self._rooms:
            return self._rooms[text]
        for room in self._rooms.values():
            if str(room.room_id) == text or str(room.real_room_id) == text:
                return room
        return None

    def _room_public_list(self) -> list[dict[str, Any]]:
        return [room.public_dict() for room in self._rooms.values()]

    # ------------------------------------------------------------------ 凭据
    def _load_credential(self) -> Credential:
        if self._cred_path.exists():
            try:
                data = json.loads(self._cred_path.read_text(encoding="utf-8"))
                cred = Credential.from_dict(data)
                if cred.sessdata:
                    return cred
            except Exception as exc:  # noqa: BLE001
                logger.warning("[BiliWelcome] 读取 credential.json 失败: %s", exc)
        cookie_text = str(self._cfg("account.cookie", "") or "").strip()
        return Credential.from_cookie_string(cookie_text)

    def _save_credential(self, cred: Credential) -> None:
        self._cred_path.parent.mkdir(parents=True, exist_ok=True)
        self._cred_path.write_text(
            json.dumps(cred.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8"
        )
        with contextlib.suppress(OSError):
            os.chmod(self._cred_path, 0o600)
        self._credential = cred

    # ------------------------------------------------------------------ 启停
    async def _ensure_api(self) -> BiliApi:
        if self._api and self._api.session and not self._api.session.closed:
            return self._api
        api = BiliApi(self._credential)
        await api.start()
        try:
            nav = await asyncio.wait_for(api.fetch_nav(), timeout=5)
            if nav and nav.get("isLogin"):
                self._account_name = str(nav.get("uname") or "")
                self._account_uid = str(nav.get("mid") or "")
        except Exception as exc:  # noqa: BLE001
            logger.debug("[BiliWelcome] 获取账号信息失败: %s", exc)
        self._api = api
        return api

    @staticmethod
    def _live_running(room: RoomRuntime) -> bool:
        return bool(room.task and not room.task.done())

    async def _start_live_client(self, room: RoomRuntime) -> bool:
        if self._live_running(room):
            return True
        try:
            api = await self._ensure_api()
        except Exception as exc:  # noqa: BLE001
            room.last_error = str(exc)
            return False
        client = LiveClient(
            api,
            room.room_id,
            room.anchor_uid,
            lambda event, rt=room: self._on_live_event(rt, event),
            debug=self._cfg_bool("connection.debug", False),
            reconnect_max=self._cfg_int("connection.reconnect_max", 300),
        )
        room.client = client
        room.task = self._spawn(client.run())
        room.last_error = ""
        logger.info("[BiliWelcome] 房间 %s 开播，进入直播间", room.room_id or room.anchor_uid)
        return True

    async def _stop_live_client(self, room: RoomRuntime) -> None:
        client, room.client = room.client, None
        if client:
            with contextlib.suppress(Exception):
                await client.stop()
        task, room.task = room.task, None
        if task and not task.done():
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task

    async def _check_room_live(self, room: RoomRuntime) -> None:
        """查一次开播状态：直播中进入，未开播/下播退出。"""
        async with room.live_lock:
            if self._closed or not room.enabled:
                return
            try:
                api = await self._ensure_api()
                info = await api.resolve_room(room.room_id, room.anchor_uid)
                status = int(info.get("live_status") or 0)
                if not room.room_id:
                    room.config["room_id"] = int(info.get("room_id") or 0)
                room.last_live_status = status
                if status == 1:
                    if not self._live_running(room):
                        await self._start_live_client(room)
                else:
                    if self._live_running(room):
                        await self._stop_live_client(room)
                        logger.info(
                            "[BiliWelcome] 房间 %s 未开播/已下播，退出直播间",
                            room.room_id or room.anchor_uid,
                        )
            except Exception as exc:  # noqa: BLE001
                room.last_error = f"开播检测失败：{type(exc).__name__}: {exc}"
                logger.warning("[BiliWelcome] 房间 %s 开播检测失败: %s", room.room_id, exc)

    async def _watch_room(self, room: RoomRuntime) -> None:
        interval = max(15, self._cfg_int("connection.live_check_interval", 60))
        while not self._closed and room.enabled:
            try:
                await self._check_room_live(room)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                logger.debug("[BiliWelcome] 房间 %s 监听循环异常: %s", room.room_id, exc)
            await asyncio.sleep(interval)

    async def _refresh_anchor_name(self, room: RoomRuntime) -> None:
        if not room.anchor_uid or room.anchor_name:
            return
        try:
            api = await self._ensure_api()
            info = await api.fetch_anchor_info(room.anchor_uid)
            name = str(info.get("uname") or "").strip()
            if name:
                room.config["anchor_name"] = name
                self._save_room_configs()
        except Exception as exc:  # noqa: BLE001
            logger.debug("[BiliWelcome] 获取主播昵称失败: %s", exc)

    async def _start_room(self, room: RoomRuntime) -> tuple[bool, str]:
        if not room.enabled:
            return False, "房间已停用"
        if not self._credential.logged_in:
            return False, "未登录，请先扫码"
        if room.room_id <= 0 and room.anchor_uid <= 0:
            return False, "房间号未配置"
        try:
            await self._ensure_api()
        except Exception as exc:  # noqa: BLE001
            room.last_error = str(exc)
            return False, f"初始化 HTTP 会话失败：{exc}"
        await self._refresh_anchor_name(room)

        if not room.watch_task or room.watch_task.done():
            room.watch_task = self._spawn(self._watch_room(room))
        await self._check_room_live(room)
        if room.connected or self._live_running(room):
            return True, "已进入直播间"
        return True, "已启动监听，等待开播"

    def _cancel_pending_gifts(self, room: RoomRuntime) -> None:
        for pending in room.pending_gifts.values():
            task = pending.get("task")
            if task and not task.done():
                task.cancel()
        room.pending_gifts.clear()

    async def _stop_room(self, room: RoomRuntime) -> None:
        watch, room.watch_task = room.watch_task, None
        self._cancel_pending_gifts(room)
        if watch and not watch.done():
            watch.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await watch
        await self._stop_live_client(room)
        room.last_live_status = -1

    async def _start_all(self) -> tuple[bool, str]:
        if not self._cfg_bool("enabled", True):
            return False, "插件总开关关闭"
        if not self._credential.logged_in:
            return False, "未登录：请先扫码，或在配置里填 Cookie"
        if not self._rooms:
            return False, "还没有配置直播间"
        started = 0
        failed: list[str] = []
        for room in self._rooms.values():
            if not room.enabled:
                continue
            ok, message = await self._start_room(room)
            if ok:
                started += 1
            else:
                failed.append(f"{room.room_id or room.anchor_uid}: {message}")
        if started == 0:
            return False, "没有房间启动成功；" + "；".join(failed[:3])
        return True, f"已启动 {started} 个房间" + ("；失败：" + "；".join(failed[:3]) if failed else "")

    async def _stop_all(self) -> None:
        for room in list(self._rooms.values()):
            await self._stop_room(room)
        api, self._api = self._api, None
        if api:
            with contextlib.suppress(Exception):
                await api.close()

    async def _start_client(self) -> tuple[bool, str]:
        """兼容旧接口：启动全部房间。"""
        return await self._start_all()

    async def _stop_client(self) -> None:
        """兼容旧接口：停止全部房间。"""
        await self._stop_all()

    async def apply_config(self) -> tuple[bool, str]:
        cookie_text = str(self._cfg("account.cookie", "") or "").strip()
        if cookie_text:
            manual = Credential.from_cookie_string(cookie_text)
            if manual.logged_in:
                self._save_credential(manual)
        self._credential = self._load_credential()
        await self._stop_all()
        self._load_room_configs()
        if not self._cfg_bool("enabled", True):
            return True, "配置已保存（总开关关闭）"
        if not self._cfg_bool("connection.auto_start", True):
            return True, "配置已保存（未开启自动启动）"
        return await self._start_all()

    async def _boot(self) -> None:
        await asyncio.sleep(1.0)
        if self._closed:
            return
        if not self._cfg_bool("enabled", True):
            return
        for room in self._rooms.values():
            if room.anchor_uid and not room.anchor_name:
                self._spawn(self._refresh_anchor_name(room))
        if not self._cfg_bool("connection.auto_start", True):
            return
        await self._start_all()

    async def terminate(self) -> None:
        self._closed = True
        if self._login_task:
            self._login_task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await self._login_task
        if self._qr:
            with contextlib.suppress(Exception):
                await self._qr.close()
        await self._stop_all()
        if self._sender_task:
            self._sender_task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await self._sender_task
        for task in list(self._event_tasks):
            task.cancel()
        for task in list(self._event_tasks):
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task
        logger.info("[BiliWelcome] 插件已停止")

    # ------------------------------------------------------------------ 事件
    async def _on_live_event(self, room: RoomRuntime, event: LiveEvent) -> None:
        if self._closed:
            return
        if event.kind == "danmaku":
            keyword_on = self._room_cfg(room, "keyword_reply", "enabled", False)
            command_on = self._cfg_bool("danmaku_commands.enabled", True)
            if not keyword_on and not command_on:
                return
            if not keyword_on:
                prefix = str(self._cfg("danmaku_commands.prefix", "#") or "#")
                if not prefix or not str(event.raw_text or "").startswith(prefix):
                    return
        room.stats["events"] += 1
        room.recent.appendleft(event.public_dict())
        item = event.public_dict()
        item["room_id"] = room.real_room_id or room.room_id
        item["room_note"] = room.note
        self._global_recent.appendleft(item)
        self._spawn(self._process_event(room, event))

    async def _record_gift(self, room: RoomRuntime, event: LiveEvent) -> None:
        try:
            await self._ledger.record(room.real_room_id or room.room_id, event)
        except Exception as exc:  # noqa: BLE001
            logger.warning("[BiliWelcome] 记录礼物账本失败: %s", exc)

    async def gift_overview(
        self,
        uid: int | None = None,
        room_id: int | None = None,
        days: int = 0,
        limit: int = 50,
    ) -> dict[str, Any]:
        summary = await self._ledger.summary(uid=uid, room_id=room_id, days=days)
        users = await self._ledger.users(room_id=room_id, days=days, limit=100, uid=uid)
        records = await self._ledger.records(
            uid=uid,
            room_id=room_id,
            days=days,
            limit=limit,
            blind_only=False,
        )
        by_room = await self._ledger.room_summary(uid=uid, days=days)
        options: list[dict[str, Any]] = []
        seen: set[int] = set()
        for room in self._rooms.values():
            rid = int(room.real_room_id or room.room_id or 0)
            if rid <= 0 or rid in seen:
                continue
            seen.add(rid)
            options.append({"room_id": rid, "label": room.display_name})
        labels = {int(item["room_id"]): str(item["label"]) for item in options}
        for item in by_room:
            rid = int(item.get("room_id") or 0)
            label = labels.get(rid)
            if not label:
                label = "未关联房间" if rid == 0 else f"历史房间 {rid}"
                options.append({"room_id": rid, "label": label})
                labels[rid] = label
            item["label"] = label
        return {
            "summary": summary,
            "users": users,
            "records": records,
            "by_room": by_room,
            "room_options": options,
            "selected_room": room_id,
        }

    async def gift_find_user(self, text: str) -> tuple[int | None, str]:
        return await self._ledger.find_user(text)

    @staticmethod
    def _gift_finance(event: LiveEvent) -> dict[str, Any]:
        num = max(1, int(event.gift_num or 1))
        value_coin = gift_value_coin(event)
        box_cost_coin = int(event.box_price or 0) * num if event.is_blind else 0
        net_coin = value_coin - box_cost_coin
        net = net_coin / 1000.0
        if net > 0:
            result = "赚"
            net_text = f"赚{abs(net):.2f}元"
        elif net < 0:
            result = "亏"
            net_text = f"亏{abs(net):.2f}元"
        else:
            result = "平"
            net_text = "不赚不亏"
        return {
            "value": value_coin / 1000.0,
            "value_coin": value_coin,
            "box_cost": box_cost_coin / 1000.0,
            "box_cost_coin": box_cost_coin,
            "net": net,
            "net_coin": net_coin,
            "net_abs": abs(net),
            "result": result,
            "net_text": net_text,
        }

    def _uid_welcome_template(self, room: RoomRuntime, uid: int) -> str:
        if not self._room_cfg(room, "welcome", "uid_welcome_enabled", True):
            return ""
        rules = parse_uid_welcome(self._room_cfg(room, "welcome", "uid_templates", ""))
        return match_uid_welcome(rules, uid)

    def _gift_context(self, event: LiveEvent) -> dict[str, Any]:
        context = self._gift_finance(event)
        context.update(
            {
                "gift_name": event.gift_name,
                "gift_num": event.gift_num,
                "gift_id": event.gift_id,
                "box_name": event.box_name or "盲盒",
            }
        )
        return context

    @staticmethod
    def _gift_batch_key(event: LiveEvent) -> str:
        return event.batch_id or f"{event.uid}-{event.gift_name}"

    def _queue_gift_batch(self, room: RoomRuntime, event: LiveEvent) -> None:
        key = self._gift_batch_key(event)
        num = max(1, int(event.gift_num or 1))
        value_coin = gift_value_coin(event)
        box_cost_coin = int(event.box_price or 0) * num if event.is_blind else 0
        pending = room.pending_gifts.get(key)
        if pending is None:
            pending = {
                "event": event,
                "gift_num": 0,
                "value_coin": 0,
                "box_cost_coin": 0,
                "gen": 0,
                "task": None,
            }
            room.pending_gifts[key] = pending
        pending["gift_num"] += num
        pending["value_coin"] += value_coin
        pending["box_cost_coin"] += box_cost_coin
        pending["event"] = event
        pending["gen"] += 1
        generation = pending["gen"]
        old_task = pending.get("task")
        if old_task and not old_task.done():
            old_task.cancel()
        pending["task"] = self._spawn(self._flush_gift_batch(room, key, generation))

    def _gift_batch_context(
        self,
        event: LiveEvent,
        num: int,
        value_coin: int,
        box_cost_coin: int,
    ) -> dict[str, Any]:
        net_coin = value_coin - box_cost_coin
        net = net_coin / 1000.0
        if net > 0:
            result = "赚"
            net_text = f"赚{abs(net):.2f}元"
        elif net < 0:
            result = "亏"
            net_text = f"亏{abs(net):.2f}元"
        else:
            result = "平"
            net_text = "不赚不亏"
        return {
            "gift_name": event.gift_name,
            "gift_num": num,
            "gift_id": event.gift_id,
            "box_name": event.box_name or "盲盒",
            "value": value_coin / 1000.0,
            "value_coin": value_coin,
            "box_cost": box_cost_coin / 1000.0,
            "box_cost_coin": box_cost_coin,
            "net": net,
            "net_coin": net_coin,
            "net_abs": abs(net),
            "result": result,
            "net_text": net_text,
        }

    def _select_gift_template(self, room: RoomRuntime, event: LiveEvent, value: float) -> str:
        notify_on = self._cfg_bool("gift_notify.enabled", False)
        if notify_on:
            if value < self._cfg_float("gift_notify.min_value", 0.0):
                return ""
            template_key = "blind_template" if event.is_blind else "template"
            default = (
                "盲盒 {box_name}：{uname} 开出 {gift_name}×{gift_num}，{net_text}"
                if event.is_blind
                else "感谢 {uname} 的 {gift_name}×{gift_num}（{value}元）"
            )
            template = str(self._cfg(f"gift_notify.{template_key}", default) or default)
        else:
            if not self._room_cfg(room, "thanks", "gift_enabled", True):
                return ""
            if event.price < float(self._room_cfg(room, "thanks", "gift_min_price", 0.0) or 0):
                return ""
            if event.is_blind:
                template = str(
                    self._room_cfg(room, "thanks", "blind_gift_template", DEFAULT_BLIND_GIFT)
                    or DEFAULT_BLIND_GIFT
                )
            else:
                template = str(self._room_cfg(room, "thanks", "gift_template", DEFAULT_GIFT))
        return self._ensure_value_template(template, event.is_blind)

    async def _flush_gift_batch(self, room: RoomRuntime, key: str, generation: int) -> None:
        window = max(1.0, min(30.0, self._cfg_float("send.gift_batch_window", 3.0)))
        try:
            await asyncio.sleep(window)
        except asyncio.CancelledError:
            raise
        pending = room.pending_gifts.get(key)
        if not pending or pending.get("gen") != generation:
            return
        room.pending_gifts.pop(key, None)
        if self._closed or not room.enabled or room.watch_task is None:
            return
        event: LiveEvent = pending["event"]
        num = int(pending["gift_num"])
        value_coin = int(pending["value_coin"])
        box_cost_coin = int(pending["box_cost_coin"])
        template = self._select_gift_template(room, event, value_coin / 1000.0)
        if not template:
            return
        context = self._ctx(room, event)
        context.update(self._gift_batch_context(event, num, value_coin, box_cost_coin))
        if not self._cfg_bool("gift_notify.enabled", False):
            room.stats["thanks"] += 1
        self._enqueue(room, self._render(template, context), f"礼物 {event.uname} ×{num}")

    @staticmethod
    def _template_has_value(template: str) -> bool:
        return any(
            token in template
            for token in ("{value}", "{value_coin}", "{net}", "{net_abs}", "{net_text}", "{box_cost}")
        )

    @staticmethod
    def _template_has_net(template: str) -> bool:
        return any(token in template for token in ("{net}", "{net_abs}", "{net_text}", "{result}"))

    def _ensure_value_template(self, template: str, is_blind: bool) -> str:
        text = str(template or "").strip()
        if not text:
            text = DEFAULT_BLIND_GIFT if is_blind else DEFAULT_GIFT
        if is_blind and not self._template_has_net(text):
            return text + "（{net_text}）"
        if not self._template_has_value(text):
            return text + "（{value}元）"
        return text

    def _is_query_admin(self, room: RoomRuntime, event: LiveEvent) -> bool:
        if int(event.uid) == int(room.anchor_uid or 0):
            return True
        admins = self._cfg("commands.admin_uids", []) or []
        return str(event.uid) in {str(item) for item in admins}

    def _gift_room_summary_lines(self, summary: dict[str, Any], today: bool = False) -> list[str]:
        max_chars = self._cfg_int("send.max_chars", 20)
        if not summary or not summary.get("records"):
            return ["今日暂无记录" if today else "本房暂无记录"]
        total = float(summary.get("total_value") or 0) / 1000.0
        cost = float(summary.get("blind_cost") or 0) / 1000.0
        net = float(summary.get("blind_net") or 0) / 1000.0
        prefix = "今日" if today else "本房"
        candidates: list[list[str]] = []
        for decimals in (1, 0):
            if net > 0:
                net_text = f"赚{abs(net):.{decimals}f}元"
            elif net < 0:
                net_text = f"亏{abs(net):.{decimals}f}元"
            else:
                net_text = "平"
            candidates.append(
                [
                    f"{prefix}总计{total:.{decimals}f}元",
                    f"盲盒成本{cost:.{decimals}f}元 {net_text}",
                ]
            )
        for lines in candidates:
            if all(len(line) <= max_chars for line in lines):
                return lines
        fallback = candidates[-1]
        return [clamp_text(line, max_chars) for line in fallback]

    def _gift_summary_text(self, name: str, summary: dict[str, Any]) -> str:
        if not summary or not summary.get("records"):
            return f"{name} 暂无记录"
        blind_net = summary.get("blind_net") or 0
        if blind_net > 0:
            net_text = f"赚{blind_net / 1000.0:.1f}元"
        elif blind_net < 0:
            net_text = f"亏{abs(blind_net) / 1000.0:.1f}元"
        else:
            net_text = "不赚不亏"
        line = (
            f"{name} 礼{(summary.get('total_value') or 0) / 1000.0:.1f} "
            f"盲盒{(summary.get('blind_cost') or 0) / 1000.0:.1f} "
            f"{net_text}"
        )
        return clamp_text(line, self._cfg_int("send.max_chars", 20))

    async def _handle_danmaku_command(self, room: RoomRuntime, event: LiveEvent, text: str) -> bool:
        if not self._cfg_bool("danmaku_commands.enabled", True) or not text:
            return False
        prefix = str(self._cfg("danmaku_commands.prefix", "#") or "#")
        if not prefix or not text.startswith(prefix):
            return False
        body = text[len(prefix):].strip()
        if not body:
            return False
        parts = body.split()
        head = parts[0]
        if head not in ("礼物", "盲盒", "记录", "查询", "礼物榜", "账单榜", "礼物统计", "本房礼物", "今日礼物", "今日收入", "今日礼物统计", "签到", "签到榜"):
            return False
        cooldown = max(0, self._cfg_int("danmaku_commands.cooldown", 10))
        if not self._cooldown_ok(room.last_danmaku_cmd, (event.uid, head), cooldown):
            return True
        try:
            if head in ("签到", "签到榜"):
                return await self._handle_checkin_command(room, event, head)
            room_filter = int(room.real_room_id or room.room_id or 0) or None
            if head in ("今日礼物", "今日收入", "今日礼物统计"):
                since = checkin_day_start(reset_hour=self._cfg_int("checkin.reset_hour", 4))
                summary = await self._ledger.summary(room_id=room_filter, since_ts=since)
                for line in self._gift_room_summary_lines(summary, today=True):
                    self._enqueue(room, line, "今日礼物统计")
                return True
            if head in ("礼物统计", "本房礼物"):
                summary = await self._ledger.summary(room_id=room_filter)
                for line in self._gift_room_summary_lines(summary):
                    self._enqueue(room, line, "礼物统计")
                return True
            if head in ("礼物榜", "账单榜"):
                users = await self._ledger.users(room_id=room_filter, limit=3)
                if not users:
                    self._enqueue(room, "暂无记录", "礼物榜")
                    return True
                parts_text = []
                for user in users:
                    net = user.get("blind_net") or 0
                    tag = f"赚{net / 1000.0:.1f}元" if net > 0 else f"亏{abs(net) / 1000.0:.1f}元" if net < 0 else "平"
                    parts_text.append(f"{user.get('uname')}{tag}")
                self._enqueue(room, clamp_text("榜:" + " ".join(parts_text), self._cfg_int("send.max_chars", 20)), "礼物榜")
                return True

            target_uid = event.uid
            target_name = event.uname
            if len(parts) > 1:
                if not self._is_query_admin(room, event):
                    self._enqueue(room, "只能查询自己的记录", "礼物查询")
                    return True
                target_uid, resolved = await self.gift_find_user(parts[1])
                if target_uid is None:
                    self._enqueue(room, "没有找到该用户的记录", "礼物查询")
                    return True
                target_name = resolved or parts[1]
            summary = await self._ledger.summary(uid=target_uid, room_id=room_filter)
            self._enqueue(room, self._gift_summary_text(target_name, summary), f"礼物查询 {target_name}")
        except Exception as exc:  # noqa: BLE001
            logger.debug("[BiliWelcome] 弹幕礼物查询失败: %s", exc)
        return True

    def _checkin_room_id(self, room: RoomRuntime) -> int:
        return int(room.real_room_id or room.room_id or 0)

    def _has_room_medal(self, room: RoomRuntime, event: LiveEvent) -> bool:
        anchor_uid = int(room.anchor_uid or 0)
        if (
            anchor_uid
            and int(event.uid or 0) == anchor_uid
            and self._cfg_bool("checkin.allow_anchor", True)
        ):
            return True
        if not self._cfg_bool("checkin.require_medal", True):
            return True
        min_level = max(1, self._cfg_int("checkin.medal_min_level", 1))
        if int(event.medal_level or 0) < min_level:
            return False
        medal_uid = int(event.medal_uid or 0)
        if medal_uid <= 0:
            return False
        return not anchor_uid or medal_uid == anchor_uid

    @staticmethod
    def _is_fan_club_gift(event: LiveEvent) -> bool:
        name = str(event.gift_name or "")
        return "粉丝团" in name or "灯牌" in name

    async def _checkin_once(
        self,
        room: RoomRuntime,
        event: LiveEvent,
        source: str,
        force: bool = False,
    ) -> tuple[dict[str, Any], str] | None:
        if not self._cfg_bool("checkin.enabled", True):
            return None
        if not force and not self._has_room_medal(room, event):
            return None
        reset_hour = self._cfg_int("checkin.reset_hour", 4)
        stats = await self._checkins.checkin(
            self._checkin_room_id(room),
            event.uid,
            event.uname,
            ts=event.ts or time.time(),
            source=source,
            reset_hour=reset_hour,
        )
        context = self._ctx(room, event)
        context.update(
            {
                "today": "已打卡" if stats.get("today_checked") else "未打卡",
                "date": stats.get("date") or "",
                "streak": stats.get("streak") or 0,
                "total": stats.get("total") or 0,
            }
        )
        template_key = "success_template" if stats.get("created") else "already_template"
        default = (
            "打卡成功！连签{streak}天，累计{total}天"
            if stats.get("created")
            else "今日已打卡，连签{streak}天，累计{total}天"
        )
        template = normalize_checkin_template(self._cfg(f"checkin.{template_key}", default) or default)
        return stats, self._render(template, context)

    async def _auto_checkin(self, room: RoomRuntime, event: LiveEvent, force: bool = False) -> None:
        if not self._cfg_bool("checkin.enabled", True):
            return
        if not force and not self._cfg_bool("checkin.auto_on_enter", True):
            return
        try:
            result = await self._checkin_once(room, event, "auto" if not force else "medal_join", force=force)
        except Exception as exc:  # noqa: BLE001
            logger.warning("[BiliWelcome] 自动签到失败: %s", exc)
            return
        if result and result[0].get("created") and self._cfg_bool("checkin.auto_reply", True):
            self._enqueue(room, result[1], f"签到 {event.uname}")

    async def _handle_checkin_command(self, room: RoomRuntime, event: LiveEvent, head: str) -> bool:
        if not self._cfg_bool("checkin.enabled", True):
            return False
        if head == "签到":
            try:
                result = await self._checkin_once(room, event, "danmaku")
            except Exception as exc:  # noqa: BLE001
                logger.warning("[BiliWelcome] 弹幕签到失败: %s", exc)
                self._enqueue(room, "打卡失败，请稍后再试", "签到")
                return True
            if result:
                self._enqueue(room, result[1], f"签到 {event.uname}")
            elif not self._has_room_medal(room, event):
                self._enqueue(room, "点亮本房间灯牌后才能打卡", "签到")
            return True
        if head == "签到榜":
            reset_hour = self._cfg_int("checkin.reset_hour", 4)
            board = await self._checkins.leaderboard(
                room_id=self._checkin_room_id(room),
                limit=3,
                reset_hour=reset_hour,
            )
            if not board:
                self._enqueue(room, "暂无打卡记录", "签到榜")
                return True
            parts = [
                f"{index}.{item.get('uname')} 累计{item.get('total')}天/连签{item.get('streak')}天"
                for index, item in enumerate(board, start=1)
            ]
            self._enqueue(room, clamp_text("打卡榜：" + " ".join(parts), self._cfg_int("send.max_chars", 20)), "签到榜")
            return True
        return False

    async def _process_event(self, room: RoomRuntime, event: LiveEvent) -> None:
        async with self._event_sem:
            try:
                await self._process_event_inner(room, event)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                room.last_error = f"{type(exc).__name__}: {exc}"
                logger.warning("[BiliWelcome] 房间 %s 处理事件失败: %s", room.room_id, exc)

    async def _process_event_inner(self, room: RoomRuntime, event: LiveEvent) -> None:
        if event.uid <= 0 or not event.uname:
            return
        if self._account_uid and str(event.uid) == str(self._account_uid):
            return
        ignore = set()
        for item in self._cfg("welcome.ignore_uids", []) or []:
            try:
                ignore.add(int(item))
            except (TypeError, ValueError):
                continue
        if event.uid in ignore:
            return

        now = time.time()
        kind = event.kind

        if kind == "medal_gain":
            if room.anchor_uid and event.medal_uid and int(event.medal_uid) != int(room.anchor_uid):
                return
            await self._auto_checkin(room, event, force=True)
            return

        if kind == "danmaku":
            text = str(event.raw_text or "").strip()
            if await self._handle_danmaku_command(room, event, text):
                return
            if not self._room_cfg(room, "keyword_reply", "enabled", False):
                return
            if not text or text[0] in "/#＃":
                return
            rules = parse_keyword_rules(self._room_cfg(room, "keyword_reply", "rules", ""))
            rule = match_keyword_rule(rules, text)
            if not rule:
                return
            cooldown = max(0, int(self._room_cfg(room, "keyword_reply", "cooldown", 30) or 0))
            key = (str(rule.get("keyword") or ""), bool(rule.get("exact")), event.uid)
            if not self._cooldown_ok(room.last_keyword, key, cooldown):
                return
            context = self._ctx(room, event)
            context["keyword"] = rule.get("keyword") or ""
            context["text"] = text
            reply = self._render(str(rule.get("reply") or ""), context)
            if not reply.strip():
                return
            room.stats["keywords"] += 1
            self._enqueue(room, reply, f"关键词 {event.uname}")
            return

        if kind == "enter":
            await self._auto_checkin(room, event)
            if not self._room_cfg(room, "welcome", "enabled", True):
                return
            if not self._cooldown_ok(room.last_welcome, event.uid, self._room_cfg(room, "welcome", "welcome_cooldown", 600)):
                return
            guard = int(event.guard_level or 0)
            uid_template = self._uid_welcome_template(room, event.uid)
            if uid_template:
                context = self._ctx(room, event, guard=GUARD_NAMES.get(guard, "大航海") if guard > 0 else "")
                text = self._render(uid_template, context)
            elif guard > 0 and self._room_cfg(room, "welcome", "guard_enabled", True):
                guard_tpl = self._room_cfg(room, "welcome", "guard_templates", DEFAULT_GUARD_TEMPLATES) or {}
                key = {3: "captain", 2: "commander", 1: "governor"}.get(guard, "captain")
                template = str(guard_tpl.get(key) or DEFAULT_GUARD_TEMPLATES.get(key, DEFAULT_WELCOME))
                context = self._ctx(room, event, guard=GUARD_NAMES.get(guard, "大航海"))
                text = await self._compose(room, "guard_welcome", template, context)
            else:
                templates = split_templates(self._room_cfg(room, "welcome", "welcome_templates", DEFAULT_WELCOME))
                template = pick_template(templates) or DEFAULT_WELCOME
                context = self._ctx(room, event)
                text = await self._compose(room, "welcome", template, context)
            room.stats["welcomed"] += 1
            self._enqueue(room, text, f"欢迎 {event.uname}")

        elif kind == "follow":
            if not self._room_cfg(room, "thanks", "follow_enabled", True):
                return
            template = str(self._room_cfg(room, "thanks", "follow_template", DEFAULT_FOLLOW))
            room.stats["thanks"] += 1
            self._enqueue(room, self._render(template, self._ctx(room, event)), f"关注 {event.uname}")

        elif kind == "share":
            if not self._room_cfg(room, "thanks", "share_enabled", True):
                return
            template = str(self._room_cfg(room, "thanks", "share_template", DEFAULT_SHARE))
            room.stats["thanks"] += 1
            self._enqueue(room, self._render(template, self._ctx(room, event)), "分享直播间")

        elif kind == "gift":
            await self._record_gift(room, event)
            if self._is_fan_club_gift(event):
                await self._auto_checkin(room, event, force=True)
            self._queue_gift_batch(room, event)

        elif kind == "guard_enter":
            await self._auto_checkin(room, event)
            if not self._room_cfg(room, "welcome", "guard_enabled", True):
                return
            if not self._cooldown_ok(room.last_welcome, event.uid, self._room_cfg(room, "welcome", "welcome_cooldown", 600)):
                return
            guard = int(event.guard_level or 0)
            uid_template = self._uid_welcome_template(room, event.uid)
            if uid_template:
                template = uid_template
            else:
                guard_tpl = self._room_cfg(room, "welcome", "guard_templates", DEFAULT_GUARD_TEMPLATES) or {}
                key = {3: "captain", 2: "commander", 1: "governor"}.get(guard, "captain")
                template = str(guard_tpl.get(key) or DEFAULT_GUARD_TEMPLATES.get(key, DEFAULT_WELCOME))
            room.stats["welcomed"] += 1
            self._enqueue(room, self._render(template, self._ctx(room, event, guard=GUARD_NAMES.get(guard, "大航海"))), f"大航海 {event.uname}")

        elif kind == "guard_buy":
            await self._record_gift(room, event)
            await self._auto_checkin(room, event, force=True)
            if not self._room_cfg(room, "thanks", "guard_buy_enabled", True):
                return
            guard = int(event.guard_level or 0)
            template = str(self._room_cfg(room, "thanks", "guard_buy_template", DEFAULT_GUARD_BUY))
            room.stats["thanks"] += 1
            self._enqueue(room, self._render(template, self._ctx(room, event, guard=GUARD_NAMES.get(guard, "大航海"))), f"上舰 {event.uname}")

        elif kind == "like":
            if not self._room_cfg(room, "thanks", "like_enabled", True):
                return
            if not self._cooldown_ok(room.last_like, event.uid, self._room_cfg(room, "thanks", "like_cooldown", 60)):
                return
            template = str(self._room_cfg(room, "thanks", "like_template", DEFAULT_LIKE))
            room.stats["thanks"] += 1
            self._enqueue(room, self._render(template, self._ctx(room, event)), f"点赞 {event.uname}")

        for table in (room.last_welcome, room.last_like, room.last_keyword, room.last_danmaku_cmd):
            if len(table) > 5000:
                kept = list(table.items())[-2000:]
                table.clear()
                table.update(kept)

    @staticmethod
    def _cooldown_ok(table: dict, key: Any, seconds: float) -> bool:
        now = time.time()
        last = table.get(key, 0.0)
        if seconds > 0 and now - last < seconds:
            return False
        table[key] = now
        return True

    def _ctx(self, room: RoomRuntime, event: LiveEvent, guard: str = "") -> dict[str, Any]:
        return {
            "uname": event.uname,
            "uid": event.uid,
            "room_id": room.real_room_id or room.room_id,
            "guard": guard or GUARD_NAMES.get(int(event.guard_level or 0), ""),
            "up_name": self._account_name or "主播",
            "gift_name": event.gift_name,
            "gift_num": event.gift_num,
            "price": f"{event.price:.1f}",
            "time": time.strftime("%H:%M"),
        }

    def _render(self, template: str, context: dict[str, Any]) -> str:
        return render_template(template, context)

    async def _compose(self, room: RoomRuntime, kind: str, template: str, context: dict[str, Any]) -> str:
        if not self._room_cfg(room, "ai", "enabled", False):
            return self._render(template, context)
        if kind not in ("welcome", "guard_welcome"):
            return self._render(template, context)
        text = await self._ai_text(room, kind, context)
        if text.strip():
            room.stats["ai_ok"] += 1
            return text
        room.stats["ai_fail"] += 1
        return self._render(template, context)

    async def _ai_text(self, room: RoomRuntime, kind: str, context: dict[str, Any]) -> str:
        async with self._ai_sem:
            try:
                ai_cfg = self._room_ai_cfg(room)
                system_prompt = str(
                    ai_cfg.get("ai_system_prompt")
                    or "你是直播间欢迎助手，语气热情、简短、自然。"
                )
                guard = context.get("guard") or ""
                max_chars = int(ai_cfg.get("ai_max_chars") or 25)
                prompt = (
                    f"观众「{context.get('uname')}」进入了 B 站直播间"
                    + (f"，身份是{guard}" if guard else "")
                    + f"。请生成一句欢迎语，不要超过 {max_chars} 个字，"
                    "不要使用引号、不要艾特人、不要加话题标签，只输出欢迎语本身。"
                )
                return await self._ai_generate(ai_cfg, prompt, system_prompt)
            except asyncio.TimeoutError:
                logger.warning("[BiliWelcome] AI 生成超时，回退模板")
                return ""
            except Exception as exc:  # noqa: BLE001
                logger.warning("[BiliWelcome] AI 生成失败，回退模板: %s", exc)
                return ""

    def _room_ai_cfg(self, room: RoomRuntime) -> dict[str, Any]:
        base = self._cfg("ai", {})
        base = base if isinstance(base, dict) else {}
        overrides = room.config.get("overrides")
        override = overrides.get("ai") if isinstance(overrides, dict) else {}
        return deep_merge(base, override if isinstance(override, dict) else {})

    async def test_ai(self, prompt: str = "请用一句话欢迎观众小明进入直播间。") -> str:
        ai_cfg = self._cfg("ai", {})
        ai_cfg = ai_cfg if isinstance(ai_cfg, dict) else {}
        system_prompt = str(ai_cfg.get("ai_system_prompt") or "你是直播间欢迎助手。")
        return await self._ai_generate(ai_cfg, str(prompt), system_prompt)

    async def generate_test_welcome(self, room: RoomRuntime, uname: str) -> str:
        """用指定房间的 AI 配置生成一条测试欢迎语（不发送）。"""
        ai_cfg = self._room_ai_cfg(room)
        system_prompt = str(ai_cfg.get("ai_system_prompt") or "你是直播间欢迎助手，语气热情、简短、自然。")
        ai_chars = int(ai_cfg.get("ai_max_chars") or 25)
        send_chars = self._cfg_int("send.max_chars", 20)
        limit = min(ai_chars, send_chars) if send_chars > 0 else ai_chars
        prompt = (
            f"观众「{uname}」进入了 B 站直播间。请生成一句欢迎语，"
            f"不要超过 {limit} 个字，不要使用引号、不要艾特人、不要加话题标签，"
            "只输出欢迎语本身。"
        )
        text = await self._ai_generate(ai_cfg, prompt, system_prompt)
        return clamp_text(text, limit)

    async def _ai_generate(self, ai_cfg: dict[str, Any], prompt: str, system_prompt: str) -> str:
        mode = str(ai_cfg.get("mode") or "astrbot").strip().lower()
        timeout = max(2.0, float(ai_cfg.get("timeout") or 8.0))
        if mode == "custom":
            return await asyncio.wait_for(
                self._custom_ai_text(ai_cfg, prompt, system_prompt),
                timeout=timeout,
            )

        provider_id = str(ai_cfg.get("provider_id") or "").strip()
        provider = None
        if provider_id:
            provider = await self.context.provider_manager.get_provider_by_id(provider_id)
        if provider is None:
            provider = await self.context.get_using_provider_async()
        if provider is None:
            raise RuntimeError("AstrBot 没有可用的对话模型提供商")
        response = await asyncio.wait_for(
            provider.text_chat(prompt=prompt, system_prompt=system_prompt),
            timeout=timeout,
        )
        return str(getattr(response, "completion_text", "") or "")

    async def _custom_ai_text(self, ai_cfg: dict[str, Any], prompt: str, system_prompt: str) -> str:
        base_url = str(ai_cfg.get("base_url") or "").strip()
        api_key = str(ai_cfg.get("api_key") or "").strip()
        model = str(ai_cfg.get("model") or "").strip()
        if not base_url:
            raise RuntimeError("自定义 AI 未填 Base URL")
        if not api_key:
            raise RuntimeError("自定义 AI 未填 API Key")
        if not model:
            raise RuntimeError("自定义 AI 未填模型名称")
        url = base_url.rstrip("/")
        if not url.endswith("/chat/completions"):
            url += "/chat/completions"
        payload = {
            "model": model,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": prompt},
            ],
            "temperature": float(ai_cfg.get("temperature") or 0.7),
            "max_tokens": int(ai_cfg.get("max_tokens") or 80),
            "stream": False,
        }
        headers = {
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        }
        timeout = max(2.0, float(ai_cfg.get("timeout") or 8.0))
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=timeout)) as session:
            async with session.post(url, json=payload, headers=headers) as response:
                body = await response.text()
                if response.status >= 400:
                    raise RuntimeError(f"AI 接口 HTTP {response.status}: {body[:300]}")
        try:
            data = json.loads(body)
        except Exception as exc:  # noqa: BLE001
            raise RuntimeError(f"AI 接口返回非 JSON: {body[:200]}") from exc
        choices = data.get("choices") if isinstance(data, dict) else None
        if not isinstance(choices, list) or not choices:
            raise RuntimeError(f"AI 接口没有 choices: {body[:200]}")
        message = choices[0].get("message") if isinstance(choices[0], dict) else None
        content = message.get("content") if isinstance(message, dict) else None
        if isinstance(content, list):
            content = "".join(str(part.get("text", "")) for part in content if isinstance(part, dict))
        return str(content or "").strip()

    # ------------------------------------------------------------------ 发送
    def _enqueue(self, room: RoomRuntime, text: str, meta: str = "", room_id: int | None = None) -> None:
        max_chars = self._cfg_int("send.max_chars", 20)
        cleaned = clamp_text(text, max_chars)
        if not cleaned:
            return
        item = (room.key, int(room_id or room.real_room_id or room.room_id), cleaned, meta)
        try:
            self._queue.put_nowait(item)
        except asyncio.QueueFull:
            room.stats["dropped"] += 1
            logger.warning("[BiliWelcome] 发送队列已满，丢弃：%s", cleaned)

    async def _sender_loop(self) -> None:
        while not self._closed:
            try:
                room_key, room_id, text, meta = await self._queue.get()
            except asyncio.CancelledError:
                raise
            room = self._get_room(room_key)
            try:
                if self._cfg_bool("send.dry_run", False):
                    logger.info("[BiliWelcome][dry-run] 房间 %s 将发送：%s（%s）", room_id, text, meta)
                    continue
                if not self._api or room_id <= 0:
                    if room:
                        room.stats["send_fail"] += 1
                    logger.warning("[BiliWelcome] 尚未连接直播间，丢弃：%s", text)
                    continue
                await self._send_with_retry(room, room_id, text)
            finally:
                self._queue.task_done()
                # B 站同一账号发言有频率限制；即使配置被改小也强制不低于 2.5 秒。
                interval = max(2.5, self._cfg_float("send.interval", 3.0))
                await asyncio.sleep(interval)

    async def _send_with_retry(self, room: RoomRuntime | None, room_id: int, text: str) -> None:
        retries = max(0, self._cfg_int("send.retry", 2))
        api = self._api
        if not api:
            return
        for attempt in range(retries + 1):
            try:
                await api.send_danmaku(room_id, text)
                if room:
                    room.stats["sent_ok"] += 1
                logger.info("[BiliWelcome] 房间 %s 已发送：%s", room_id, text)
                return
            except BiliSendError as exc:
                if room:
                    room.stats["send_fail"] += 1
                if exc.code in (1003212, 10030, 10031, 10032):
                    logger.warning("[BiliWelcome] 发送被拒 code=%s msg=%s 文本=%s", exc.code, exc.message, text)
                    return
                logger.warning("[BiliWelcome] 发送失败 code=%s msg=%s（第 %s 次）", exc.code, exc.message, attempt + 1)
            except BiliAuthError as exc:
                if room:
                    room.stats["send_fail"] += 1
                    room.last_error = str(exc)
                logger.error("[BiliWelcome] 登录态失效，停止发送：%s", exc)
                return
            except Exception as exc:  # noqa: BLE001
                if room:
                    room.stats["send_fail"] += 1
                logger.warning("[BiliWelcome] 发送异常：%s（第 %s 次）", exc, attempt + 1)
            await asyncio.sleep(max(3.0, self._cfg_float("send.interval", 3.0)))

    # ------------------------------------------------------------------ 指令
    @filter.command("biliwelcome")
    async def biliwelcome(self, event: AstrMessageEvent):
        """B站多直播间欢迎：/biliwelcome help 查看用法"""
        if not self._is_admin(event):
            yield event.plain_result("仅管理员可以使用 B站欢迎插件指令。")
            return

        raw = (event.message_str or "").strip()
        parts = raw.split()
        if parts and "biliwelcome" in parts[0].lower():
            parts = parts[1:]
        sub = parts[0].lower() if parts else "help"
        args = parts[1:]

        if sub in ("help", "帮助", "?"):
            yield event.plain_result(self._help_text())
            return

        if sub in ("status", "状态"):
            yield event.plain_result(self._status_text())
            return

        if sub in ("rooms", "房间"):
            yield event.plain_result(self._rooms_text())
            return

        if sub in ("start", "启动", "stop", "停止", "restart", "重连"):
            target = args[0] if args else "all"
            yield event.plain_result(await self._cmd_control(sub, target))
            return

        if sub in ("test", "测试"):
            room_arg = args[0] if args else ""
            uname = " ".join(args[1:]).strip() if len(args) > 1 else ("" if room_arg.isdigit() else " ".join(args).strip())
            async for item in self._cmd_test(event, uname or "测试观众", room_arg):
                yield item
            return

        if sub in ("login", "登录", "扫码"):
            async for item in self._cmd_login(event):
                yield item
            return

        if sub in ("gift", "礼物", "盲盒"):
            yield event.plain_result(await self._cmd_gift(args))
            return

        if sub in ("gifts", "账本", "礼物榜"):
            yield event.plain_result(await self._cmd_gifts(args))
            return

        if sub in ("recent", "最近"):
            count = 10
            if args and str(args[0]).isdigit():
                count = max(1, min(50, int(args[0])))
            yield event.plain_result(self._recent_text(count))
            return

        yield event.plain_result(f"未知子命令：{sub}\n\n{self._help_text()}")

    async def _cmd_control(self, action: str, target: str) -> str:
        target = str(target or "all").lower()
        if target in ("all", "全部", "所有"):
            if action in ("start", "启动"):
                ok, message = await self._start_all()
                return ("已启动：" if ok else "启动失败：") + message
            if action in ("stop", "停止"):
                await self._stop_all()
                return "已停止全部直播间。"
            await self._stop_all()
            ok, message = await self._start_all()
            return ("已重启：" if ok else "重启失败：") + message

        room = self._find_room(target)
        if not room:
            return f"找不到直播间：{target}"
        if action in ("start", "启动"):
            ok, message = await self._start_room(room)
            return ("已启动：" if ok else "启动失败：") + message
        if action in ("stop", "停止"):
            await self._stop_room(room)
            return f"已停止直播间 {room.room_id}。"
        await self._stop_room(room)
        ok, message = await self._start_room(room)
        return ("已重启：" if ok else "重启失败：") + message

    @staticmethod
    def _yuan(coin: Any) -> str:
        try:
            return f"{(float(coin or 0) / 1000.0):.2f}"
        except (TypeError, ValueError):
            return "0.00"

    @staticmethod
    def _net_text(coin: Any) -> str:
        try:
            value = float(coin or 0)
        except (TypeError, ValueError):
            value = 0.0
        if value < 0:
            return f"亏{abs(value) / 1000.0:.2f}元"
        if value > 0:
            return f"赚{value / 1000.0:.2f}元"
        return "不赚不亏"

    @staticmethod
    def _extract_room_filter(args: list[str]) -> tuple[int | None, list[str], str]:
        room_filter: int | None = None
        rest: list[str] = []
        for token in args or []:
            if not str(token).lower().startswith("room="):
                rest.append(str(token))
                continue
            raw = str(token).split("=", 1)[1].strip()
            if raw.lower() in ("all", "*"):
                room_filter = None
                continue
            try:
                value = int(raw)
                if value < 0:
                    raise ValueError
            except ValueError:
                return None, [], "房间号必须是数字，或 room=all"
            room_filter = value
        return room_filter, rest, ""

    async def _cmd_gift(self, args: list[str]) -> str:
        room_filter, rest, error = self._extract_room_filter(args)
        if error:
            return error
        text = " ".join(rest).strip()
        uid: int | None = None
        name = ""
        if text:
            uid, name = await self.gift_find_user(text)
            if uid is None:
                return f"没有找到「{text}」的礼物记录。"
        summary = await self._ledger.summary(uid=uid, room_id=room_filter)
        records = await self._ledger.records(uid=uid, room_id=room_filter, limit=6)
        title = f"{name}（UID {uid}）" if uid else "全部用户"
        room_title = f"房间 {room_filter}" if room_filter is not None else "全部房间"
        lines = [
            f"礼物账本：{title} · {room_title}",
            f"礼物总价值：¥{self._yuan(summary.get('total_value'))}",
            f"盲盒成本：¥{self._yuan(summary.get('blind_cost'))}",
            f"盲盒净盈亏：{self._net_text(summary.get('blind_net'))}",
            f"盲盒次数：{summary.get('blind_count') or 0}",
        ]
        if records:
            lines.append("最近记录：")
            for record in records:
                ts = time.strftime("%m-%d %H:%M", time.localtime(float(record.get("ts") or 0)))
                gift = f"盲盒[{record.get('box_name') or record.get('gift_name')}]" if record.get("blind") else str(record.get("gift_name") or "")
                net = self._yuan(record.get("net_coin"))
                lines.append(
                    f"{ts} {record.get('uname')} {gift} ×{record.get('gift_num')} "
                    f"价值¥{self._yuan(record.get('value_coin'))} 净¥{net}"
                )
        return "\n".join(lines)

    async def _cmd_gifts(self, args: list[str] | None = None) -> str:
        room_filter, _rest, error = self._extract_room_filter(args or [])
        if error:
            return error
        users = await self._ledger.users(room_id=room_filter, limit=10)
        room_title = f"房间 {room_filter}" if room_filter is not None else "全部房间"
        if not users:
            return f"{room_title}暂无礼物记录。"
        lines = [f"用户盲盒盈亏（{room_title}，净盈亏升序）："]
        for user in users:
            lines.append(
                f"{user.get('uname')}（{user.get('uid')}）"
                f" 盲盒成本¥{self._yuan(user.get('blind_cost'))}"
                f" 净{self._net_text(user.get('blind_net'))}"
                f" 次数{user.get('blind_count') or 0}"
            )
        return "\n".join(lines)

    def _is_admin(self, event: AstrMessageEvent) -> bool:
        try:
            if event.is_admin():
                return True
        except Exception:
            pass
        try:
            if event.get_platform_name() == "webchat":
                return True
        except Exception:
            pass
        sender = ""
        with contextlib.suppress(Exception):
            sender = str(event.get_sender_id() or "")
        admins = {str(item) for item in (self._cfg("commands.admin_uids", []) or [])}
        return bool(sender and sender in admins)

    async def _cmd_test(self, event: AstrMessageEvent, uname: str, room_arg: str = ""):
        room = self._find_room(room_arg) if room_arg else None
        if room is None:
            for candidate in self._rooms.values():
                if candidate.connected:
                    room = candidate
                    break
        if room is None:
            yield event.plain_result("当前没有已连接的直播间，请先启动。")
            return
        if not self._api:
            yield event.plain_result("HTTP 会话未初始化。")
            return
        templates = split_templates(self._room_cfg(room, "welcome", "welcome_templates", DEFAULT_WELCOME))
        template = pick_template(templates) or DEFAULT_WELCOME
        ctx = {
            "uname": uname,
            "uid": 0,
            "room_id": room.real_room_id or room.room_id,
            "guard": "",
            "up_name": self._account_name or "主播",
            "gift_name": "礼物",
            "gift_num": 1,
            "price": "0.0",
            "time": time.strftime("%H:%M"),
        }
        text = clamp_text(self._render(template, ctx), self._cfg_int("send.max_chars", 20))
        if self._cfg_bool("send.dry_run", False):
            logger.info("[BiliWelcome][dry-run] 测试欢迎：%s", text)
            yield event.plain_result(f"dry_run 已开启，只记录不发送：{text}")
            return
        try:
            await self._api.send_danmaku(room.real_room_id or room.room_id, text)
            room.stats["sent_ok"] += 1
            yield event.plain_result(f"测试弹幕已发送到 {room.room_id}：{text}")
        except BiliSendError as exc:
            yield event.plain_result(f"发送失败：code={exc.code} {exc.message}")
        except Exception as exc:  # noqa: BLE001
            yield event.plain_result(f"发送异常：{type(exc).__name__}: {exc}")

    async def _cmd_login(self, event: AstrMessageEvent):
        if self._login_task and not self._login_task.done():
            yield event.plain_result("已有扫码登录流程进行中，请先完成或等它过期。")
            return
        qr = BiliQrLogin()
        try:
            data = await qr.start()
        except Exception as exc:  # noqa: BLE001
            yield event.plain_result(f"二维码生成失败：{type(exc).__name__}: {exc}")
            return
        self._qr = qr
        qr_url = str(data.get("url") or "")
        image_path = self._data_dir / "qr.png"
        try:
            import qrcode

            image = qrcode.make(qr_url)
            image.save(image_path)
        except Exception as exc:  # noqa: BLE001
            logger.warning("[BiliWelcome] 二维码图片生成失败: %s", exc)
            yield event.plain_result(f"请用 B站 App 打开以下链接登录（二维码图片生成失败）：\n{qr_url}")
            return

        yield event.image_result(str(image_path))
        yield event.plain_result("请用 B站 App 扫码登录（约 3 分钟内有效），登录成功后会自动保存凭据并启动全部房间。")
        umo = event.unified_msg_origin
        self._login_task = self._spawn(self._poll_qr(qr, umo))

    async def _poll_qr(self, qr: BiliQrLogin, umo: str) -> None:
        deadline = time.time() + 180
        try:
            while time.time() < deadline:
                await asyncio.sleep(2.0)
                try:
                    code, data, cookies = await qr.poll()
                except Exception as exc:  # noqa: BLE001
                    logger.warning("[BiliWelcome] 扫码轮询异常: %s", exc)
                    continue
                if code == 0:
                    cred = Credential(
                        sessdata=cookies.get("SESSDATA", ""),
                        bili_jct=cookies.get("bili_jct", ""),
                        buvid3=cookies.get("buvid3", ""),
                        dedeuserid=cookies.get("DedeUserID", ""),
                    )
                    cred.extra = {
                        key: value
                        for key, value in cookies.items()
                        if key not in ("SESSDATA", "bili_jct", "buvid3", "DedeUserID")
                    }
                    if not cred.sessdata:
                        await self._notify(umo, "扫码成功但没有拿到 SESSDATA，请重试。")
                        return
                    try:
                        api = BiliApi(cred)
                        await api.start()
                        if not cred.buvid3:
                            buvid = await api.fetch_buvid()
                            if buvid:
                                cred.buvid3 = buvid
                        nav = await api.fetch_nav()
                        await api.close()
                        if nav.get("isLogin"):
                            self._account_name = str(nav.get("uname") or "")
                            self._account_uid = str(nav.get("mid") or "")
                    except Exception as exc:  # noqa: BLE001
                        logger.warning("[BiliWelcome] 登录态校验异常: %s", exc)
                    self._save_credential(cred)
                    await self._notify(
                        umo,
                        f"B站登录成功：{self._account_name or cred.dedeuserid or '未知账号'}（UID {self._account_uid or '?'}），正在重启全部房间。",
                    )
                    await self.apply_config()
                    return
                if code == 86038:
                    await self._notify(umo, "二维码已过期，请重新 /biliwelcome login。")
                    return
        finally:
            with contextlib.suppress(Exception):
                await qr.close()
            if self._qr is qr:
                self._qr = None

    async def _notify(self, umo: str, text: str) -> None:
        try:
            await self.context.send_message(umo, MessageChain().message(text))
        except Exception as exc:  # noqa: BLE001
            logger.warning("[BiliWelcome] 主动消息发送失败: %s", exc)

    # ------------------------------------------------------------------ 文本
    def _help_text(self) -> str:
        return (
            "B站多直播间欢迎插件\n"
            "/biliwelcome status — 所有房间状态\n"
            "/biliwelcome rooms — 房间列表\n"
            "/biliwelcome start|stop|restart [房间号|all]\n"
            "/biliwelcome test [房间号] [昵称]\n"
            "/biliwelcome gift [UID/昵称] [room=房间号] — 礼物/盲盒账本\n"
            "/biliwelcome gifts [room=房间号] — 用户盲盒盈亏榜\n"
            "直播弹幕：#礼物统计 — 本房间礼物总收入/盲盒成本/盈亏\n"
            "直播弹幕：#今日礼物 — 今日礼物收入/盲盒成本/盈亏\n"
            "/biliwelcome login — 扫码登录 B 站账号\n"
            "/biliwelcome recent [n] — 最近事件\n"
            "/biliwelcome help — 本帮助"
        )

    def _status_text(self) -> str:
        if not self._rooms:
            return "还没有配置直播间，请到 WebUI 面板添加。"
        lines = [f"账号：{self._account_name or self._credential.masked()}", f"房间数：{len(self._rooms)}"]
        for room in self._rooms.values():
            if room.connected:
                state = "已连接"
            elif room.waiting_live:
                state = "等待开播"
            else:
                state = "未连接"
            lines.append(
                f"- {room.room_id or room.anchor_uid}（{room.display_name}）[{state}] "
                f"欢迎 {room.stats['welcomed']} / 发送 {room.stats['sent_ok']}/{room.stats['send_fail']}"
            )
            if room.last_error:
                lines.append(f"  错误：{room.last_error}")
        return "\n".join(lines)

    def _rooms_text(self) -> str:
        if not self._rooms:
            return "还没有房间。"
        lines = ["房间列表："]
        for room in self._rooms.values():
            lines.append(
                f"- id={room.key} room={room.room_id or '?'} uid={room.anchor_uid or '?'} "
                f"display={room.display_name} enabled={'是' if room.enabled else '否'} note={room.note or ''}"
            )
        return "\n".join(lines)

    def _recent_text(self, count: int) -> str:
        if not self._global_recent:
            return "暂无事件。"
        lines = ["最近事件："]
        for item in list(self._global_recent)[:count]:
            ts = time.strftime("%H:%M:%S", time.localtime(float(item.get("ts") or 0)))
            lines.append(
                f"{ts} 房间{item.get('room_id')} {item.get('kind')} {item.get('uname')}({item.get('uid')})"
            )
        return "\n".join(lines)



