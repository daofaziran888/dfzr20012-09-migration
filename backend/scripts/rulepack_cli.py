#!/usr/bin/env python3
"""规则包迁移/核验/双跑/重放 命令行工具（部署可核验新包的构建与验收入口）。

在 backend 目录下运行（使用后端虚拟环境）：

    .venv/bin/python scripts/rulepack_cli.py build
    .venv/bin/python scripts/rulepack_cli.py verify \
        --package rule_packages/packages/contract-clause-rules-2.0.0.json
    .venv/bin/python scripts/rulepack_cli.py scenario
    .venv/bin/python scripts/rulepack_cli.py replay

``build`` 只依赖代码中的旧 R 定义与 legacy 状态文件，产出带摘要/校验和的
规则包制品；``scenario`` 面向配置的 SQLite 库（默认 runtime/workbench.sqlite3，
与 uvicorn 同一库）执行完整承接演练并写出验收报告。
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any

BACKEND_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND_DIR))

# 与 run.sh / 应用默认保持同一个存量数据库；必须在导入 app.store 前设置。
os.environ.setdefault("WORKBENCH_DB", str(BACKEND_DIR / "runtime" / "workbench.sqlite3"))

from app.rulepack import build_package, verify_package, legacy_version_ref  # noqa: E402
from app.services.rule_engine import RULES, SAMPLE_CONTRACT_CLAUSES  # noqa: E402

DEFAULT_STATE = BACKEND_DIR / "rule_packages" / "legacy" / "legacy_operational_state.json"
DEFAULT_PACKAGE = BACKEND_DIR / "rule_packages" / "packages" / "contract-clause-rules-2.0.0.json"
DEFAULT_REPORT = BACKEND_DIR / "rule_packages" / "reports" / "migration_acceptance_report.json"
DEFAULT_AUDIT = BACKEND_DIR / "rule_packages" / "reports" / "replay_audit_report.json"
DEFAULT_SAMPLE = BACKEND_DIR / "rule_packages" / "sample_clauses.json"


def load_json(path: Path) -> Any:
    with path.open("r", encoding="utf-8") as fh:
        return json.load(fh)


def dump_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as fh:
        json.dump(payload, fh, ensure_ascii=False, indent=2)
        fh.write("\n")


def cmd_build(args: argparse.Namespace) -> int:
    state = load_json(Path(args.state)) if args.state else None
    package = build_package(RULES, state, version=args.version)
    result = verify_package(package)
    out = Path(args.out)
    dump_json(out, package)
    print(f"[build] 规则包已写出: {out}")
    print(f"[build] 格式: {package['format']}  版本: {package['manifest']['version']}")
    print(f"[build] 规则数: {result['rule_count']}  启用: {result['enabled_count']}")
    print(f"[build] rules_digest: {package['manifest']['rules_digest']}")
    print(f"[build] checksum:      {package['checksum']}")
    print(f"[verify] valid={result['valid']}")
    for error in result["errors"]:
        print(f"  ERROR {error}")
    return 0 if result["valid"] else 1


def cmd_verify(args: argparse.Namespace) -> int:
    package = load_json(Path(args.package))
    result = verify_package(package)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result["valid"] else 1


def cmd_snapshot_legacy(args: argparse.Namespace) -> int:
    snapshot = {
        "format": "legacy-flat-rules-snapshot/1",
        "ref": legacy_version_ref(RULES),
        "rules": RULES,
    }
    out = Path(args.out)
    dump_json(out, snapshot)
    print(f"[snapshot] 旧定义快照已写出: {out}")
    print(f"[snapshot] {snapshot['ref']['label']}")
    return 0


def cmd_scenario(args: argparse.Namespace) -> int:
    # 延迟导入，保证 build/verify 子命令不需要数据库侧服务初始化之外的东西。
    from app.services.rule_package_service import RulePackageService

    svc = RulePackageService()
    package = load_json(Path(args.package)) if args.package else None
    # 编排内部已完成：迁移部署 -> 反例闸门 -> 等价核验 -> 双跑登记 ->
    # 逐笔风险「登记风险」证据核对与建议传递 -> 重放审计。
    report = svc.cutover_scenario(
        contract_name=args.contract_name,
        activate=not args.keep_unactivated,
        package=package,
        source="cli-built-artifact",
        formal_register=True,
    )

    registrations = report.get("formal_registrations", [])
    # 再跑一次独立审计作为登记后的最终核对快照。
    final_audit = svc.audit_replay()
    acceptance = {
        "acceptance": "规则包迁移上线前后核验",
        "contract_name": args.contract_name,
        "report": report,
        "formal_registrations": registrations,
        "post_registration_audit_summary": final_audit["summary"],
        "post_registration_overall_replayable": final_audit["overall_replayable"],
    }
    dump_json(Path(args.report), acceptance)
    dump_json(Path(args.sample_out), {"clauses": SAMPLE_CONTRACT_CLAUSES})

    steps = report["steps"]
    reg_ok = sum(1 for item in registrations if item["ok"])
    gates = {
        "迁移包核验通过": steps["migration"]["verification_valid"],
        "篡改包被拒绝": steps["negative_gate"]["tampered_package_rejected"],
        "冻结视图等价闸门": steps["equivalence_gate_passed"],
        "运行状态视图严格等价": steps["operational_equivalence_gate_passed"],
        "双跑审计可重放": steps["audit_overall_replayable"],
        f"风险正式登记全部通过({reg_ok}/{len(registrations)})": reg_ok == len(registrations) and len(registrations) > 0,
        "登记后审计仍可重放": final_audit["overall_replayable"],
    }

    print("=" * 72)
    print("规则包迁移切换验收")
    print("=" * 72)
    print(f"新包: {steps['migration']['package_id']}@{steps['migration']['version']} "
          f"status={steps['migration']['status']}")
    print(f"摘要: {steps['migration']['digest']}")
    print(f"双跑批次: {steps['dual_batch_no']}  "
          f"旧通道风险 {steps['legacy_risk_count']} 笔 / 新包风险 {steps['package_risk_count']} 笔")
    print(f"审计: {json.dumps(steps['audit_summary'], ensure_ascii=False)}")
    print("-" * 72)
    for name, passed in gates.items():
        print(f"[{'PASS' if passed else 'FAIL'}] {name}")
    print("-" * 72)
    print(f"验收报告: {args.report}")
    print(f"同份示例数据: {args.sample_out}")

    failed = [name for name, passed in gates.items() if not passed]
    if failed:
        print(f"[scenario] 验收未通过: {failed}", file=sys.stderr)
        return 1
    print("[scenario] 全部验收闸门通过")
    return 0


def cmd_replay(args: argparse.Namespace) -> int:
    from app.services.rule_package_service import RulePackageService

    audit = RulePackageService().audit_replay()
    out = Path(args.out)
    dump_json(out, audit)
    print(f"[replay] 审计报告已写出: {out}")
    print(json.dumps(audit["summary"], ensure_ascii=False, indent=2))
    print(f"overall_replayable={audit['overall_replayable']}")
    return 0 if audit["overall_replayable"] else 1


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="审查规则包迁移与核验工具")
    sub = parser.add_subparsers(dest="command", required=True)

    p_build = sub.add_parser("build", help="从旧 R 定义与停用状态构建规则包制品")
    p_build.add_argument("--out", default=str(DEFAULT_PACKAGE))
    p_build.add_argument("--state", default=str(DEFAULT_STATE))
    p_build.add_argument("--version", default="2.0.0")
    p_build.set_defaults(func=cmd_build)

    p_verify = sub.add_parser("verify", help="核验规则包文件")
    p_verify.add_argument("--package", required=True)
    p_verify.set_defaults(func=cmd_verify)

    p_snap = sub.add_parser("snapshot-legacy", help="导出旧 R 定义快照与摘要")
    p_snap.add_argument("--out", default=str(BACKEND_DIR / "rule_packages" / "legacy" / "legacy_rules_snapshot.json"))
    p_snap.set_defaults(func=cmd_snapshot_legacy)

    p_scenario = sub.add_parser("scenario", help="执行迁移-核验-双跑-登记-重放全链路验收")
    p_scenario.add_argument("--contract-name", default="法务上线前后同数据核验合同")
    p_scenario.add_argument("--package", default=str(DEFAULT_PACKAGE),
                           help="要部署的规则包制品（默认使用 build 产物）")
    p_scenario.add_argument("--report", default=str(DEFAULT_REPORT))
    p_scenario.add_argument("--sample-out", default=str(DEFAULT_SAMPLE))
    p_scenario.add_argument("--keep-unactivated", action="store_true",
                           help="只登记不激活（验证未完整生效时旧规则兜底）")
    p_scenario.set_defaults(func=cmd_scenario)

    p_replay = sub.add_parser("replay", help="对库中所有版本运行重放审计")
    p_replay.add_argument("--out", default=str(DEFAULT_AUDIT))
    p_replay.set_defaults(func=cmd_replay)
    return parser


def main() -> int:
    args = build_parser().parse_args()
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
