# 合同风险条款审查台

法务、业务人员和签约方在审查台中对合同条款进行文本比对、风险提示和条款修正，系统基于本地规则匹配识别常见条款陷阱并提供替换建议。

界面使用 Vue 3 + Vite + TypeScript，服务使用 FastAPI（Python）。
两边各自独立启动，前端 dev server 已关掉自动打开页面，启动后按终端打印的地址手工打开。

## 目录结构

```text
.
├── frontend/                 Vue 3 + Vite + TypeScript 前端
│   ├── src/views/WorkbenchView.vue|tsx  全部模块共享工作台
│   ├── src/data/modules.ts              18个业务模块配置
│   ├── src/api/              统一请求封装
│   └── vite.config.ts        dev server 配置（open: false）
├── backend/                  FastAPI（Python） 后端
│   ├── app/routers/resource.py  通用查询/导出/登记/动作接口
│   ├── app/services/<key>.py    每个模块独立领域逻辑
│   ├── app/services/base.py     共享服务骨架
│   └── app/store.py          内存数据仓库与示例数据
├── .gitignore
└── docker-compose.yml
```

## 启动

### 后端

```bash
cd backend
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
./run.sh
```

健康检查：`curl http://127.0.0.1:8000/api/health`

### 前端

```bash
cd frontend
npm ci
npm run dev
```

前端默认监听 `http://127.0.0.1:5173/`，dev server 不会自动打开浏览器，
需要自己访问。`/api` 由 vite 代理到后端 `http://127.0.0.1:8000`。

## 业务模块

| 模块 | 目录 | 业务对象 | 主要字段 |
| --- | --- | --- | --- |
| 合同登记 | `contract` | 合同 | 合同名称、签约主体、合同金额 |
| 条款扫描 | `clause_scanner` | 扫描报告 | 被扫合同、扫描范围、扫描结果 |
| 风险记录 | `risk_entry` | 风险条目 | 风险类型、涉及条款、严重程度 |
| 修正建议 | `replacement` | 建议条目 | 原文摘录、风险说明、修正方案 |
| 审查规则 | `rule_set` | 规则 | 规则名称、适用情形、触发条件 |
| 模板管理 | `template` | 模板 | 模板名称、合同类型、版本号 |
| 版本比对 | `compare` | 比对记录 | 基准版本、对比版本、差异数量 |
| 审批流程 | `approval` | 审批节点 | 审批人、审批意见、审批时间 |
| 签章管理 | `stamp` | 签章记录 | 签章类型、用章时间、用章人员 |
| 签约方信息 | `party_info` | 签约方 | 主体名称、统一代码、法定代表人 |
| 归档记录 | `archive` | 归档 | 归档分类、保存位置、保管期限 |
| 到期提醒 | `expiry` | 提醒记录 | 关联合同、到期性质、提醒日期 |
| 条款冲突 | `conflict` | 冲突记录 | 冲突条款、冲突根源、协商方案 |
| 补充协议 | `amendment` | 补充协议 | 原始合同、补充内容、签署日期 |
| 争议案件 | `dispute` | 案件 | 案由、涉案合同、标的金额 |
| 风险统计 | `statistics` | 统计报告 | 统计周期、合同总数、风险合同数 |
| 外聘意见 | `external_opinion` | 意见书 | 律所名称、出具日期、法律意见 |
| 案例库 | `knowledge` | 案例 | 案例名称、案由分类、裁判结果 |

## 约定

- 全部模块共享`frontend/src/views/WorkbenchView.vue|tsx`和一套资源路由。
- 各模块的校验和状态流转位于对应的服务文件中。
- 列表接口统一返回 `{ items, total, page, size }`，动作接口统一返回 `{ ok, message }`。
- 状态流转只允许在 `app/services` 里改，路由层不做业务判断。

## 审查规则包迁移与可重放版本

