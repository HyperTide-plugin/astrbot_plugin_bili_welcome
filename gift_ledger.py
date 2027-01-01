"""礼物计费与盲盒盈亏账本（SQLite）。

记录每次礼物/盲盒事件，支持按用户、房间、时间范围聚合与查询。
金额原始值统一为 B 站协议金瓜子；1000 金瓜子 = 1 元。
"""

from __future__ import annotations

import asyncio
import contextlib
import sqlite3
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .bili_client import LiveEvent

__all__ = ["GiftLedger", "gift_value_coin"]


def gift_value_coin(event: Any) -> int:
    """计算礼物的真实价值（金瓜子）。

    盲盒的 ``total_coin`` 在部分协议包里是盒子成本，不能直接当作爆出礼物价值。
    优先使用爆出礼物的单价字段（price / discount_price），再回退到总价字段。
    """
    num = max(1, int(getattr(event, "gift_num", 1) or 1))
    tip = int(getattr(event, "blind_tip_price", 0) or 0)
    unit = int(getattr(event, "unit_price_coin", 0) or 0)
    discount = int(getattr(event, "discount_price_coin", 0) or 0)
    total = int(getattr(event, "total_coin", 0) or 0)
    combo_total = int(getattr(event, "combo_total_coin", 0) or 0)
    if getattr(event, "is_blind", False):
        for candidate in (tip, unit, discount):
            if candidate > 0:
                return candidate * num
        if total > 0:
            return total
        return combo_total if combo_total > 0 else 0
    if total > 0:
        return total
    if combo_total > 0:
        return combo_total
    for candidate in (unit, discount):
        if candidate > 0:
            return candidate * num
    return 0


SCHEMA = """
CREATE TABLE IF NOT EXISTS gift_records (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts REAL NOT NULL,
    room_id INTEGER NOT NULL,
    uid INTEGER NOT NULL,
    uname TEXT NOT NULL,
    gift_id INTEGER DEFAULT 0,
    gift_name TEXT DEFAULT '',
    gift_num INTEGER DEFAULT 1,
    unit_price INTEGER DEFAULT 0,
    value_coin INTEGER DEFAULT 0,
    blind INTEGER DEFAULT 0,
    box_name TEXT DEFAULT '',
    box_price INTEGER DEFAULT 0,
    box_cost INTEGER DEFAULT 0,
    net_coin INTEGER DEFAULT 0,
    batch_id TEXT DEFAULT '',
    action TEXT DEFAULT '',
    cmd TEXT DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_gift_records_uid ON gift_records(uid);
CREATE INDEX IF NOT EXISTS idx_gift_records_room ON gift_records(room_id);
CREATE INDEX IF NOT EXISTS idx_gift_records_ts ON gift_records(ts);
CREATE INDEX IF NOT EXISTS idx_gift_records_batch ON gift_records(batch_id);
"""

SUMMARY_SQL = """
SELECT
    COUNT(*) AS records,
    COALESCE(SUM(value_coin), 0) AS total_value,
    COALESCE(SUM(box_cost), 0) AS blind_cost,
    COALESCE(SUM(CASE WHEN blind = 1 THEN net_coin ELSE 0 END), 0) AS blind_net,
    COALESCE(SUM(CASE WHEN blind = 1 THEN 1 ELSE 0 END), 0) AS blind_count,
    COALESCE(SUM(CASE WHEN blind = 0 THEN value_coin ELSE 0 END), 0) AS normal_value
FROM gift_records
"""

USERS_SQL = """
SELECT
    uid,
    MAX(uname) AS uname,
    COUNT(*) AS records,
    COALESCE(SUM(value_coin), 0) AS total_value,
    COALESCE(SUM(box_cost), 0) AS blind_cost,
    COALESCE(SUM(CASE WHEN blind = 1 THEN net_coin ELSE 0 END), 0) AS blind_net,
    COALESCE(SUM(CASE WHEN blind = 1 THEN 1 ELSE 0 END), 0) AS blind_count
FROM gift_records
"""


