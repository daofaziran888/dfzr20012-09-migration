# 审查规则包（Rule Package）迁移与核验制品

旧审查规则原本以 `R001`…`R020` 编号、平铺关键词数组和 Python 正则保存在
`backend/app/services/rule_engine.py` 的 `RULES` 中。本目录承载迁移后的
**可重放规则包格式** `contract-review.rule-package/1` 与验收证据。

## 目录

```text
rule_packages/
├── legacy/
│   ├── legacy_operational_state.json   # 旧运行期停用决定导出（R008 停用证据）
│   └── legacy_rules_snapshot.json      # 旧 R 定义集快照 + 内容摘要（CLI 生成）
├── packages/
│   └── contract-clause-rules-2.0.0.json # 构建出的可部署规则包（清单+规则+校验和）
├── reports/
│   ├── migration_acceptance_report.json# 一键切换验收报告（闸门/双跑/登记/审计）
│   └── replay_audit_report.json         # 全量重放审计报告
└── sample_clauses.json                 # 法务上线前后核验共用的同一份示例条款
```

## 规则包结构与版本证据

```jsonc
{
  "format": "contract-review.rule-package/1",
  "manifest": {
    "package_id": "contract-clause-rules",
    "version": "2.0.0",
    "rules_digest": "sha256:<canonical-json(rules)>",
    "rule_count": 20,
    "enabled_count": 19,
    "source": { "kind": "legacy-rules-migration", "legacy_rules_digest": "..." },
    "migration_decisions": [ { "legacy_code": "R008", "enabled": false, "...": "停用证据" } ]
  },
  "rules": [ { "id": "R001", "legacy_code": "R001", "keywords": [...], "patterns": [...],
               "severity": "高风险", "suggestion": "...", "resolution": "...",
               "enabled": true, "provenance": { "matchers_migrated_unchanged": true } } ],
  "checksum": "sha256:<canonical-json({format, manifest, rules})>"
}
```

- 摘要算法：对对象做 `sort_keys=True, separators=(",",":")` 的规范化 JSON 后取 sha256。
- 每条扫描/报告/风险引用的 VersionRef 形如
  `{kind:"rule-package", package_id, version, digest: 包校验和, rules_digest}`；
  旧定义通道引用 `{kind:"legacy-rules", digest: 旧 RULES 规范化摘要}`。
- 核验内容：格式、版本号、id/旧编号唯一、必填字段、等级枚举、正则可编译、
  计数一致、`rules_digest` 与包 `checksum` 重算一致。

## 常用命令（在 backend/ 下，使用 .venv）

```bash
# 1. 从旧 R 定义 + 停用状态构建规则包并自核验
.venv/bin/python scripts/rulepack_cli.py build

# 2. 核验任意规则包文件（篡改/坏正则会返回非零）
.venv/bin/python scripts/rulepack_cli.py verify \
  --package rule_packages/packages/contract-clause-rules-2.0.0.json

# 3. 导出旧定义快照
.venv/bin/python scripts/rulepack_cli.py snapshot-legacy

# 4. 全链路切换验收：迁移部署 -> 篡改反例 -> 等价核验 -> 新旧双跑分别登记风险
#    -> 逐笔登记核对证据并生成建议 -> 重放审计，写出 reports/migration_acceptance_report.json
.venv/bin/python scripts/rulepack_cli.py scenario

# 5. 对数据库中所有版本运行重放审计
.venv/bin/python scripts/rulepack_cli.py replay
```

可用 `WORKBENCH_DB=/path/to/db.sqlite3` 指定数据库（默认 `runtime/workbench.sqlite3`，
与 uvicorn 相同）。`scenario --keep-unactivated` 只登记不激活，用于验证
「新包尚未完整生效时，生产扫描仍由旧定义引擎兜底」。

## HTTP 接口（服务启动后，前缀 /api/rule-packages）

| 方法 | 路径 | 作用 |
| --- | --- | --- |
| GET | `` | 运行时指针、已登记包、旧版本证据与计数 |
| GET | `/sample-clauses` | 同一份示例条款 |
| GET | `/legacy` | 旧 R 定义版本证据与 R008 停用状态 |
| POST | `/migrate` | 从旧定义构建、核验、登记（可 `activate`） |
| POST | `/verify` | 只核验提交的包，不落库 |
| POST | `/deploy` | 核验并装载包；失败留痕 rejected 且不影响在用规则 |
| POST | `/{id}/activate`、`/rollback` | 激活 / 回滚上一可用包 |
| GET | `/{id}` | 完整包与核验结果 |
| POST | `/equivalence` | 同数据上线前后命中/等级/建议比对 |
| POST | `/scan-legacy`、`/scan-package` | 单通道版本化试扫（留运行记录） |
| POST | `/dual-run` | 旧定义 + 新包同条款双跑，两结果分别登记报告与风险 |
| POST | `/replay-audit` | 整套定义/运行/报告/风险重放核对并持久化 |
| POST | `/cutover-scenario` | 上述全流程一键演练 |

前端入口：侧边栏「规则包迁移核验」（路由 `/rule-packages`）。

## 验收结论（本次构建）

- 20 条旧规则全部迁移；R001 等 19 条启用规则在 8 条示例条款上的命中编号、
  等级、类别、关键词/正则证据、建议与修正方案逐字段一致（14 处同编号命中全部 preserved）。
- R008 的停用决定以 `enabled=false` + 决策证据迁入新包；冻结旧定义视图下唯一差异
  即第 6 条的 R008（预期决策差异）；对旧引擎施加同一停用状态后的运行状态视图严格等价。
- 双跑：旧通道 15 笔风险（含 R008）、新包通道 14 笔（R008 不再产出），分别登记；
  29 笔双跑风险正式「登记风险」时版本证据全部核验通过并把摘要传给修正建议。
- 重放审计：2 个版本集合均可加载复算，2 笔运行复算零不一致；种子库 5 笔旧风险
  识别为 `missing_version_evidence`，其中 R008 旧风险可追溯旧编号且定义级重放一致；
  1 项 R008 版本冲突（旧版在扫任务 vs 新包停用决定）被明确列出。
