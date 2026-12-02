"""规则包迁移与版本治理领域服务。

职责：

- 从旧 R 编号平铺定义（``rule_engine.RULES``）与旧运行期停用状态
  （``rule_legacy_state``，含 R008 停用决定）构建可核验规则包；
- 规则包登记/核验/激活/回滚，校验失败的包只留痕、不生效、不出正式风险；
- 扫描来源解析：显式版本钉选（旧任务/重放）> 当前生效包 > 旧定义引擎兜底，
  切换期间任何已有合同始终有一套可用规则；
- 上线前后同条款双跑，旧定义通道与新包通道分别建扫描报告、分别登记风险，
  每条风险携带同一版规则证据；
- 风险正式登记时核对版本证据并把证据传给修正建议（在 RiskEntryService 中衔接）；
- 重放审计：核对每笔实际采用的一整套定义能否重载复算，旧风险按可追溯旧编号
  做定义级重放，缺失版本证据的旧记录被明确识别。
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any, Callable

from app.rulepack import (
    build_package,
    compare_finding_sets,
    diff_clause_findings,
    finding_projection,
    legacy_version_ref,
    package_version_ref,
    scan_package,
    verify_package,
)
from app.store import store
from app.services.rule_engine import (
    RULES as LEGACY_RULES,
    SAMPLE_CONTRACT_CLAUSES,
    calculate_overall_risk,
    scan_clause as legacy_scan_clause,
)

_CST = timezone(timedelta(hours=8))

RULE_PACKAGE_MODULE = "rule_package"
RUNTIME_MODULE = "rule_package_runtime"
RUN_MODULE = "rule_scan_run"
BATCH_MODULE = "rule_dual_batch"
AUDIT_MODULE = "rule_replay_audit"
LEGACY_STATE_MODULE = "rule_legacy_state"

CLAUSE_SCANNER_MODULE = "clause_scanner"
RISK_ENTRY_MODULE = "risk_entry"


class RulePackageError(RuntimeError):
    """规则包治理的业务错误（如引用了无法加载的版本）。"""


def now_iso() -> str:
    return datetime.now(_CST).isoformat(timespec="seconds")


def _next_id(rows: list[dict[str, Any]]) -> int:
    return max((int(row.get("id", 0)) for row in rows), default=0) + 1


class ResolvedSource:
    """一次扫描实际采用的一整套定义 + 版本证据。"""

    def __init__(self, ref: dict[str, Any], scanner: Callable[[str], list[dict[str, Any]]],
                 channel: str):
        self.ref = ref
        self._scanner = scanner
        self.channel = channel

    def scan(self, clause_text: str) -> list[dict[str, Any]]:
        return self._scanner(clause_text)


class RulePackageService:
    # ------------------------------------------------------------------
    # 旧定义与旧运行状态（迁移输入，也是长期保留的旧扫描通道）
    # ------------------------------------------------------------------
    def legacy_rules(self) -> list[dict[str, Any]]:
        """冻结的旧 R 编号定义集（与线上旧引擎同一份代码定义）。"""
        return LEGACY_RULES

    def legacy_ref(self) -> dict[str, Any]:
        return legacy_version_ref(LEGACY_RULES)

    def legacy_state(self) -> dict[str, Any]:
        rows = store.rows(LEGACY_STATE_MODULE)
        state = next((row for row in rows if row.get("id") == 1), None)
        if state is None:
            # 理论上种子已写入；兜底保证任何存量库都能拿到 R008 停用证据。
            state = {
                "id": 1,
                "state_id": "legacy-operational-state-fallback",
                "updated_at": now_iso(),
                "overrides": [
                    {
                        "legacy_code": "R008",
                        "enabled": False,
                        "reason": "旧系统停用决定（迁移兜底证据）",
                        "operator": "张法务",
                        "decided_at": "2026-11-20T10:15:00+08:00",
                        "evidence": "DEACT-R008-20261120",
                        "state_id": "legacy-operational-state-fallback",
                    }
                ],
            }
        return state

    def disabled_codes_from_state(self) -> set[str]:
        return {
            str(item["legacy_code"])
            for item in self.legacy_state().get("overrides", [])
            if not item.get("enabled", True)
        }

    def legacy_evidence(self) -> dict[str, Any]:
        return {
            "version_ref": self.legacy_ref(),
            "operational_state": self.legacy_state(),
            "rule_count": len(LEGACY_RULES),
            "enabled_in_frozen_definitions": sum(
                1 for rule in LEGACY_RULES if rule.get("enabled", True)
            ),
            "sample_clauses": SAMPLE_CONTRACT_CLAUSES,
        }

    # ------------------------------------------------------------------
    # 构建 / 核验 / 登记 / 激活
    # ------------------------------------------------------------------
    def build_migrated_package(
        self, *, version: str = "2.0.0", created_at: str | None = None
    ) -> dict[str, Any]:
        """从旧定义 + 停用状态构建新规则包；构建结果必须通过自核验。"""
        package = build_package(
            LEGACY_RULES,
            self.legacy_state(),
            version=version,
            created_at=created_at or now_iso(),
        )
        verification = verify_package(package)
        if not verification["valid"]:
            raise RulePackageError(
                "迁移生成的规则包未通过核验：" + "；".join(verification["errors"])
            )
        return package

    def verify_payload(self, payload: Any) -> dict[str, Any]:
        return verify_package(payload)

    def list_packages(self) -> list[dict[str, Any]]:
        return [self._summary(row) for row in store.rows(RULE_PACKAGE_MODULE)]

    def _summary(self, row: dict[str, Any]) -> dict[str, Any]:
        return {
            "id": row.get("id"),
            "package_id": row.get("package_id"),
            "version": row.get("version"),
            "format": row.get("format"),
            "digest": row.get("digest"),
            "rules_digest": row.get("rules_digest"),
            "rule_count": row.get("rule_count"),
            "enabled_count": row.get("enabled_count"),
            "status": row.get("status"),
            "source": row.get("source"),
            "created_at": row.get("created_at"),
            "activated_at": row.get("activated_at"),
            "verify_valid": bool((row.get("verify") or {}).get("valid")),
            "verify_errors": (row.get("verify") or {}).get("errors", []),
        }

    def get_package_record(self, package_id: int) -> dict[str, Any] | None:
        return store.find(RULE_PACKAGE_MODULE, package_id)

    def find_package_by_digest(self, digest: str) -> dict[str, Any] | None:
        if not digest:
            return None
        return next(
            (
                row
                for row in store.rows(RULE_PACKAGE_MODULE)
                if row.get("digest") == digest
            ),
            None,
        )

    def runtime_state(self) -> dict[str, Any]:
        rows = store.rows(RUNTIME_MODULE)
        runtime = rows[0] if rows else {"id": 1}
        active = None
        if runtime.get("active_package_id"):
            record = self.get_package_record(int(runtime["active_package_id"]))
            if record is not None:
                active = self._summary(record)
        last_good = None
        if runtime.get("last_good_package_id"):
            record = self.get_package_record(int(runtime["last_good_package_id"]))
            if record is not None:
                last_good = self._summary(record)
        return {
            "active_package_id": runtime.get("active_package_id"),
            "last_good_package_id": runtime.get("last_good_package_id"),
            "fallback_source": runtime.get("fallback_source", "legacy-engine"),
            "updated_at": runtime.get("updated_at"),
            "active": active,
            "last_good": last_good,
            "effective_source": "rule-package" if active else "legacy-engine",
        }

    def overview(self) -> dict[str, Any]:
        return {
            "runtime": self.runtime_state(),
            "packages": self.list_packages(),
            "legacy": {
                "version_ref": self.legacy_ref(),
                "disabled_codes": sorted(self.disabled_codes_from_state()),
                "state_id": self.legacy_state().get("state_id"),
            },
            "counts": {
                "scan_runs": len(store.rows(RUN_MODULE)),
                "dual_batches": len(store.rows(BATCH_MODULE)),
                "audits": len(store.rows(AUDIT_MODULE)),
            },
        }

    def register_migrated(
        self, *, activate: bool = False, version: str = "2.0.0"
    ) -> dict[str, Any]:
        package = self.build_migrated_package(version=version)
        record = self._insert_package_record(package, source="legacy-migration")
        if activate:
            self.activate(record["id"])
            record = self.get_package_record(record["id"])
        return record

    def deploy_payload(
        self, payload: Any, *, activate: bool = False, source: str = "upload"
    ) -> dict[str, Any]:
        """核验并登记外部提交的规则包；失败包留痕为 rejected 且不生效。"""
        verification = verify_package(payload)
        if not verification["valid"]:
            rejected = self._insert_rejected(payload, verification, source=source)
            return {
                "ok": False,
                "message": "规则包校验失败，已拒绝装载；当前生效规则不受影响，失败包不得出具正式风险。",
                "verification": verification,
                "package": self._summary(rejected),
            }

        record = self._insert_package_record(payload, source=source, verification=verification)
        if activate:
            self.activate(record["id"])
            record = self.get_package_record(record["id"])
        return {
            "ok": True,
            "message": "规则包核验通过并已登记" + ("，且已激活为当前生效版本。" if activate else "（未激活，可稍后激活）。"),
            "verification": verification,
            "package": self._summary(record),
        }

    def _insert_package_record(
        self,
        package: dict[str, Any],
        *,
        source: str,
        verification: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        verification = verification or verify_package(package)
        ref = package_version_ref(package)
        with store.edit(RULE_PACKAGE_MODULE):
            rows = store.rows(RULE_PACKAGE_MODULE)
            # 同一摘要重复登记时幂等返回已有记录（可重放版本不重复建版）。
            existing = next((r for r in rows if r.get("digest") == ref["digest"]), None)
            if existing is not None:
                return existing
            record = {
                "id": _next_id(rows),
                "package_id": ref["package_id"],
                "version": ref["version"],
                "format": ref["format"],
                "digest": ref["digest"],
                "rules_digest": ref["rules_digest"],
                "rule_count": verification["rule_count"],
                "enabled_count": verification["enabled_count"],
                "status": "verified",
                "source": source,
                "package": package,
                "verify": verification,
                "created_at": now_iso(),
                "activated_at": None,
                "deactivated_at": None,
            }
            rows.append(record)
            return record

    def _insert_rejected(
        self, payload: Any, verification: dict[str, Any], *, source: str
    ) -> dict[str, Any]:
        with store.edit(RULE_PACKAGE_MODULE):
            rows = store.rows(RULE_PACKAGE_MODULE)
            manifest = payload.get("manifest") if isinstance(payload, dict) else None
            record = {
                "id": _next_id(rows),
                "package_id": (manifest or {}).get("package_id", "unknown"),
                "version": (manifest or {}).get("version", "unknown"),
                "format": (payload or {}).get("format") if isinstance(payload, dict) else None,
                "digest": (payload or {}).get("checksum") if isinstance(payload, dict) else None,
                "rules_digest": (manifest or {}).get("rules_digest") if isinstance(manifest, dict) else None,
                "rule_count": verification["rule_count"],
                "enabled_count": verification["enabled_count"],
                "status": "rejected",
                "source": source,
                "package": payload if isinstance(payload, dict) else None,
                "verify": verification,
                "created_at": now_iso(),
                "activated_at": None,
                "deactivated_at": None,
            }
            rows.append(record)
            return record

    def activate(self, package_id: int) -> dict[str, Any]:
        record = self.get_package_record(package_id)
        if record is None:
            raise RulePackageError(f"规则包 {package_id} 未登记")
        verification = record.get("verify") or verify_package(record["package"])
        if not verification["valid"] or record.get("status") == "rejected":
            raise RulePackageError("规则包核验未通过，禁止激活")

        with store.edit(RUNTIME_MODULE):
            runtime_rows = store.rows(RUNTIME_MODULE)
            runtime = runtime_rows[0] if runtime_rows else {"id": 1}
            previous_active = runtime.get("active_package_id")
            if previous_active and previous_active != package_id:
                runtime["last_good_package_id"] = previous_active
            elif not runtime.get("last_good_package_id"):
                runtime["last_good_package_id"] = package_id
            runtime["active_package_id"] = package_id
            runtime["fallback_source"] = "legacy-engine"
            runtime["updated_at"] = now_iso()
            if not runtime_rows:
                runtime_rows.append(runtime)

        with store.edit(RULE_PACKAGE_MODULE):
            rows = store.rows(RULE_PACKAGE_MODULE)
            for row in rows:
                if row["id"] == package_id:
                    row["status"] = "active"
                    row["activated_at"] = now_iso()
                elif row.get("status") == "active":
                    row["status"] = "superseded"
                    row["deactivated_at"] = now_iso()
        return self.get_package_record(package_id)

    def rollback(self) -> dict[str, Any]:
        """回滚到上一可用包；没有历史包时回到旧定义引擎兜底。"""
        runtime = self.runtime_state()
        last_good = runtime.get("last_good_package_id")
        with store.edit(RUNTIME_MODULE):
            rows = store.rows(RUNTIME_MODULE)
            rt = rows[0]
            rt["active_package_id"] = last_good
            rt["updated_at"] = now_iso()
        if last_good:
            self.activate(int(last_good))
            return {"ok": True, "message": f"已回滚到上一可用规则包 #{last_good}",
                    "runtime": self.runtime_state()}
        return {"ok": True, "message": "无历史规则包，已切换到旧定义引擎兜底规则集。",
                "runtime": self.runtime_state()}

    # ------------------------------------------------------------------
    # 扫描来源解析：版本钉选 / 生效包 / 旧引擎兜底
    # ------------------------------------------------------------------
    def source_for_ref(self, ref: dict[str, Any]) -> ResolvedSource:
        """按版本引用加载**那一整套**定义（重放/旧任务钉选用）。"""
        kind = ref.get("kind")
        if kind == "rule-package":
            record = self.find_package_by_digest(ref.get("digest") or "")
            if record is None:
                raise RulePackageError(
                    f"版本证据对应的规则包未登记：{ref.get('digest')}"
                )
            verification = verify_package(record["package"])
            if not verification["valid"]:
                raise RulePackageError("钉选规则包核验失败，不能用于重放或出具风险")
            package = record["package"]
            return ResolvedSource(
                ref=package_version_ref(package),
                scanner=lambda text, pkg=package: scan_package(pkg, text),
                channel="rule-package-pinned",
            )
        if kind == "legacy-rules":
            current_ref = self.legacy_ref()
            if ref.get("digest") != current_ref["digest"]:
                raise RulePackageError(
                    "钉选的旧定义摘要与当前保留的旧定义集不一致，"
                    "缺少该历史版本的完整定义，无法重放"
                )
            return ResolvedSource(
                ref=current_ref,
                scanner=legacy_scan_clause,
                channel="legacy-definition-pinned",
            )
        raise RulePackageError(f"未知规则版本类型：{kind!r}")

    def resolve_source(
        self, *, version_ref: dict[str, Any] | None = None,
        package_id: int | None = None,
    ) -> ResolvedSource:
        """生产扫描的来源解析。

        - 显式 version_ref：旧版任务/重放，严格钉选；
        - 显式 package_id：双跑/演练指定新包；
        - 默认：当前激活且核验通过的包；否则旧定义引擎（始终可用的兜底）。
        """
        if version_ref is not None:
            return self.source_for_ref(version_ref)

        if package_id is not None:
            record = self.get_package_record(package_id)
            if record is None:
                raise RulePackageError(f"规则包 {package_id} 不存在")
            verification = record.get("verify") or verify_package(record["package"])
            if not verification["valid"] or record.get("status") == "rejected":
                raise RulePackageError("指定规则包校验失败，拒绝用于扫描")
            package = record["package"]
            return ResolvedSource(
                ref=package_version_ref(package),
                scanner=lambda text, pkg=package: scan_package(pkg, text),
                channel="rule-package-selected",
            )

        runtime = self.runtime_state()
        active_id = runtime.get("active_package_id")
        if active_id:
            record = self.get_package_record(int(active_id))
            if record is not None:
                verification = record.get("verify") or verify_package(record["package"])
                if verification["valid"] and record.get("status") != "rejected":
                    package = record["package"]
                    return ResolvedSource(
                        ref=package_version_ref(package),
                        scanner=lambda text, pkg=package: scan_package(pkg, text),
                        channel="rule-package-active",
                    )
        # 校验失败 / 尚未完整生效 / 从未装包：旧定义引擎仍是一套能用的规则。
        return ResolvedSource(
            ref=self.legacy_ref(),
            scanner=legacy_scan_clause,
            channel="legacy-engine-fallback",
        )

    # ------------------------------------------------------------------
    # 版本化扫描运行
    # ------------------------------------------------------------------
    def execute_run(
        self,
        clauses: list[dict[str, str]],
        source: ResolvedSource,
        *,
        contract_name: str,
        batch_id: str | None = None,
        channel_label: str | None = None,
        persist: bool = True,
    ) -> dict[str, Any]:
        """对一批条款用同一版规则扫描，形成一笔可重放运行记录。"""
        items: list[dict[str, Any]] = []
        all_findings: list[dict[str, Any]] = []
        for clause in clauses:
            title = str(clause.get("title") or "未命名条款")
            content = str(clause.get("content") or "")
            findings = source.scan(content)
            for finding in findings:
                finding["rule_version"] = source.ref
            items.append(
                {"clause_title": title, "content": content, "findings": findings}
            )
            all_findings.extend(findings)

        summary = calculate_overall_risk(all_findings)
        run: dict[str, Any] = {
            "id": 0,
            "run_no": "",
            "contract_name": contract_name,
            "batch_id": batch_id,
            "channel": source.channel,
            "channel_label": channel_label or source.channel,
            "version_ref": source.ref,
            "clause_count": len(clauses),
            "finding_count": len(all_findings),
            "risk_summary": summary,
            "items": items,
            "status": "completed",
            "created_at": now_iso(),
        }
        if persist:
            with store.edit(RUN_MODULE):
                rows = store.rows(RUN_MODULE)
                run["id"] = _next_id(rows)
                run["run_no"] = f"RUN-{run['id']:04d}"
                rows.append(run)
        else:
            run["id"] = 0
            run["run_no"] = "RUN-DRY"
        return run

    # ------------------------------------------------------------------
    # 上线前后双跑：恢复旧定义扫描 + 同条款新包扫描，分别登记风险
    # ------------------------------------------------------------------
    def equivalence_check(
        self,
        clauses: list[dict[str, str]] | None = None,
        *,
        package_id: int | None = None,
        include_operational_view: bool = True,
    ) -> dict[str, Any]:
        """用同一份示例条款比对旧定义集与（迁移）新包的命中。"""
        clauses = clauses if clauses is not None else SAMPLE_CONTRACT_CLAUSES
        if package_id is not None:
            source = self.resolve_source(package_id=package_id)
            package_ref = source.ref
            package_scanner = source.scan
            package_rules = None
            if source.channel in ("rule-package-selected", "rule-package-active"):
                record = self.find_package_by_digest(package_ref["digest"])
                package_rules = record["package"]["rules"] if record else None
        else:
            package = self.build_migrated_package()
            package_ref = package_version_ref(package)
            package_scanner = lambda text: scan_package(package, text)
            package_rules = package["rules"]

        legacy_ref = self.legacy_ref()
        clause_results: list[dict[str, Any]] = []
        for clause in clauses:
            content = str(clause.get("content") or "")
            legacy_findings = legacy_scan_clause(content)
            package_findings = package_scanner(content)
            clause_results.append(
                {
                    "clause_title": clause.get("title", ""),
                    "legacy": legacy_findings,
                    "package": package_findings,
                }
            )

        expected_disabled = self.disabled_codes_from_state()
        report = compare_finding_sets(
            clause_results, expected_disabled_codes=expected_disabled
        )

        operational_report = None
        if include_operational_view and package_rules is not None:
            # 旧运行状态视图：旧引擎定义也施加 R008 停用决定后再比，
            # 此时两侧应严格逐字段等价。
            operational_rules = [
                dict(rule, enabled=rule["id"] not in expected_disabled)
                for rule in LEGACY_RULES
            ]
            op_results = []
            for clause in clauses:
                content = str(clause.get("content") or "")
                op_findings = scan_definitions_compat(operational_rules, content)
                pkg_findings = package_scanner(content)
                op_results.append(
                    {
                        "clause_title": clause.get("title", ""),
                        "legacy": op_findings,
                        "package": pkg_findings,
                    }
                )
            operational_report = compare_finding_sets(
                op_results, expected_disabled_codes=set()
            )

        return {
            "generated_at": now_iso(),
            "clause_count": len(clauses),
            "legacy_ref": legacy_ref,
            "package_ref": package_ref,
            "expected_disabled_codes": sorted(expected_disabled),
            "frozen_view": report,
            "operational_view": operational_report,
            # 法务核验结论：冻结旧定义 vs 新包时，唯一允许的差异是携带的停用决定。
            "gate_passed": report["migration_equivalent"]
            and not report["unexpected_deltas"]
            and all(
                delta["code"] in expected_disabled
                for delta in report["expected_decision_deltas"]
            ),
            "operational_gate_passed": (
                operational_report["migration_equivalent"]
                if operational_report is not None
                else None
            ),
        }

    def dual_run(
        self,
        *,
        contract_name: str = "法务上线前后同数据核验合同",
        clauses: list[dict[str, str]] | None = None,
        package_id: int | None = None,
        register_risks: bool = True,
        create_reports: bool = True,
    ) -> dict[str, Any]:
        """执行双跑并把两个结果分别登记为扫描报告与风险记录。"""
        clauses = clauses if clauses is not None else SAMPLE_CONTRACT_CLAUSES

        # 旧定义通道：长期保留的旧扫描能力（冻结 R 定义 + 旧引擎实现）。
        legacy_source = ResolvedSource(
            ref=self.legacy_ref(),
            scanner=legacy_scan_clause,
            channel="legacy-definition-online",
        )
        # 新包通道：指定包 / 当前生效包 / 最近登记的可用包；都没有则先迁移登记。
        if package_id is None:
            runtime = self.runtime_state()
            package_id = runtime.get("active_package_id")
            if package_id is None:
                packages = self.list_packages()
                verified = [
                    p for p in packages
                    if p["status"] in ("verified", "active", "superseded")
                    and p["verify_valid"]
                ]
                if verified:
                    package_id = int(verified[-1]["id"])
        if package_id is None:
            record = self.register_migrated(activate=False)
            package_id = record["id"]
        new_source = self.resolve_source(package_id=int(package_id))

        with store.edit(BATCH_MODULE):
            batch_rows = store.rows(BATCH_MODULE)
            batch_id_alloc = _next_id(batch_rows)
            batch_no = f"DUAL-{batch_id_alloc:04d}"
            batch = {
                "id": batch_id_alloc,
                "batch_no": batch_no,
                "batch_id": f"DUAL-RUN-{datetime.now(_CST).strftime('%Y%m%d%H%M%S')}-{batch_id_alloc:04d}",
                "contract_name": contract_name,
                "clause_count": len(clauses),
                "status": "running",
                "created_at": now_iso(),
                "legacy_run_id": None,
                "package_run_id": None,
                "legacy_report_id": None,
                "package_report_id": None,
                "legacy_risk_ids": [],
                "package_risk_ids": [],
                "comparison": None,
            }
            batch_rows.append(batch)

        legacy_run = self.execute_run(
            clauses, legacy_source, contract_name=contract_name,
            batch_id=batch["batch_no"], channel_label="旧定义扫描（保留在线）",
        )
        package_run = self.execute_run(
            clauses, new_source, contract_name=contract_name,
            batch_id=batch["batch_no"], channel_label="新版规则包扫描",
        )

        legacy_report_id = package_report_id = None
        if create_reports:
            legacy_report_id = self._create_scanner_report(
                legacy_run, contract_name, channel_label="旧定义通道"
            )
            package_report_id = self._create_scanner_report(
                package_run, contract_name, channel_label="新规则包通道"
            )

        legacy_risk_ids: list[int] = []
        package_risk_ids: list[int] = []
        if register_risks:
            legacy_risk_ids = self._register_run_risks(
                legacy_run,
                report_id=legacy_report_id,
                contract_name=contract_name,
                channel="legacy-definition",
                channel_label="旧定义双跑",
                batch_no=batch["batch_no"],
            )
            package_risk_ids = self._register_run_risks(
                package_run,
                report_id=package_report_id,
                contract_name=contract_name,
                channel="rule-package",
                channel_label="新包双跑",
                batch_no=batch["batch_no"],
            )

        comparison = compare_finding_sets(
            [
                {
                    "clause_title": li["clause_title"],
                    "legacy": li["findings"],
                    "package": pi["findings"],
                }
                for li, pi in zip(legacy_run["items"], package_run["items"])
            ],
            expected_disabled_codes=self.disabled_codes_from_state(),
        )

        with store.edit(BATCH_MODULE):
            rows = store.rows(BATCH_MODULE)
            target = next(r for r in rows if r["id"] == batch["id"])
            target.update(
                status="completed",
                legacy_run_id=legacy_run["id"],
                package_run_id=package_run["id"],
                legacy_report_id=legacy_report_id,
                package_report_id=package_report_id,
                legacy_risk_ids=legacy_risk_ids,
                package_risk_ids=package_risk_ids,
                comparison_summary={
                    "preserved_hit_count": comparison["preserved_hit_count"],
                    "drifted_rules": len(comparison["drifted_rules"]),
                    "expected_decision_deltas": comparison["expected_decision_deltas"],
                    "unexpected_deltas": comparison["unexpected_deltas"],
                    "migration_equivalent": comparison["migration_equivalent"],
                },
                completed_at=now_iso(),
            )

        return {
            "ok": True,
            "batch": self.get_batch(batch["id"]),
            "legacy_run": self._run_summary(legacy_run),
            "package_run": self._run_summary(package_run),
            "comparison": comparison,
            "legacy_risk_ids": legacy_risk_ids,
            "package_risk_ids": package_risk_ids,
        }

    def get_batch(self, batch_id: int) -> dict[str, Any] | None:
        return store.find(BATCH_MODULE, batch_id)

    def _run_summary(self, run: dict[str, Any]) -> dict[str, Any]:
        return {
            "id": run["id"],
            "run_no": run["run_no"],
            "channel": run["channel"],
            "channel_label": run["channel_label"],
            "version_ref": run["version_ref"],
            "clause_count": run["clause_count"],
            "finding_count": run["finding_count"],
            "risk_summary": run["risk_summary"],
            "items": [
                {
                    "clause_title": item["clause_title"],
                    "codes": [f["rule_id"] for f in item["findings"]],
                    "findings": item["findings"],
                }
                for item in run["items"]
            ],
            "created_at": run["created_at"],
        }

    def _create_scanner_report(
        self, run: dict[str, Any], contract_name: str, *, channel_label: str
    ) -> int:
        """在条款扫描模块登记一笔带版本证据的业务报告（一单报告同一版规则）。"""
        ref = run["version_ref"]
        summary = run["risk_summary"]
        with store.edit(CLAUSE_SCANNER_MODULE):
            rows = store.rows(CLAUSE_SCANNER_MODULE)
            report_id = _next_id(rows)
            all_findings = [f for item in run["items"] for f in item["findings"]]
            report = {
                "id": report_id,
                "status": "待确认",
                "pending": True,
                "abnormal": summary.get("overall_risk") == "高风险",
                "被扫合同": contract_name,
                "扫描范围": f"同条款双跑·{channel_label}",
                "扫描结果": f"共发现{run['finding_count']}项风险（{run['clause_count']}条条款）",
                "风险等级": summary.get("overall_risk", "无风险"),
                "登记编号": f"CLAU-{run['run_no']}",
                "负责人": "法务迁移核验",
                "生效版本": ref["label"],
                "备注说明": (
                    f"{channel_label}：高风险{summary.get('high_count', 0)}项、"
                    f"中风险{summary.get('medium_count', 0)}项、"
                    f"低风险{summary.get('low_count', 0)}项；版本证据 {ref['digest'][:22]}…"
                ),
                "_run_id": run["id"],
                "_dual_batch_id": run.get("batch_id"),
                "_rule_version": ref,
                "_rule_version_digest": ref["digest"],
                "_rule_source_channel": run["channel"],
                "_findings": all_findings,
                "_risk_summary": summary,
            }
            rows.append(report)
            return report_id

    def _register_run_risks(
        self,
        run: dict[str, Any],
        *,
        report_id: int | None,
        contract_name: str,
        channel: str,
        channel_label: str,
        batch_no: str,
    ) -> list[int]:
        """把一笔运行的每项命中登记为独立风险记录，逐条携带版本证据。"""
        risk_ids: list[int] = []
        with store.edit(RISK_ENTRY_MODULE):
            rows = store.rows(RISK_ENTRY_MODULE)
            next_id = _next_id(rows)
            for item in run["items"]:
                for finding in item["findings"]:
                    ref = run["version_ref"]
                    risk_record = {
                        "id": next_id,
                        "风险类型": finding["rule_name"],
                        "涉及条款": item["clause_title"],
                        "严重程度": finding["risk_level"],
                        "处置状态": "待处置",
                        "登记编号": f"RISK-{next_id:04d}",
                        "负责人": "法务迁移双跑",
                        "生效版本": ref["label"],
                        "备注说明": (
                            f"[{channel_label}] 合同「{contract_name}」条款 "
                            f"{item['clause_title']} 命中 {finding['rule_id']}："
                            f"{finding['suggestion'][:48]}…"
                        ),
                        "status": "草稿",
                        "pending": True,
                        "abnormal": finding["risk_level"] == "高风险",
                        "_scan_id": report_id,
                        "_run_id": run["id"],
                        "_dual_batch_id": batch_no,
                        "_source_channel": channel,
                        "_rule_id": finding["rule_id"],
                        "_rule_code": finding.get("legacy_code", finding["rule_id"]),
                        "_rule_version": ref,
                        "_rule_digest": ref["digest"],
                        "_evidence_status": "verified",
                        "_resolution": finding.get("resolution", ""),
                        "_clause_title": item["clause_title"],
                        "_contract_name": contract_name,
                    }
                    rows.append(risk_record)
                    risk_ids.append(next_id)
                    next_id += 1
        return risk_ids

    # ------------------------------------------------------------------
    # 风险登记时的版本证据核对（供 RiskEntryService 调用，只读）
    # ------------------------------------------------------------------
    def verify_risk_evidence(self, risk_row: dict[str, Any]) -> dict[str, Any]:
        """核对一笔风险实际采用的版本证据。

        返回 ``{ok, status, message, ref}``：
        - 有完整版本引用且摘要可复核 -> verified；
        - 旧记录只有 R 编号/生效版本字样、没有摘要证据 ->
          missing_version_evidence（可追溯旧编号，但证据缺失，不伪造）；
        - 引用了登记过的包但摘要/核验失败 -> ok=False，阻止正式登记。
        """
        ref = risk_row.get("_rule_version")
        if not ref:
            code = risk_row.get("_rule_code") or risk_row.get("_rule_id")
            return {
                "ok": True,
                "status": "missing_version_evidence",
                "message": (
                    f"旧风险缺少规则版本摘要证据"
                    + (f"，仅可追溯旧编号 {code}" if code else "，且无旧编号")
                    + "；按旧编号做定义级追溯，不补造版本证据。"
                ),
                "ref": None,
                "traceable_code": code,
            }

        kind = ref.get("kind")
        if kind == "rule-package":
            record = self.find_package_by_digest(ref.get("digest") or "")
            if record is None:
                return {"ok": False, "status": "evidence_unregistered",
                        "message": f"风险引用的规则包摘要未登记：{ref.get('digest')}",
                        "ref": ref}
            verification = verify_package(record["package"])
            if not verification["valid"]:
                return {"ok": False, "status": "evidence_invalid",
                        "message": "风险引用的规则包核验失败："
                                   + "；".join(verification["errors"][:3]),
                        "ref": ref}
            if record.get("digest") != ref.get("digest"):
                return {"ok": False, "status": "evidence_mismatch",
                        "message": "风险记录的版本摘要与登记包不一致", "ref": ref}
            return {"ok": True, "status": "verified",
                    "message": f"版本证据核验通过：{ref.get('label')}", "ref": ref}

        if kind == "legacy-rules":
            current = self.legacy_ref()
            if ref.get("digest") != current["digest"]:
                return {"ok": False, "status": "legacy_version_unavailable",
                        "message": "风险引用的旧定义版本摘要与保留的旧定义集不一致，无法重放",
                        "ref": ref}
            code = risk_row.get("_rule_code") or risk_row.get("_rule_id")
            if code and code not in current["codes"]:
                return {"ok": False, "status": "legacy_code_missing",
                        "message": f"旧编号 {code} 不在保留的旧定义集中", "ref": ref}
            return {"ok": True, "status": "verified",
                    "message": f"旧定义版本证据核验通过：{ref.get('label')}", "ref": ref}

        return {"ok": False, "status": "unknown_version_kind",
                "message": f"未知版本类型：{kind!r}", "ref": ref}

    # ------------------------------------------------------------------
    # 重放审计：每笔实际采用的一整套定义 + 旧风险可重放性
    # ------------------------------------------------------------------
    def _trace_legacy_code(
        self, risk: dict[str, Any], name_to_code: dict[str, str]
    ) -> str | None:
        """把没有版本证据的旧风险追溯到可复核的旧 R 编号。

        依次使用：记录自带编号 -> 风险类型与规则名精确匹配 ->
        名称包含匹配（兼容种子文案「单方解约权不平衡」与引擎名
        「单方解约权不平」这类细微差异）-> 关键词命中投票。
        追溯不到时返回 None（审计会标记为不可重放，绝不臆造编号）。
        """
        direct = risk.get("_rule_code") or risk.get("_rule_id")
        if direct:
            return str(direct)
        risk_type = str(risk.get("风险类型") or "").strip()
        if risk_type in name_to_code:
            return name_to_code[risk_type]
        for rule_name, code in name_to_code.items():
            if rule_name and (rule_name in risk_type or risk_type in rule_name):
                return code
        haystack = " ".join(
            str(risk.get(field) or "")
            for field in ("风险类型", "备注说明", "涉及条款", "处置状态")
        )
        best_code: str | None = None
        best_hits = 0
        for rule in LEGACY_RULES:
            hits = sum(1 for kw in rule.get("keywords", []) if kw and kw in haystack)
            if hits > best_hits:
                best_hits = hits
                best_code = str(rule["id"])
        return best_code if best_hits > 0 else None

    def audit_replay(self, *, persist: bool = True) -> dict[str, Any]:
        version_sets: dict[str, dict[str, Any]] = {}

        def register_ref(ref: dict[str, Any] | None, usage: dict[str, Any]) -> None:
            if not ref:
                return
            key = f"{ref.get('kind')}:{ref.get('digest')}"
            bucket = version_sets.setdefault(
                key,
                {"ref": ref, "used_by": {"runs": [], "reports": [], "risks": []}},
            )
            bucket["used_by"][usage["where"]].append(usage["id"])

        run_replays: list[dict[str, Any]] = []
        for run in store.rows(RUN_MODULE):
            ref = run.get("version_ref") or {}
            register_ref(ref, {"where": "runs", "id": run.get("id")})
            replay = self._replay_run(run)
            run_replays.append(replay)

        report_audits: list[dict[str, Any]] = []
        for report in store.rows(CLAUSE_SCANNER_MODULE):
            ref = report.get("_rule_version")
            register_ref(ref, {"where": "reports", "id": report.get("id")})
            if ref:
                check = self.verify_risk_evidence(report)
                report_audits.append({
                    "report_id": report.get("id"),
                    "登记编号": report.get("登记编号"),
                    "evidence_status": check["status"],
                    "evidence_complete": check["ok"] and check["status"] == "verified",
                    "replayable": check["ok"],
                    "version_label": (ref or {}).get("label"),
                    "detail": check["message"],
                })
            else:
                codes = [
                    f.get("rule_id")
                    for f in (report.get("_findings") or [])
                    if isinstance(f, dict)
                ]
                report_audits.append({
                    "report_id": report.get("id"),
                    "登记编号": report.get("登记编号"),
                    "evidence_status": "missing_version_evidence",
                    "evidence_complete": False,
                    "replayable": bool(codes),
                    "traceable_codes": codes,
                    "scan_version_field": report.get("生效版本"),
                    "detail": "旧扫描报告只保留 scan 版本字样/旧编号，"
                              "没有规则集内容摘要证据，按旧编号追溯。",
                })

        risk_audits: list[dict[str, Any]] = []
        name_to_code = {rule["name"]: str(rule["id"]) for rule in LEGACY_RULES}
        level_by_code = {str(rule["id"]): rule["risk_level"] for rule in LEGACY_RULES}
        for risk in store.rows(RISK_ENTRY_MODULE):
            ref = risk.get("_rule_version")
            register_ref(ref, {"where": "risks", "id": risk.get("id")})
            if ref:
                check = self.verify_risk_evidence(risk)
                risk_audits.append({
                    "risk_id": risk.get("id"),
                    "登记编号": risk.get("登记编号"),
                    "风险类型": risk.get("风险类型"),
                    "severity": risk.get("严重程度"),
                    "code": risk.get("_rule_code") or risk.get("_rule_id"),
                    "evidence_status": check["status"],
                    "evidence_complete": check["status"] == "verified",
                    "replayable": check["ok"],
                    "version_label": (ref or {}).get("label"),
                    "detail": check["message"],
                })
                continue

            code = self._trace_legacy_code(risk, name_to_code)
            entry = {
                "risk_id": risk.get("id"),
                "登记编号": risk.get("登记编号"),
                "风险类型": risk.get("风险类型"),
                "severity": risk.get("严重程度"),
                "code": code,
                "evidence_status": "missing_version_evidence",
                "evidence_complete": False,
                "replay_mode": "legacy_code_only",
                "traceable_legacy_code": code,
            }
            if code and code in level_by_code:
                entry["definition_present"] = True
                entry["level_matches_definition"] = (
                    level_by_code[code] == risk.get("严重程度")
                )
                entry["replayable"] = bool(entry["level_matches_definition"])
                entry["detail"] = (
                    f"旧风险可按旧编号 {code} 在保留的旧定义集中重放该规则；"
                    "但缺少整版规则摘要证据，不能证明当时采用的完整定义集。"
                )
            else:
                entry["definition_present"] = False
                entry["replayable"] = False
                entry["detail"] = "旧风险无法映射到任何保留的 R 编号定义。"
            risk_audits.append(entry)

        # 核对每一套实际被采用的定义是否可加载、可核验、可重放。
        version_set_audits: list[dict[str, Any]] = []
        for key, bucket in version_sets.items():
            ref = bucket["ref"]
            audit_entry: dict[str, Any] = {
                "key": key,
                "kind": ref.get("kind"),
                "label": ref.get("label"),
                "digest": ref.get("digest"),
                "used_by": bucket["used_by"],
            }
            try:
                source = self.source_for_ref(ref)
                audit_entry["definitions_available"] = True
                audit_entry["replayable"] = True
                audit_entry["channel"] = source.channel
                if ref.get("kind") == "rule-package":
                    record = self.find_package_by_digest(ref["digest"])
                    audit_entry["rule_count"] = (
                        record["rule_count"] if record else None
                    )
                    audit_entry["enabled_count"] = (
                        record["enabled_count"] if record else None
                    )
                    audit_entry["deployment_status"] = (
                        record.get("status") if record else None
                    )
                else:
                    audit_entry["rule_count"] = len(LEGACY_RULES)
                    audit_entry["enabled_count"] = sum(
                        1 for r in LEGACY_RULES if r.get("enabled", True)
                    )
            except RulePackageError as exc:
                audit_entry["definitions_available"] = False
                audit_entry["replayable"] = False
                audit_entry["error"] = str(exc)
            version_set_audits.append(audit_entry)

        conflicts = self._detect_version_conflicts(version_set_audits)

        run_mismatches = sum(
            1 for replay in run_replays if not replay["matched"]
        )
        evidence_failures = [
            item for item in risk_audits
            if item.get("evidence_complete") and not item.get("replayable")
        ]
        legacy_gaps = sum(
            1 for item in risk_audits if item.get("evidence_status") == "missing_version_evidence"
        )
        overall_replayable = (
            all(item["replayable"] for item in version_set_audits)
            and run_mismatches == 0
            and not evidence_failures
        )

        report = {
            "generated_at": now_iso(),
            "overall_replayable": overall_replayable,
            "summary": {
                "version_set_count": len(version_set_audits),
                "run_count": len(run_replays),
                "run_replay_mismatches": run_mismatches,
                "report_count": len(report_audits),
                "risk_count": len(risk_audits),
                "legacy_evidence_gaps": legacy_gaps,
                "evidence_failures": len(evidence_failures),
                "conflict_count": len(conflicts),
            },
            "version_sets": version_set_audits,
            "run_replays": run_replays,
            "reports": report_audits,
            "risks": risk_audits,
            "conflicts": conflicts,
        }

        if persist:
            with store.edit(AUDIT_MODULE):
                rows = store.rows(AUDIT_MODULE)
                audit_id = _next_id(rows)
                report["id"] = audit_id
                report["audit_no"] = f"AUDIT-{audit_id:04d}"
                rows.append(report)
        return report

    def latest_audit(self) -> dict[str, Any] | None:
        rows = store.rows(AUDIT_MODULE)
        return rows[-1] if rows else None

    def _replay_run(self, run: dict[str, Any]) -> dict[str, Any]:
        ref = run.get("version_ref") or {}
        try:
            source = self.source_for_ref(ref)
        except RulePackageError as exc:
            return {
                "run_id": run.get("id"),
                "run_no": run.get("run_no"),
                "channel": run.get("channel"),
                "version_label": ref.get("label"),
                "matched": False,
                "error": str(exc),
                "mismatches": [],
            }
        mismatches: list[dict[str, Any]] = []
        for item in run.get("items", []):
            fresh = source.scan(str(item.get("content") or ""))
            stored_proj = [finding_projection(f) for f in item.get("findings", [])]
            fresh_proj = [finding_projection(f) for f in fresh]
            if stored_proj != fresh_proj:
                mismatches.append({
                    "clause_title": item.get("clause_title"),
                    "stored_codes": [f.get("rule_id") for f in item.get("findings", [])],
                    "replayed_codes": [f["rule_id"] for f in fresh],
                })
        return {
            "run_id": run.get("id"),
            "run_no": run.get("run_no"),
            "channel": run.get("channel"),
            "version_label": ref.get("label"),
            "clause_count": run.get("clause_count"),
            "matched": not mismatches,
            "mismatches": mismatches,
        }

    def _detect_version_conflicts(
        self, version_set_audits: list[dict[str, Any]]
    ) -> list[dict[str, Any]]:
        """识别仍钉在旧版定义上的任务与当前新包之间的版本冲突。

        典型场景：新包携带 R008 停用决定（启用集合不含 R008），
        而仍在扫描的旧版任务/旧报告钉选的旧定义集中 R008 仍启用。
        """
        conflicts: list[dict[str, Any]] = []
        runtime = self.runtime_state()
        active_summary = runtime.get("active")
        if not active_summary:
            return conflicts
        active_record = self.get_package_record(int(runtime["active_package_id"]))
        if active_record is None:
            return conflicts
        active_disabled = {
            str(rule["id"])
            for rule in active_record["package"]["rules"]
            if not rule.get("enabled", True)
        }

        for bucket in version_set_audits:
            if bucket.get("kind") != "legacy-rules":
                continue
            legacy_enabled = {str(rule["id"]) for rule in LEGACY_RULES if rule.get("enabled", True)}
            for code in sorted(legacy_enabled & active_disabled):
                usage = bucket.get("used_by", {})
                conflicts.append({
                    "type": "rule_enabled_state_conflict",
                    "code": code,
                    "legacy_version": bucket.get("label"),
                    "active_package": active_summary.get("version"),
                    "active_digest": active_summary.get("digest"),
                    "detail": (
                        f"旧版任务钉选的旧定义集仍启用 {code}，"
                        f"当前生效规则包 {active_summary.get('version')} 已携带停用决定；"
                        "旧任务按其钉选版本继续出命中，新扫描按新包不再出该规则，"
                        "两份结果必须分别归因到各自版本，不得互相覆盖。"
                    ),
                    "affected": {
                        "runs": usage.get("runs", []),
                        "reports": usage.get("reports", []),
                        "risks": usage.get("risks", []),
                    },
                })
        return conflicts

    # ------------------------------------------------------------------
    # 一键切换演练（CLI / HTTP 共用）
    # ------------------------------------------------------------------
    def cutover_scenario(
        self,
        *,
        contract_name: str = "法务上线前后同数据核验合同",
        clauses: list[dict[str, str]] | None = None,
        activate: bool = True,
        package: dict[str, Any] | None = None,
        source: str = "legacy-migration",
        formal_register: bool = True,
    ) -> dict[str, Any]:
        clauses = clauses if clauses is not None else SAMPLE_CONTRACT_CLAUSES
        # 1) 迁移构建 + 自核验；也可直接部署 CLI build 产出的制品，
        #    保证制品文件、库内登记、扫描与审计引用同一摘要。
        if package is None:
            package = self.build_migrated_package()
        verification = verify_package(package)
        if not verification["valid"]:
            raise RulePackageError(
                "切换演练所用规则包未通过核验：" + "；".join(verification["errors"][:5])
            )
        # 1b) 反例：篡改包必须被核验闸门拒绝（失败包不得生效/出风险）
        tampered = json_roundtrip(package)
        tampered["rules"][0]["suggestion"] = "【被篡改的建议】"
        tampered_verification = verify_package(tampered)
        # 1c) 登记并激活（或仅登记）；同一摘要幂等
        deploy_result = self.deploy_payload(
            package, activate=activate, source=source
        )
        record = deploy_result["package"]
        # 2) 同一份示例数据的上线前后等价核验
        equivalence = self.equivalence_check(clauses, package_id=record["id"])
        # 3) 恢复旧定义扫描并立即同条款新扫描，两结果分别登记风险
        dual = self.dual_run(
            contract_name=contract_name,
            clauses=clauses,
            package_id=record["id"],
            register_risks=True,
            create_reports=True,
        )
        # 3b) 对两个通道登记的风险逐笔执行正式「登记风险」：
        #     登记时核对版本证据，通过后把证据传给修正建议。
        formal_registrations: list[dict[str, Any]] = []
        if formal_register:
            from app.services.risk_entry import RiskEntryService

            risk_svc = RiskEntryService()
            channel_by_id = {
                risk_id: "legacy-definition" for risk_id in dual["legacy_risk_ids"]
            }
            channel_by_id.update(
                {risk_id: "rule-package" for risk_id in dual["package_risk_ids"]}
            )
            for risk_id in [*dual["legacy_risk_ids"], *dual["package_risk_ids"]]:
                entry, message = risk_svc.run_action(int(risk_id), "登记风险")
                repl_ids = [
                    row.get("id")
                    for row in store.rows("replacement")
                    if row.get("_risk_id") == risk_id
                ]
                formal_registrations.append(
                    {
                        "channel": channel_by_id.get(risk_id),
                        "risk_id": risk_id,
                        "ok": entry is not None,
                        "message": message,
                        "replacement_ids": repl_ids,
                        "evidence_status": (entry or {}).get("_evidence_status"),
                    }
                )
        # 4) 全量重放审计（登记与建议落库后再核对）
        audit = self.audit_replay()

        registrations_passed = bool(formal_registrations) and all(
            item["ok"] for item in formal_registrations
        )

        return {
            "generated_at": now_iso(),
            "steps": {
                "migration": {
                    "package_id": record["package_id"],
                    "version": record["version"],
                    "digest": record["digest"],
                    "rules_digest": record["rules_digest"],
                    "rule_count": record["rule_count"],
                    "enabled_count": record["enabled_count"],
                    "status": record["status"],
                    "verification_valid": verification["valid"],
                    "deploy_message": deploy_result["message"],
                },
                "negative_gate": {
                    "tampered_package_rejected": not tampered_verification["valid"],
                    "tampered_errors": tampered_verification["errors"][:5],
                },
                "equivalence_gate_passed": equivalence["gate_passed"],
                "operational_equivalence_gate_passed": equivalence["operational_gate_passed"],
                "dual_batch_no": dual["batch"]["batch_no"],
                "legacy_run_id": dual["legacy_run"]["id"],
                "package_run_id": dual["package_run"]["id"],
                "legacy_risk_count": len(dual["legacy_risk_ids"]),
                "package_risk_count": len(dual["package_risk_ids"]),
                "formal_registration_passed": registrations_passed,
                "formal_registration_count": len(formal_registrations),
                "audit_overall_replayable": audit["overall_replayable"],
                "audit_summary": audit["summary"],
            },
            "formal_registrations": formal_registrations,
            "equivalence": equivalence,
            "dual_run": dual,
            "audit": audit,
            "runtime": self.runtime_state(),
        }


def scan_definitions_compat(rules: list[dict[str, Any]], text: str) -> list[dict[str, Any]]:
    """供等价核验的旧状态视图使用：规则 DTO 可能是旧字典形态。"""
    from app.rulepack.engine import scan_definitions

    return scan_definitions(rules, text)


def json_roundtrip(obj: Any) -> Any:
    import json

    return json.loads(json.dumps(obj, ensure_ascii=False))


# 进程内单例：路由与各领域服务共享同一治理入口。
rule_package_service = RulePackageService()
