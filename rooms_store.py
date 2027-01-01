"""多直播间配置存储（rooms.json）。

每个房间保存自己的房间号/主播 UID/启停/备注，以及可选的
welcome / thanks / ai / keyword_reply 覆盖配置；没有覆盖的字段回落到全局配置。
"""

from __future__ import annotations

import json
import os
import uuid
from pathlib import Path
from typing import Any

OVERRIDE_GROUPS = ("welcome", "thanks", "ai", "keyword_reply")


def deep_merge(base: Any, override: Any) -> Any:
    """递归合并 dict；override 优先，list/标量直接替换。"""
    if not isinstance(base, dict) or not isinstance(override, dict):
        return override if override is not None else base
    result = dict(base)
    for key, value in override.items():
        if key in result and isinstance(result[key], dict) and isinstance(value, dict):
            result[key] = deep_merge(result[key], value)
        else:
            result[key] = value
    return result


def new_room(room_id: int, anchor_uid: int = 0, note: str = "", anchor_name: str = "") -> dict[str, Any]:
    return {
        "id": uuid.uuid4().hex[:8],
        "room_id": int(room_id or 0),
        "anchor_uid": int(anchor_uid or 0),
        "anchor_name": str(anchor_name or "").strip(),
        "enabled": True,
        "note": str(note or "").strip(),
        "overrides": {group: {} for group in OVERRIDE_GROUPS},
    }


def normalize_room(raw: Any, index: int = 0) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    try:
        room_id = int(raw.get("room_id") or 0)
    except (TypeError, ValueError):
        room_id = 0
    try:
        anchor_uid = int(raw.get("anchor_uid") or 0)
    except (TypeError, ValueError):
        anchor_uid = 0
    if room_id <= 0 and anchor_uid <= 0:
        return None
    overrides = raw.get("overrides")
    normalized_overrides = {}
    for group in OVERRIDE_GROUPS:
        value = overrides.get(group) if isinstance(overrides, dict) else None
        normalized_overrides[group] = value if isinstance(value, dict) else {}
    return {
        "id": str(raw.get("id") or uuid.uuid4().hex[:8]),
        "room_id": room_id,
        "anchor_uid": anchor_uid,
        "anchor_name": str(raw.get("anchor_name") or "").strip(),
        "enabled": bool(raw.get("enabled", True)),
        "note": str(raw.get("note") or ""),
        "overrides": normalized_overrides,
    }


def load_rooms(
    path: Path,
    legacy_room_id: int = 0,
    legacy_anchor_uid: int = 0,
) -> tuple[list[dict[str, Any]], bool]:
    """读取 rooms.json；不存在时用旧单房间配置迁移。返回 (rooms, migrated)。"""
    if path.exists():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            raw_rooms = data.get("rooms") if isinstance(data, dict) else data
            if isinstance(raw_rooms, list):
                rooms = [room for index, item in enumerate(raw_rooms) if (room := normalize_room(item, index))]
                return rooms, False
        except Exception:
            pass

    if legacy_room_id > 0 or legacy_anchor_uid > 0:
        room = new_room(legacy_room_id, legacy_anchor_uid)
        room["note"] = "默认直播间"
        return [room], True
    return [], False


def save_rooms(path: Path, rooms: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {"version": 1, "rooms": rooms}
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(temp, path)


def effective_group(global_config: dict[str, Any], room: dict[str, Any], group: str) -> dict[str, Any]:
    base = global_config.get(group)
    base = base if isinstance(base, dict) else {}
    overrides = room.get("overrides")
    override = overrides.get(group) if isinstance(overrides, dict) else None
    override = override if isinstance(override, dict) else {}
    return deep_merge(base, override)


def duplicate_room(rooms: list[dict[str, Any]], room_id: int, exclude_id: str = "") -> bool:
    for room in rooms:
        if str(room.get("id")) == exclude_id:
            continue
        if int(room.get("room_id") or 0) == int(room_id):
            return True
    return False
