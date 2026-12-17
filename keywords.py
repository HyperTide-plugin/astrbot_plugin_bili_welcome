"""关键词回复规则解析与匹配。"""

from __future__ import annotations

import re
from typing import Any

__all__ = [
    "parse_keyword_rules",
    "match_keyword_rule",
    "group_keyword_rules",
    "serialize_keyword_rules",
]


def parse_keyword_rules(text: Any) -> list[dict[str, Any]]:
    """解析多行规则。

    每行格式：``关键词1,关键词2 => 回复模板``。
    关键词以 ``=`` 开头表示精确匹配，否则为包含匹配。
    """
    rules: list[dict[str, Any]] = []
    for raw_line in str(text or "").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=>" not in line:
            continue
        left, reply = line.split("=>", 1)
        reply = reply.strip()
        if not reply:
            continue
        for token in re.split(r"[,，]", left):
            token = token.strip()
            if not token:
                continue
            exact = token.startswith("=")
            keyword = token[1:].strip() if exact else token
            if not keyword:
                continue
            rules.append(
                {
                    "keyword": keyword,
                    "reply": reply,
                    "exact": exact,
                }
            )
    # 长关键词优先，避免“欢迎”先于“欢迎回来”命中
    rules.sort(key=lambda item: len(item["keyword"]), reverse=True)
    return rules


def match_keyword_rule(rules: list[dict[str, Any]], content: str) -> dict[str, Any] | None:
    text = str(content or "").strip()
    if not text:
        return None
    for rule in rules:
        keyword = str(rule.get("keyword") or "")
        if not keyword:
            continue
        if rule.get("exact"):
            if text == keyword:
                return rule
        elif keyword in text:
            return rule
    return None


def group_keyword_rules(rules: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """把按关键词展开的规则合并成 UI 规则组。"""
    grouped: list[dict[str, Any]] = []
    for rule in rules:
        reply = str(rule.get("reply") or "")
        match = "exact" if rule.get("exact") else "contains"
        keyword = str(rule.get("keyword") or "").strip()
        if not keyword:
            continue
        for item in grouped:
            if item["reply"] == reply and item["match"] == match:
                item["keywords"].append(keyword)
                break
        else:
            grouped.append({"keywords": [keyword], "reply": reply, "match": match})
    return grouped


def serialize_keyword_rules(rules: list[dict[str, Any]]) -> str:
    """把 UI 规则组序列化为 ``keyword => reply`` 多行文本。"""
    lines: list[str] = []
    for index, rule in enumerate(rules or [], start=1):
        reply = " ".join(str(rule.get("reply") or "").splitlines()).strip()
        if not reply:
            raise ValueError(f"第 {index} 条规则缺少回复内容")
        raw_keywords = rule.get("keywords") or []
        if isinstance(raw_keywords, str):
            raw_keywords = re.split(r"[,，]", raw_keywords)
        keywords = []
        for keyword in raw_keywords:
            value = str(keyword).strip().lstrip("=").strip()
            if not value:
                continue
            if "=>" in value or "\n" in value or "," in value or "，" in value:
                raise ValueError(f"第 {index} 条规则的关键词「{value}」包含非法字符")
            keywords.append(value)
        if not keywords:
            raise ValueError(f"第 {index} 条规则缺少关键词")
        match = "exact" if str(rule.get("match") or "").lower() == "exact" else "contains"
        prefix = "=" if match == "exact" else ""
        lines.append(",".join(prefix + keyword for keyword in keywords) + " => " + reply)
    return "\n".join(lines)
