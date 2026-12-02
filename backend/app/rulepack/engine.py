"""规则包版本化扫描引擎。

匹配语义与旧 ``app.services.rule_engine.scan_clause`` 保持一致
（关键词子串 + 上下文摘录、Python 正则 finditer、摘录去重、
``pattern_match/keyword_match`` 命中层级），但输入是规则包 DTO，
因此同一条未修改规则在同一违约条款上的命中、等级与建议完全可复现。
"""
from __future__ import annotations

import re
from typing import Any


def _severity(rule: dict[str, Any]) -> str:
    return str(rule.get("risk_level") or rule.get("severity") or "")


def scan_definitions(
    rules: list[dict[str, Any]], clause_text: str
) -> list[dict[str, Any]]:
    """对单条条款文本执行一整套规则定义，返回命中列表。

    输出字段与旧引擎 ``scan_clause`` 对齐，便于上线前后逐字段比对。
    """
    findings: list[dict[str, Any]] = []

    for rule in rules:
        if not rule.get("enabled", True):
            continue

        matched_keywords: list[str] = []
        matched_patterns: list[str] = []
        matched_excerpts: list[str] = []

        # 关键词匹配（与旧引擎相同的首现位置 + 前后 15 字窗口摘录）。
        for kw in rule.get("keywords", []):
            if kw in clause_text:
                matched_keywords.append(kw)
                idx = clause_text.find(kw)
                start = max(0, idx - 15)
                end = min(len(clause_text), idx + len(kw) + 15)
                excerpt = clause_text[start:end].strip()
                if start > 0:
                    excerpt = "..." + excerpt
                if end < len(clause_text):
                    excerpt = excerpt + "..."
                matched_excerpts.append(excerpt)

        # 正则模式匹配。
        for pattern in rule.get("patterns", []):
            for match in re.finditer(pattern, clause_text):
                matched_patterns.append(pattern)
                if match.group() not in matched_excerpts:
                    matched_excerpts.append(match.group())

        if matched_keywords or matched_patterns:
            hit_level = "pattern_match" if matched_patterns else "keyword_match"
            findings.append(
                {
                    "rule_id": rule["id"],
                    "legacy_code": rule.get("legacy_code", rule["id"]),
                    "rule_name": rule["name"],
                    "risk_level": _severity(rule),
                    "risk_category": rule.get("category", ""),
                    "matched_keywords": matched_keywords,
                    "matched_patterns": matched_patterns,
                    "matched_excerpts": matched_excerpts[:3],
                    "suggestion": rule["suggestion"],
                    "resolution": rule["resolution"],
                    "hit_level": hit_level,
                }
            )

    return findings


def scan_package(package: dict[str, Any], clause_text: str) -> list[dict[str, Any]]:
    """用一个已核验规则包扫描条款。"""
    return scan_definitions(package["rules"], clause_text)
