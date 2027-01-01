"""B站多直播间欢迎插件的 AstrBot WebUI 后端。"""

from __future__ import annotations

import asyncio
import base64
import inspect
import io
import json
import re
import time
from pathlib import Path
from typing import Any

from astrbot.api import logger
from astrbot.api.web import error_response, json_response, request

from .bili_client import BiliApi, BiliAuthError, BiliQrLogin, BiliSendError, Credential
from .keywords import group_keyword_rules, parse_keyword_rules, serialize_keyword_rules
from .checkin_ledger import normalize_checkin_template
from .uid_welcome import parse_uid_welcome, serialize_uid_welcome
from .rooms_store import (
    OVERRIDE_GROUPS,
    deep_merge,
    duplicate_room,
    effective_group,
    new_room,
)
from .templates import clamp_text, pick_template, render_template, split_templates

PLUGIN_NAME = "astrbot_plugin_bili_welcome"
PAGE_PREFIX = f"/{PLUGIN_NAME}"
GROUP_LABELS = {
    "enabled": "总开关",
    "connection": "连接与账号",
    "account": "B站账号",
    "welcome": "进房欢迎",
    "thanks": "自动感谢",
    "keyword_reply": "关键词回复",
    "gift_notify": "礼物价值播报",
    "danmaku_commands": "弹幕查询指令",
    "ai": "AI 欢迎",
    "send": "发送控制",
    "commands": "指令权限",
}
ROOM_GROUPS = ("welcome", "thanks", "ai", "keyword_reply")


def _get_nested(data: Any, path) -> tuple[bool, Any]:
    current = data
    for key in path:
        if not isinstance(current, dict) or key not in current:
            return False, None
        current = current[key]
    return True, current


def _set_nested(data: dict, path, value: Any) -> None:
    keys = list(path)
    current = data
    for key in keys[:-1]:
        child = current.get(key)
        if not isinstance(child, dict):
            child = {}
            current[key] = child
        current = child
    current[keys[-1]] = value


def _walk_schema(items: dict[str, Any], prefix: tuple[str, ...] = ()):
    for key, field in items.items():
        if not isinstance(field, dict):
            continue
        path = prefix + (key,)
        yield path, field
        if field.get("type") == "object" and isinstance(field.get("items"), dict):
            yield from _walk_schema(field["items"], path)


def _coerce_value(field: dict[str, Any], value: Any) -> Any:
    kind = str(field.get("type") or "string")
    if kind == "bool":
        if isinstance(value, bool):
            return value
        return str(value).strip().lower() in ("1", "true", "yes", "on", "开")
    if kind == "int":
        return int(float(value))
    if kind == "float":
        return float(value)
    if kind == "list":
        if isinstance(value, (list, tuple)):
            return [str(item).strip() for item in value if str(item).strip()]
        return [item.strip() for item in re.split(r"[,，\n]", str(value or "")) if item.strip()]
    if kind == "object":
        return value if isinstance(value, dict) else {}
    return str(value if value is not None else "")


