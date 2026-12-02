"""规则包核验：结构完整性、正则可编译、摘要/校验和一致。

核验是部署闸门：只有 ``valid=True`` 的包允许登记为可生效版本；
校验失败的包会被拒绝并留痕，任何扫描都不得引用它出具正式风险。
"""
from __future__ import annotations

import re
from typing import Any

from app.rulepack.canonical import digest_obj
from app.rulepack.model import PACKAGE_FORMAT, SEVERITIES


def verify_package(package: Any) -> dict[str, Any]:
    """返回 ``{valid, errors, warnings, digest, rules_digest, ...}``。

    纯函数：不读数据库、不抛业务异常（正则错误等都收集为 errors）。
    """
    errors: list[str] = []
    warnings: list[str] = []

    if not isinstance(package, dict):
        return {
            "valid": False,
            "errors": ["规则包必须是 JSON 对象"],
            "warnings": [],
            "digest": None,
            "rules_digest": None,
            "rule_count": 0,
            "enabled_count": 0,
        }

    if package.get("format") != PACKAGE_FORMAT:
        errors.append(
            f"格式标识不匹配：期望 {PACKAGE_FORMAT}，实际 {package.get('format')!r}"
        )

    manifest = package.get("manifest")
    if not isinstance(manifest, dict):
        errors.append("缺少 manifest 清单对象")
        manifest = {}

    package_id = str(manifest.get("package_id") or "").strip()
    version = str(manifest.get("version") or "").strip()
    if not package_id:
        errors.append("manifest.package_id 不能为空")
    if not version:
        errors.append("manifest.version 不能为空")
    elif not re.fullmatch(r"\d+\.\d+\.\d+(?:[-+][0-9A-Za-z.-]+)?", version):
        errors.append(f"manifest.version 不是语义化版本：{version!r}")

    rules = package.get("rules")
    if not isinstance(rules, list) or not rules:
        errors.append("rules 必须是非空数组")
        rules = []

    seen_ids: set[str] = set()
    seen_codes: set[str] = set()
    enabled_count = 0
    for index, rule in enumerate(rules):
        where = f"rules[{index}]"
        if not isinstance(rule, dict):
            errors.append(f"{where} 不是规则对象")
            continue

        rule_id = str(rule.get("id") or "").strip()
        code = str(rule.get("legacy_code") or rule_id).strip()
        if not rule_id:
            errors.append(f"{where} 缺少 id")
        elif rule_id in seen_ids:
            errors.append(f"{where} 规则 id 重复：{rule_id}")
        seen_ids.add(rule_id)

        if not code:
            errors.append(f"{where}({rule_id}) 缺少 legacy_code")
        elif code in seen_codes:
            errors.append(f"{where}({rule_id}) 旧编号 legacy_code 重复：{code}")
        seen_codes.add(code)

        for field in ("name", "category", "suggestion", "resolution"):
            if not str(rule.get(field) or "").strip():
                errors.append(f"{where}({rule_id}) 缺少必填字段 {field}")

        severity = rule.get("severity")
        if severity not in SEVERITIES:
            errors.append(
                f"{where}({rule_id}) 风险等级非法：{severity!r}，允许 {SEVERITIES}"
            )

        keywords = rule.get("keywords")
        if not isinstance(keywords, list) or not keywords or not all(
            isinstance(kw, str) and kw.strip() for kw in keywords
        ):
            errors.append(f"{where}({rule_id}) keywords 必须是非空字符串数组")

        patterns = rule.get("patterns")
        if not isinstance(patterns, list) or not patterns or not all(
            isinstance(p, str) and p for p in patterns
        ):
            errors.append(f"{where}({rule_id}) patterns 必须是非空字符串数组")
        else:
            for pattern in patterns:
                try:
                    re.compile(pattern)
                except re.error as exc:
                    errors.append(
                        f"{where}({rule_id}) 正则无法编译：{pattern!r} -> {exc}"
                    )

        matchers = rule.get("matchers")
        if matchers is not None:
            if not isinstance(matchers, list):
                errors.append(f"{where}({rule_id}) matchers 必须是数组")
            else:
                for matcher in matchers:
                    if not isinstance(matcher, dict) or matcher.get("type") not in (
                        "keyword",
                        "regex",
                    ):
                        errors.append(
                            f"{where}({rule_id}) 存在非法 matcher：{matcher!r}"
                        )
                    elif matcher.get("type") == "regex":
                        try:
                            re.compile(str(matcher.get("pattern", "")))
                        except re.error as exc:
                            errors.append(
                                f"{where}({rule_id}) matcher 正则无法编译："
                                f"{matcher.get('pattern')!r} -> {exc}"
                            )

        enabled = rule.get("enabled")
        if not isinstance(enabled, bool):
            errors.append(f"{where}({rule_id}) enabled 必须是布尔值")
        else:
            if enabled:
                enabled_count += 1
            expected_status = "active" if enabled else "disabled"
            if rule.get("status") not in (None, expected_status):
                errors.append(
                    f"{where}({rule_id}) status={rule.get('status')!r} "
                    f"与 enabled={enabled} 不一致（应为 {expected_status}）"
                )

    # 摘要核验：规则内容摘要必须与清单一致。
    rules_digest = digest_obj(rules) if isinstance(rules, list) else None
    manifest_rules_digest = manifest.get("rules_digest")
    if manifest_rules_digest and rules_digest != manifest_rules_digest:
        errors.append(
            "rules_digest 不匹配：清单声明 "
            f"{manifest_rules_digest}，按当前规则重算为 {rules_digest}"
        )

    # 包校验和核验：对除 checksum 外的整个包重算。
    checksum = package.get("checksum")
    if checksum:
        recomputed = digest_obj(
            {key: value for key, value in package.items() if key != "checksum"}
        )
        if checksum != recomputed:
            errors.append(
                "包校验和不匹配：声明 "
                f"{checksum}，重算为 {recomputed}（包内容可能被篡改或迁移不完整）"
            )
    else:
        errors.append("缺少包 checksum，无法核验部署完整性")

    if isinstance(manifest.get("rule_count"), int) and manifest["rule_count"] != len(rules):
        errors.append(
            f"manifest.rule_count={manifest['rule_count']} 与实际规则数 {len(rules)} 不一致"
        )
    if (
        isinstance(manifest.get("enabled_count"), int)
        and manifest["enabled_count"] != enabled_count
    ):
        errors.append(
            f"manifest.enabled_count={manifest['enabled_count']} 与实际启用数 "
            f"{enabled_count} 不一致"
        )

    if errors:
        warnings.append("核验未通过：该包禁止登记为生效版本，也不得用于出具正式风险。")

    return {
        "valid": not errors,
        "errors": errors,
        "warnings": warnings,
        "digest": checksum if isinstance(checksum, str) else None,
        "rules_digest": manifest_rules_digest if isinstance(manifest_rules_digest, str) else rules_digest,
        "rule_count": len(rules) if isinstance(rules, list) else 0,
        "enabled_count": enabled_count,
    }
