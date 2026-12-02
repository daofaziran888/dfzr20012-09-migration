<template>
  <section class="page rp-page" data-testid="rule-package-view">
    <header class="page-head">
      <div>
        <h2>规则包迁移与版本核验</h2>
        <p class="page-desc">
          把旧 R 编号 + 平铺关键词/正则定义迁移为带摘要的可重放规则包；法务用同一份示例数据核验上线前后命中，
          旧报告按旧编号溯源、缺失版本证据可识别；失败包不生效、不出正式风险。
        </p>
      </div>
      <div class="page-actions rp-actions">
        <button class="btn" type="button" :disabled="!!busy" data-testid="btn-migrate" @click="migrate(false)">
          {{ busy === 'migrate' ? '迁移中…' : '从旧定义迁移登记' }}
        </button>
        <button class="btn primary" type="button" :disabled="!!busy" data-testid="btn-migrate-activate" @click="migrate(true)">
          {{ busy === 'migrate-activate' ? '迁移激活中…' : '迁移并激活新包' }}
        </button>
        <button class="btn" type="button" :disabled="!!busy" data-testid="btn-equivalence" @click="checkEquivalence">
          同数据等价核验
        </button>
        <button class="btn" type="button" :disabled="!!busy" data-testid="btn-dual" @click="runDual">
          新旧双跑登记
        </button>
        <button class="btn primary" type="button" :disabled="!!busy" data-testid="btn-scenario" @click="runScenario">
          一键切换演练
        </button>
        <button class="btn" type="button" :disabled="!!busy" data-testid="btn-audit" @click="runAudit">
          重放审计
        </button>
        <button class="btn ghost" type="button" :disabled="!!busy" data-testid="btn-rollback" @click="rollback">
          回滚上一版
        </button>
      </div>
    </header>

    <p v-if="error" class="error-text rp-banner" role="alert" data-testid="rp-error">{{ error }}</p>
    <p v-if="notice" class="rp-notice" role="status" data-testid="rp-notice">{{ notice }}</p>

    <div class="stat-row" v-if="ov">
      <article class="stat-card">
        <span class="stat-label">当前生效规则来源</span>
        <strong class="stat-value" :class="ov.runtime.effective_source === 'rule-package' ? 'ok-text' : 'warn-text'">
          {{ ov.runtime.effective_source === 'rule-package' ? '新版规则包' : '旧定义引擎兜底' }}
        </strong>
      </article>
      <article class="stat-card">
        <span class="stat-label">生效版本证据</span>
        <strong class="stat-value rp-mono rp-small">
          {{ ov.runtime.active ? `${ov.runtime.active.version}#${short(ov.runtime.active.digest)}` : ov.legacy.version_ref.label }}
        </strong>
      </article>
      <article class="stat-card">
        <span class="stat-label">规则 / 启用（R008 停用已携带）</span>
        <strong class="stat-value">
          {{ ov.runtime.active ? `${ov.runtime.active.rule_count} / ${ov.runtime.active.enabled_count}` : `${ov.legacy.rule_count ?? 20} / 20` }}
        </strong>
      </article>
      <article class="stat-card">
        <span class="stat-label">双跑批次 / 审计报告</span>
        <strong class="stat-value">{{ ov.counts.dual_batches }} / {{ ov.counts.audits }}</strong>
      </article>
    </div>

    <!-- 一键演练闸门结果 -->
    <section v-if="scenario" class="rp-panel" data-testid="scenario-panel">
      <h3>一键切换演练闸门（{{ scenario.generated_at }}）</h3>
      <div class="rp-gate-grid">
        <div v-for="gate in scenarioGates" :key="gate.name" class="rp-gate" :class="gate.pass ? 'pass' : 'fail'">
          <span class="rp-badge">{{ gate.pass ? 'PASS' : 'FAIL' }}</span>
          <span>{{ gate.name }}</span>
        </div>
      </div>
      <p class="rp-muted">
        部署包：{{ scenario.steps.migration.package_id }}@{{ scenario.steps.migration.version }}
        <code>{{ short(scenario.steps.migration.digest, 24) }}</code>
        ；双跑批次 {{ scenario.steps.dual_batch_no }}
        ；旧通道 {{ scenario.steps.legacy_risk_count }} 笔 / 新包 {{ scenario.steps.package_risk_count }} 笔风险。
      </p>
      <ul v-if="scenario.steps.negative_gate.tampered_errors?.length" class="rp-muted rp-small">
        <li v-for="e in scenario.steps.negative_gate.tampered_errors" :key="e">篡改反例被拦截：{{ e }}</li>
      </ul>
    </section>

    <!-- 规则包登记 -->
    <section class="rp-panel">
      <h3>已登记规则包（部署可核验、可回滚）</h3>
      <div class="table-scroll">
        <table class="data-table" data-testid="package-table">
          <thead>
            <tr>
              <th>ID</th><th>包 / 版本</th><th>摘要（可复核）</th><th>规则/启用</th>
              <th>状态</th><th>来源</th><th>登记时间</th><th>操作</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="p in ov?.packages ?? []" :key="p.id" :data-testid="`package-row-${p.id}`">
              <td>{{ p.id }}</td>
              <td>{{ p.package_id }}<br /><span class="rp-muted">v{{ p.version }}</span></td>
              <td class="rp-mono rp-small">{{ short(p.digest, 20) }}</td>
              <td>{{ p.rule_count }} / {{ p.enabled_count }}</td>
              <td>
                <span class="rp-status" :class="`st-${p.status}`">{{ statusLabel(p.status) }}</span>
                <span v-if="!p.verify_valid" class="rp-badge fail">核验失败</span>
              </td>
              <td>{{ sourceLabel(p.source) }}</td>
              <td class="rp-small">{{ p.created_at }}</td>
              <td class="row-actions">
                <button
                  v-if="p.status !== 'active' && p.verify_valid && p.status !== 'rejected'"
                  class="link" type="button" :data-testid="`activate-${p.id}`"
                  @click="activateRow(p.id)"
                >激活</button>
                <span v-else-if="p.status === 'active'" class="rp-muted">生效中</span>
                <span v-else class="rp-muted">不可用</span>
              </td>
            </tr>
            <tr v-if="!ov?.packages?.length">
              <td colspan="8" class="empty-state">尚未登记规则包；可先「从旧定义迁移登记」或执行一键演练。</td>
            </tr>
          </tbody>
        </table>
      </div>
      <p class="rp-muted rp-small">
        旧定义兜底版本：{{ ov?.legacy.version_ref.label }}（摘要 {{ short(ov?.legacy.version_ref.digest, 20) }}）；
        迁移携带的停用决定：<code>{{ (ov?.legacy.disabled_codes ?? []).join('、') || '无' }}</code>。
      </p>
    </section>

    <!-- 等价核验 -->
    <section v-if="eq" class="rp-panel" data-testid="equivalence-panel">
      <h3>法务同一份示例数据 · 上线前后命中核验</h3>
      <div class="rp-gate-grid">
        <div class="rp-gate" :class="eq.gate_passed ? 'pass' : 'fail'">
          <span class="rp-badge">{{ eq.gate_passed ? 'PASS' : 'FAIL' }}</span>
          <span>冻结旧定义 vs 新包（仅允许 R008 停用差异）</span>
        </div>
        <div class="rp-gate" :class="eq.operational_gate_passed ? 'pass' : 'fail'">
          <span class="rp-badge">{{ eq.operational_gate_passed ? 'PASS' : 'FAIL' }}</span>
          <span>旧运行状态视图（R008 已停用）严格逐字段等价</span>
        </div>
      </div>
      <p class="rp-muted rp-small">
        旧版本：{{ eq.legacy_ref.label }} ｜ 新包：{{ eq.package_ref.label }} ｜ 条款 {{ eq.clause_count }} 条 ｜
        同编号命中字段一致 {{ eq.frozen_view.preserved_hit_count }} 处 ｜
        预期停用差异 {{ eq.frozen_view.expected_decision_deltas.length }} 处 ｜
        非预期漂移 {{ eq.frozen_view.drifted_rules.length }} 处
      </p>
      <div class="table-scroll">
        <table class="data-table" data-testid="equivalence-table">
          <thead>
            <tr><th>示例条款</th><th>旧定义命中</th><th>新包命中</th><th>差异与归因</th><th>字段核验</th></tr>
          </thead>
          <tbody>
            <tr v-for="c in eq.frozen_view.clauses" :key="c.clause_title">
              <td>{{ c.clause_title }}</td>
              <td><code v-for="code in c.legacy_codes" :key="code" class="rp-code">{{ code }}</code></td>
              <td><code v-for="code in c.package_codes" :key="code" class="rp-code">{{ code }}</code></td>
              <td>
                <span v-for="d in eq.frozen_view.expected_decision_deltas.filter((x: any) => x.clause_title === c.clause_title)" :key="d.code" class="rp-badge warn">
                  {{ d.code }} 随停用决定迁移
                </span>
                <span v-for="d in eq.frozen_view.unexpected_deltas.filter((x: any) => x.clause_title === c.clause_title)" :key="d.code" class="rp-badge fail">
                  {{ d.code }} 非预期缺失
                </span>
                <span v-for="h in eq.frozen_view.only_package_hits.filter((x: any) => x.clause_title === c.clause_title)" :key="h.code" class="rp-badge fail">
                  {{ h.code }} 新包新增
                </span>
                <span v-if="c.equivalent && !c.only_legacy_codes.length" class="ok-text">完全一致</span>
              </td>
              <td>
                <span v-if="c.preserved_rules.length === 0" class="rp-muted">—</span>
                <span v-for="p in c.preserved_rules" :key="p.code" :class="p.preserved ? 'ok-text' : 'error-text'">
                  {{ p.code }}{{ p.preserved ? '✓' : '✗' }}
                </span>
              </td>
            </tr>
          </tbody>
        </table>
      </div>
    </section>

    <!-- 双跑结果 -->
    <section v-if="dual" class="rp-panel" data-testid="dual-panel">
      <h3>新旧双跑 · 两个结果分别登记风险（批次 {{ dual.batch.batch_no }}）</h3>
      <div class="rp-run-grid">
        <article class="analysis-card">
          <h4>① 旧定义扫描（保留在线）</h4>
          <p class="rp-mono rp-small">{{ dual.legacy_run.version_ref.label }}</p>
          <p>条款 {{ dual.legacy_run.clause_count }} ｜ 命中 <strong>{{ dual.legacy_run.finding_count }}</strong> ｜ 登记风险 {{ dual.legacy_risk_ids.length }} 笔</p>
          <p class="rp-muted rp-small">风险编号：{{ dual.legacy_risk_ids.join(', ') }}</p>
        </article>
        <article class="analysis-card">
          <h4>② 新版规则包扫描</h4>
          <p class="rp-mono rp-small">{{ dual.package_run.version_ref.label }}</p>
          <p>条款 {{ dual.package_run.clause_count }} ｜ 命中 <strong>{{ dual.package_run.finding_count }}</strong> ｜ 登记风险 {{ dual.package_risk_ids.length }} 笔</p>
          <p class="rp-muted rp-small">风险编号：{{ dual.package_risk_ids.join(', ') }}</p>
        </article>
      </div>
      <p class="rp-muted rp-small">
        比对：同编号保留 {{ dual.comparison.preserved_hit_count }} 处；
        预期停用差异：{{ dual.comparison.expected_decision_deltas.map((d: any) => `${d.code}@${d.clause_title}`).join('；') || '无' }}；
        非预期漂移 {{ dual.comparison.drifted_rules.length }} 处；
        迁移等价结论：<strong :class="dual.comparison.migration_equivalent ? 'ok-text' : 'error-text'">
          {{ dual.comparison.migration_equivalent ? '通过' : '未通过' }}
        </strong>
      </p>
    </section>

    <!-- 重放审计 -->
    <section v-if="audit" class="rp-panel" data-testid="audit-panel">
      <h3>重放审计：每笔实际采用的整套定义与旧风险可重放性</h3>
      <div class="stat-row">
        <article class="stat-card"><span class="stat-label">整体可重放</span>
          <strong class="stat-value" :class="audit.overall_replayable ? 'ok-text' : 'error-text'">
            {{ audit.overall_replayable ? '是' : '否' }}
          </strong>
        </article>
        <article class="stat-card"><span class="stat-label">版本集合</span><strong class="stat-value">{{ audit.summary.version_set_count }}</strong></article>
        <article class="stat-card"><span class="stat-label">运行复算不一致</span><strong class="stat-value">{{ audit.summary.run_replay_mismatches }}</strong></article>
        <article class="stat-card"><span class="stat-label">旧证据缺失（已识别）</span><strong class="stat-value warn-text">{{ audit.summary.legacy_evidence_gaps }}</strong></article>
        <article class="stat-card"><span class="stat-label">版本冲突</span><strong class="stat-value" :class="audit.summary.conflict_count ? 'warn-text' : 'ok-text'">{{ audit.summary.conflict_count }}</strong></article>
      </div>

      <h4>实际采用的版本集合</h4>
      <div class="table-scroll">
        <table class="data-table" data-testid="version-sets-table">
          <thead><tr><th>版本</th><th>类型</th><th>规则/启用</th><th>定义可用</th><th>可重放</th><th>使用位置（运行/报告/风险）</th></tr></thead>
          <tbody>
            <tr v-for="v in audit.version_sets" :key="v.key">
              <td class="rp-mono rp-small">{{ v.label }}</td>
              <td>{{ v.kind }}</td>
              <td>{{ v.rule_count ?? '—' }} / {{ v.enabled_count ?? '—' }}</td>
              <td>{{ v.definitions_available ? '是' : '否' }}</td>
              <td><span :class="v.replayable ? 'ok-text' : 'error-text'">{{ v.replayable ? '可重放' : (v.error || '不可重放') }}</span></td>
              <td class="rp-small">
                运行 {{ v.used_by.runs.join(',') || '—' }} ｜
                报告 {{ v.used_by.reports.join(',') || '—' }} ｜
                风险 {{ v.used_by.risks.length }} 笔
              </td>
            </tr>
          </tbody>
        </table>
      </div>

      <h4 v-if="audit.conflicts?.length">版本冲突（旧版在扫任务 vs 新包停用决定）</h4>
      <div class="table-scroll" v-if="audit.conflicts?.length">
        <table class="data-table" data-testid="conflicts-table">
          <thead><tr><th>规则</th><th>旧版本</th><th>当前包</th><th>说明</th><th>受影响记录</th></tr></thead>
          <tbody>
            <tr v-for="(c, i) in audit.conflicts" :key="i">
              <td><code class="rp-code">{{ c.code }}</code></td>
              <td class="rp-small">{{ c.legacy_version }}</td>
              <td class="rp-small">{{ c.active_package }}<br /><code>{{ short(c.active_digest, 16) }}</code></td>
              <td class="rp-small">{{ c.detail }}</td>
              <td class="rp-small">运行 {{ c.affected.runs.join(',') || '—' }}；报告 {{ c.affected.reports.join(',') || '—' }}；风险 {{ c.affected.risks.length }} 笔</td>
            </tr>
          </tbody>
        </table>
      </div>

      <h4>缺失版本证据的旧风险（仅能追溯旧编号，不补造证据）</h4>
      <div class="table-scroll">
        <table class="data-table" data-testid="legacy-gaps-table">
          <thead><tr><th>风险ID</th><th>登记编号</th><th>风险类型</th><th>等级</th><th>追溯旧编号</th><th>定义级重放</th><th>证据状态</th></tr></thead>
          <tbody>
            <tr v-for="r in legacyGapRisks" :key="r.risk_id">
              <td>{{ r.risk_id }}</td>
              <td>{{ r.登记编号 }}</td>
              <td>{{ r.风险类型 }}</td>
              <td>{{ r.severity }}</td>
              <td><code class="rp-code">{{ r.traceable_legacy_code || r.code || '无法映射' }}</code></td>
              <td><span :class="r.replayable ? 'ok-text' : 'error-text'">{{ r.replayable ? '可重放' : '不可重放' }}</span></td>
              <td><span class="rp-badge warn">缺失摘要证据</span></td>
            </tr>
            <tr v-if="!legacyGapRisks.length"><td colspan="7" class="empty-state">没有缺失版本证据的旧风险。</td></tr>
          </tbody>
        </table>
      </div>
    </section>

    <footer class="page-foot">
      <span>规则包格式 contract-review.rule-package/1 ｜ 证据算法 sha256:canonical-json</span>
      <span v-if="busy">正在执行：{{ busy }}…</span>
    </footer>
  </section>
