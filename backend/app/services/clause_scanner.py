"""条款扫描领域服务：集成规则包版本引擎，扫描合同时自动关联风险记录和审查规则。

扫描不再直接依赖进程内平铺规则：每次扫描通过
``RulePackageService.resolve_source`` 解析**同一版**可重放规则
（当前生效规则包 -> 旧定义引擎兜底 -> 显式钉选版本），报告与每条风险
都携带该版本的摘要证据。一次扫描只执行一次，报告、返回值与风险登记
共用同一份命中，保证「一个报告的命中都归到能复核的同一版规则」。
"""
from __future__ import annotations

from typing import Any

from app.services.base import BaseModuleService
from app.services.rule_engine import calculate_overall_risk, get_enabled_rules
from app.services.rule_package_service import rule_package_service
from app.store import store


class ClauseScannerService(BaseModuleService):
    MODULE = "clause_scanner"
    ENTITY = "扫描报告"
    OPERATION_TERM = "确认扫描"
    LIST_FIELDS = ["被扫合同", "扫描范围", "扫描结果", "风险等级", "登记编号", "负责人", "生效版本", "备注说明"]
    REQUIRED_FIELDS = ["被扫合同", "扫描范围", "扫描结果"]
    STATUS_ORDER = ["草稿", "待确认", "已确认", "已撤回"]
    ACTION_RULES = {"确认扫描": "已确认", "提交确认": "待确认", "撤回记录": "已撤回"}
    NEGATIVE_ACTIONS = ["撤回记录"]

    def resolve_scan_source(
        self,
        *,
        version_ref: dict[str, Any] | None = None,
        package_id: int | None = None,
    ):
        """解析本次扫描采用的规则版本来源。"""
        return rule_package_service.resolve_source(
            version_ref=version_ref, package_id=package_id
        )

    @staticmethod
    def _attach_version(findings: list[dict[str, Any]], version_ref: dict[str, Any]) -> None:
        for finding in findings:
            finding["rule_version"] = version_ref

    def _create_entry(self, values: dict[str, Any]) -> tuple[dict[str, Any] | None, list[str]]:
        entry, missing = super()._create_entry(values)
        if entry is None:
            return None, missing

        clause_text = str(values.get("扫描结果", ""))
        contract_name = str(values.get("被扫合同", ""))

        if clause_text and clause_text != "—":
            # scan_contract 会传入预计算扫描结果，保证报告与风险登记同一份命中；
            # 通用登记入口则在此按当前生效版本即时扫描。
            precomputed = values.get("_scan")
            if isinstance(precomputed, dict) and precomputed.get("findings") is not None:
                findings = precomputed["findings"]
                version_ref = precomputed["version_ref"]
                channel = precomputed.get("channel", "active")
            else:
                source = self.resolve_scan_source()
                findings = source.scan(clause_text)
                self._attach_version(findings, source.ref)
                version_ref = source.ref
                channel = source.channel

            risk_summary = calculate_overall_risk(findings)

            # 更新扫描报告（扫描结果字段对外只展示汇总，原文保留在版本运行记录中）
            entry["扫描结果"] = f"共发现{len(findings)}项风险"
            entry["风险等级"] = risk_summary["overall_risk"]
            entry["备注说明"] = (
                f"扫描完成：高风险{risk_summary['high_count']}项、"
                f"中风险{risk_summary['medium_count']}项、"
                f"低风险{risk_summary['low_count']}项；"
                f"规则版本：{version_ref.get('label')}"
            )

            entry["_findings"] = findings
            entry["_risk_summary"] = risk_summary
            entry["_rule_version"] = version_ref
            entry["_rule_version_digest"] = version_ref.get("digest")
            entry["_rule_source_channel"] = channel

            entry["_pending_risk_entries"] = {
                "contract_name": contract_name,
                "scan_id": entry["id"],
                "findings": findings,
                "version_ref": version_ref,
                "channel": channel,
            }

        return entry, []

    def scan_contract(
        self,
        contract_name: str,
        clause_text: str,
        *,
        version_ref: dict[str, Any] | None = None,
        package_id: int | None = None,
    ) -> dict[str, Any]:
        """对指定合同执行条款扫描，返回扫描结果和风险发现。

        可通过 ``version_ref`` 钉选历史规则版本（旧版任务/重放），
        或通过 ``package_id`` 指定已登记规则包；默认走当前生效版本，
        没有生效包时回退到保留的旧定义引擎。
        """
        source = self.resolve_scan_source(
            version_ref=version_ref, package_id=package_id
        )
        findings = source.scan(clause_text)
        self._attach_version(findings, source.ref)
        risk_summary = calculate_overall_risk(findings)

        values = {
            "被扫合同": contract_name,
            "扫描范围": "全部条款",
            "扫描结果": clause_text,
            "生效版本": source.ref.get("label", ""),
            "_scan": {
                "findings": findings,
                "version_ref": source.ref,
                "channel": source.channel,
            },
        }
        entry_result, missing = self.create_entry(values)
        scan_result = entry_result if entry_result else {}
        scan_id = 0
        if scan_result and isinstance(scan_result, dict):
            scan_id = scan_result.get("id", 0)
            scan_result["风险等级"] = risk_summary["overall_risk"]
            scan_result["findings"] = [{
                "rule_id": f["rule_id"],
                "rule_name": f["rule_name"],
                "risk_level": f["risk_level"],
                "category": f["risk_category"],
                "suggestion": f["suggestion"],
                "resolution": f["resolution"],
                "excerpts": f["matched_excerpts"],
                "rule_version": source.ref,
            } for f in findings]

        # 写入风险记录到 risk_entry 模块（携带同一版规则证据）
        if findings and scan_id > 0:
            self._auto_create_risk_entries(
                contract_name, scan_id, findings, source.ref, source.channel
            )

        return {
            "scan_id": scan_id,
            "contract_name": contract_name,
            "risk_summary": risk_summary,
            "findings_count": len(findings),
            "findings": findings,
            "enabled_rules_count": len(get_enabled_rules()),
            "rule_version": source.ref,
            "rule_source": source.channel,
        }

    def _auto_create_risk_entries(
        self,
        contract_name: str,
        scan_id: int,
        findings: list[dict[str, Any]],
        version_ref: dict[str, Any] | None = None,
        channel: str = "active",
    ) -> None:
        """自动将扫描发现的每项风险写入 risk_entry 模块。"""
        ref = version_ref or {}
        with store.edit("risk_entry"):
            risk_rows = store.rows("risk_entry")
            max_id = max((int(row.get("id", 0)) for row in risk_rows), default=0)

            for finding in findings:
                max_id += 1
                risk_record = {
                    "id": max_id,
                    "风险类型": finding["rule_name"],
                    "涉及条款": contract_name,
                    "严重程度": finding["risk_level"],
                    "处置状态": "待处置",
                    "登记编号": f"RISK-{max_id:04d}",
                    "负责人": "系统自动",
                    "生效版本": ref.get("label", f"scan-{scan_id}"),
                    "备注说明": f"扫描发现：{finding['suggestion'][:50]}...",
                    "status": "草稿",
                    "pending": True,
                    "abnormal": finding["risk_level"] == "高风险",
                    "_scan_id": scan_id,
                    "_rule_id": finding["rule_id"],
                    "_rule_code": finding.get("legacy_code", finding["rule_id"]),
                    "_resolution": finding["resolution"],
                    "_rule_version": ref or finding.get("rule_version"),
                    "_rule_digest": ref.get("digest")
                    or (finding.get("rule_version") or {}).get("digest"),
                    "_evidence_status": "verified" if ref else "missing_version_evidence",
                    "_rule_source_channel": channel,
                }
                risk_rows.append(risk_record)
