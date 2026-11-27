"""B 站登录凭据与 Cookie 解析（不依赖 aiohttp，方便单测）。"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

__all__ = ["Credential", "parse_cookie_string", "normalize_cookie_string"]


def parse_cookie_string(text: str) -> dict[str, str]:
    """解析浏览器里复制出来的整段 Cookie。"""
    result: dict[str, str] = {}
    value = str(text or "").strip()
    if not value:
        return result
    value = value.replace("\r", ";").replace("\n", ";")
    for part in value.split(";"):
        part = part.strip()
        if not part or "=" not in part:
            continue
        key, val = part.split("=", 1)
        key = key.strip()
        val = val.strip().strip('"')
        if key:
            result[key] = val
    return result


def normalize_cookie_string(text: str) -> str:
    return Credential.from_cookie_string(text).cookie_header()


@dataclass
class Credential:
    """B 站登录凭据。"""

    sessdata: str = ""
    bili_jct: str = ""
    buvid3: str = ""
    dedeuserid: str = ""
    extra: dict[str, str] = field(default_factory=dict)

    def cookie_dict(self) -> dict[str, str]:
        result: dict[str, str] = {}
        if self.buvid3:
            result["buvid3"] = self.buvid3
        if self.sessdata:
            result["SESSDATA"] = self.sessdata
        if self.bili_jct:
            result["bili_jct"] = self.bili_jct
        if self.dedeuserid:
            result["DedeUserID"] = self.dedeuserid
        result.update({k: v for k, v in self.extra.items() if v})
        return result

    def cookie_header(self) -> str:
        return "; ".join(f"{key}={value}" for key, value in self.cookie_dict().items())

    @property
    def can_send(self) -> bool:
        return bool(self.sessdata and self.bili_jct)

    @property
    def logged_in(self) -> bool:
        return bool(self.sessdata)

    def masked(self) -> str:
        if not self.sessdata:
            return "未登录"
        tail = self.sessdata[-6:] if len(self.sessdata) > 6 else "***"
        return f"已配置（SESSDATA 尾号 {tail}）"

    def to_dict(self) -> dict[str, Any]:
        return {
            "sessdata": self.sessdata,
            "bili_jct": self.bili_jct,
            "buvid3": self.buvid3,
            "dedeuserid": self.dedeuserid,
            "extra": dict(self.extra),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> "Credential":
        source = data if isinstance(data, dict) else {}
        extra = source.get("extra")
        return cls(
            sessdata=str(source.get("sessdata") or ""),
            bili_jct=str(source.get("bili_jct") or ""),
            buvid3=str(source.get("buvid3") or ""),
            dedeuserid=str(source.get("dedeuserid") or ""),
            extra=dict(extra) if isinstance(extra, dict) else {},
        )

    @classmethod
    def from_cookie_string(cls, text: str) -> "Credential":
        cookies = parse_cookie_string(text)
        cred = cls(
            sessdata=cookies.pop("SESSDATA", ""),
            bili_jct=cookies.pop("bili_jct", ""),
            buvid3=cookies.pop("buvid3", ""),
            dedeuserid=cookies.pop("DedeUserID", ""),
        )
        cred.extra = cookies
        return cred