</template>

<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'

import { rpApi } from '@/api/rule-package'

const ov = ref<Record<string, any> | null>(null)
const eq = ref<Record<string, any> | null>(null)
const dual = ref<Record<string, any> | null>(null)
const audit = ref<Record<string, any> | null>(null)
const scenario = ref<Record<string, any> | null>(null)
const busy = ref('')
const error = ref('')
const notice = ref('')

const legacyGapRisks = computed<any[]>(() =>
  (audit.value?.risks ?? []).filter((r: any) => r.evidence_status === 'missing_version_evidence'),
)

const scenarioGates = computed(() => {
  const s = scenario.value?.steps
  if (!s) return []
  const regs = scenario.value?.formal_registrations ?? []
  return [
    { name: '迁移包核验通过', pass: !!s.migration?.verification_valid },
    { name: '篡改包被核验闸门拒绝', pass: !!s.negative_gate?.tampered_package_rejected },
    { name: '冻结视图等价（仅 R008 停用差异）', pass: !!s.equivalence_gate_passed },
    { name: '运行状态视图严格等价', pass: !!s.operational_equivalence_gate_passed },
    { name: '双跑审计可重放', pass: !!s.audit_overall_replayable },
    { name: `风险登记证据核对通过（${regs.filter((r: any) => r.ok).length}/${regs.length}）`, pass: regs.length > 0 && regs.every((r: any) => r.ok) },
  ]
})

