<template>
  <section class="page" data-testid="migration-console">
    <header class="page-head">
      <div>
        <h2>质量评分单位迁移控制台</h2>
        <p class="page-desc">
          小数字符串 / 百分数迁移到带单位数值指标；新旧列双写，支持部署切换与模拟回滚。
        </p>
      </div>
      <div class="page-actions">
        <button class="btn" data-testid="bootstrap" type="button" @click="bootstrap">写入演练数据</button>
        <button class="btn primary" data-testid="migrate" type="button" @click="migrateAll">执行存量迁移</button>
      </div>
    </header>

    <div class="stat-row">
      <article class="stat-card">
        <span class="stat-label">当前部署模式</span>
        <strong class="stat-value" data-testid="current-mode">{{ mode }}</strong>
      </article>
      <article class="stat-card">
        <span class="stat-label">迁移成功 / 失败</span>
        <strong class="stat-value">{{ summary?.migrated ?? '—' }} / {{ summary?.failed ?? '—' }}</strong>
      </article>
      <article class="stat-card">
        <span class="stat-label">重复回填跳过</span>
        <strong class="stat-value">{{ summary?.skipped_already ?? '—' }}</strong>
      </article>
    </div>

    <div class="page-actions console-block">
      <button class="btn" data-testid="cutover" type="button" @click="cutover">切换到带单位指标（v2）</button>
      <button class="btn ghost" data-testid="rollback" type="button" @click="rollback">模拟回滚旧版（v1）</button>
      <span class="status-legend">模式切换全程留痕，旧列与新列始终双写。</span>
    </div>

    <h3>迁移审计（失败保留原值与原因，重复回填只确认一笔）</h3>
    <table class="data-table">
      <thead>
        <tr>
          <th>报告ID</th>
          <th>原始评分</th>
          <th>迁移状态</th>
          <th>原单位</th>
          <th>规范化值</th>
          <th>回填次数</th>
          <th>失败原因</th>
        </tr>
      </thead>
      <tbody>
        <tr v-for="audit in audits" :key="audit.report_id" :data-status="audit.status">
          <td>{{ audit.report_id }}</td>
          <td>{{ audit.raw_value }}</td>
          <td>{{ audit.status }}</td>
          <td>{{ audit.source_unit ?? '—' }}</td>
          <td>{{ audit.canonical_value ?? '—' }}</td>
          <td>{{ audit.attempts }}</td>
          <td>{{ audit.reason ?? '—' }}</td>
        </tr>
        <tr v-if="!audits.length">
          <td colspan="7" class="empty-state">尚未执行迁移</td>
        </tr>
      </tbody>
    </table>

    <h3>报告查询与更正（带单位提交 / 旧读入口字符串受理）</h3>
    <form class="filter-bar" @submit.prevent="openReport">
      <label class="filter-item">
        <span>报告ID</span>
        <input v-model="reportId" data-testid="report-id" required />
      </label>
      <button class="btn" type="submit">按原编号打开报告</button>
    </form>

    <div v-if="report" class="console-block report-card" data-testid="report-card">
      <p><b>读入口：</b>{{ report.reader }}　<b>原报告保留：</b>{{ report.原始报告保留 ? '是' : '否' }}</p>
      <p><b>原始评分原值：</b>{{ report.原始评分原值 }}　<b>迁移状态：</b>{{ report.迁移状态 ?? '—' }}</p>
      <template v-if="report.reader === 'v2'">
        <p>
          <b>规范化数值：</b>{{ report.normalized_metric?.value }} {{ report.normalized_metric?.unit }}
          　<b>原单位：</b>{{ report.source_unit ?? '—' }}
          　<b>按原单位展示：</b>{{ report.display_by_source_unit ?? '—' }}
          　<b>百分数视图：</b>{{ report.percent_view ?? '—' }}
        </p>
        <p class="status-legend">{{ report.rollback?.detail }}</p>
      </template>
      <template v-else>
        <p><b>旧版读取字段：</b>{{ report.legacy_score_value }}</p>
        <p class="status-legend">{{ report.legacy_usage?.detail }}</p>
      </template>
    </div>

    <div class="console-block">
      <h4>新版应用更正（显式带单位）</h4>
      <form class="filter-bar" @submit.prevent="submitV2">
        <input v-model="v2Form.value" data-testid="v2-value" placeholder="数值，如 88" required />
        <select v-model="v2Form.unit" data-testid="v2-unit">
          <option value="percent">percent（%）</option>
          <option value="ratio">ratio（0~1）</option>
        </select>
        <button class="btn primary" type="submit">提交 v2 更正</button>
      </form>

      <h4>旧读入口更正（旧字符串，受理即显式解析）</h4>
      <form class="filter-bar" @submit.prevent="submitLegacy">
        <input v-model="legacyRaw" data-testid="legacy-raw" placeholder="如 88% 或 0.88" required />
        <button class="btn" type="submit">旧读入口受理</button>
      </form>
      <p v-if="lastReceipt" class="report-card" data-testid="last-receipt">
        回执 {{ lastReceipt.receipt_no ?? '（未受理）' }}：
        受理方={{ lastReceipt.accepted_by }}，模式={{ lastReceipt.mode_when_received }}，
        解析={{ lastReceipt.interpreted_metric?.value }}{{ lastReceipt.interpreted_metric?.unit }}，
        规范化={{ lastReceipt.normalized_metric?.value }}，
        回滚后可由旧版使用={{ lastReceipt.replayable_after_rollback }}，
        <template v-if="lastReceipt.reason">失败原因={{ lastReceipt.reason }}</template>
      </p>
    </div>

    <div class="console-block">
      <h4>按原报告 + 当时单位查询</h4>
      <form class="filter-bar" @submit.prevent="queryByUnit('percent')">
        <button class="btn" type="submit">按 percent 查询当前评分</button>
      </form>
      <form class="filter-bar" @submit.prevent="queryByUnit('ratio')">
        <button class="btn" type="submit">按 ratio 查询当前评分</button>
      </form>
      <p v-if="unitResult" class="report-card" data-testid="unit-result">{{ unitResult }}</p>
    </div>

    <div class="console-block">
      <h4>看板边界检查（100% 满分不再越界）</h4>
      <form class="filter-bar" @submit.prevent="checkBoundary">
        <input v-model="boundaryValue" data-testid="boundary-value" placeholder="100" required />
        <select v-model="boundaryUnit" data-testid="boundary-unit">
          <option value="percent">percent</option>
          <option value="ratio">ratio</option>
        </select>
        <button class="btn primary" type="submit">按数值指标查边界</button>
      </form>
      <p v-if="boundaryNote" class="report-card" data-testid="boundary-note">{{ boundaryNote }}</p>
    </div>

    <footer class="page-foot">
      <span v-if="errorMessage" class="error-text">{{ errorMessage }}</span>
    </footer>
  </section>