class GiftLedger:
    def __init__(self, path: Path):
        self.path = path

    def init(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._connection() as conn:
            conn.executescript(SCHEMA)

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.path), timeout=10)
        conn.row_factory = sqlite3.Row
        with conn:
            conn.execute("PRAGMA journal_mode=WAL")
        return conn

    @contextlib.contextmanager
    def _connection(self):
        conn = self._connect()
        try:
            with conn:
                yield conn
        finally:
            conn.close()

    async def record(self, room_id: int, event: "LiveEvent") -> dict[str, Any] | None:
        return await asyncio.to_thread(self._record_sync, room_id, event)

    def _record_sync(self, room_id: int, event: "LiveEvent") -> dict[str, Any] | None:
        gift_num = max(1, int(event.gift_num or 1))
        unit_price = int(getattr(event, "blind_tip_price", 0) or 0) or int(
            getattr(event, "unit_price_coin", 0) or 0
        ) or int(round(float(event.price or 0) * 1000))
        value_coin = gift_value_coin(event)
        box_cost = int(event.box_price or 0) * gift_num if event.is_blind else 0
        net_coin = value_coin - box_cost if event.is_blind else value_coin
        ts = float(event.ts or time.time())
        batch_id = str(event.batch_id or "")
        values = (
            ts,
            int(room_id),
            int(event.uid),
            str(event.uname or ""),
            int(event.gift_id or 0),
            str(event.gift_name or ""),
            gift_num,
            unit_price,
            value_coin,
            1 if event.is_blind else 0,
            str(event.box_name or ""),
            int(event.box_price or 0),
            box_cost,
            net_coin,
            batch_id,
            str(event.box_action or ""),
            str(event.cmd or ""),
        )
        with self._connection() as conn:
            if event.uname:
                conn.execute("UPDATE gift_records SET uname=? WHERE uid=?", (str(event.uname), int(event.uid)))
            if batch_id:
                row = conn.execute(
                    "SELECT id, gift_num, value_coin, box_cost, net_coin FROM gift_records "
                    "WHERE batch_id = ? AND uid = ? AND room_id = ? AND gift_name = ? "
                    "ORDER BY id DESC LIMIT 1",
                    (batch_id, int(event.uid), int(room_id), str(event.gift_name or "")),
                ).fetchone()
                if row:
                    total_num = int(row["gift_num"]) + gift_num
                    total_value = int(row["value_coin"]) + value_coin
                    total_cost = int(row["box_cost"]) + box_cost
                    total_net = int(row["net_coin"]) + net_coin
                    conn.execute(
                        "UPDATE gift_records SET ts=?, gift_num=?, unit_price=?, value_coin=?, "
                        "blind=?, box_name=?, box_price=?, box_cost=?, net_coin=?, "
                        "action=?, cmd=? WHERE id=?",
                        (
                            ts,
                            total_num,
                            unit_price,
                            total_value,
                            1 if event.is_blind else 0,
                            str(event.box_name or ""),
                            int(event.box_price or 0),
                            total_cost,
                            total_net,
                            str(event.box_action or ""),
                            str(event.cmd or ""),
                            int(row["id"]),
                        ),
                    )
                    return {"updated": int(row["id"]), "net_coin": total_net}
            cursor = conn.execute(
                "INSERT INTO gift_records "
                "(ts, room_id, uid, uname, gift_id, gift_name, gift_num, unit_price, "
                "value_coin, blind, box_name, box_price, box_cost, net_coin, batch_id, action, cmd) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                values,
            )
            return {"inserted": int(cursor.lastrowid), "net_coin": net_coin}

    async def summary(
        self,
        uid: int | None = None,
        room_id: int | None = None,
        days: int = 0,
        since_ts: float | None = None,
    ) -> dict[str, Any]:
        return await asyncio.to_thread(self._summary_sync, uid, room_id, days, since_ts)

    def _summary_sync(
        self,
        uid: int | None,
        room_id: int | None,
        days: int,
        since_ts: float | None = None,
    ) -> dict[str, Any]:
        where, params = self._where(uid, room_id, days, since_ts)
        sql = SUMMARY_SQL + where
        with self._connection() as conn:
            row = conn.execute(sql, params).fetchone()
        return dict(row) if row else {
            "records": 0,
            "total_value": 0,
            "blind_cost": 0,
            "blind_net": 0,
            "blind_count": 0,
            "normal_value": 0,
        }

    async def users(
        self,
        room_id: int | None = None,
        days: int = 0,
        limit: int = 100,
        uid: int | None = None,
    ) -> list[dict[str, Any]]:
        return await asyncio.to_thread(self._users_sync, room_id, days, limit, uid)

    def _users_sync(
        self,
        room_id: int | None,
        days: int,
        limit: int,
        uid: int | None = None,
    ) -> list[dict[str, Any]]:
        where, params = self._where(uid, room_id, days)
        sql = USERS_SQL + where + " GROUP BY uid ORDER BY blind_net ASC, blind_cost DESC LIMIT ?"
        params = list(params) + [max(1, min(500, int(limit)))]
        with self._connection() as conn:
            rows = conn.execute(sql, params).fetchall()
        return [dict(row) for row in rows]

    async def room_summary(self, uid: int | None = None, days: int = 0) -> list[dict[str, Any]]:
        return await asyncio.to_thread(self._room_summary_sync, uid, days)

    def _room_summary_sync(self, uid: int | None, days: int) -> list[dict[str, Any]]:
        where, params = self._where(uid, None, days)
        sql = (
            "SELECT room_id, COUNT(*) AS records, "
            "COALESCE(SUM(value_coin), 0) AS total_value, "
            "COALESCE(SUM(box_cost), 0) AS blind_cost, "
            "COALESCE(SUM(CASE WHEN blind = 1 THEN net_coin ELSE 0 END), 0) AS blind_net, "
            "COALESCE(SUM(CASE WHEN blind = 1 THEN 1 ELSE 0 END), 0) AS blind_count "
            "FROM gift_records" + where + " GROUP BY room_id ORDER BY total_value DESC"
        )
        with self._connection() as conn:
            rows = conn.execute(sql, params).fetchall()
        return [dict(row) for row in rows]

    async def records(
        self,
        uid: int | None = None,
        room_id: int | None = None,
        days: int = 0,
        limit: int = 50,
        blind_only: bool = False,
    ) -> list[dict[str, Any]]:
        return await asyncio.to_thread(self._records_sync, uid, room_id, days, limit, blind_only)

    def _records_sync(
        self,
        uid: int | None,
        room_id: int | None,
        days: int,
        limit: int,
        blind_only: bool,
    ) -> list[dict[str, Any]]:
        where, params = self._where(uid, room_id, days)
        if blind_only:
            where += (" AND " if where else " WHERE ") + "blind = 1"
        sql = (
            "SELECT id, ts, room_id, uid, uname, gift_name, gift_num, unit_price, value_coin, "
            "blind, box_name, box_price, box_cost, net_coin, batch_id, action "
            "FROM gift_records" + where + " ORDER BY ts DESC LIMIT ?"
        )
        params = list(params) + [max(1, min(500, int(limit)))]
        with self._connection() as conn:
            rows = conn.execute(sql, params).fetchall()
        return [dict(row) for row in rows]

    async def find_user(self, text: str) -> tuple[int | None, str]:
        return await asyncio.to_thread(self._find_user_sync, text)

    def _find_user_sync(self, text: str) -> tuple[int | None, str]:
        value = str(text or "").strip()
        if not value:
            return None, ""
        if value.isdigit():
            return int(value), ""
        with self._connection() as conn:
            row = conn.execute(
                "SELECT uid, MAX(uname) AS uname FROM gift_records WHERE uname LIKE ? "
                "GROUP BY uid ORDER BY COUNT(*) DESC LIMIT 1",
                (f"%{value}%",),
            ).fetchone()
        if row:
            return int(row["uid"]), str(row["uname"] or "")
        return None, ""

    @staticmethod
    def _where(
        uid: int | None,
        room_id: int | None,
        days: int,
        since_ts: float | None = None,
    ) -> tuple[str, list[Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if uid:
            clauses.append("uid = ?")
            params.append(int(uid))
        if room_id is not None:
            clauses.append("room_id = ?")
            params.append(int(room_id))
        if since_ts is not None:
            clauses.append("ts >= ?")
            params.append(float(since_ts))
        elif days and days > 0:
            clauses.append("ts >= ?")
            params.append(time.time() - int(days) * 86400)
        return (" WHERE " + " AND ".join(clauses) if clauses else ""), params

