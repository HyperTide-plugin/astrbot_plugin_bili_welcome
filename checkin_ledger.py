"""直播间签到账本（SQLite）。

每个直播间、每个用户、每个签到自然日一条记录；自然日按 UTC+8 的
``reset_hour``（默认 04:00）切分。只记录签到，不发放积分或礼物。
"""

from __future__ import annotations

import asyncio
import contextlib
import sqlite3
import time
from datetime import date, datetime, time as dt_time, timedelta, timezone
from pathlib import Path
from typing import Any

__all__ = ["CheckinLedger", "CHECKIN_TZ", "checkin_day", "checkin_day_start", "normalize_checkin_template"]

CHECKIN_TZ = timezone(timedelta(hours=8))

_LEGACY_TEMPLATES = {
    "签到成功！今日已签到，连签{streak}天，累计{total}天": "打卡成功！连签{streak}天，累计{total}天",
    "今日已签到，连签{streak}天，累计{total}天": "今日已打卡，连签{streak}天，累计{total}天",
}


def normalize_checkin_template(value: Any) -> str:
    """把旧的“签到”回复模板迁移为 B 站可正常发送的“打卡”短文案。"""
    text = str(value or "")
    text = _LEGACY_TEMPLATES.get(text, text)
    return text.replace("签到", "打卡")


def checkin_day(ts: float | None = None, reset_hour: int = 4) -> date:
    """返回时间戳所属的签到自然日（默认 04:00 切换）。"""
    value = time.time() if ts is None else float(ts)
    local = datetime.fromtimestamp(value, CHECKIN_TZ) - timedelta(hours=int(reset_hour))
    return local.date()


def checkin_day_start(ts: float | None = None, reset_hour: int = 4) -> float:
    """返回当前签到自然日（默认 04:00 开始）的起始时间戳。"""
    value = time.time() if ts is None else float(ts)
    day = checkin_day(value, reset_hour)
    return datetime.combine(day, dt_time(hour=int(reset_hour)), tzinfo=CHECKIN_TZ).timestamp()


SCHEMA = """
CREATE TABLE IF NOT EXISTS checkin_records (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    room_id INTEGER NOT NULL,
    uid INTEGER NOT NULL,
    uname TEXT NOT NULL DEFAULT '',
    checkin_date TEXT NOT NULL,
    ts REAL NOT NULL,
    source TEXT NOT NULL DEFAULT 'danmaku',
    created_at REAL NOT NULL,
    UNIQUE(room_id, uid, checkin_date)
);
CREATE INDEX IF NOT EXISTS idx_checkin_room_date ON checkin_records(room_id, checkin_date);
CREATE INDEX IF NOT EXISTS idx_checkin_uid_room ON checkin_records(uid, room_id);
"""


