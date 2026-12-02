"""规则包迁移、可重放版本、双跑登记与存量承接的验收测试。

覆盖任务要求的关键链路：

- 旧 R 定义迁移为规则包，未编辑规则保留命中/等级/建议，R008 停用决定不丢失；
- 规则包核验闸门：篡改/坏正则/缺摘要必须被拒绝，失败包不影响在用规则；
- 一份报告的全部命中归到同一版可复核规则；
- 旧定义扫描在线保留，装载新包后同条款双跑、两个结果分别登记风险；
- 风险正式登记时核对版本证据并传给修正建议，证据造假被阻止；
- 旧报告/旧风险只能追溯旧编号、缺失版本证据可被审计识别；
- 旧版任务钉选旧版本与新包（R008 停用）的版本冲突可识别；
- CLI 构建/核验/场景脚本端到端可用。
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

BACKEND_DIR = Path(__file__).resolve().parents[1]
CLI = BACKEND_DIR / "scripts" / "rulepack_cli.py"

pytestmark = pytest.mark.usefixtures("clean_db")


def _service():
    from app.services.rule_package_service import RulePackageService

    return RulePackageService()


def _legacy():
    from app.services.rule_engine import RULES

    return RULES


def _pkg_verify(pkg):
    from app.rulepack import verify_package

    return verify_package(pkg)


# ============================================================
# 1. 迁移保真：R001 等未编辑规则逐字段保留
# ============================================================
def test_migration_preserves_unmodified_rule_hits_level_and_suggestion():
    from app.rulepack import scan_package
    from app.services.rule_engine import scan_clause, SAMPLE_CONTRACT_CLAUSES

    svc = _service()
    pkg = svc.build_migrated_package()
    verification = _pkg_verify(pkg)
    assert verification["valid"], verification["errors"]
    assert verification["rule_count"] == 20
    assert verification["enabled_count"] == 19  # R008 随停用决定关闭

    legacy_r001 = next(r for r in _legacy() if r["id"] == "R001")
    pkg_r001 = next(r for r in pkg["rules"] if r["id"] == "R001")
    # 匹配定义原样搬迁
    assert pkg_r001["keywords"] == legacy_r001["keywords"]
    assert pkg_r001["patterns"] == legacy_r001["patterns"]
    assert pkg_r001["severity"] == legacy_r001["risk_level"]
    assert pkg_r001["suggestion"] == legacy_r001["suggestion"]
    assert pkg_r001["resolution"] == legacy_r001["resolution"]
    assert pkg_r001["enabled"] is True

    clause1 = SAMPLE_CONTRACT_CLAUSES[0]["content"]
    legacy_hits = {f["rule_id"]: f for f in scan_clause(clause1)}
    pkg_hits = {f["rule_id"]: f for f in scan_package(pkg, clause1)}

    assert "R001" in legacy_hits and "R001" in pkg_hits
    old, new = legacy_hits["R001"], pkg_hits["R001"]
    for field in (
        "rule_name", "risk_level", "risk_category", "matched_keywords",
        "matched_patterns", "matched_excerpts", "suggestion", "resolution",
        "hit_level",
    ):
        assert new[field] == old[field], f"R001 字段 {field} 迁移后不一致"
    assert new["risk_level"] == "高风险"
    assert "1.3倍" in new["suggestion"] or "20%" in new["suggestion"]


# ============================================================
# 2. R008 停用决定随迁移保留，且不污染匹配定义
# ============================================================
def test_r008_deactivation_decision_is_carried_into_package():
    from app.rulepack import scan_package
    from app.services.rule_engine import scan_clause, SAMPLE_CONTRACT_CLAUSES
    from app.store import store

    svc = _service()
    state_rows = store.rows("rule_legacy_state")
    assert state_rows, "存量种子应包含旧运行状态（R008 停用证据）"
    decision = state_rows[0]["overrides"][0]
    assert decision["legacy_code"] == "R008"
    assert decision["enabled"] is False
    assert "DEACT-R008" in decision["evidence"]

    pkg = svc.build_migrated_package()
    r008 = next(r for r in pkg["rules"] if r["id"] == "R008")
    assert r008["enabled"] is False
    assert r008["status"] == "disabled"
    assert r008["provenance"]["matchers_migrated_unchanged"] is True
    assert r008["provenance"]["operational_decision"]["operator"] == "张法务"
    # 停用的是启用状态，不是删除定义：正则仍在包内可复核
    assert r008["patterns"] == next(r for r in _legacy() if r["id"] == "R008")["patterns"]

    clause6 = next(c for c in SAMPLE_CONTRACT_CLAUSES if c["title"].startswith("第6条"))["content"]
    assert any(f["rule_id"] == "R008" for f in scan_clause(clause6))
    assert not any(f["rule_id"] == "R008" for f in scan_package(pkg, clause6))

    assert svc.disabled_codes_from_state() == {"R008"}


# ============================================================
# 3. 同一份示例数据的上线前后等价闸门
# ============================================================
def test_equivalence_gate_on_same_sample_data():
    svc = _service()
    report = svc.equivalence_check()

    assert report["clause_count"] == 8
    assert report["gate_passed"] is True
    assert report["operational_gate_passed"] is True

    frozen = report["frozen_view"]
    # 除 R008（携带的停用决定）外，不得有任何命中集合/字段漂移
    assert frozen["drifted_rules"] == []
    assert frozen["unexpected_deltas"] == []
    assert frozen["only_package_hits"] == []
    decision_deltas = frozen["expected_decision_deltas"]
    assert [(d["code"], d["clause_title"]) for d in decision_deltas] == [
        ("R008", "第6条 合同解除")
    ]
    assert frozen["preserved_hit_count"] >= 10

    clause1_diff = next(c for c in frozen["clauses"] if c["clause_title"].startswith("第1条"))
    r001 = next(p for p in clause1_diff["preserved_rules"] if p["code"] == "R001")
    assert r001["preserved"] is True and r001["field_diffs"] == []

    # 旧运行状态视图（旧引擎同样施加 R008 停用）应严格逐字段等价
    op = report["operational_view"]
    assert op["migration_equivalent"] is True
    assert op["expected_decision_deltas"] == []


# ============================================================
# 4. 核验闸门：篡改摘要、坏正则、结构错误都不能通过
# ============================================================
def test_verify_rejects_tampered_and_malformed_packages():
    from app.rulepack import digest_obj, PACKAGE_FORMAT

    svc = _service()
    pkg = svc.build_migrated_package()

    tampered = json.loads(json.dumps(pkg, ensure_ascii=False))
    tampered["rules"][0]["suggestion"] = "被篡改的建议文本"
    result = _pkg_verify(tampered)
    assert result["valid"] is False
    assert any("rules_digest 不匹配" in e for e in result["errors"])
    assert any("包校验和不匹配" in e for e in result["errors"])

    bad_regex = json.loads(json.dumps(pkg, ensure_ascii=False))
    bad_regex["rules"][0]["patterns"] = ["([unclosed"]
    bad_regex["manifest"]["rules_digest"] = digest_obj(bad_regex["rules"])
    bad_regex["checksum"] = digest_obj(
        {k: v for k, v in bad_regex.items() if k != "checksum"}
    )
    result = _pkg_verify(bad_regex)
    assert result["valid"] is False
    assert any("正则无法编译" in e for e in result["errors"])

    duplicate = json.loads(json.dumps(pkg, ensure_ascii=False))
    duplicate["rules"][1]["id"] = duplicate["rules"][0]["id"]
    result = _pkg_verify(duplicate)
    assert result["valid"] is False
    assert any("规则 id 重复" in e for e in result["errors"])

    empty = {"format": PACKAGE_FORMAT, "manifest": {"package_id": "x", "version": "1.0.0"}, "rules": []}
    result = _pkg_verify(empty)
    assert result["valid"] is False


# ============================================================
# 5. 失败包不得影响在用规则；未装包时旧引擎始终兜底
# ============================================================
def test_failed_deploy_keeps_active_rules_and_legacy_fallback():
    from app.services.rule_engine import SAMPLE_CONTRACT_CLAUSES

    svc = _service()
    good = svc.register_migrated(activate=True)
    assert good["status"] == "active"
    runtime = svc.runtime_state()
    assert runtime["active_package_id"] == good["id"]

    bad_payload = {
        "format": "contract-review.rule-package/1",
        "manifest": {"package_id": "broken", "version": "9.9.9"},
        "rules": [],
    }
    result = svc.deploy_payload(bad_payload, activate=True)
    assert result["ok"] is False
    assert "校验失败" in result["message"]

    rejected = [p for p in svc.list_packages() if p["status"] == "rejected"]
    assert len(rejected) == 1
    # 激活指针没有被失败包移动
    assert svc.runtime_state()["active_package_id"] == good["id"]

    source = svc.resolve_source()
    assert source.channel == "rule-package-active"
    clause6 = next(c for c in SAMPLE_CONTRACT_CLAUSES if c["title"].startswith("第6条"))["content"]
    assert not any(f["rule_id"] == "R008" for f in source.scan(clause6))

    # 全新库（本测试内直接清空运行指针模拟「尚未完整生效」）后仍有旧规则可用
    from app.store import store

    with store.edit("rule_package_runtime"):
        rt = store.rows("rule_package_runtime")[0]
        rt["active_package_id"] = None
    fallback = svc.resolve_source()
    assert fallback.channel == "legacy-engine-fallback"
    assert any(f["rule_id"] == "R008" for f in fallback.scan(clause6))


def test_fresh_database_scan_uses_legacy_fallback_with_evidence():
    from app.services.clause_scanner import ClauseScannerService

    result = ClauseScannerService().scan_contract(
        "兜底合同", "甲方有权随时单方解除本合同。"
    )
    assert result["rule_source"] == "legacy-engine-fallback"
    assert result["rule_version"]["kind"] == "legacy-rules"
    assert any(f["rule_id"] == "R008" for f in result["findings"])


# ============================================================
# 6. 一份报告的全部命中归到同一版规则证据
# ============================================================
def test_report_and_risks_share_single_package_version():
    from app.services.clause_scanner import ClauseScannerService
    from app.store import store

    svc = _service()
    record = svc.register_migrated(activate=True)
    digest = record["digest"]

    result = ClauseScannerService().scan_contract(
        "单版本归因合同", "违约金超过合同总额百分之五十，且知识产权归属尚未明确约定。"
    )
    ref = result["rule_version"]
    assert ref["kind"] == "rule-package"
    assert ref["digest"] == digest
    assert len({f["rule_version"]["digest"] for f in result["findings"]}) == 1

    reports = [r for r in store.rows("clause_scanner") if r.get("_rule_version")]
    report = next(r for r in reports if r.get("_rule_source_channel") == "rule-package-active")
    assert report["_rule_version"]["digest"] == digest
    assert len({f["rule_version"]["digest"] for f in report["_findings"]}) == 1

    risks = [r for r in store.rows("risk_entry") if r.get("_contract_name") is None
            and r.get("_scan_id") == report["id"]]
    assert risks, "扫描应登记风险"
    assert all(r["_rule_digest"] == digest for r in risks)
    assert all(r["_evidence_status"] == "verified" for r in risks)


# ============================================================
# 7. 双跑：旧定义在线恢复 + 同条款新包，两个结果分别登记
# ============================================================
def test_dual_run_registers_legacy_and_package_results_separately():
    from app.store import store

    svc = _service()
    svc.register_migrated(activate=True)
    dual = svc.dual_run(contract_name="双跑核验合同")

    batch = dual["batch"]
    assert batch["status"] == "completed"
    legacy_run = dual["legacy_run"]
    package_run = dual["package_run"]
    assert legacy_run["version_ref"]["kind"] == "legacy-rules"
    assert package_run["version_ref"]["kind"] == "rule-package"
    assert legacy_run["version_ref"]["digest"] != package_run["version_ref"]["digest"]

    legacy_codes = {code for item in legacy_run["items"] for code in item["codes"]}
    package_codes = {code for item in package_run["items"] for code in item["codes"]}
    assert "R008" in legacy_codes
    assert "R008" not in package_codes
    assert "R001" in legacy_codes and "R001" in package_codes
    assert len(dual["legacy_risk_ids"]) == 15
    assert len(dual["package_risk_ids"]) == 14
    # 种子风险占 id 1..5；双跑登记的风险 id 必须连续，不得跳号
    assert dual["legacy_risk_ids"] == list(range(6, 21))
    assert dual["package_risk_ids"] == list(range(21, 35))

    risks = store.rows("risk_entry")
    legacy_risks = [r for r in risks if r.get("_dual_batch_id") == batch["batch_no"]
                    and r.get("_source_channel") == "legacy-definition"]
    package_risks = [r for r in risks if r.get("_dual_batch_id") == batch["batch_no"]
                     and r.get("_source_channel") == "rule-package"]
    assert len(legacy_risks) == 15 and len(package_risks) == 14
    assert {r["_rule_digest"] for r in legacy_risks} == {legacy_run["version_ref"]["digest"]}
    assert {r["_rule_digest"] for r in package_risks} == {package_run["version_ref"]["digest"]}
    assert all(r["_evidence_status"] == "verified" for r in legacy_risks + package_risks)

    # 两笔业务扫描报告各自只引用一版规则
    reports = [r for r in store.rows("clause_scanner")
               if r.get("_dual_batch_id") == batch["batch_no"]]
    assert len(reports) == 2
    assert {r["_rule_version"]["kind"] for r in reports} == {"legacy-rules", "rule-package"}


# ============================================================
# 8. 风险登记核对证据并传给修正建议；造假证据被阻止；旧缺失证据可识别
# ============================================================
def test_registration_verifies_evidence_and_propagates_to_replacement():
    from app.services.risk_entry import RiskEntryService
    from app.store import store

    svc = _service()
    clauses = [
        {"title": "第1条 违约责任", "content": "违约金为合同总额的50%。"},
        {"title": "第6条 合同解除", "content": "甲方有权随时单方解除本合同。"},
    ]
    dual = svc.dual_run(contract_name="证据传递合同", clauses=clauses)
    risk_svc = RiskEntryService()

    pkg_risk_id = dual["package_risk_ids"][0]
    legacy_risk_id = dual["legacy_risk_ids"][0]

    entry, msg = risk_svc.run_action(pkg_risk_id, "登记风险")
    assert entry is not None, msg
    assert entry["_evidence_status"] == "verified"
    repl = [r for r in store.rows("replacement") if r.get("_risk_id") == pkg_risk_id]
    assert len(repl) == 1
    pkg_digest = dual["package_run"]["version_ref"]["digest"]
    assert repl[0]["_rule_digest"] == pkg_digest
    assert repl[0]["_evidence_status"] == "verified"
    assert repl[0]["_rule_version"]["kind"] == "rule-package"

    entry2, msg2 = risk_svc.run_action(legacy_risk_id, "登记风险")
    assert entry2 is not None, msg2
    repl2 = [r for r in store.rows("replacement") if r.get("_risk_id") == legacy_risk_id]
    assert len(repl2) == 1
    assert repl2[0]["_rule_digest"] == dual["legacy_run"]["version_ref"]["digest"]

    # 篡改某笔包风险的版本摘要 -> 正式登记被阻止，状态回退，不生成建议
    target_id = dual["package_risk_ids"][1]
    with store.edit("risk_entry"):
        row = store.find("risk_entry", target_id)
        row["_rule_version"]["digest"] = "sha256:deadbeef" * 4
        row["_rule_digest"] = row["_rule_version"]["digest"]
    before = len([r for r in store.rows("replacement") if r.get("_risk_id") == target_id])
    blocked, block_msg = risk_svc.run_action(target_id, "登记风险")
    assert blocked is None
    assert "证据核验未通过" in block_msg
    after = len([r for r in store.rows("replacement") if r.get("_risk_id") == target_id])
    assert before == after == 0
    reverted = store.find("risk_entry", target_id)
    assert reverted["status"] == "草稿"
    assert reverted["_evidence_status"] == "evidence_rejected"

    # 种子旧风险没有版本摘要：登记允许，但标记缺失证据并传给建议
    seed_risk = store.find("risk_entry", 1)  # RISK-0001 违约金过高
    assert seed_risk.get("_rule_version") is None
    old_entry, old_msg = risk_svc.run_action(1, "登记风险")
    assert old_entry is not None, old_msg
    old_repl = [r for r in store.rows("replacement") if r.get("_risk_id") == 1]
    assert len(old_repl) == 1
    assert old_repl[0]["_evidence_status"] == "missing_version_evidence"


# ============================================================
# 9. 重放审计：整套定义可重放、旧风险按旧编号可追溯、证据缺失被识别、冲突可见
# ============================================================
def test_replay_audit_covers_version_sets_legacy_gaps_and_conflicts():
    svc = _service()
    svc.register_migrated(activate=True)
    svc.dual_run(contract_name="审计合同")

    audit = svc.audit_replay()
    assert audit["overall_replayable"] is True
    summary = audit["summary"]
    assert summary["run_count"] == 2
    assert summary["run_replay_mismatches"] == 0
    assert summary["legacy_evidence_gaps"] == 5  # 种子库 5 笔旧风险
    assert summary["evidence_failures"] == 0

    assert all(v["replayable"] for v in audit["version_sets"])
    assert {v["kind"] for v in audit["version_sets"]} == {"legacy-rules", "rule-package"}
    assert all(r["matched"] for r in audit["run_replays"])

    # 种子 RISK-0005 = 单方解约权不平衡 -> 可追到 R008，但无版本摘要证据
    r008_risk = next(r for r in audit["risks"] if r["risk_id"] == 5)
    assert r008_risk["traceable_legacy_code"] == "R008"
    assert r008_risk["evidence_complete"] is False
    assert r008_risk["evidence_status"] == "missing_version_evidence"
    assert r008_risk["replayable"] is True
    assert r008_risk["level_matches_definition"] is True

    # 种子扫描报告 CLAU-0001/2 缺版本证据
    seed_reports = [r for r in audit["reports"]
                    if r["report_id"] in (1, 2) and r["evidence_status"] == "missing_version_evidence"]
    assert len(seed_reports) == 2

    # 新包停用 R008 与钉选旧定义的运行构成版本冲突
    conflicts = [c for c in audit["conflicts"] if c["code"] == "R008"]
    assert len(conflicts) == 1
    assert conflicts[0]["active_package"] == "2.0.0"
    assert "旧版任务" in conflicts[0]["detail"]

    # 审计报告已持久化，可再次读取
    latest = svc.latest_audit()
    assert latest["id"] == audit["id"]


# ============================================================
# 10. 仍在扫描的旧版任务钉选旧版本：保留 R008 命中并被冲突审计捕获
# ============================================================
def test_pinned_legacy_task_keeps_old_version_hits_and_is_flagged():
    from app.services.clause_scanner import ClauseScannerService
    from app.store import store

    svc = _service()
    svc.register_migrated(activate=True)
    legacy_ref = svc.legacy_ref()

    result = ClauseScannerService().scan_contract(
        "旧版在扫任务合同",
        "甲方有权根据业务需要随时单方解除本合同。",
        version_ref=legacy_ref,
    )
    assert result["rule_source"] == "legacy-definition-pinned"
    assert result["rule_version"]["digest"] == legacy_ref["digest"]
    assert any(f["rule_id"] == "R008" for f in result["findings"])

    audit = svc.audit_replay()
    conflict = next(c for c in audit["conflicts"] if c["code"] == "R008")
    assert result["scan_id"] in conflict["affected"]["reports"]
    new_risk_ids = [r["id"] for r in store.rows("risk_entry")
                    if r.get("涉及条款") == "旧版在扫任务合同"]
    assert len(new_risk_ids) == 1
    assert set(new_risk_ids) <= set(conflict["affected"]["risks"])

    # 无法加载的钉选版本必须报错，不能静默套用新规则
    with pytest.raises(Exception):
        svc.resolve_source(version_ref={"kind": "legacy-rules", "digest": "sha256:missing"})


# ============================================================
# 11. HTTP 路由装配顺序与入口可调用（不依赖 httpx/TestClient）
# ============================================================
def test_fastapi_router_wiring_and_service_endpoint():
    from app.main import app
    from app.routers import ROUTERS
    from app.routers import rule_packages as rp_router
    from app.routers.rule_packages import MigratePayload

    assert ROUTERS[0].router is rp_router.router
    assert [module.router for module in ROUTERS][0] is rp_router.router
    paths = set(app.openapi()["paths"])
    assert "/api/rule-packages" in paths
    assert "/api/rule-packages/dual-run" in paths
    assert "/api/rule-packages/replay-audit" in paths
    assert "/api/rule-packages/cutover-scenario" in paths

    overview = rp_router.overview()
    assert "runtime" in overview and "packages" in overview and "legacy" in overview

    migrated = rp_router.migrate_package(MigratePayload(activate=True))
    assert migrated["ok"] is True
    assert migrated["package"]["status"] == "active"


# ============================================================
# 12. 存量数据库承接：只有旧 18 个模块键的库自动补建新子系统
# ============================================================
def test_existing_legacy_database_upgrade_and_continuation(tmp_path, monkeypatch):
    import sqlite3

    db_path = tmp_path / "legacy_workbench.sqlite3"
    conn = sqlite3.connect(db_path)
    conn.execute("CREATE TABLE modules (name TEXT PRIMARY KEY, records TEXT NOT NULL)")
    from app.seed import SEED_ROWS

    new_keys = {
        "rule_legacy_state", "rule_package", "rule_package_runtime",
        "rule_scan_run", "rule_dual_batch", "rule_replay_audit",
    }
    legacy_rows = {k: v for k, v in SEED_ROWS.items() if k not in new_keys}
    # 一笔旧库遗留的 R008 风险：只有旧编号文案、没有版本摘要证据。
    legacy_rows["risk_entry"] = list(legacy_rows["risk_entry"]) + [{
        "id": 99, "status": "草稿", "pending": True, "abnormal": True,
        "风险类型": "单方解约权不平衡", "涉及条款": "第6条 合同解除",
        "严重程度": "高风险", "处置状态": "待处置",
        "登记编号": "RISK-OLD-99", "负责人": "李法务",
        "生效版本": "scan-legacy", "备注说明": "旧库遗留：甲方任意解除",
    }]
    for name, rows in legacy_rows.items():
        conn.execute(
            "INSERT INTO modules VALUES (?,?)",
            (name, json.dumps(rows, ensure_ascii=False)),
        )
    conn.commit()
    conn.close()

    # 让本测试导入的 app.store 单例指向这份存量库（须在首次导入 app.store 前设置）
    monkeypatch.setenv("WORKBENCH_DB", str(db_path))
    from app.store import store as upgraded_store

    # Store 启动对新 key 执行 INSERT OR IGNORE：旧数据原样保留，新子系统补建
    assert any(
        c.get("合同名称") == "2026年度软件开发服务合同"
        for c in upgraded_store.rows("contract")
    )
    assert len(upgraded_store.rows("rule_set")) == 6
    legacy_state = upgraded_store.rows("rule_legacy_state")[0]
    assert legacy_state["overrides"][0]["legacy_code"] == "R008"

    from app.services.rule_package_service import RulePackageService

    svc = RulePackageService()
    record = svc.register_migrated(activate=True)
    assert record["status"] == "active"
    dual = svc.dual_run(contract_name="存量库承接合同")
    assert dual["batch"]["status"] == "completed"
    assert len(dual["legacy_risk_ids"]) == 15
    assert len(dual["package_risk_ids"]) == 14

    audit = svc.audit_replay()
    old_risk = next(r for r in audit["risks"] if r["risk_id"] == 99)
    assert old_risk["traceable_legacy_code"] == "R008"
    assert old_risk["evidence_complete"] is False
    assert old_risk["replayable"] is True
    assert audit["overall_replayable"] is True
    # 新双跑风险 id 从存量最大 id（99）之后分配，不与旧记录冲突
    assert min(dual["legacy_risk_ids"]) == 100


# ============================================================
# 13. CLI 构建/核验/篡改拒绝/场景脚本端到端（独立临时库）
# ============================================================
def test_cli_build_verify_and_scenario(tmp_path):
    env = dict(os.environ)
    db_path = tmp_path / "cli_scenario.sqlite3"
    env["WORKBENCH_DB"] = str(db_path)

    pkg_path = tmp_path / "pkg.json"
    build = subprocess.run(
        [sys.executable, str(CLI), "build", "--out", str(pkg_path)],
        cwd=str(BACKEND_DIR), env=env, capture_output=True, text=True, timeout=120,
    )
    assert build.returncode == 0, build.stderr + build.stdout
    pkg = json.loads(pkg_path.read_text(encoding="utf-8"))
    assert pkg["manifest"]["rule_count"] == 20
    assert pkg["manifest"]["enabled_count"] == 19

    verify = subprocess.run(
        [sys.executable, str(CLI), "verify", "--package", str(pkg_path)],
        cwd=str(BACKEND_DIR), env=env, capture_output=True, text=True, timeout=120,
    )
    assert verify.returncode == 0, verify.stdout
    assert json.loads(verify.stdout)["valid"] is True

    tampered_path = tmp_path / "tampered.json"
    bad = json.loads(pkg_path.read_text(encoding="utf-8"))
    bad["rules"][0]["name"] = "被篡改"
    tampered_path.write_text(json.dumps(bad, ensure_ascii=False), encoding="utf-8")
    bad_verify = subprocess.run(
        [sys.executable, str(CLI), "verify", "--package", str(tampered_path)],
        cwd=str(BACKEND_DIR), env=env, capture_output=True, text=True, timeout=120,
    )
    assert bad_verify.returncode != 0

    report_path = tmp_path / "acceptance.json"
    sample_path = tmp_path / "sample.json"
    scenario = subprocess.run(
        [
            sys.executable, str(CLI), "scenario",
            "--package", str(pkg_path),
            "--report", str(report_path),
            "--sample-out", str(sample_path),
        ],
        cwd=str(BACKEND_DIR), env=env, capture_output=True, text=True, timeout=300,
    )
    assert scenario.returncode == 0, scenario.stderr + scenario.stdout
    acceptance = json.loads(report_path.read_text(encoding="utf-8"))
    gates = acceptance["report"]["steps"]
    assert gates["migration"]["digest"] == pkg["checksum"]  # 部署的就是构建制品
    assert gates["migration"]["status"] == "active"
    assert gates["negative_gate"]["tampered_package_rejected"] is True
    assert gates["equivalence_gate_passed"] is True
    assert gates["audit_overall_replayable"] is True
    assert all(item["ok"] for item in acceptance["formal_registrations"])
    assert sample_path.exists()