function short(digest: string | undefined | null, len = 12): string {
  if (!digest) return '—'
  return String(digest).replace('sha256:', '').slice(0, len)
}

function statusLabel(status: string): string {
  return ({ active: '生效中', verified: '已核验待激活', superseded: '已被替代', rejected: '校验失败' } as Record<string, string>)[status] ?? status
}

function sourceLabel(source: string): string {
  return ({
    'legacy-migration': '旧定义迁移',
    'legacy-migration-artifact': '迁移制品',
    'cli-built-artifact': 'CLI 构建制品',
    upload: '外部上传',
  } as Record<string, string>)[source] ?? source
}

async function refresh() {
  ov.value = await rpApi.overview()
}

async function run(name: string, task: () => Promise<void>) {
  if (busy.value) return
  busy.value = name
  error.value = ''
  notice.value = ''
  try {
    await task()
    await refresh()
  } catch (e) {
    error.value = e instanceof Error ? e.message : '操作失败'
  } finally {
    busy.value = ''
  }
}

function migrate(activate: boolean) {
  void run(activate ? 'migrate-activate' : 'migrate', async () => {
    const res = await rpApi.migrate(activate)
    notice.value = res.message ?? '迁移完成'
  })
}

function checkEquivalence() {
  void run('equivalence', async () => {
    eq.value = await rpApi.equivalence()
  })
}

