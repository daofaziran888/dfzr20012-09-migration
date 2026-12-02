"""规则包格式常量与「可重放规则版本」引用（VersionRef）。

一条 VersionRef 是一次扫描/一份报告/一笔风险所采用的**一整套定义**的
身份证据：既说明格式与版本号，也携带内容摘要，使任何拿到记录的人都能
重新加载同一套定义并复算命中。
"""
from __future__ import annotations

from typing import Any

from app.rulepack.canonical import digest_obj, short_digest

# 新规则包格式标识（格式名/主版本）。
PACKAGE_FORMAT = "contract-review.rule-package/1"
PACKAGE_ID = "contract-clause-rules"
# 首次由旧 R 定义迁移出的规则包版本。
MIGRATED_VERSION = "2.0.0"

# 旧规则引擎定义集的引用格式（R 编号区间 + 内容摘要）。
LEGACY_FORMAT = "legacy-flat-rules/1"

SEVERITIES = ("高风险", "中风险", "低风险")
RULE_ENABLED_STATES = ("active", "disabled")


def package_version_ref(package: dict[str, Any]) -> dict[str, Any]:
    """从已构建/已核验的规则包生成版本引用。"""
    manifest = package["manifest"]
    digest = package["checksum"]
    return {
        "kind": "rule-package",
        "format": PACKAGE_FORMAT,
        "package_id": manifest["package_id"],
        "version": manifest["version"],
        "digest": digest,
        "rules_digest": manifest["rules_digest"],
        "label": (
            f"规则包 {manifest['package_id']}@{manifest['version']}"
            f"#{short_digest(digest)}"
        ),
    }


def legacy_version_ref(rules: list[dict[str, Any]]) -> dict[str, Any]:
    """为旧版平铺 R 定义集生成版本引用（对完整定义列表取摘要）。"""
    codes = [str(rule["id"]) for rule in rules]
    digest = digest_obj(rules)
    first, last = codes[0], codes[-1]
    return {
        "kind": "legacy-rules",
        "format": LEGACY_FORMAT,
        "source": "app.services.rule_engine.RULES",
        "ref": f"legacy:{first}-{last}",
        "codes": codes,
        "digest": digest,
        "label": f"旧定义 {first}-{last}#{short_digest(digest)}",
    }


def ref_key(ref: dict[str, Any] | None) -> str:
    """版本引用的稳定去重键。"""
    if not ref:
        return "unversioned"
    return f"{ref.get('kind')}:{ref.get('digest') or ref.get('ref')}"
