/** 质量评分单位迁移控制台接口：迁移、切换/回滚、双方更正、按单位查询、看板边界。 */
import { request } from './client'

const BASE = '/api/quality-migration'

async function postJson<T>(path: string, payload: Record<string, unknown> = {}): Promise<T> {
  const response = await request(`${BASE}${path}`, {
    method: 'POST',
    body: JSON.stringify(payload),
  })
  return (await response.json()) as T
}

async function getJson<T>(path: string): Promise<T> {
  const response = await request(`${BASE}${path}`)
  return (await response.json()) as T
}

export type Metric = { value: string; unit: string }

export type MigrationAudit = {
  report_id: number
  raw_value: string
  status: string
  source_unit: string | null
  canonical_value: string | null
  reason: string | null
  attempts: number
}

export type ReportView = {
  ok: boolean
  report_id: number
  reader: string
  原始报告保留: boolean
  原始评分原值: string
  迁移状态?: string
  source_unit?: string
  normalized_metric?: Metric
  display_by_source_unit?: string
  percent_view?: string
  legacy_score_value?: string
  data_usable_by_legacy?: boolean
  legacy_usage?: { usable: boolean; detail: string; original_unit: string | null }
  rollback?: { can_legacy_app_use: boolean; detail: string }
}

export type Receipt = {
  ok: boolean
  accepted: boolean
  receipt_no?: string
  report_id: number
  correction_seq?: number
  supersedes_seq?: number | null
  accepted_by?: string
  mode_when_received?: string
  raw_payload?: string
  interpreted_metric?: Metric
  normalized_metric?: Metric
  legacy_field_written?: string
  replayable_after_rollback?: boolean
  legacy_compatible?: boolean
  reason?: string
}

export const migrationApi = {
  bootstrap: () => postJson<{ report_ids: Record<string, number> }>('/scenario/bootstrap'),
  state: () => getJson<{ mode: string; history: { at: string; mode: string; reason: string }[] }>('/state'),
  migrateAll: () => postJson<{ summary: { migrated: number; failed: number; skipped_already: number; audits: MigrationAudit[] } }>('/migrate'),
  audits: () => getJson<{ items: MigrationAudit[]; total: number }>('/audits'),
  cutover: (reason: string) => postJson<{ mode: string }>('/cutover', { reason }),
  rollback: (reason: string) => postJson<{ mode: string }>('/rollback', { reason }),
  openReport: (id: number) => getJson<ReportView>(`/reports/${id}`),
  byUnit: (id: number, unit: string) =>
    postJson<{ ok: boolean; display?: string; metric?: Metric; message?: string }>('/reports/by-unit', { report_id: id, unit }),
  v2Correction: (id: number, value: string, unit: string) =>
    postJson<Receipt>('/corrections/v2', { report_id: id, value, unit }),
  legacyCorrection: (id: number, raw: string) =>
    postJson<Receipt>('/corrections/legacy', { report_id: id, raw }),
  boundary: (value: string, unit: string) =>
    postJson<{ count: number; items: Record<string, unknown>[]; note: string }>('/dashboard/boundary', { value, unit }),
}