</template>

<script setup lang="ts">
import { onMounted, reactive, ref } from 'vue'

import { migrationApi, type MigrationAudit, type Receipt, type ReportView } from '@/api/quality-migration'

const mode = ref('—')
const audits = ref<MigrationAudit[]>([])
const summary = ref<{ migrated: number; failed: number; skipped_already: number } | null>(null)
const reportId = ref('')
const report = ref<ReportView | null>(null)
const legacyRaw = ref('')
const boundaryValue = ref('100')
const boundaryUnit = ref('percent')
const boundaryNote = ref('')
const unitResult = ref('')
const errorMessage = ref('')
const lastReceipt = ref<Receipt | null>(null)
const v2Form = reactive({ value: '88', unit: 'percent' })

async function refreshState() {
  const state = await migrationApi.state()
  mode.value = state.mode
  const auditPayload = await migrationApi.audits()
  audits.value = auditPayload.items
}

async function bootstrap() {
  errorMessage.value = ''
  try {
    await migrationApi.bootstrap()
    await refreshState()
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '引导失败'
  }
}

async function migrateAll() {
  errorMessage.value = ''
  try {
    const payload = await migrationApi.migrateAll()
    summary.value = payload.summary
    await refreshState()
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '迁移失败'
  }
}

async function cutover() {
  await migrationApi.cutover('控制台切换到带单位指标')
  await refreshState()
}

async function rollback() {
  await migrationApi.rollback('控制台模拟回滚到旧版')
  await refreshState()
  if (report.value) await openReport()
}

async function openReport() {
  errorMessage.value = ''
  if (!reportId.value) return
  try {
    report.value = await migrationApi.openReport(Number(reportId.value))
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '报告读取失败'
  }
}

async function submitV2() {
  if (!reportId.value) return
  lastReceipt.value = await migrationApi.v2Correction(Number(reportId.value), v2Form.value, v2Form.unit)
  await openReport()
}

async function submitLegacy() {
  if (!reportId.value || !legacyRaw.value) return
  lastReceipt.value = await migrationApi.legacyCorrection(Number(reportId.value), legacyRaw.value)
  await openReport()
}

async function queryByUnit(unit: string) {
  if (!reportId.value) return
  const result = await migrationApi.byUnit(Number(reportId.value), unit)
  unitResult.value = result.ok
    ? `${unit} 口径当前评分：${result.display}（数值 ${result.metric?.value}）`
    : result.message ?? '查询失败'
}

async function checkBoundary() {
  const result = await migrationApi.boundary(boundaryValue.value, boundaryUnit.value)
  if (!result.count) {
    boundaryNote.value = '未匹配到该数值的快照'
    return
  }
  const first = result.items[0] as { 实体编码: string; status: string; 质量评分告警: boolean; 质量评分展示: string }
  boundaryNote.value =
    `命中 ${result.count} 条：实体 ${first.实体编码}，展示 ${first.质量评分展示}，` +
    `看板状态=${first.status}，评分告警=${first.质量评分告警 ? '是' : '否'}。${result.note}`
}

onMounted(refreshState)
</script>
