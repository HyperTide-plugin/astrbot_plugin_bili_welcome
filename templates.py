"""欢迎/感谢文案的模板渲染与清洗。"""

from __future__ import annotations

import re
import secrets
from typing import Any, Iterable

__all__ = ["split_templates", "render_template", "clamp_text", "pick_template"]

_CONTROL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_SPACE_RE = re.compile(r"[ \t\u3000]+")


def split_templates(text: Any) -> list[str]:
    """把多行文本框拆成模板列表；空行和 ``#`` 注释行忽略。"""
    if isinstance(text, (list, tuple)):
        lines = [str(item) for item in text]
    else:
        lines = str(text or "").splitlines()
    result: list[str] = []
    for line in lines:
        value = line.strip()
        if not value or value.startswith("#"):
            continue
        result.append(value)
    return result


def render_template(template: str, context: dict[str, Any]) -> str:
    """替换 ``{key}`` 变量；不使用 str.format，避免文案里的花括号报错。"""
    text = str(template or "")
    for key, value in context.items():
        text = text.replace("{" + key + "}", str(value))
    return text


def clamp_text(text: Any, max_chars: int = 20) -> str:
    """去换行/控制符、压缩空白，并按字符数截断。"""
    value = _CONTROL_RE.sub("", str(text or ""))
    value = value.replace("\r", " ").replace("\n", " ")
    value = _SPACE_RE.sub(" ", value).strip()
    limit = max(1, int(max_chars or 20))
    if len(value) > limit:
        value = value[:limit].rstrip()
    return value


def pick_template(templates: Iterable[str]) -> str:
    items = [item for item in templates if item]
    if not items:
        return ""
    return secrets.choice(items)
