"""B 站直播弹幕客户端：HTTP API、WBI 签名、WebSocket、扫码登录、发送弹幕。

协议实现参考了 MIT 许可的 astrbot_plugin_live_stream_companion（见
THIRD_PARTY_NOTICES.md），并按本插件需要做了精简与发送/扫码扩展。
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import hashlib
import json
import struct
import time
import urllib.parse
import zlib
from dataclasses import dataclass, field
from http.cookies import SimpleCookie
from typing import Any, Awaitable, Callable

import aiohttp

from astrbot.api import logger

from .bili_auth import Credential, normalize_cookie_string, parse_cookie_string
from .bili_proto import (
    decode_b64_pb,
    decode_interact_word_v2,
    decode_send_gift_v2,
)

__all__ = [
    "BiliApi",
    "BiliAuthError",
    "BiliError",
    "BiliQrLogin",
    "BiliRiskControlError",
    "BiliSendError",
    "Credential",
    "LiveClient",
    "LiveEvent",
    "normalize_cookie_string",
    "parse_cookie_string",
]

HEADER_LEN = 16
OP_HEARTBEAT = 2
OP_HEARTBEAT_REPLY = 3
OP_MESSAGE = 5
OP_AUTH = 7
OP_AUTH_REPLY = 8

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0 Safari/537.36"
)
BASE_HEADERS = {
    "User-Agent": USER_AGENT,
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "zh-CN,zh;q=0.9",
    "Origin": "https://live.bilibili.com",
    "Referer": "https://live.bilibili.com/",
}
WBI_MIXIN_KEY_ENC_TAB = [
    46, 47, 18, 2, 53, 8, 23, 32,
    15, 50, 10, 31, 58, 3, 45, 35,
    27, 43, 5, 49, 33, 9, 42, 19,
    29, 28, 14, 39, 12, 38, 41, 13,
    37, 48, 7, 16, 24, 55, 40, 61,
    26, 17, 0, 1, 60, 51, 30, 4,
    22, 25, 54, 21, 56, 59, 6, 63,
    57, 62, 11, 36, 20, 34, 44, 52,
]


class BiliError(Exception):
    """B 站客户端通用错误。"""


class BiliAuthError(BiliError):
    """Cookie 失效、CSRF 错误或未登录。"""


class BiliRiskControlError(BiliError):
    """B 站风控（常见 code=-352）。"""


class BiliSendError(BiliError):
    """发送弹幕返回非 0 code。"""

    def __init__(self, code: int, message: str, data: Any = None):
        super().__init__(f"code={code} message={message}")
        self.code = code
        self.message = message
        self.data = data


@dataclass
class LiveEvent:
    """归一化后的直播事件，供上层做欢迎逻辑。"""

    kind: str
    uid: int = 0
    uname: str = ""
    ts: float = field(default_factory=time.time)
    guard_level: int = 0
    medal_level: int = 0
    medal_uid: int = 0
    medal_name: str = ""
    gift_name: str = ""
    gift_num: int = 0
    price: float = 0.0
    batch_id: str = ""
    gift_id: int = 0
    total_coin: int = 0
    unit_price_coin: int = 0
    discount_price_coin: int = 0
    combo_total_coin: int = 0
    blind_tip_price: int = 0
    is_blind: bool = False
    box_name: str = ""
    box_price: int = 0
    box_action: str = ""
    cmd: str = ""
    raw_text: str = ""

    def public_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "uid": self.uid,
            "uname": self.uname,
            "ts": self.ts,
            "guard_level": self.guard_level,
            "medal_level": self.medal_level,
            "medal_uid": self.medal_uid,
            "medal_name": self.medal_name,
            "gift_name": self.gift_name,
            "gift_num": self.gift_num,
            "price": self.price,
            "gift_id": self.gift_id,
            "total_coin": self.total_coin,
            "unit_price_coin": self.unit_price_coin,
            "discount_price_coin": self.discount_price_coin,
            "combo_total_coin": self.combo_total_coin,
            "blind_tip_price": self.blind_tip_price,
            "is_blind": self.is_blind,
            "box_name": self.box_name,
            "box_price": self.box_price,
            "cmd": self.cmd,
            "text": self.raw_text,
        }


def _safe_int(value: Any, default: int = 0) -> int:
    try:
        if value is None or value == "":
            return default
        return int(value)
    except (TypeError, ValueError):
        return default


def _extract_cookies(response: aiohttp.ClientResponse) -> dict[str, str]:
    cookies: dict[str, str] = {}
    for raw in response.headers.getall("Set-Cookie", []) or []:
        jar = SimpleCookie()
        try:
            jar.load(raw)
        except Exception:
            continue
        for key, morsel in jar.items():
            if morsel.value:
                cookies[key] = morsel.value
    for key, morsel in response.cookies.items():
        if morsel.value:
            cookies.setdefault(key, morsel.value)
    return cookies


class BiliApi:
    """B 站 HTTP 接口封装。"""

    def __init__(self, credential: Credential | None = None, timeout: int = 12):
        self.credential = credential or Credential()
        self.timeout = timeout
        self.session: aiohttp.ClientSession | None = None
        self._wbi_key: str = ""
        self._wbi_expire_at: float = 0.0

    async def start(self) -> None:
        if self.session and not self.session.closed:
            return
        jar = aiohttp.CookieJar(unsafe=True)
        self.session = aiohttp.ClientSession(
            headers=BASE_HEADERS,
            cookie_jar=jar,
            timeout=aiohttp.ClientTimeout(total=self.timeout),
        )
        if self.credential.cookie_dict():
            self.session.cookie_jar.update_cookies(self.credential.cookie_dict())

    async def close(self) -> None:
        if self.session and not self.session.closed:
            await self.session.close()
        self.session = None

    async def _json(
        self,
        method: str,
        url: str,
        *,
        params: dict[str, Any] | None = None,
        data: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
        allow_error_code: bool = False,
    ) -> dict[str, Any]:
        if not self.session:
            raise BiliError("HTTP session 未初始化")
        merged_headers = dict(headers or {})
        async with self.session.request(
            method, url, params=params, data=data, headers=merged_headers
        ) as response:
            response.raise_for_status()
            payload = await response.json(content_type=None)
        if not isinstance(payload, dict):
            raise BiliError(f"接口返回格式异常: {url}")
        if not allow_error_code and _safe_int(payload.get("code"), -1) != 0:
            raise BiliError(f"接口返回错误: {payload.get('code')} {payload.get('message')}")
        return payload

    async def resolve_room(self, room_id: int, anchor_uid: int = 0) -> dict[str, Any]:
        """解析直播间号；room_id 为 0 时用 anchor_uid 反查。"""
        if room_id > 0:
            payload = await self._json(
                "GET",
                "https://api.live.bilibili.com/room/v1/Room/room_init",
                params={"id": room_id},
            )
            data = payload.get("data") or {}
            real_room_id = _safe_int(data.get("room_id"), room_id)
            return {
                "room_id": real_room_id,
                "short_id": _safe_int(data.get("short_id")),
                "anchor_uid": _safe_int(data.get("uid")),
                "live_status": _safe_int(data.get("live_status")),
            }
        if anchor_uid > 0:
            payload = await self._json(
                "GET",
                "https://api.live.bilibili.com/room/v1/Room/getRoomInfoOld",
                params={"mid": anchor_uid},
            )
            data = payload.get("data") or {}
            return {
                "room_id": _safe_int(data.get("roomid"), 0),
                "short_id": 0,
                "anchor_uid": anchor_uid,
                "live_status": _safe_int(data.get("live_status")),
            }
        raise BiliError("未配置 room_id 或 anchor_uid")

    async def _load_wbi_key(self) -> str:
        if self._wbi_key and time.time() < self._wbi_expire_at:
            return self._wbi_key
        payload = await self._json(
            "GET",
            "https://api.bilibili.com/x/web-interface/nav",
            allow_error_code=True,
        )
        data = payload.get("data") or {}
        wbi_img = data.get("wbi_img") or {}
        img_url = str(wbi_img.get("img_url") or "")
        sub_url = str(wbi_img.get("sub_url") or "")
        if not img_url or not sub_url:
            raise BiliError(f"获取 WBI 密钥失败: {payload.get('code')}")
        img_key = img_url.rsplit("/", 1)[-1].split(".", 1)[0]
        sub_key = sub_url.rsplit("/", 1)[-1].split(".", 1)[0]
        raw = img_key + sub_key
        if len(raw) < 64:
            raise BiliError("WBI 密钥长度异常")
        self._wbi_key = "".join(raw[index] for index in WBI_MIXIN_KEY_ENC_TAB)[:32]
        self._wbi_expire_at = time.time() + 6 * 3600
        return self._wbi_key

    async def sign_wbi(self, params: dict[str, Any]) -> dict[str, Any]:
        key = await self._load_wbi_key()
        signed = {k: v for k, v in params.items() if v is not None}
        signed["wts"] = int(time.time())
        items = sorted(signed.items())
        query = urllib.parse.urlencode(items)
        signed["w_rid"] = hashlib.md5((query + key).encode("utf-8")).hexdigest()
        return signed

    async def get_danmu_info(self, real_room_id: int) -> dict[str, Any]:
        params = await self.sign_wbi({"id": real_room_id, "type": 0, "web_location": "444.8"})
        payload = await self._json(
            "GET",
            "https://api.live.bilibili.com/xlive/web-room/v1/index/getDanmuInfo",
            params=params,
            allow_error_code=True,
        )
        code = _safe_int(payload.get("code"), -1)
        if code == -352:
            raise BiliRiskControlError(
                "getDanmuInfo -352：B 站风控或 Cookie 失效。请更新 Cookie，或等几分钟再试。"
            )
        if code == -101:
            raise BiliAuthError("getDanmuInfo -101：未登录，Cookie 无效。")
        if code != 0:
            raise BiliError(f"getDanmuInfo 失败: {code} {payload.get('message')}")
        return payload.get("data") or {}

    async def fetch_nav(self) -> dict[str, Any]:
        payload = await self._json(
            "GET",
            "https://api.bilibili.com/x/web-interface/nav",
            allow_error_code=True,
        )
        return payload.get("data") or {}

    async def fetch_anchor_info(self, uid: int) -> dict[str, Any]:
        """获取主播昵称/头像；失败返回空字段，不影响 UID→房间号。"""
        payload = await self._json(
            "GET",
            "https://api.live.bilibili.com/live_user/v1/Master/info",
            params={"uid": int(uid)},
            allow_error_code=True,
        )
        data = payload.get("data") or {}
        info = data.get("info") or {}
        return {
            "uname": str(info.get("uname") or ""),
            "face": str(info.get("face") or ""),
            "room_id": _safe_int(data.get("room_id")),
        }

    async def fetch_buvid(self) -> str:
        try:
            payload = await self._json(
                "GET",
                "https://api.bilibili.com/x/frontend/finger/spi",
                headers={"Referer": "https://www.bilibili.com/"},
                allow_error_code=True,
            )
            return str((payload.get("data") or {}).get("b_3") or "")
        except Exception:
            return ""

    async def send_danmaku(self, real_room_id: int, text: str) -> dict[str, Any]:
        if not self.credential.sessdata:
            raise BiliAuthError("未登录，无法发送弹幕")
        if not self.credential.bili_jct:
            raise BiliAuthError("缺少 bili_jct，无法通过 CSRF 校验")
        data = {
            "bubble": "0",
            "msg": text,
            "color": "16777215",
            "mode": "1",
            "fontsize": "25",
            "rnd": str(int(time.time())),
            "roomid": str(real_room_id),
            "csrf": self.credential.bili_jct,
            "csrf_token": self.credential.bili_jct,
            "web_location": "444.8",
        }
        payload = await self._json(
            "POST",
            "https://api.live.bilibili.com/msg/send",
            data=data,
            headers={"Referer": f"https://live.bilibili.com/{real_room_id}"},
            allow_error_code=True,
        )
        code = _safe_int(payload.get("code"), -1)
        if code != 0:
            raise BiliSendError(code, str(payload.get("message") or payload.get("msg") or ""), payload.get("data"))
        return payload


class BiliQrLogin:
    """B 站网页扫码登录。"""

    def __init__(self, timeout: int = 12):
        self.timeout = timeout
        self.session: aiohttp.ClientSession | None = None
        self.url: str = ""
        self.key: str = ""

    async def start(self) -> dict[str, Any]:
        if self.session and not self.session.closed:
            await self.session.close()
        self.session = aiohttp.ClientSession(
            headers=BASE_HEADERS,
            cookie_jar=aiohttp.CookieJar(unsafe=True),
            timeout=aiohttp.ClientTimeout(total=self.timeout),
        )
        async with self.session.get(
            "https://passport.bilibili.com/x/passport-login/web/qrcode/generate",
            params={"source": "main-fe-header"},
            headers={"Referer": "https://www.bilibili.com/"},
        ) as response:
            response.raise_for_status()
            payload = await response.json(content_type=None)
        data = payload.get("data") or {}
        self.url = str(data.get("url") or "")
        self.key = str(data.get("qrcode_key") or "")
        if not self.url or not self.key:
            raise BiliError(f"二维码生成失败: {payload}")
        return data

    async def poll(self) -> tuple[int, dict[str, Any], dict[str, str]]:
        """返回 (业务 code, data, cookies)。code: 0 成功，86101 未扫，86090 已扫待确认，86038 过期。"""
        if not self.session or not self.key:
            raise BiliError("请先调用 start()")
        async with self.session.get(
            "https://passport.bilibili.com/x/passport-login/web/qrcode/poll",
            params={"qrcode_key": self.key, "source": "main-fe-header"},
            headers={"Referer": "https://www.bilibili.com/"},
        ) as response:
            response.raise_for_status()
            payload = await response.json(content_type=None)
            cookies = _extract_cookies(response)
        data = payload.get("data") or {}
        return _safe_int(data.get("code"), _safe_int(payload.get("code"), -1)), data, cookies

    async def close(self) -> None:
        if self.session and not self.session.closed:
            await self.session.close()
        self.session = None


class LiveClient:
    """直播间 WebSocket 客户端。"""

    def __init__(
        self,
        api: BiliApi,
        room_id: int,
        anchor_uid: int,
        on_event: Callable[[LiveEvent], Awaitable[None]],
        *,
        debug: bool = False,
        reconnect_max: int = 300,
    ):
        self.api = api
        self.room_id = int(room_id or 0)
        self.anchor_uid = int(anchor_uid or 0)
        self.on_event = on_event
        self.debug = bool(debug)
        self.reconnect_max = max(30, int(reconnect_max or 300))

        self.real_room_id: int = 0
        self.anchor_uid_resolved: int = 0
        self.live_status: int = -1
        self.connected = False
        self.auth_ok = False
        self.last_error = ""
        self.connected_at: float = 0.0
        self.reconnects = 0

        self._ws: aiohttp.ClientWebSocketResponse | None = None
        self._hb_task: asyncio.Task | None = None
        self._stop = asyncio.Event()

    async def stop(self) -> None:
        self._stop.set()
        if self._hb_task:
            self._hb_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._hb_task
            self._hb_task = None
        if self._ws and not self._ws.closed:
            with contextlib.suppress(Exception):
                await self._ws.close()
        self._ws = None
        self.connected = False
        self.auth_ok = False

    async def run(self) -> None:
        backoff = 5.0
        while not self._stop.is_set():
            try:
                await self._ensure_room()
                await self._connect_once()
                backoff = 5.0
            except asyncio.CancelledError:
                raise
            except BiliRiskControlError as exc:
                self.last_error = str(exc)
                logger.warning("[BiliWelcome] %s；%.0fs 后重试", exc, backoff)
            except BiliAuthError as exc:
                self.last_error = str(exc)
                logger.error("[BiliWelcome] 登录态异常：%s；%.0fs 后重试", exc, backoff)
            except Exception as exc:  # noqa: BLE001
                self.last_error = f"{type(exc).__name__}: {exc}"
                logger.warning("[BiliWelcome] 监听异常：%s；%.0fs 后重试", exc, backoff)
            if self._stop.is_set():
                break
            self.connected = False
            self.auth_ok = False
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=backoff)
                break
            except asyncio.TimeoutError:
                pass
            self.reconnects += 1
            backoff = min(backoff * 1.8, float(self.reconnect_max))

    async def _ensure_room(self) -> None:
        if self.real_room_id > 0:
            return
        info = await self.api.resolve_room(self.room_id, self.anchor_uid)
        self.real_room_id = _safe_int(info.get("room_id"))
        self.anchor_uid_resolved = _safe_int(info.get("anchor_uid"))
        self.live_status = _safe_int(info.get("live_status"), -1)
        if self.real_room_id <= 0:
            raise BiliError("直播间号解析结果为空")
        logger.info(
            "[BiliWelcome] 直播间解析成功: room=%s anchor=%s live_status=%s",
            self.real_room_id,
            self.anchor_uid_resolved,
            self.live_status,
        )

    async def _connect_once(self) -> None:
        info = await self.api.get_danmu_info(self.real_room_id)
        token = str(info.get("token") or "")
        hosts = info.get("host_list") or []
        if not token or not hosts:
            raise BiliError("弹幕服务器信息为空")
        host = hosts[0]
        host_name = str(host.get("host") or "")
        port = _safe_int(host.get("wss_port"), 443)
        if not host_name:
            raise BiliError("弹幕服务器 host 为空")
        url = f"wss://{host_name}:{port}/sub"

        if not self.api.session:
            raise BiliError("HTTP session 未初始化")
        logger.info("[BiliWelcome] 正在连接弹幕服务器 %s", url)
        self._ws = await self.api.session.ws_connect(url, heartbeat=None, timeout=15)
        await self._send_auth(token)
        self._hb_task = asyncio.create_task(self._heartbeat_loop())
        self.connected = True
        self.connected_at = time.time()

        try:
            async for message in self._ws:
                if self._stop.is_set():
                    break
                if message.type == aiohttp.WSMsgType.BINARY:
                    for payload in self._unpack_packets(message.data):
                        await self._handle_payload(payload)
                elif message.type == aiohttp.WSMsgType.ERROR:
                    raise BiliError(f"WebSocket 错误: {self._ws.exception()}")
                elif message.type in (
                    aiohttp.WSMsgType.CLOSED,
                    aiohttp.WSMsgType.CLOSE,
                ):
                    break
        finally:
            self.connected = False
            self.auth_ok = False
            if self._hb_task:
                self._hb_task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await self._hb_task
                self._hb_task = None
            if self._ws and not self._ws.closed:
                with contextlib.suppress(Exception):
                    await self._ws.close()
            self._ws = None

    async def _send_auth(self, token: str) -> None:
        uid = _safe_int(self.api.credential.dedeuserid, 0)
        payload = {
            "uid": uid,
            "roomid": self.real_room_id,
            "protover": 2,
            "platform": "web",
            "type": 2,
            "key": token,
        }
        await self._send_packet(OP_AUTH, json.dumps(payload).encode("utf-8"), protover=1)

    async def _heartbeat_loop(self) -> None:
        try:
            while not self._stop.is_set():
                await self._send_packet(OP_HEARTBEAT, b"[object Object]", protover=1)
                await asyncio.sleep(30)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            logger.debug("[BiliWelcome] 心跳停止: %s", exc)

    async def _send_packet(self, operation: int, body: bytes, protover: int = 1) -> None:
        if not self._ws or self._ws.closed:
            raise BiliError("WebSocket 未连接")
        packet_len = HEADER_LEN + len(body)
        header = struct.pack(">IHHII", packet_len, HEADER_LEN, protover, operation, 1)
        await self._ws.send_bytes(header + body)

    def _unpack_packets(self, data: bytes) -> list[dict[str, Any]]:
        packets: list[dict[str, Any]] = []
        offset = 0
        length = len(data)
        while offset + HEADER_LEN <= length:
            try:
                packet_len, header_len, protover, operation, _seq = struct.unpack(
                    ">IHHII", data[offset : offset + HEADER_LEN]
                )
            except struct.error:
                break
            if packet_len <= 0 or header_len < HEADER_LEN or offset + packet_len > length:
                break
            body = data[offset + header_len : offset + packet_len]
            offset += packet_len

            if operation == OP_MESSAGE:
                if protover in (0, 1):
                    self._append_json(body, packets)
                elif protover == 2:
                    try:
                        packets.extend(self._unpack_packets(zlib.decompress(body)))
                    except Exception as exc:  # noqa: BLE001
                        logger.debug("[BiliWelcome] zlib 解包失败: %s", exc)
                else:
                    logger.debug("[BiliWelcome] 未知 protover=%s，跳过", protover)
            elif operation == OP_AUTH_REPLY:
                self.auth_ok = True
                logger.info("[BiliWelcome] 弹幕服务器鉴权成功 room=%s", self.real_room_id)
            elif operation == OP_HEARTBEAT_REPLY:
                if self.debug and len(body) >= 4:
                    popularity = struct.unpack(">I", body[:4])[0]
                    logger.info("[BiliWelcome] 人气值 %s", popularity)
        return packets

    def _append_json(self, body: bytes, packets: list[dict[str, Any]]) -> None:
        try:
            text = body.decode("utf-8", errors="ignore").strip("\x00").strip()
            if text:
                payload = json.loads(text)
                if isinstance(payload, dict):
                    packets.append(payload)
        except Exception as exc:  # noqa: BLE001
            logger.debug("[BiliWelcome] JSON 解包失败: %s", exc)

    async def _handle_payload(self, payload: dict[str, Any]) -> None:
        cmd = str(payload.get("cmd") or "").split(":")[0]
        if self.debug:
            logger.info("[BiliWelcome] 收到事件 cmd=%s", cmd)
        try:
            events = self._payload_to_events(payload, cmd)
        except Exception as exc:  # noqa: BLE001
            logger.warning("[BiliWelcome] 解析 %s 失败: %s", cmd, exc)
            return
        for event in events:
            await self.on_event(event)

    def _payload_to_events(self, payload: dict[str, Any], cmd: str) -> list[LiveEvent]:
        data = self._payload_data(payload)

        if cmd == "DANMU_MSG":
            info = payload.get("info")
            if not isinstance(info, list):
                info = data.get("info")
            if not isinstance(info, list) or len(info) < 3:
                return []
            try:
                content = str(info[1])
                uid = _safe_int(info[2][0])
                uname = str(info[2][1])
            except Exception:  # noqa: BLE001
                return []
            if not content or uid <= 0 or not uname:
                return []
            medal_level = 0
            medal_uid = 0
            medal_name = ""
            if len(info) > 3 and isinstance(info[3], list) and len(info[3]) > 12:
                medal_level = _safe_int(info[3][0])
                medal_name = str(info[3][1] or "")
                medal_uid = _safe_int(info[3][12])
            return [
                LiveEvent(
                    kind="danmaku",
                    uid=uid,
                    uname=uname,
                    medal_level=medal_level,
                    medal_uid=medal_uid,
                    medal_name=medal_name,
                    raw_text=content,
                    cmd=cmd,
                )
            ]

        if cmd == "INTERACT_WORD":
            uid = _safe_int(data.get("uid"))
            uname = str(data.get("uname") or "")
            msg_type = _safe_int(data.get("msg_type"))
            if not uid or not uname or msg_type not in (1, 2, 3):
                return []
            kind = {1: "enter", 2: "follow", 3: "share"}[msg_type]
            medal = data.get("fans_medal")
            medal = medal if isinstance(medal, dict) else {}
            return [
                LiveEvent(
                    kind=kind,
                    uid=uid,
                    uname=uname,
                    ts=float(_safe_int(data.get("timestamp")) or time.time()),
                    guard_level=_safe_int(data.get("privilege_type")),
                    medal_level=_safe_int(medal.get("medal_level")),
                    medal_uid=_safe_int(medal.get("target_id")),
                    medal_name=str(medal.get("medal_name") or ""),
                    cmd=cmd,
                )
            ]

        if cmd == "INTERACT_WORD_V2":
            pb = data.get("pb")
            if not pb:
                return []
            decoded = decode_interact_word_v2(decode_b64_pb(pb))
            uid = _safe_int(decoded.get("uid"))
            uname = str(decoded.get("uname") or "")
            msg_type = _safe_int(decoded.get("msg_type"))
            if not uid or not uname or msg_type not in (1, 2, 3):
                return []
            kind = {1: "enter", 2: "follow", 3: "share"}[msg_type]
            return [
                LiveEvent(
                    kind=kind,
                    uid=uid,
                    uname=uname,
                    ts=float(_safe_int(decoded.get("timestamp")) or time.time()),
                    guard_level=_safe_int(decoded.get("guard_level")),
                    medal_level=_safe_int(decoded.get("medal_level")),
                    medal_uid=_safe_int(decoded.get("ruid")),
                    cmd=cmd,
                )
            ]

        if cmd == "SEND_GIFT":
            uid = _safe_int(data.get("uid"))
            uname = str(data.get("uname") or "")
            if not uid or not uname:
                return []
            price_raw = _safe_int(data.get("price"))
            num = max(1, _safe_int(data.get("num"), 1))
            total_coin = _safe_int(data.get("total_coin")) or price_raw * num
            blind = data.get("blind_gift")
            blind = blind if isinstance(blind, dict) else {}
            return [
                LiveEvent(
                    kind="gift",
                    uid=uid,
                    uname=uname,
                    guard_level=_safe_int(data.get("guard_level")),
                    gift_name=str(data.get("giftName") or "礼物"),
                    gift_num=num,
                    price=price_raw / 1000.0,
                    batch_id=str(data.get("batch_combo_id") or ""),
                    gift_id=_safe_int(data.get("giftId")),
                    total_coin=total_coin,
                    unit_price_coin=price_raw,
                    discount_price_coin=_safe_int(data.get("discount_price")),
                    combo_total_coin=_safe_int(data.get("combo_total_coin")),
                    blind_tip_price=_safe_int(blind.get("gift_tip_price")),
                    is_blind=bool(blind),
                    box_name=str(blind.get("original_gift_name") or ""),
                    box_price=_safe_int(blind.get("original_gift_price")),
                    box_action=str(blind.get("gift_action") or ""),
                    cmd=cmd,
                )
            ]

        if cmd == "SEND_GIFT_V2":
            pb = data.get("pb")
            if not pb:
                return []
            decoded = decode_send_gift_v2(decode_b64_pb(pb))
            uid = _safe_int(decoded.get("uid"))
            uname = str(decoded.get("uname") or "")
            if not uid or not uname:
                return []
            blind = decoded.get("blind") or {}
            blind = blind if isinstance(blind, dict) else {}
            events: list[LiveEvent] = []
            for gift in decoded.get("gifts") or []:
                price_raw = _safe_int(gift.get("price"))
                num = max(1, _safe_int(gift.get("num"), 1))
                total_coin = _safe_int(gift.get("total_coin")) or price_raw * num
                events.append(
                    LiveEvent(
                        kind="gift",
                        uid=uid,
                        uname=uname,
                        guard_level=_safe_int(decoded.get("guard_level")),
                        gift_name=str(gift.get("gift_name") or "礼物"),
                        gift_num=num,
                        price=price_raw / 1000.0,
                        batch_id=str(gift.get("batch_combo_id") or ""),
                        gift_id=_safe_int(gift.get("gift_id")),
                        total_coin=total_coin,
                        unit_price_coin=price_raw,
                        discount_price_coin=_safe_int(gift.get("discount_price")),
                        combo_total_coin=_safe_int(gift.get("combo_total_coin")),
                        blind_tip_price=_safe_int(blind.get("gift_tip_price")),
                        is_blind=bool(blind),
                        box_name=str(blind.get("original_gift_name") or ""),
                        box_price=_safe_int(blind.get("original_gift_price")),
                        box_action=str(blind.get("gift_action") or ""),
                        cmd=cmd,
                    )
                )
            return events

        if cmd == "MESSAGEBOX_USER_GAIN_MEDAL":
            uid = _safe_int(data.get("uid"))
            up_uid = _safe_int(data.get("up_uid"))
            if not uid or not up_uid:
                return []
            uname = str(
                data.get("fan_name")
                or data.get("uname")
                or data.get("username")
                or f"UID {uid}"
            )
            return [
                LiveEvent(
                    kind="medal_gain",
                    uid=uid,
                    uname=uname,
                    ts=time.time(),
                    medal_level=_safe_int(data.get("medal_level")),
                    medal_uid=up_uid,
                    medal_name=str(data.get("medal_name") or ""),
                    cmd=cmd,
                )
            ]

        if cmd == "GUARD_BUY":
            uid = _safe_int(data.get("uid"))
            uname = str(data.get("username") or data.get("uname") or "")
            if not uid or not uname:
                return []
            return [
                LiveEvent(
                    kind="guard_buy",
                    uid=uid,
                    uname=uname,
                    guard_level=_safe_int(data.get("guard_level")),
                    gift_name=str(data.get("gift_name") or "大航海"),
                    gift_num=max(1, _safe_int(data.get("num"), 1)),
                    price=_safe_int(data.get("price")) / 1000.0,
                    cmd=cmd,
                )
            ]

        if cmd == "WELCOME_GUARD":
            uid = _safe_int(data.get("uid"))
            uname = str(data.get("username") or data.get("uname") or "")
            if not uid or not uname:
                return []
            return [
                LiveEvent(
                    kind="guard_enter",
                    uid=uid,
                    uname=uname,
                    guard_level=_safe_int(data.get("guard_level")),
                    cmd=cmd,
                )
            ]

        if cmd == "LIKE_INFO_V3_CLICK":
            uid = _safe_int(data.get("uid"))
            uname = str(data.get("uname") or "")
            if not uid or not uname:
                return []
            return [LiveEvent(kind="like", uid=uid, uname=uname, cmd=cmd)]

        return []

    @staticmethod
    def _payload_data(payload: dict[str, Any]) -> dict[str, Any]:
        """兼容 ``data`` / ``payload.data`` / ``data.data`` 三种包裹层。"""
        for container in (payload.get("payload"), payload):
            if not isinstance(container, dict):
                continue
            candidate = container.get("data")
            if isinstance(candidate, dict):
                inner = candidate.get("data")
                if isinstance(inner, dict) and ("pb" in inner or "cmd" in inner):
                    return inner
                return candidate
        return {}


