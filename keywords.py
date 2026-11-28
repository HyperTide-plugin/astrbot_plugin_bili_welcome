"""关键词回复规则解析与匹配。"""

from __future__ import annotations

import re
from typing import Any

__all__ = ["parse_keyword_rules", "match_keyword_rule"]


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