旧规则以 `R001`…`R020` 编号、平铺关键词和正则保存在 `backend/app/services/rule_engine.py`。
现已迁移为带 `manifest`、`rules_digest` 与包 `checksum` 的**审查规则包**
（格式 `contract-review.rule-package/1`），实现版本可重放、部署可核验、存量库可承接：

- 核心格式与引擎：`backend/app/rulepack/`（规范化摘要、迁移器、核验器、同语义扫描、等价比对）。
- 治理服务与接口：`backend/app/services/rule_package_service.py`、
  `backend/app/routers/rule_packages.py`（前缀 `/api/rule-packages`，路由先于通用 `/{module}` 注册）。
- 构建/验收 CLI：`backend/scripts/rulepack_cli.py`（`build` / `verify` / `snapshot-legacy` / `scenario` / `replay`）；
  制品与报告在 `backend/rule_packages/`，详见 `backend/rule_packages/README.md`。
- 前端控制台：侧边栏「规则包迁移核验」（路由 `/rule-packages`，`frontend/src/views/RulePackageView.vue`）。
- 测试：`backend/tests/test_rule_package_migration.py`（14 项，覆盖保真迁移、R008 停用携带、
  核验闸门、失败包兜底、单报告单版本、双跑分别登记、登记证据核对与建议传递、
  旧证据缺失识别、版本冲突、存量库升级与 CLI 端到端）。

关键保证：

1. **迁移保真**：未编辑规则对同一条款的命中、等级、建议逐字段不变；R008 的停用决定
   （旧运行状态证据 `rule_legacy_state` / `legacy_operational_state.json`）以
   `enabled=false` 迁入新包，不会因格式变化丢失。
2. **一报告一版本**：扫描报告与每条风险都携带同一 VersionRef（包 id@version +  sha256 摘要）；
   风险正式「登记风险」时核对证据，核验通过才生成修正建议并把版本摘要传入建议记录；
   证据造假/版本不可加载会阻止正式登记。
3. **切换安全**：规则包校验失败只登记 `rejected` 留痕，不移动生效指针；
   包未激活或无包时，扫描自动回退到始终在线的旧 R 定义引擎，已有合同始终有一套可用规则；
   失败包不得出具正式风险。
4. **法务前后核验**：`/equivalence` 与 CLI `scenario` 用同一份 8 条示例条款
   （`rule_engine.SAMPLE_CONTRACT_CLAUSES` / `rule_packages/sample_clauses.json`）
   比对旧定义与新包；`/dual-run` 恢复旧定义扫描并立即同条款新扫描，两个结果分别建报告、
   分别登记风险（旧通道保留 R008 命中，新包按停用决定不产出）。
5. **旧报告溯源与重放审计**：`/replay-audit` 核对每笔实际采用的整套定义能否重载复算；
   旧报告/旧风险只保留 `scan-v1` 等旧版本字样或 R 编号时，标记
   `missing_version_evidence`，能按旧编号映射回定义（含「单方解约权不平衡」→ R008 的文案兼容），
   但不补造摘要证据；钉选旧版本仍在扫描的任务与新包 R008 停用之间的冲突会被显式列出。
6. **存量数据库承接**：规则包子系统使用既有 SQLite `modules` KV 表新增
   `rule_package` / `rule_package_runtime` / `rule_scan_run` / `rule_dual_batch` /
   `rule_replay_audit` / `rule_legacy_state` 六个键；`Store` 启动对新键
   `INSERT OR IGNORE`，旧库无需迁移脚本即可补建，旧模块数据原样保留。

快速验收：

```bash
cd backend
.venv/bin/python -m pytest tests/ -q                      # 30 项测试
.venv/bin/python scripts/rulepack_cli.py build             # 构建可核验新包
.venv/bin/python scripts/rulepack_cli.py scenario          # 全链路切换验收并出报告
.venv/bin/python scripts/rulepack_cli.py replay            # 重放审计
```
