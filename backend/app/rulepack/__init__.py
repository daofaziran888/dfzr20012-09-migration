"""审查规则包（Rule Package）格式与可重放引擎。

旧规则以 ``R001`` 编号 + 平铺关键词 + 正则保存在
``app.services.rule_engine.RULES``；迁移后的规则包是带清单（manifest）、
内容摘要和包校验和的可部署、可核验、可重放制品：

- :mod:`app.rulepack.canonical`  规范化 JSON 与 sha256 证据摘要；
- :mod:`app.rulepack.migrate`    旧 R 定义 + 停用决定 -> 规则包；
- :mod:`app.rulepack.verify`     规则包结构/正则/摘要核验；
- :mod:`app.rulepack.engine`     与旧引擎同语义的版本化扫描；
- :mod:`app.rulepack.equivalence` 上线前后同条款命中比对。

所有模块均不依赖 FastAPI / SQLite，可被服务层、CLI 和测试直接复用。
"""
from __future__ import annotations

from app.rulepack.canonical import (
    canonical_json,
    digest_obj,
    sha256_hex,
    short_digest,
)
from app.rulepack.engine import scan_definitions, scan_package
from app.rulepack.equivalence import (
    compare_finding_sets,
    diff_clause_findings,
    finding_projection,
)
from app.rulepack.migrate import build_package, migrate_legacy_rule
from app.rulepack.model import (
    LEGACY_FORMAT,
    PACKAGE_FORMAT,
    PACKAGE_ID,
    MIGRATED_VERSION,
    SEVERITIES,
    legacy_version_ref,
    package_version_ref,
)
from app.rulepack.verify import verify_package

__all__ = [
    "canonical_json",
    "digest_obj",
    "sha256_hex",
    "short_digest",
    "scan_definitions",
    "scan_package",
    "compare_finding_sets",
    "diff_clause_findings",
    "finding_projection",
    "build_package",
    "migrate_legacy_rule",
    "PACKAGE_FORMAT",
    "LEGACY_FORMAT",
    "PACKAGE_ID",
    "MIGRATED_VERSION",
    "SEVERITIES",
    "legacy_version_ref",
    "package_version_ref",
    "verify_package",
]
