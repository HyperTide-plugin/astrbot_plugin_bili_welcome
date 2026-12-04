"""B 站直播弹幕 WebSocket 里用到的两种 protobuf 消息的最小解码器。

B 站从 2025 年起把 ``INTERACT_WORD`` / ``SEND_GIFT`` 换成了 protobuf 编码的
``INTERACT_WORD_V2`` / ``SEND_GIFT_V2``，原始 JSON 事件不保证还在。这里不引入
``protobuf`` 运行时，只按 wire format 读取需要的字段，避免给 AstrBot 增加依赖。

字段编号来自社区整理的 proto 定义：
- InteractWordV2: uid=1, uname=2, msg_type=5, fans_medal=9, privilege_type=16, uinfo=22
  - FansMedalInfo: target_id=1, medal_level=2, guard_level=9
  - UserInfo: medal=3 -> Medal: level=2, ruid=10, guard_level=11
- SendGiftV2: uid=1, uname=2, guard_level=5, gift_list=10
  - GiftItem: gift_name=2, num=3, price=5, total_coin=7, coin_type=8,
    batch_combo_id=12, action=18
"""

from __future__ import annotations

import base64
from typing import Any, Iterator

__all__ = [
    "decode_interact_word_v2",
    "decode_send_gift_v2",
    "decode_b64_pb",
]


def _read_varint(data: bytes, pos: int) -> tuple[int, int]:
    result = 0
    shift = 0
    length = len(data)
    while pos < length:
        byte = data[pos]
        pos += 1
        result |= (byte & 0x7F) << shift
        if not byte & 0x80:
            return result, pos
        shift += 7
        if shift > 63:
            raise ValueError("protobuf varint too long")
    raise ValueError("truncated protobuf varint")


def iter_fields(data: bytes) -> Iterator[tuple[int, int, Any]]:
    """Yield ``(field_number, wire_type, value)`` for one message payload."""
    pos = 0
    length = len(data)
    while pos < length:
        key, pos = _read_varint(data, pos)
        field_no = key >> 3
        wire_type = key & 0x07
        if field_no <= 0:
            raise ValueError("invalid protobuf field number")
        if wire_type == 0:  # varint
            value, pos = _read_varint(data, pos)
        elif wire_type == 1:  # 64-bit
            value = data[pos : pos + 8]
            pos += 8
        elif wire_type == 2:  # length-delimited
            size, pos = _read_varint(data, pos)
            value = data[pos : pos + size]
            pos += size
        elif wire_type == 5:  # 32-bit
            value = data[pos : pos + 4]
            pos += 4
        else:
            raise ValueError(f"unsupported protobuf wire type {wire_type}")
        if pos > length:
            raise ValueError("truncated protobuf message")
        yield field_no, wire_type, value


def _fields(data: bytes) -> dict[int, list[tuple[int, Any]]]:
    out: dict[int, list[tuple[int, Any]]] = {}
    for field_no, wire_type, value in iter_fields(data):
        out.setdefault(field_no, []).append((wire_type, value))
    return out


def _varint(fields: dict[int, list[tuple[int, Any]]], field_no: int, default: int = 0) -> int:
    for wire_type, value in fields.get(field_no, ()):
        if wire_type == 0 and isinstance(value, int):
            return value
    return default


def _string(fields: dict[int, list[tuple[int, Any]]], field_no: int, default: str = "") -> str:
    for wire_type, value in fields.get(field_no, ()):
        if wire_type == 2 and isinstance(value, (bytes, bytearray)):
            try:
                return bytes(value).decode("utf-8", errors="replace")
            except Exception:
                return default
    return default


def _messages(fields: dict[int, list[tuple[int, Any]]], field_no: int) -> list[bytes]:
    return [
        bytes(value)
        for wire_type, value in fields.get(field_no, ())
        if wire_type == 2 and isinstance(value, (bytes, bytearray))
    ]


def decode_b64_pb(value: Any) -> bytes:
    """Decode the base64 ``pb`` payload; tolerate bytes and missing padding."""
    if isinstance(value, (bytes, bytearray)):
        raw = bytes(value)
    else:
        text = str(value or "").strip()
        if not text:
            return b""
        raw = text.encode("ascii", errors="ignore")
    try:
        return base64.b64decode(raw + b"=" * (-len(raw) % 4), validate=False)
    except Exception:
        return b""


def decode_interact_word_v2(pb: bytes) -> dict[str, Any]:
    """Decode an ``INTERACT_WORD_V2`` payload into the fields the plugin needs."""
    fields = _fields(pb)
    uid = _varint(fields, 1)
    uname = _string(fields, 2)
    msg_type = _varint(fields, 5)
    timestamp = _varint(fields, 7)

    guard_level = 0
    medal_level = 0
    ruid = 0
    # 新版结构：uinfo.medal
    for uinfo in _messages(fields, 22):
        ufields = _fields(uinfo)
        for medal in _messages(ufields, 3):
            mfields = _fields(medal)
            guard_level = _varint(mfields, 11) or guard_level
            medal_level = _varint(mfields, 2) or medal_level
            ruid = _varint(mfields, 10) or ruid
    # 旧版/兼容结构：fans_medal
    if guard_level == 0:
        for medal in _messages(fields, 9):
            mfields = _fields(medal)
            guard_level = _varint(mfields, 9) or guard_level
            medal_level = _varint(mfields, 2) or medal_level
            ruid = _varint(mfields, 1) or ruid

    return {
        "uid": uid,
        "uname": uname,
        "msg_type": msg_type,
        "timestamp": timestamp,
        "privilege_type": _varint(fields, 16),
        "guard_level": guard_level,
        "medal_level": medal_level,
        "ruid": ruid,
    }


def decode_send_gift_v2(pb: bytes) -> dict[str, Any]:
    """Decode a ``SEND_GIFT_V2`` payload.

    Returns the sender info plus a ``gifts`` list, because one broadcast can
    carry several gift items (blind box / batch gifts).
    """
    fields = _fields(pb)
    sender = {
        "uid": _varint(fields, 1),
        "uname": _string(fields, 2),
        "guard_level": _varint(fields, 5),
    }
    gifts: list[dict[str, Any]] = []
    for item in _messages(fields, 10):
        gfields = _fields(item)
        gifts.append(
            {
                "gift_id": _varint(gfields, 1),
                "gift_name": _string(gfields, 2) or "礼物",
                "num": max(1, _varint(gfields, 3, 1)),
                "price": _varint(gfields, 5),
                "discount_price": _varint(gfields, 6),
                "total_coin": _varint(gfields, 7),
                "coin_type": _string(gfields, 8),
                "batch_combo_id": _string(gfields, 12),
                "combo_total_coin": _varint(gfields, 14),
                "action": _string(gfields, 18),
            }
        )

    blind: dict[str, Any] = {}
    blind_messages = _messages(fields, 9)
    if blind_messages:
        bfields = _fields(blind_messages[0])
        blind = {
            "original_gift_id": _varint(bfields, 2),
            "original_gift_name": _string(bfields, 3),
            "gift_action": _string(bfields, 5),
            "original_gift_price": _varint(bfields, 6),
            "gift_tip_price": _varint(bfields, 7),
        }
    return {**sender, "gifts": gifts, "blind": blind}