class BiliWelcomePageApi:
    def __init__(self, plugin: Any):
        self.plugin = plugin
        self._schema: dict[str, Any] | None = None
        self._qr: BiliQrLogin | None = None
        self._qr_key = ""
        self._lock = asyncio.Lock()

    # ------------------------------------------------------------------ setup
    def register_routes(self) -> None:
        register = getattr(self.plugin.context, "register_web_api", None)
        if not callable(register):
            logger.warning("[BiliWelcome] 当前 AstrBot 不支持插件 Web API")
            return
        routes = [
            ("/overview", self.get_overview, ["GET"], "Bili welcome overview"),
            ("/config", self.get_config, ["GET"], "Bili welcome global config"),
            ("/config/save", self.save_config, ["POST"], "Bili welcome save global config"),
            ("/resolve-uid", self.resolve_uid, ["POST"], "Resolve Bilibili room by UID"),
            ("/login/start", self.login_start, ["POST"], "Start Bilibili QR login"),
            ("/login/poll", self.login_poll, ["GET"], "Poll Bilibili QR login"),
            ("/control", self.control, ["POST"], "Start/stop all or one room"),
            ("/test", self.send_test, ["POST"], "Send test welcome"),
            ("/providers", self.get_providers, ["GET"], "List chat providers"),
            ("/keywords", self.get_keywords, ["GET"], "List keyword reply rules"),
            ("/keywords/save", self.save_keywords, ["POST"], "Save keyword reply rules"),
            ("/keywords/reset", self.reset_keywords, ["POST"], "Reset room keyword overrides"),
            ("/uid-welcome", self.get_uid_welcome, ["GET"], "List UID welcome rules"),
            ("/uid-welcome/save", self.save_uid_welcome, ["POST"], "Save UID welcome rules"),
            ("/welcome/overview", self.get_welcome_overview, ["GET"], "Welcome config scope"),
            ("/welcome/save", self.save_welcome, ["POST"], "Save welcome config scope"),
            ("/welcome/reset", self.reset_welcome, ["POST"], "Reset room welcome overrides"),
            ("/checkin/overview", self.get_checkin_overview, ["GET"], "Check-in overview"),
            ("/checkin/backfill", self.backfill_checkin, ["POST"], "Backfill a check-in"),
            ("/checkin/reset", self.reset_checkin, ["POST"], "Reset user check-ins"),
            ("/gifts/overview", self.gift_overview, ["GET"], "Gift and blind box ledger"),
            ("/ai/test", self.test_ai, ["POST"], "Test AI welcome generation"),
            ("/rooms", self.get_rooms, ["GET"], "List rooms"),
            ("/rooms/add", self.add_room, ["POST"], "Add room"),
            ("/rooms/update", self.update_room, ["POST"], "Update room"),
            ("/rooms/remove", self.remove_room, ["POST"], "Remove room"),
            ("/rooms/control", self.room_control, ["POST"], "Control one room"),
            ("/rooms/config", self.get_room_config, ["GET"], "Room template overrides"),
            ("/rooms/config/save", self.save_room_config, ["POST"], "Save room template overrides"),
        ]
        for path, handler, methods, desc in routes:
            register(f"{PAGE_PREFIX}{path}", handler, methods, desc)

    # ------------------------------------------------------------------ schema
    def _load_schema(self) -> dict[str, Any]:
        if self._schema is not None:
            return self._schema
        path = Path(__file__).with_name("_conf_schema.json")
        try:
            data = json.loads(path.read_text(encoding="utf-8-sig"))
            self._schema = data if isinstance(data, dict) else {}
        except Exception as exc:  # noqa: BLE001
            logger.warning("[BiliWelcome] 读取配置 schema 失败: %s", exc)
            self._schema = {}
        return self._schema

    def _values(self) -> dict[str, Any]:
        schema = self._load_schema()

        def build(items: dict[str, Any], prefix: tuple[str, ...]) -> dict[str, Any]:
            out: dict[str, Any] = {}
            for key, field in items.items():
                if not isinstance(field, dict):
                    continue
                path = prefix + (key,)
                if field.get("type") == "object" and isinstance(field.get("items"), dict):
                    out[key] = build(field["items"], path)
                    continue
                value = self.plugin._cfg(".".join(path), field.get("default"))
                if path == ("checkin", "success_template") or path == ("checkin", "already_template"):
                    value = normalize_checkin_template(value)
                out[key] = "" if field.get("secret") else value
            return out

        return build(schema, ())

    def _secrets(self) -> dict[str, bool]:
        result: dict[str, bool] = {}
        for path, field in _walk_schema(self._load_schema()):
            if field.get("secret"):
                _, value = _get_nested(self.plugin.config, path)
                result[".".join(path)] = bool(str(value or "").strip())
        return result

    def _overview_data(self) -> dict[str, Any]:
        plugin = self.plugin
        cred = getattr(plugin, "_credential", None) or Credential()
        rooms = [room.public_dict() for room in plugin._rooms.values()]
        connected = sum(1 for room in rooms if room["connected"])
        stats = {
            key: sum(int(room["stats"].get(key, 0)) for room in rooms)
            for key in ("welcomed", "thanks", "keywords", "sent_ok", "send_fail", "dropped", "ai_ok", "ai_fail", "events")
        }
        recent = list(getattr(plugin, "_global_recent", []))[:20]
        return {
            "connected": connected > 0,
            "connected_count": connected,
            "room_count": len(rooms),
            "rooms": rooms,
            "account": plugin._account_name or cred.masked(),
            "account_uid": getattr(plugin, "_account_uid", ""),
            "credential": {
                "logged_in": cred.logged_in,
                "can_send": cred.can_send,
                "masked": cred.masked(),
            },
            "stats": stats,
            "recent": recent,
            "last_error": getattr(plugin, "_last_error", ""),
            "uptime": int(time.time() - getattr(plugin, "_started_at", time.time())),
            "login_active": bool(self._qr is not None),
            "config": {
                "enabled": plugin._cfg_bool("enabled", True),
                "auto_start": plugin._cfg_bool("connection.auto_start", True),
                "dry_run": plugin._cfg_bool("send.dry_run", False),
                "ai_enabled": plugin._cfg_bool("ai.enabled", False),
            },
        }

    # ------------------------------------------------------------------ global config
    async def get_overview(self):
        return json_response(self._overview_data())

    async def get_config(self):
        return json_response(
            {
                "schema": self._load_schema(),
                "values": self._values(),
                "secrets": self._secrets(),
                "groups": GROUP_LABELS,
                "plugin": {"name": PLUGIN_NAME, "version": "1.12.8"},
            }
        )

    async def save_config(self):
        payload = await request.json(default={})
        values = payload.get("values") if isinstance(payload, dict) else None
        if not isinstance(values, dict):
            return error_response("缺少 values 配置对象", status_code=400)
        schema = self._load_schema()
        updates = []
        errors = []
        for path, field in _walk_schema(schema):
            if field.get("type") == "object":
                continue
            present, value = _get_nested(values, path)
            if not present:
                continue
            if field.get("secret") and not str(value or "").strip():
                continue
            try:
                updates.append((path, _coerce_value(field, value)))
            except (TypeError, ValueError) as exc:
                errors.append(f"{'.'.join(path)}: {exc}")
        if errors:
            return error_response("配置校验失败：" + "；".join(errors[:5]), status_code=400)
        for path, value in updates:
            _set_nested(self.plugin.config, path, value)
        saved = await self._persist()
        restarted, message = await self.plugin.apply_config()
        return json_response(
            {
                "saved": saved,
                "restarted": bool(restarted),
                "message": message,
                "overview": self._overview_data(),
            }
        )

    # ------------------------------------------------------------------ UID / rooms
    async def resolve_uid(self):
        payload = await request.json(default={})
        try:
            uid = int(str(payload.get("uid") or "").strip())
        except (TypeError, ValueError):
            return error_response("UID 必须是数字", status_code=400)
        if uid <= 0:
            return error_response("UID 必须大于 0", status_code=400)
        api = BiliApi(self.plugin._credential)
        try:
            await api.start()
            info = await api.resolve_room(0, uid)
            anchor = {}
            try:
                anchor = await api.fetch_anchor_info(uid)
            except Exception:
                pass
        except Exception as exc:  # noqa: BLE001
            return error_response(f"查询 UID 失败：{type(exc).__name__}: {exc}", status_code=502)
        finally:
            await api.close()
        room_id = int(info.get("room_id") or 0)
        if room_id <= 0:
            return error_response("这个 UID 没有开通直播间", status_code=404)
        return json_response(
            {
                "room_id": room_id,
                "anchor_uid": uid,
                "uname": anchor.get("uname") or "",
                "face": anchor.get("face") or "",
                "live_status": int(info.get("live_status") or 0),
            }
        )

    async def get_rooms(self):
        return json_response({"rooms": [room.public_dict() for room in self.plugin._rooms.values()]})

    async def add_room(self):
        payload = await request.json(default={})
        note = str(payload.get("note") or "").strip()
        anchor_name = str(payload.get("anchor_name") or "").strip()
        try:
            room_id = int(str(payload.get("room_id") or 0).strip())
        except (TypeError, ValueError):
            room_id = 0
        try:
            uid = int(str(payload.get("anchor_uid") or payload.get("uid") or 0).strip())
        except (TypeError, ValueError):
            uid = 0

        if room_id <= 0 and uid <= 0:
            return error_response("请填直播间号或主播 UID", status_code=400)
        if room_id <= 0:
            api = BiliApi(self.plugin._credential)
            try:
                await api.start()
                info = await api.resolve_room(0, uid)
                room_id = int(info.get("room_id") or 0)
                uid = int(info.get("anchor_uid") or uid)
                if room_id > 0 and uid > 0 and not anchor_name:
                    try:
                        anchor = await api.fetch_anchor_info(uid)
                        anchor_name = str(anchor.get("uname") or "").strip()
                    except Exception:
                        pass
            except Exception as exc:  # noqa: BLE001
                return error_response(f"UID 反查失败：{type(exc).__name__}: {exc}", status_code=502)
            finally:
                await api.close()
        if room_id <= 0:
            return error_response("没有解析到直播间号", status_code=404)
        if duplicate_room([room.config for room in self.plugin._rooms.values()], room_id):
            return error_response(f"直播间 {room_id} 已经在列表里", status_code=409)
        if not anchor_name or uid <= 0:
            api = BiliApi(self.plugin._credential)
            try:
                await api.start()
                if uid <= 0:
                    info = await api.resolve_room(room_id, 0)
                    uid = int(info.get("anchor_uid") or 0)
                if uid > 0 and not anchor_name:
                    anchor = await api.fetch_anchor_info(uid)
                    anchor_name = str(anchor.get("uname") or "").strip()
            except Exception:
                pass
            finally:
                await api.close()

        config = new_room(room_id, uid, note, anchor_name)
        room = self.plugin._new_room_runtime(config)
        self.plugin._rooms[room.key] = room
        self.plugin._save_room_configs()
        ok, message = True, "已添加"
        if self.plugin._cfg_bool("enabled", True) and self.plugin._cfg_bool("connection.auto_start", True):
            ok, message = await self.plugin._start_room(room)
        return json_response(
            {"ok": ok, "message": message, "room": room.public_dict(), "overview": self._overview_data()}
        )

    async def update_room(self):
        payload = await request.json(default={})
        room = self.plugin._find_room(str(payload.get("id") or payload.get("room_id") or ""))
        if not room:
            return error_response("找不到房间", status_code=404)
        restart = False
        for field, caster in (("room_id", int), ("anchor_uid", int)):
            if field in payload and payload[field] not in (None, ""):
                try:
                    value = caster(payload[field])
                except (TypeError, ValueError):
                    return error_response(f"{field} 必须是数字", status_code=400)
                if value != int(room.config.get(field) or 0):
                    room.config[field] = value
                    if field == "anchor_uid":
                        room.config["anchor_name"] = ""
                    restart = True
        if "note" in payload:
            room.config["note"] = str(payload.get("note") or "").strip()
        if "anchor_name" in payload:
            room.config["anchor_name"] = str(payload.get("anchor_name") or "").strip()
        if "enabled" in payload:
            enabled = bool(payload.get("enabled"))
            if enabled != bool(room.config.get("enabled", True)):
                room.config["enabled"] = enabled
                restart = True
        self.plugin._save_room_configs()
        if restart:
            await self.plugin._stop_room(room)
            if room.enabled and self.plugin._cfg_bool("enabled", True):
                await self.plugin._start_room(room)
        return json_response({"ok": True, "room": room.public_dict(), "overview": self._overview_data()})

    async def remove_room(self):
        payload = await request.json(default={})
        room = self.plugin._find_room(str(payload.get("id") or payload.get("room_id") or ""))
        if not room:
            return error_response("找不到房间", status_code=404)
        await self.plugin._stop_room(room)
        self.plugin._rooms.pop(room.key, None)
        self.plugin._save_room_configs()
        return json_response({"ok": True, "overview": self._overview_data()})

    async def room_control(self):
        payload = await request.json(default={})
        action = str(payload.get("action") or "").lower()
        room = self.plugin._find_room(str(payload.get("id") or payload.get("room_id") or ""))
        if not room:
            return error_response("找不到房间", status_code=404)
        if action == "start":
            ok, message = await self.plugin._start_room(room)
        elif action == "stop":
            await self.plugin._stop_room(room)
            ok, message = True, "已停止"
        elif action == "restart":
            await self.plugin._stop_room(room)
            ok, message = await self.plugin._start_room(room)
        else:
            return error_response("action 必须是 start/stop/restart", status_code=400)
        return json_response({"ok": ok, "message": message, "overview": self._overview_data()})

    async def get_room_config(self):
        room = self.plugin._find_room(str(request.query.get("id", "") or ""))
        if not room:
            return error_response("找不到房间", status_code=404)
        globals_map = {
            group: (self.plugin._cfg(group, {}) if isinstance(self.plugin._cfg(group, {}), dict) else {})
            for group in ROOM_GROUPS
        }
        overrides = room.config.get("overrides") if isinstance(room.config.get("overrides"), dict) else {}
        effective = {group: effective_group(globals_map, room.config, group) for group in ROOM_GROUPS}
        return json_response(
            {
                "room": room.public_dict(),
                "global": globals_map,
                "overrides": {group: overrides.get(group, {}) for group in ROOM_GROUPS},
                "effective": effective,
            }
        )

    async def save_room_config(self):
        payload = await request.json(default={})
        room = self.plugin._find_room(str(payload.get("id") or ""))
        if not room:
            return error_response("找不到房间", status_code=404)
        overrides = payload.get("overrides")
        if not isinstance(overrides, dict):
            return error_response("缺少 overrides", status_code=400)
        current = room.config.get("overrides")
        if not isinstance(current, dict):
            current = {}
        for group in ROOM_GROUPS:
            if group not in overrides:
                continue
            value = overrides.get(group)
            current[group] = deep_merge(
                current.get(group) if isinstance(current.get(group), dict) else {},
                value if isinstance(value, dict) else {},
            )
        room.config["overrides"] = current
        self.plugin._save_room_configs()
        return json_response({"ok": True, "room": room.public_dict(), "overview": self._overview_data()})

    # ------------------------------------------------------------------ control
    async def control(self):
        payload = await request.json(default={})
        action = str(payload.get("action") or "").lower()
        try:
            if action == "start":
                ok, message = await self.plugin._start_all()
            elif action == "stop":
                await self.plugin._stop_all()
                ok, message = True, "已停止全部房间"
            elif action == "restart":
                await self.plugin._stop_all()
                ok, message = await self.plugin._start_all()
            else:
                return error_response("action 必须是 start/stop/restart", status_code=400)
        except Exception as exc:  # noqa: BLE001
            return error_response(f"{type(exc).__name__}: {exc}", status_code=500)
        return json_response({"ok": ok, "message": message, "overview": self._overview_data()})

    async def send_test(self):
        payload = await request.json(default={})
        uname = str(payload.get("uname") or "").strip() or "测试观众"
        use_ai = bool(payload.get("use_ai"))
        room = self.plugin._find_room(str(payload.get("room_id") or payload.get("id") or ""))
        if room is None:
            for candidate in self.plugin._rooms.values():
                if candidate.connected:
                    room = candidate
                    break
        if room is None:
            return error_response("没有已连接的直播间，请先启动", status_code=409)
        if not self.plugin._api:
            return error_response("HTTP 会话未初始化", status_code=409)

        if use_ai:
            try:
                text = await self.plugin.generate_test_welcome(room, uname)
            except Exception as exc:  # noqa: BLE001
                return json_response(
                    {
                        "ok": False,
                        "ai": True,
                        "message": f"AI 生成失败：{type(exc).__name__}: {exc}",
                    }
                )
            if not text:
                return json_response({"ok": False, "ai": True, "message": "AI 返回空内容，未发送"})
        else:
            templates = split_templates(self.plugin._room_cfg(room, "welcome", "welcome_templates", "欢迎 {uname} 来到直播间~"))
            template = pick_template(templates) or "欢迎 {uname} 来到直播间~"
            ctx = {
                "uname": uname,
                "uid": 0,
                "room_id": room.real_room_id or room.room_id,
                "guard": "",
                "up_name": self.plugin._account_name or "主播",
                "gift_name": "礼物",
                "gift_num": 1,
                "price": "0.0",
                "time": time.strftime("%H:%M"),
            }
            text = clamp_text(render_template(template, ctx), self.plugin._cfg_int("send.max_chars", 20))

        if self.plugin._cfg_bool("send.dry_run", False):
            return json_response(
                {"ok": False, "dry_run": True, "ai": use_ai, "text": text, "message": "dry_run 已开启，未真实发送"}
            )
        try:
            await self.plugin._api.send_danmaku(room.real_room_id or room.room_id, text)
        except BiliSendError as exc:
            return json_response({"ok": False, "ai": use_ai, "code": exc.code, "message": exc.message, "text": text})
        except BiliAuthError as exc:
            return json_response({"ok": False, "ai": use_ai, "code": -101, "message": str(exc), "text": text})
        except Exception as exc:  # noqa: BLE001
            return json_response({"ok": False, "ai": use_ai, "code": -1, "message": f"{type(exc).__name__}: {exc}", "text": text})
        room.stats["sent_ok"] += 1
        return json_response(
            {
                "ok": True,
                "ai": use_ai,
                "text": text,
                "message": f"{'AI ' if use_ai else ''}已发送到 {room.room_id}",
            }
        )

    async def gift_overview(self):
        uid_raw = str(request.query.get("uid", "") or "").strip()
        room_raw = str(request.query.get("room_id", "") or "").strip()
        try:
            days = int(request.query.get("days", 0) or 0)
        except (TypeError, ValueError):
            days = 0
        try:
            limit = int(request.query.get("limit", 50) or 50)
        except (TypeError, ValueError):
            limit = 50
        room_id = int(room_raw) if room_raw.isdigit() else None
        uid: int | None = None
        user_name = ""
        if uid_raw:
            if uid_raw.isdigit():
                uid = int(uid_raw)
            else:
                uid, user_name = await self.plugin.gift_find_user(uid_raw)
                if uid is None:
                    return error_response("没有找到该用户的礼物记录", status_code=404)
        data = await self.plugin.gift_overview(uid=uid, room_id=room_id, days=days, limit=limit)
        data["uid"] = uid
        data["user_name"] = user_name
        return json_response(data)

    def _keyword_room_options(self) -> list[dict[str, Any]]:
        options = []
        for room in self.plugin._rooms.values():
            overrides = room.config.get("overrides")
            override = overrides.get("keyword_reply") if isinstance(overrides, dict) else None
            options.append(
                {
                    "id": room.key,
                    "room_id": room.real_room_id or room.room_id,
                    "label": room.display_name,
                    "has_override": bool(override),
                }
            )
        return options

    async def get_keywords(self):
        room_raw = str(request.query.get("room_id", "") or "").strip()
        room = None
        if room_raw:
            room = self.plugin._find_room(room_raw)
            if room is None:
                return error_response("没有找到该直播间", status_code=404)
        if room is not None:
            effective = effective_group(self.plugin.config, room.config, "keyword_reply")
            raw = str(effective.get("rules", "") or "")
            enabled = bool(effective.get("enabled", False))
            cooldown = int(effective.get("cooldown", 30) or 0)
            override = (room.config.get("overrides") or {}).get("keyword_reply")
            inherited = not bool(override)
        else:
            raw = str(self.plugin._cfg("keyword_reply.rules", "") or "")
            enabled = self.plugin._cfg_bool("keyword_reply.enabled", False)
            cooldown = self.plugin._cfg_int("keyword_reply.cooldown", 30)
            inherited = True
        return json_response(
            {
                "enabled": enabled,
                "cooldown": cooldown,
                "rules": group_keyword_rules(parse_keyword_rules(raw)),
                "raw": raw,
                "room_id": room.key if room is not None else "",
                "inherited": inherited,
                "room_options": self._keyword_room_options(),
            }
        )

    async def save_keywords(self):
        payload = await request.json(default={})
        if not isinstance(payload, dict):
            return error_response("缺少规则对象", status_code=400)
        rules = payload.get("rules")
        if not isinstance(rules, list):
            return error_response("rules 必须是数组", status_code=400)
        try:
            text = serialize_keyword_rules(rules)
            cooldown = max(0, min(3600, int(payload.get("cooldown", 30) or 0)))
        except (TypeError, ValueError) as exc:
            return error_response(f"关键词规则校验失败：{exc}", status_code=400)
        enabled = bool(payload.get("enabled", False))
        room_raw = str(payload.get("room_id") or "").strip()
        if room_raw:
            room = self.plugin._find_room(room_raw)
            if room is None:
                return error_response("没有找到该直播间", status_code=404)
            overrides = room.config.setdefault("overrides", {})
            overrides = overrides if isinstance(overrides, dict) else {}
            overrides["keyword_reply"] = {
                "enabled": enabled,
                "cooldown": cooldown,
                "rules": text,
            }
            room.config["overrides"] = overrides
            try:
                self.plugin._save_room_configs()
            except Exception as exc:  # noqa: BLE001
                return error_response(f"保存失败：{type(exc).__name__}: {exc}", status_code=500)
            saved = True
        else:
            config = self.plugin.config
            section = config.get("keyword_reply") if isinstance(config.get("keyword_reply"), dict) else {}
            section = dict(section)
            section["enabled"] = enabled
            section["cooldown"] = cooldown
            section["rules"] = text
            config["keyword_reply"] = section
            try:
                saved = await self._persist()
            except Exception as exc:  # noqa: BLE001
                return error_response(f"保存失败：{type(exc).__name__}: {exc}", status_code=500)
        return json_response(
            {
                "saved": bool(saved),
                "enabled": enabled,
                "cooldown": cooldown,
                "rules": group_keyword_rules(parse_keyword_rules(text)),
                "raw": text,
                "room_id": room_raw,
                "inherited": not bool(room_raw),
                "room_options": self._keyword_room_options(),
            }
        )

    async def reset_keywords(self):
        payload = await request.json(default={})
        if not isinstance(payload, dict):
            return error_response("缺少房间对象", status_code=400)
        room_raw = str(payload.get("room_id") or "").strip()
        if not room_raw:
            return error_response("缺少 room_id", status_code=400)
        room = self.plugin._find_room(room_raw)
        if room is None:
            return error_response("没有找到该直播间", status_code=404)
        overrides = room.config.get("overrides")
        if isinstance(overrides, dict):
            overrides.pop("keyword_reply", None)
        try:
            self.plugin._save_room_configs()
        except Exception as exc:  # noqa: BLE001
            return error_response(f"保存失败：{type(exc).__name__}: {exc}", status_code=500)
        effective = effective_group(self.plugin.config, room.config, "keyword_reply")
        return json_response(
            {
                "ok": True,
                "enabled": bool(effective.get("enabled", False)),
                "cooldown": int(effective.get("cooldown", 30) or 0),
                "rules": group_keyword_rules(parse_keyword_rules(str(effective.get("rules", "") or ""))),
                "room_id": room.key,
                "inherited": True,
                "room_options": self._keyword_room_options(),
            }
        )

    def _welcome_room_options(self) -> list[dict[str, Any]]:
        options = []
        for room in self.plugin._rooms.values():
            overrides = room.config.get("overrides")
            override = overrides.get("welcome") if isinstance(overrides, dict) else None
            options.append(
                {
                    "id": room.key,
                    "room_id": room.real_room_id or room.room_id,
                    "label": room.display_name,
                    "has_override": bool(override),
                }
            )
        return options

    def _welcome_effective_values(self, room: Any | None) -> dict[str, Any]:
        values = self._values().get("welcome", {})
        values = values if isinstance(values, dict) else {}
        if room is None:
            return dict(values)
        effective = effective_group(self.plugin.config, room.config, "welcome")
        return deep_merge(values, effective)

    async def get_welcome_overview(self):
        room_raw = str(request.query.get("room_id", "") or "").strip()
        room = None
        if room_raw:
            room = self.plugin._find_room(room_raw)
            if room is None:
                return error_response("没有找到该直播间", status_code=404)
        values = self._welcome_effective_values(room)
        override = (room.config.get("overrides") or {}).get("welcome") if room is not None else None
        return json_response(
            {
                "values": values,
                "uid_rules": parse_uid_welcome(values.get("uid_templates", "")),
                "room_id": room.key if room is not None else "",
                "inherited": not bool(override) if room is not None else True,
                "room_options": self._welcome_room_options(),
            }
        )

    async def save_welcome(self):
        payload = await request.json(default={})
        if not isinstance(payload, dict):
            return error_response("缺少欢迎配置对象", status_code=400)
        values = payload.get("values")
        values = values if isinstance(values, dict) else {}
        room_raw = str(payload.get("room_id") or "").strip()
        room = None
        if room_raw:
            room = self.plugin._find_room(room_raw)
            if room is None:
                return error_response("没有找到该直播间", status_code=404)
        merged = deep_merge(self._welcome_effective_values(room), values)
        rules = payload.get("rules")
        if rules is not None:
            if not isinstance(rules, list):
                return error_response("rules 必须是数组", status_code=400)
            try:
                merged["uid_templates"] = serialize_uid_welcome(rules)
            except (TypeError, ValueError) as exc:
                return error_response(f"UID 欢迎规则校验失败：{exc}", status_code=400)
        schema = self._load_schema()
        try:
            for path, field in _walk_schema(schema):
                if path[0] != "welcome" or field.get("type") == "object":
                    continue
                if path == ("welcome", "uid_templates"):
                    continue
                present, value = _get_nested(merged, path)
                if present:
                    _set_nested(merged, path, _coerce_value(field, value))
        except (TypeError, ValueError) as exc:
            return error_response(f"欢迎配置校验失败：{exc}", status_code=400)
        if room is not None:
            overrides = room.config.setdefault("overrides", {})
            overrides = overrides if isinstance(overrides, dict) else {}
            overrides["welcome"] = merged
            room.config["overrides"] = overrides
            try:
                self.plugin._save_room_configs()
            except Exception as exc:  # noqa: BLE001
                return error_response(f"保存失败：{type(exc).__name__}: {exc}", status_code=500)
            saved = True
        else:
            self.plugin.config["welcome"] = merged
            try:
                saved = await self._persist()
            except Exception as exc:  # noqa: BLE001
                return error_response(f"保存失败：{type(exc).__name__}: {exc}", status_code=500)
        return json_response(
            {
                "saved": bool(saved),
                "values": merged,
                "uid_rules": parse_uid_welcome(merged.get("uid_templates", "")),
                "room_id": room.key if room is not None else "",
                "inherited": not bool(room),
                "room_options": self._welcome_room_options(),
            }
        )

    async def reset_welcome(self):
        payload = await request.json(default={})
        if not isinstance(payload, dict):
            return error_response("缺少房间对象", status_code=400)
        room_raw = str(payload.get("room_id") or "").strip()
        if not room_raw:
            return error_response("缺少 room_id", status_code=400)
        room = self.plugin._find_room(room_raw)
        if room is None:
            return error_response("没有找到该直播间", status_code=404)
        overrides = room.config.get("overrides")
        if isinstance(overrides, dict):
            overrides.pop("welcome", None)
        try:
            self.plugin._save_room_configs()
        except Exception as exc:  # noqa: BLE001
            return error_response(f"保存失败：{type(exc).__name__}: {exc}", status_code=500)
        values = self._welcome_effective_values(room)
        return json_response(
            {
                "ok": True,
                "values": values,
                "uid_rules": parse_uid_welcome(values.get("uid_templates", "")),
                "room_id": room.key,
                "inherited": True,
                "room_options": self._welcome_room_options(),
            }
        )

    async def get_uid_welcome(self):
        raw = str(self.plugin._cfg("welcome.uid_templates", "") or "")
        return json_response(
            {
                "enabled": self.plugin._cfg_bool("welcome.uid_welcome_enabled", True),
                "rules": parse_uid_welcome(raw),
                "raw": raw,
            }
        )

    async def save_uid_welcome(self):
        payload = await request.json(default={})
        if not isinstance(payload, dict):
            return error_response("缺少规则对象", status_code=400)
        rules = payload.get("rules")
        if not isinstance(rules, list):
            return error_response("rules 必须是数组", status_code=400)
        try:
            text = serialize_uid_welcome(rules)
        except (TypeError, ValueError) as exc:
            return error_response(f"UID 欢迎规则校验失败：{exc}", status_code=400)
        enabled = bool(payload.get("enabled", True))
        config = self.plugin.config
        section = config.get("welcome") if isinstance(config.get("welcome"), dict) else {}
        section = dict(section)
        section["uid_welcome_enabled"] = enabled
        section["uid_templates"] = text
        config["welcome"] = section
        try:
            saved = await self._persist()
        except Exception as exc:  # noqa: BLE001
            return error_response(f"保存失败：{type(exc).__name__}: {exc}", status_code=500)
        return json_response({"saved": bool(saved), "enabled": enabled, "rules": parse_uid_welcome(text), "raw": text})

    async def get_checkin_overview(self):
        room_raw = str(request.query.get("room_id", "") or "").strip()
        uid_raw = str(request.query.get("uid", "") or "").strip()
        try:
            days = int(request.query.get("days", 0) or 0)
        except (TypeError, ValueError):
            days = 0
        room_id = int(room_raw) if room_raw.isdigit() else None
        uid: int | None = None
        user_name = ""
        if uid_raw:
            if uid_raw.isdigit():
                uid = int(uid_raw)
            else:
                uid, user_name = await self.plugin.gift_find_user(uid_raw)
                if uid is None:
                    return error_response("没有找到该用户的签到记录", status_code=404)
        reset_hour = self.plugin._cfg_int("checkin.reset_hour", 4)
        limit = max(3, min(100, self.plugin._cfg_int("checkin.leaderboard_size", 10)))
        summary = await self.plugin._checkins.summary(room_id=room_id, days=days, reset_hour=reset_hour)
        leaderboard = await self.plugin._checkins.leaderboard(room_id=room_id, limit=limit, reset_hour=reset_hour)
        records = await self.plugin._checkins.records(
            room_id=room_id,
            uid=uid,
            days=days,
            limit=100,
            reset_hour=reset_hour,
        )
        options: list[dict[str, Any]] = []
        seen: set[int] = set()
        for room in self.plugin._rooms.values():
            rid = int(room.real_room_id or room.room_id or 0)
            if rid <= 0 or rid in seen:
                continue
            seen.add(rid)
            options.append({"room_id": rid, "label": room.display_name})
        labels = {int(item["room_id"]): item["label"] for item in options}
        for rid in await self.plugin._checkins.room_ids():
            if rid in seen:
                continue
            seen.add(rid)
            label = "未关联房间" if rid == 0 else f"历史房间 {rid}"
            options.append({"room_id": rid, "label": label})
            labels[rid] = label
        for item in leaderboard:
            item.setdefault("uname", f"UID {item.get('uid')}")
        return json_response(
            {
                "summary": summary,
                "leaderboard": leaderboard,
                "records": records,
                "room_options": options,
                "selected_room": room_id,
                "uid": uid,
                "user_name": user_name,
                "today": summary.get("today"),
            }
        )

    async def backfill_checkin(self):
        payload = await request.json(default={})
        if not isinstance(payload, dict):
            return error_response("缺少补签参数", status_code=400)
        try:
            room_id = int(payload.get("room_id"))
            uid = int(payload.get("uid"))
            date_text = str(payload.get("date") or "").strip()
        except (TypeError, ValueError):
            return error_response("房间号、UID、日期不能为空", status_code=400)
        if room_id < 0 or uid <= 0 or not date_text:
            return error_response("房间号、UID、日期不合法", status_code=400)
        reset_hour = self.plugin._cfg_int("checkin.reset_hour", 4)
        try:
            result = await self.plugin._checkins.backfill(
                room_id=room_id,
                uid=uid,
                uname=str(payload.get("uname") or ""),
                date_text=date_text,
                reset_hour=reset_hour,
            )
        except ValueError as exc:
            return error_response(str(exc), status_code=400)
        if not result.get("created"):
            return error_response("该用户当天已经签到，无需补签", status_code=409)
        return json_response({"ok": True, "result": result})

    async def reset_checkin(self):
        payload = await request.json(default={})
        if not isinstance(payload, dict):
            return error_response("缺少重置参数", status_code=400)
        try:
            room_id = int(payload.get("room_id"))
            uid = int(payload.get("uid"))
        except (TypeError, ValueError):
            return error_response("房间号和 UID 不能为空", status_code=400)
        if room_id < 0 or uid <= 0:
            return error_response("房间号或 UID 不合法", status_code=400)
        deleted = await self.plugin._checkins.reset(room_id=room_id, uid=uid)
        return json_response({"ok": True, "deleted": deleted})

    async def get_providers(self):
        providers = []
        try:
            manager = getattr(self.plugin.context, "provider_manager", None)
            for method_name in ("get_all_chat_providers", "get_all_providers"):
                method = getattr(manager, method_name, None)
                if not callable(method):
                    continue
                items = method()
                if inspect.isawaitable(items):
                    items = await items
                for provider in items or []:
                    config = getattr(provider, "provider_config", None)
                    if isinstance(config, dict):
                        pid = str(config.get("id") or "")
                        name = str(config.get("name") or config.get("type") or pid)
                    else:
                        pid = str(getattr(provider, "provider_id", "") or "")
                        name = str(getattr(provider, "name", "") or pid)
                    if pid:
                        providers.append({"id": pid, "name": name})
                if providers:
                    break
        except Exception as exc:  # noqa: BLE001
            logger.debug("[BiliWelcome] 获取模型提供商失败: %s", exc)
        return json_response({"providers": providers})

    async def test_ai(self):
        payload = await request.json(default={})
        prompt = str(payload.get("prompt") or "").strip() or "请用一句话欢迎观众小明进入直播间。"
        ai_cfg = self.plugin._cfg("ai", {})
        ai_cfg = ai_cfg if isinstance(ai_cfg, dict) else {}
        try:
            text = await self.plugin.test_ai(prompt)
        except Exception as exc:  # noqa: BLE001
            return json_response(
                {
                    "ok": False,
                    "message": f"{type(exc).__name__}: {exc}",
                    "mode": ai_cfg.get("mode") or "astrbot",
                }
            )
        return json_response(
            {
                "ok": bool(str(text).strip()),
                "text": str(text).strip(),
                "mode": ai_cfg.get("mode") or "astrbot",
                "model": ai_cfg.get("model") or "",
                "message": "生成成功" if str(text).strip() else "模型返回空内容",
            }
        )

    # ------------------------------------------------------------------ login
    async def login_start(self):
        async with self._lock:
            await self._close_qr()
            qr = BiliQrLogin()
            try:
                data = await qr.start()
            except Exception as exc:  # noqa: BLE001
                return error_response(f"二维码生成失败：{type(exc).__name__}: {exc}", status_code=502)
            self._qr = qr
            self._qr_key = str(data.get("qrcode_key") or "")
            image = ""
            try:
                import qrcode

                img = qrcode.make(str(data.get("url") or ""))
                buffer = io.BytesIO()
                img.save(buffer, format="PNG")
                image = "data:image/png;base64," + base64.b64encode(buffer.getvalue()).decode("ascii")
            except Exception as exc:  # noqa: BLE001
                logger.warning("[BiliWelcome] WebUI 二维码图片生成失败: %s", exc)
            return json_response(
                {
                    "key": self._qr_key,
                    "image": image,
                    "url": str(data.get("url") or ""),
                    "expires_in": 180,
                }
            )

    async def login_poll(self):
        key = str(request.query.get("key", "") or "")
        if not self._qr or not key or key != self._qr_key:
            return error_response("扫码会话不存在或已过期", status_code=404)
        try:
            code, data, cookies = await self._qr.poll()
        except Exception as exc:  # noqa: BLE001
            return json_response({"status": "waiting", "message": str(exc)})
        if code == 86038:
            await self._close_qr()
            return json_response({"status": "expired", "message": "二维码已过期"})
        if code == 86090:
            return json_response({"status": "scanned", "message": "已扫码，等待手机确认"})
        if code != 0:
            return json_response({"status": "waiting", "message": str(data.get("message") or "")})

        cred = Credential(
            sessdata=cookies.get("SESSDATA", ""),
            bili_jct=cookies.get("bili_jct", ""),
            buvid3=cookies.get("buvid3", ""),
            dedeuserid=cookies.get("DedeUserID", ""),
        )
        cred.extra = {k: v for k, v in cookies.items() if k not in ("SESSDATA", "bili_jct", "buvid3", "DedeUserID")}
        if not cred.sessdata:
            await self._close_qr()
            return error_response("扫码成功但没有拿到 SESSDATA，请重试", status_code=502)
        account = ""
        account_uid = ""
        try:
            api = BiliApi(cred)
            await api.start()
            try:
                if not cred.buvid3:
                    buvid = await api.fetch_buvid()
                    if buvid:
                        cred.buvid3 = buvid
                nav = await api.fetch_nav()
                if nav.get("isLogin"):
                    account = str(nav.get("uname") or "")
                    account_uid = str(nav.get("mid") or "")
            finally:
                await api.close()
        except Exception as exc:  # noqa: BLE001
            logger.warning("[BiliWelcome] WebUI 登录态校验失败: %s", exc)
        self.plugin._save_credential(cred)
        self.plugin._account_name = account
        self.plugin._account_uid = account_uid
        await self._close_qr()
        ok, message = await self.plugin.apply_config()
        return json_response(
            {
                "status": "success",
                "account": account or cred.masked(),
                "account_uid": account_uid,
                "restarted": bool(ok),
                "message": message,
            }
        )

    async def _close_qr(self):
        qr, self._qr = self._qr, None
        self._qr_key = ""
        if qr:
            try:
                await qr.close()
            except Exception:  # noqa: BLE001
                pass

    async def _persist(self):
        config = self.plugin.config
        for name in ("save_config_async", "save_config"):
            method = getattr(config, name, None)
            if not callable(method):
                continue
            try:
                result = method()
                if inspect.isawaitable(result):
                    await result
                return True
            except TypeError:
                continue
            except Exception as exc:  # noqa: BLE001
                logger.warning("[BiliWelcome] 保存配置失败（%s）: %s", name, exc)
                return False
        return False