function runDual() {
  void run('dual', async () => {
    dual.value = await rpApi.dualRun()
    notice.value = `双跑批次 ${dual.value.batch.batch_no} 已完成，两个结果已分别登记`
  })
}

function runAudit() {
  void run('audit', async () => {
    const res = await rpApi.replayAudit()
    audit.value = res.audit
  })
}

function runScenario() {
  void run('scenario', async () => {
    scenario.value = await rpApi.cutoverScenario()
    eq.value = scenario.value.equivalence
    dual.value = scenario.value.dual_run
    audit.value = scenario.value.audit
    notice.value = '一键切换演练完成，全部闸门结果见上方面板'
  })
}

function activateRow(id: number) {
  void run(`activate-${id}`, async () => {
    const res = await rpApi.activate(id)
    notice.value = res.message ?? '已激活'
  })
}

function rollback() {
  void run('rollback', async () => {
    const res = await rpApi.rollback()
    notice.value = res.message ?? '已回滚'
  })
}

onMounted(() => {
  void refresh().catch((e) => {
    error.value = e instanceof Error ? e.message : '规则包总览读取失败'
  })
  rpApi.replayAudit().then((res) => {
    if (res.audit) audit.value = res.audit
  }).catch(() => undefined)
})
</script>

<style scoped>
.rp-actions { flex-wrap: wrap; justify-content: flex-end; gap: 8px; max-width: 640px; }
.rp-panel { background: #fff; border: 1px solid var(--border); border-radius: 10px; padding: 14px 16px; margin: 14px 0; }
.rp-panel h3 { margin: 0 0 10px; font-size: 15px; }
.rp-panel h4 { margin: 14px 0 8px; font-size: 13px; }
.rp-mono { font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace; }
.rp-small { font-size: 12px; color: var(--muted); }
.rp-muted { color: var(--muted); }
.ok-text { color: #15803d; font-weight: 600; }
.warn-text { color: #b45309; font-weight: 600; }
.rp-banner { background: #fef3f2; border: 1px solid #fecdca; padding: 10px 12px; border-radius: 8px; }
.rp-notice { background: #ecfdf3; border: 1px solid #abefc6; color: #067647; padding: 10px 12px; border-radius: 8px; font-size: 13px; }
.rp-badge { display: inline-block; font-size: 11px; font-weight: 700; border-radius: 4px; padding: 1px 6px; margin: 1px 2px; background: #e5e7eb; color: #374151; }
.rp-badge.pass, .rp-gate.pass .rp-badge { background: #dcfae6; color: #067647; }
.rp-badge.fail, .rp-gate.fail .rp-badge { background: #fee4e2; color: #b42318; }
.rp-badge.warn { background: #fef0c7; color: #b54708; }
.rp-status { font-size: 12px; padding: 2px 8px; border-radius: 999px; background: #eef2f7; }
.rp-status.st-active { background: #dcfae6; color: #067647; }
.rp-status.st-verified { background: #e0ecff; color: #1849a9; }
.rp-status.st-superseded { background: #f2f4f7; color: #475467; }
.rp-status.st-rejected { background: #fee4e2; color: #b42318; }
.rp-code { background: #f2f4f7; border-radius: 4px; padding: 0 4px; margin: 0 2px; font-size: 12px; color: #1d4e89; white-space: nowrap; }
.rp-gate-grid { display: flex; flex-wrap: wrap; gap: 8px; margin-bottom: 10px; }
.rp-gate { display: flex; align-items: center; gap: 8px; border: 1px solid var(--border); border-radius: 8px; padding: 8px 12px; font-size: 13px; background: #fafbfc; }
.rp-gate.pass { border-color: #abefc6; background: #f6fef9; }
.rp-gate.fail { border-color: #fecdca; background: #fef3f2; }
.rp-run-grid { display: grid; grid-template-columns: 1fr 1fr; gap: 12px; margin-bottom: 8px; }
.rp-run-grid .analysis-card h4 { margin-top: 0; }
@media (max-width: 900px) { .rp-run-grid { grid-template-columns: 1fr; } .rp-actions { max-width: none; } }
</style>
