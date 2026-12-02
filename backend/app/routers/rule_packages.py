"""规则包迁移与版本治理接口。

路由前缀 ``/api/rule-packages``；必须在通用资源路由 ``/api/{module}``
之前注册（见 ``app.routers``），避免集合根路径被动态模块路由抢先匹配。
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from app.services.rule_package_service import RulePackageError, rule_package_service

router = APIRouter(prefix="/api/rule-packages", tags=["规则包迁移核验"])


class MigratePayload(BaseModel):
    activate: bool = False
    version: str = "2.0.0"


class VerifyPayload(BaseModel):
    package: dict[str, Any] = Field(default_factory=dict)


class DeployPayload(BaseModel):
    package: dict[str, Any] = Field(default_factory=dict)
    activate: bool = False
    source: str = "upload"


class EquivalencePayload(BaseModel):
    clauses: list[dict[str, str]] | None = None
    package_id: int | None = None


class DualRunPayload(BaseModel):
    contract_name: str = "法务上线前后同数据核验合同"
    clauses: list[dict[str, str]] | None = None
    package_id: int | None = None
    register_risks: bool = True
    create_reports: bool = True


class ScenarioPayload(BaseModel):
    contract_name: str = "法务上线前后同数据核验合同"
    clauses: list[dict[str, str]] | None = None
    activate: bool = True
    formal_register: bool = True


class ScanPayload(BaseModel):
    clauses: list[dict[str, str]] | None = None
    text: str | None = None
    package_id: int | None = None
    contract_name: str = "单条款扫描"


@router.get("")
def overview() -> dict[str, Any]:
    """规则包总览：运行时指针、已登记包、旧定义证据与子系统计数。"""
    return rule_package_service.overview()


@router.get("/sample-clauses")
def sample_clauses() -> dict[str, Any]:
    """法务核验用的同一份示例条款数据（旧/新通道共用）。"""
    from app.services.rule_engine import SAMPLE_CONTRACT_CLAUSES

    return {"clauses": SAMPLE_CONTRACT_CLAUSES, "count": len(SAMPLE_CONTRACT_CLAUSES)}


@router.get("/legacy")
def legacy_evidence() -> dict[str, Any]:
    """旧 R 编号定义集版本证据与 R008 停用决定。"""
    return rule_package_service.legacy_evidence()


@router.get("/audits/latest")
def latest_audit() -> dict[str, Any]:
    audit = rule_package_service.latest_audit()
    if audit is None:
        return {"ok": True, "audit": None, "message": "尚未执行重放审计"}
    return {"ok": True, "audit": audit}


@router.post("/migrate")
def migrate_package(payload: MigratePayload) -> dict[str, Any]:
    """从旧 R 定义 + 停用状态构建、核验并登记新规则包。"""
    try:
        record = rule_package_service.register_migrated(
            activate=payload.activate, version=payload.version
        )
    except RulePackageError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return {
        "ok": True,
        "message": "旧定义已迁移为规则包并通过核验"
        + ("，且已激活。" if payload.activate else "（已登记为待生效版本）。"),
        "package": rule_package_service._summary(record),  # noqa: SLF001
    }


@router.post("/verify")
def verify_package_endpoint(payload: VerifyPayload) -> dict[str, Any]:
    """只核验不落库：用于部署前检查外部规则包（含篡改/坏正则识别）。"""
    result = rule_package_service.verify_payload(payload.package)
    return {"ok": result["valid"], **result}


@router.post("/deploy")
def deploy_package(payload: DeployPayload) -> dict[str, Any]:
    """核验并装载规则包；校验失败返回 ok=False 并留痕，当前生效规则不变。"""
    return rule_package_service.deploy_payload(
        payload.package, activate=payload.activate, source=payload.source
    )


@router.post("/equivalence")
def equivalence(payload: EquivalencePayload) -> dict[str, Any]:
    """同一份示例数据的上线前后命中/等级/建议比对。"""
    return rule_package_service.equivalence_check(
        payload.clauses, package_id=payload.package_id
    )


@router.post("/dual-run")
def dual_run(payload: DualRunPayload) -> dict[str, Any]:
    """恢复旧定义扫描并与新包同条款双跑，两个结果分别登记报告与风险。"""
    try:
        return rule_package_service.dual_run(
            contract_name=payload.contract_name,
            clauses=payload.clauses,
            package_id=payload.package_id,
            register_risks=payload.register_risks,
            create_reports=payload.create_reports,
        )
    except RulePackageError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.post("/scan-legacy")
def scan_legacy(payload: ScanPayload) -> dict[str, Any]:
    """保留在线的旧 R 编号定义扫描通道：钉选冻结旧定义集并留运行证据。"""
    clauses = payload.clauses
    if not clauses and payload.text is not None:
        clauses = [{"title": "单条款", "content": payload.text}]
    if not clauses:
        raise HTTPException(status_code=422, detail="需要提供 clauses 或 text")
    source = rule_package_service.resolve_source(
        version_ref=rule_package_service.legacy_ref()
    )
    run = rule_package_service.execute_run(
        clauses, source,
        contract_name=payload.contract_name,
        channel_label="旧定义扫描（在线保留）",
    )
    return {"ok": True, "run": rule_package_service._run_summary(run)}  # noqa: SLF001


@router.post("/scan-package")
def scan_package_endpoint(payload: ScanPayload) -> dict[str, Any]:
    """用指定规则包（或缺省当前生效包）执行版本化扫描。"""
    clauses = payload.clauses
    if not clauses and payload.text is not None:
        clauses = [{"title": "单条款", "content": payload.text}]
    if not clauses:
        raise HTTPException(status_code=422, detail="需要提供 clauses 或 text")
    try:
        source = rule_package_service.resolve_source(package_id=payload.package_id)
        run = rule_package_service.execute_run(
            clauses, source,
            contract_name=payload.contract_name,
            channel_label="规则包扫描",
        )
    except RulePackageError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return {"ok": True, "run": rule_package_service._run_summary(run)}  # noqa: SLF001


@router.post("/replay-audit")
def replay_audit() -> dict[str, Any]:
    """核对每笔实际采用的整套定义与旧风险的可重放性，并持久化审计报告。"""
    return {"ok": True, "audit": rule_package_service.audit_replay()}


@router.post("/cutover-scenario")
def cutover_scenario(payload: ScenarioPayload) -> dict[str, Any]:
    """一键切换演练：迁移核验 -> 反例闸门 -> 等价比对 -> 双跑登记 ->
    风险登记证据核对与建议传递 -> 重放审计。"""
    return rule_package_service.cutover_scenario(
        contract_name=payload.contract_name,
        clauses=payload.clauses,
        activate=payload.activate,
        formal_register=payload.formal_register,
    )


@router.post("/{package_id}/activate")
def activate_package(package_id: int) -> dict[str, Any]:
    try:
        record = rule_package_service.activate(package_id)
    except RulePackageError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return {
        "ok": True,
        "message": f"规则包 {record['package_id']}@{record['version']} 已激活",
        "package": rule_package_service._summary(record),  # noqa: SLF001
        "runtime": rule_package_service.runtime_state(),
    }


@router.post("/rollback")
def rollback_package() -> dict[str, Any]:
    """回滚到上一可用规则包；无历史包时回到旧定义引擎兜底。"""
    return rule_package_service.rollback()


@router.get("/{package_id}")
def get_package(package_id: int) -> dict[str, Any]:
    record = rule_package_service.get_package_record(package_id)
    if record is None:
        raise HTTPException(status_code=404, detail=f"规则包 {package_id} 未登记")
    return {"ok": True, "package": record}
