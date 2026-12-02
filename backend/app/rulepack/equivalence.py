"""上线前后同一份示例数据的命中比对（法务核验用）。

比对以规则编号（R 编号 / 包内稳定 id）为锚，逐条款检查：

- 未编辑规则是否保留命中、等级、类别、建议、修正方案与命中证据；
- 两侧各自独有的命中（例如新包携带 R008 停用决定后不再产出 R008）；
- 字段级差异，任何非预期漂移都能被识别。
"""
from __future__ import annotations

from typing import Any

# 参与等价比对的命中字段（刻意排除 rule_version / legacy_code 等版本元数据）。
FINDING_PROJECTION_KEYS = (
    "rule_id",
    "rule_name",
    "risk_level",
    "risk_category",
    "matched_keywords",
    "matched_patterns",
    "matched_excerpts",
    "suggestion",
    "resolution",
    "hit_level",
)


def finding_projection(finding: dict[str, Any]) -> dict[str, Any]:
    return {key: finding.get(key) for key in FINDING_PROJECTION_KEYS}


def _index(findings: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    return {str(finding["rule_id"]): finding for finding in findings}


def _field_diffs(
    legacy: dict[str, Any], package: dict[str, Any]
) -> list[dict[str, Any]]:
    old_proj = finding_projection(legacy)
    new_proj = finding_projection(package)
    diffs: list[dict[str, Any]] = []
    for key in FINDING_PROJECTION_KEYS:
        if old_proj.get(key) != new_proj.get(key):
            diffs.append(
                {
                    "field": key,
                    "legacy": old_proj.get(key),
                    "package": new_proj.get(key),
                }
            )
    return diffs


def diff_clause_findings(
    clause_title: str,
    legacy_findings: list[dict[str, Any]],
    package_findings: list[dict[str, Any]],
) -> dict[str, Any]:
    """比对同一条条款在旧定义集与新规则包下的两组命中。"""
    legacy_map = _index(legacy_findings)
    package_map = _index(package_findings)
    legacy_codes = sorted(legacy_map)
    package_codes = sorted(package_map)

    only_legacy = sorted(set(legacy_codes) - set(package_codes))
    only_package = sorted(set(package_codes) - set(legacy_codes))

    preserved: list[dict[str, Any]] = []
    for code in sorted(set(legacy_codes) & set(package_codes)):
        diffs = _field_diffs(legacy_map[code], package_map[code])
        preserved.append(
            {
                "code": code,
                "rule_name": legacy_map[code].get("rule_name"),
                "preserved": not diffs,
                "field_diffs": diffs,
            }
        )

    return {
        "clause_title": clause_title,
        "legacy_codes": legacy_codes,
        "package_codes": package_codes,
        "only_legacy_codes": only_legacy,
        "only_package_codes": only_package,
        "preserved_rules": preserved,
        "equivalent": (
            not only_package
            and all(item["preserved"] for item in preserved)
            # only_legacy 允许来自「迁移携带的停用决定」，由上层按决策白名单解释。
        ),
    }


def compare_finding_sets(
    clause_results: list[dict[str, Any]],
    *,
    expected_disabled_codes: set[str] | None = None,
) -> dict[str, Any]:
    """汇总多条条款的比对结果并给出核验结论。

    ``clause_results`` 每项为 ``{clause_title, legacy, package}``。
    ``expected_disabled_codes`` 是迁移时明确携带停用决定的旧编号
    （如 ``{"R008"}``）：这些编号只在旧侧出现属于**预期决策差异**，
    不算迁移漂移。
    """
    expected_disabled_codes = expected_disabled_codes or set()
    clauses: list[dict[str, Any]] = []
    preserved_rule_count = 0
    drifted_rules: list[dict[str, Any]] = []
    expected_decision_deltas: list[dict[str, Any]] = []
    unexpected_deltas: list[dict[str, Any]] = []
    only_package_hits: list[dict[str, Any]] = []

    for item in clause_results:
        diff = diff_clause_findings(
            item["clause_title"], item.get("legacy", []), item.get("package", [])
        )
        clauses.append(diff)

        for preserved in diff["preserved_rules"]:
            if preserved["preserved"]:
                preserved_rule_count += 1
            else:
                drifted_rules.append(
                    {
                        "clause_title": diff["clause_title"],
                        "code": preserved["code"],
                        "field_diffs": preserved["field_diffs"],
                    }
                )

        for code in diff["only_legacy_codes"]:
            delta = {
                "clause_title": diff["clause_title"],
                "code": code,
                "reason": "migrated-disable-decision"
                if code in expected_disabled_codes
                else "unexpected-missing-in-package",
            }
            if code in expected_disabled_codes:
                expected_decision_deltas.append(delta)
            else:
                unexpected_deltas.append(delta)

        for code in diff["only_package_codes"]:
            only_package_hits.append(
                {"clause_title": diff["clause_title"], "code": code}
            )

    return {
        "clauses": clauses,
        "preserved_hit_count": preserved_rule_count,
        "drifted_rules": drifted_rules,
        "expected_decision_deltas": expected_decision_deltas,
        "unexpected_deltas": unexpected_deltas,
        "only_package_hits": only_package_hits,
        # 闸门：同编号命中字段零漂移；除携带停用决定的编号外，命中集合一致；
        # 新包不得凭空多出旧定义没有的命中。
        "migration_equivalent": (
            not drifted_rules
            and not unexpected_deltas
            and not only_package_hits
        ),
    }
