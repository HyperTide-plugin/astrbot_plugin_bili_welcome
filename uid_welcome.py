"""UID 定制欢迎模板解析与匹配。"""

from __future__ import annotations

from typing import Any

__all__ = ["parse_uid_welcome", "serialize_uid_welcome", "match_uid_welcome"]


def parse_uid_welcome(text: Any) -> list[dict[str, Any]]:
    """解析 ``UID => 模板`` 多行文本。"""
    rules: list[dict[str, Any]] = []
    for raw_line in str(text or "").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=>" not in line:
            continue
        left, template = line.split("=>", 1)
        uid_text = left.strip().lstrip("@").strip()
        template = template.strip()
        if not uid_text.isdigit() or int(uid_text) <= 0 or not template:
            continue
        uid = int(uid_text)
        if any(item["uid"] == uid for item in rules):
            rules = [item for item in rules if item["uid"] != uid]
        rules.append({"uid": uid, "template": template})
    return rules


def serialize_uid_welcome(rules: Any) -> str:
    lines: list[str] = []
    seen: set[int] = set()
    for index, rule in enumerate(rules or [], start=1):
        if not isinstance(rule, dict):
            raise ValueError(f"第 {index} 条规则格式错误")
        try:
            uid = int(str(rule.get("uid") or "").strip().lstrip("@"))
        except (TypeError, ValueError) as exc:
            raise ValueError(f"第 {index} 条规则的 UID 必须是数字") from exc
        if uid <= 0:
            raise ValueError(f"第 {index} 条规则的 UID 必须大于 0")
        if uid in seen:
            raise ValueError(f"UID {uid} 重复")
        seen.add(uid)
        template = " ".join(str(rule.get("template") or "").splitlines()).strip()
        if not template:
            raise ValueError(f"UID {uid} 缺少欢迎模板")
        lines.append(f"{uid} => {template}")
    return "\n".join(lines)


def match_uid_welcome(rules: list[dict[str, Any]], uid: int) -> str:
    for rule in rules:
        if int(rule.get("uid") or 0) == int(uid or 0):
            return str(rule.get("template") or "")
    return ""