class CheckinLedger:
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

    @staticmethod
    def _streak(dates: set[str], today: date) -> int:
        if not dates:
            return 0
        parsed = sorted({date.fromisoformat(item) for item in dates}, reverse=True)
        last = parsed[0]
        if last != today and last != today - timedelta(days=1):
            return 0
        expected = last
        count = 0
        for item in parsed:
            if item == expected:
                count += 1
                expected -= timedelta(days=1)
            elif item < expected:
                break
        return count

    async def checkin(
        self,
        room_id: int,
        uid: int,
        uname: str,
        ts: float | None = None,
        source: str = "danmaku",
        reset_hour: int = 4,
    ) -> dict[str, Any]:
        return await asyncio.to_thread(self._checkin_sync, room_id, uid, uname, ts, source, reset_hour)

    def _checkin_sync(
        self,
        room_id: int,
        uid: int,
        uname: str,
        ts: float | None,
        source: str,
        reset_hour: int,
    ) -> dict[str, Any]:
        now = time.time() if ts is None else float(ts)
        day = checkin_day(now, reset_hour).isoformat()
        with self._connection() as conn:
            if uname:
                conn.execute("UPDATE checkin_records SET uname=? WHERE uid=?", (str(uname), int(uid)))
            cursor = conn.execute(
                "INSERT OR IGNORE INTO checkin_records "
                "(room_id, uid, uname, checkin_date, ts, source, created_at) VALUES (?,?,?,?,?,?,?)",
                (int(room_id), int(uid), str(uname or ""), day, now, str(source or "danmaku"), time.time()),
            )
            created = cursor.rowcount > 0
            if not created and uname:
                conn.execute(
                    "UPDATE checkin_records SET uname=? WHERE room_id=? AND uid=? AND checkin_date=?",
                    (str(uname), int(room_id), int(uid), day),
                )
        stats = self._user_stats_sync(room_id, uid, reset_hour, now_ts=now)
        stats.update({"created": created, "date": day})
        return stats

    async def user_stats(
        self,
        room_id: int,
        uid: int,
        reset_hour: int = 4,
        now_ts: float | None = None,
    ) -> dict[str, Any]:
        return await asyncio.to_thread(self._user_stats_sync, room_id, uid, reset_hour, now_ts)

    def _user_stats_sync(
        self,
        room_id: int,
        uid: int,
        reset_hour: int,
        now_ts: float | None = None,
    ) -> dict[str, Any]:
        today = checkin_day(now_ts, reset_hour)
        with self._connection() as conn:
            rows = conn.execute(
                "SELECT checkin_date FROM checkin_records WHERE room_id=? AND uid=?",
                (int(room_id), int(uid)),
            ).fetchall()
        dates = {str(row["checkin_date"]) for row in rows}
        return {
            "today": today.isoformat(),
            "today_checked": today.isoformat() in dates,
            "streak": self._streak(dates, today),
            "total": len(dates),
        }

    async def records(
        self,
        room_id: int | None = None,
        uid: int | None = None,
        days: int = 0,
        limit: int = 100,
        reset_hour: int = 4,
    ) -> list[dict[str, Any]]:
        return await asyncio.to_thread(self._records_sync, room_id, uid, days, limit, reset_hour)

    def _records_sync(
        self,
        room_id: int | None,
        uid: int | None,
        days: int,
        limit: int,
        reset_hour: int = 4,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if room_id is not None:
            clauses.append("room_id = ?")
            params.append(int(room_id))
        if uid:
            clauses.append("uid = ?")
            params.append(int(uid))
        if days and days > 0:
            start = checkin_day(reset_hour=reset_hour) - timedelta(days=int(days) - 1)
            clauses.append("checkin_date >= ?")
            params.append(start.isoformat())
        where = " WHERE " + " AND ".join(clauses) if clauses else ""
        sql = (
            "SELECT id, room_id, uid, uname, checkin_date, ts, source, created_at "
            "FROM checkin_records" + where + " ORDER BY ts DESC LIMIT ?"
        )
        params.append(max(1, min(1000, int(limit))))
        with self._connection() as conn:
            rows = conn.execute(sql, params).fetchall()
        return [dict(row) for row in rows]

    async def leaderboard(self, room_id: int | None = None, limit: int = 10, reset_hour: int = 4) -> list[dict[str, Any]]:
        return await asyncio.to_thread(self._leaderboard_sync, room_id, limit, reset_hour)

    def _leaderboard_sync(self, room_id: int | None, limit: int, reset_hour: int) -> list[dict[str, Any]]:
        today = checkin_day(reset_hour=reset_hour)
        clauses: list[str] = []
        params: list[Any] = []
        if room_id is not None:
            clauses.append("room_id = ?")
            params.append(int(room_id))
        where = " WHERE " + " AND ".join(clauses) if clauses else ""
        with self._connection() as conn:
            rows = conn.execute(
                "SELECT uid, uname, checkin_date, ts FROM checkin_records" + where + " ORDER BY ts ASC",
                params,
            ).fetchall()
        users: dict[int, dict[str, Any]] = {}
        for row in rows:
            uid = int(row["uid"])
            item = users.setdefault(
                uid,
                {"uid": uid, "uname": "", "dates": set(), "last_date": "", "last_ts": 0.0},
            )
            item["dates"].add(str(row["checkin_date"]))
            if str(row["uname"] or ""):
                item["uname"] = str(row["uname"])
            if float(row["ts"] or 0) >= item["last_ts"]:
                item["last_ts"] = float(row["ts"] or 0)
                item["last_date"] = str(row["checkin_date"])
        ranked = []
        for item in users.values():
            total = len(item["dates"])
            streak = self._streak(item["dates"], today)
            ranked.append(
                {
                    "uid": item["uid"],
                    "uname": item["uname"] or f"UID {item['uid']}",
                    "total": total,
                    "streak": streak,
                    "last_date": item["last_date"],
                }
            )
        ranked.sort(key=lambda item: (item["total"], item["streak"], item["last_date"], -item["uid"]), reverse=True)
        return ranked[: max(1, min(500, int(limit)))]

    async def summary(self, room_id: int | None = None, days: int = 0, reset_hour: int = 4) -> dict[str, Any]:
        return await asyncio.to_thread(self._summary_sync, room_id, days, reset_hour)

    def _summary_sync(self, room_id: int | None, days: int, reset_hour: int) -> dict[str, Any]:
        today = checkin_day(reset_hour=reset_hour)
        clauses: list[str] = []
        params: list[Any] = []
        if room_id is not None:
            clauses.append("room_id = ?")
            params.append(int(room_id))
        if days and days > 0:
            clauses.append("checkin_date >= ?")
            params.append((today - timedelta(days=int(days) - 1)).isoformat())
        where = " WHERE " + " AND ".join(clauses) if clauses else ""
        with self._connection() as conn:
            row = conn.execute(
                "SELECT COUNT(*) AS records, COUNT(DISTINCT uid) AS users, "
                "SUM(CASE WHEN checkin_date = ? THEN 1 ELSE 0 END) AS today_records, "
                "COUNT(DISTINCT CASE WHEN checkin_date = ? THEN uid END) AS today_users "
                "FROM checkin_records" + where,
                [today.isoformat(), today.isoformat(), *params],
            ).fetchone()
        board = self._leaderboard_sync(room_id, 500, reset_hour)
        return {
            "records": int(row["records"] or 0) if row else 0,
            "users": int(row["users"] or 0) if row else 0,
            "today_records": int(row["today_records"] or 0) if row else 0,
            "today_users": int(row["today_users"] or 0) if row else 0,
            "max_streak": max((int(item["streak"]) for item in board), default=0),
            "today": today.isoformat(),
        }

    async def room_ids(self) -> list[int]:
        return await asyncio.to_thread(self._room_ids_sync)

    def _room_ids_sync(self) -> list[int]:
        with self._connection() as conn:
            rows = conn.execute("SELECT DISTINCT room_id FROM checkin_records ORDER BY room_id").fetchall()
        return [int(row["room_id"]) for row in rows]

    async def backfill(
        self,
        room_id: int,
        uid: int,
        uname: str,
        date_text: str,
        reset_hour: int = 4,
        now_ts: float | None = None,
    ) -> dict[str, Any]:
        return await asyncio.to_thread(self._backfill_sync, room_id, uid, uname, date_text, reset_hour, now_ts)

    def _backfill_sync(
        self,
        room_id: int,
        uid: int,
        uname: str,
        date_text: str,
        reset_hour: int,
        now_ts: float | None,
    ) -> dict[str, Any]:
        try:
            day = date.fromisoformat(str(date_text or "").strip())
        except ValueError as exc:
            raise ValueError("日期格式应为 YYYY-MM-DD") from exc
        today = checkin_day(now_ts, reset_hour)
        if day > today:
            raise ValueError("不能补签未来日期")
        if day < today - timedelta(days=6):
            raise ValueError("只能补签最近 7 天")
        with self._connection() as conn:
            name = str(uname or "").strip()
            if not name:
                row = conn.execute(
                    "SELECT uname FROM checkin_records WHERE room_id=? AND uid=? AND uname <> '' ORDER BY ts DESC LIMIT 1",
                    (int(room_id), int(uid)),
                ).fetchone()
                name = str(row["uname"]) if row else f"UID {int(uid)}"
            conn.execute("UPDATE checkin_records SET uname=? WHERE uid=?", (name, int(uid)))
            ts = datetime.combine(day, dt_time(hour=int(reset_hour)), tzinfo=CHECKIN_TZ).timestamp()
            cursor = conn.execute(
                "INSERT OR IGNORE INTO checkin_records "
                "(room_id, uid, uname, checkin_date, ts, source, created_at) VALUES (?,?,?,?,?,?,?)",
                (int(room_id), int(uid), name, day.isoformat(), ts, "backfill", time.time()),
            )
            created = cursor.rowcount > 0
        stats = self._user_stats_sync(room_id, uid, reset_hour, now_ts=now_ts)
        stats.update({"created": created, "date": day.isoformat()})
        return stats

    async def reset(self, room_id: int, uid: int) -> int:
        return await asyncio.to_thread(self._reset_sync, room_id, uid)

    def _reset_sync(self, room_id: int, uid: int) -> int:
        with self._connection() as conn:
            cursor = conn.execute(
                "DELETE FROM checkin_records WHERE room_id=? AND uid=?",
                (int(room_id), int(uid)),
            )
            return int(cursor.rowcount)
