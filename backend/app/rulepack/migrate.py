"""旧 R 编号平铺定义 -> 审查规则包的迁移器。

迁移原则（对应上线核验要求）：

1. 每条旧规则的匹配定义（关键词、正则、等级、类别、建议、修正方案）
   **原样搬迁**，包内稳定 ``id`` 沿用旧 ``R001`` 编号，并保留
   ``legacy_code`` 与来源溯源；
2. 旧系统运行期的**停用决定**（如停用的 R008）通过 operational state
   作为迁移决策显式注入，转换为包规则的 ``enabled=false`` /
   ``status=disabled`` 与 ``provenance.operational_decision``，
   格式变化不会丢掉停用决定；
3. 迁移产物立即计算 rules 摘要与包校验和，交给 :mod:`verify` 核验。
"""
from __future__ import annotations

from datetime import datetime, timezone, timedelta
from typing import Any

from app.rulepack.canonical import digest_obj
from app.rulepack.model import MIGRATED_VERSION, PACKAGE_FORMAT, PACKAGE_ID

_CST = timezone(timedelta(hours=8))


def now_iso() -> str:
    return datetime.now(_CST).isoformat(timespec="seconds")


def migrate_legacy_rule(
    legacy: dict[str, Any],
    decision: dict[str, Any] | None,
    *,
    migrated_at: str,
) -> dict[str, Any]:
    """把一条旧规则字典转换为规则包规则 DTO。"""
    code = str(legacy["id"])
    enabled = bool(legacy.get("enabled", True))

    operational_decision: dict[str, Any] | None = None
    if decision is not None:
        # 停用/启用决定以运行期状态为准；匹配定义本身保持不变。
        enabled = bool(decision.get("enabled", enabled))
        operational_decision = {
            "state": "disabled" if not enabled else "active",
            "reason": decision.get("reason", ""),
            "operator": decision.get("operator", ""),
            "decided_at": decision.get("decided_at", ""),
            "evidence": decision.get("evidence", ""),
            "state_id": decision.get("state_id", ""),
        }

    keywords = list(legacy.get("keywords", []))
    patterns = list(legacy.get("patterns", []))

    return {
        # 包内稳定 ID 沿用旧 R 编号：报告/风险可同时指向新版版本与旧编号。
        "id": code,
        "legacy_code": code,
        "name": legacy["name"],
        "category": legacy["category"],
        "severity": legacy["risk_level"],
        "keywords": keywords,
        "patterns": patterns,
        # 结构化匹配器，供新引擎与外部部署核验使用；与 keywords/patterns 等价。
        "matchers": [{"type": "keyword", "value": kw} for kw in keywords] + [
            {"type": "regex", "pattern": pattern, "flags": 0} for pattern in patterns
        ],
        "suggestion": legacy["suggestion"],
        "resolution": legacy["resolution"],
        "enabled": enabled,
        "status": "active" if enabled else "disabled",
        "provenance": {
            "origin": "legacy-flat-definition",
            "source": "app.services.rule_engine.RULES",
            "legacy_id": code,
            "legacy_name": legacy["name"],
            "matchers_migrated_unchanged": True,
            "migrated_at": migrated_at,
            "operational_decision": operational_decision,
        },
    }


def build_package(
    legacy_rules: list[dict[str, Any]],
    operational_state: dict[str, Any] | None = None,
    *,
    package_id: str = PACKAGE_ID,
    version: str = MIGRATED_VERSION,
    created_at: str | None = None,
) -> dict[str, Any]:
    """从旧定义集 + 旧运行状态构建完整规则包（含清单与校验和）。"""
    created_at = created_at or now_iso()
    overrides = {
        str(item.get("legacy_code")): item
        for item in (operational_state or {}).get("overrides", [])
        if item.get("legacy_code")
    }

    rules = [
        migrate_legacy_rule(
            rule,
            overrides.get(str(rule["id"])),
            migrated_at=created_at,
        )
        for rule in legacy_rules
    ]

    rules_digest = digest_obj(rules)
    legacy_digest = digest_obj(legacy_rules)
    state_digest = digest_obj(operational_state) if operational_state else None

    decisions = [
        {
            "legacy_code": code,
            "enabled": bool(item.get("enabled", True)),
            "decision": "停用迁移" if not item.get("enabled", True) else "启用迁移",
            "reason": item.get("reason", ""),
            "operator": item.get("operator", ""),
            "decided_at": item.get("decided_at", ""),
            "evidence": item.get("evidence", ""),
        }
        for code, item in sorted(overrides.items())
    ]

    manifest: dict[str, Any] = {
        "format": PACKAGE_FORMAT,
        "package_id": package_id,
        "version": version,
        "schema": 1,
        "created_at": created_at,
        "checksum_algorithm": "sha256:canonical-json",
        "rules_digest": rules_digest,
        "rule_count": len(rules),
        "enabled_count": sum(1 for rule in rules if rule["enabled"]),
        "disabled_count": sum(1 for rule in rules if not rule["enabled"]),
        "matcher_dialect": "keyword-substring + python-regex(v1)",
        "source": {
            "kind": "legacy-rules-migration",
            "legacy_format": "legacy-flat-rules/1",
            "legacy_rules_digest": legacy_digest,
            "legacy_codes": [str(rule["id"]) for rule in legacy_rules],
            "legacy_operational_state_id": (operational_state or {}).get("state_id"),
            "legacy_operational_state_digest": state_digest,
            "migrated_at": created_at,
        },
        "migration_decisions": decisions,
    }

    package: dict[str, Any] = {
        "format": PACKAGE_FORMAT,
        "manifest": manifest,
        "rules": rules,
    }
    # 包校验和覆盖除 checksum 外的全部内容（清单 + 规则）。
    package["checksum"] = digest_obj({key: value for key, value in package.items()
                                      if key != "checksum"})
    return package
