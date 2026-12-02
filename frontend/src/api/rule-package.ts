/** 规则包迁移核验专用接口封装。 */
import { request } from './client'

async function rpRequest<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await request(path, init)
  const text = await response.text()
  const data = text ? (JSON.parse(text) as unknown) : null
  if (!response.ok) {
    const detail =
      (data as { detail?: unknown; message?: string } | null)?.detail ??
      (data as { message?: string } | null)?.message ??
      `接口返回 ${response.status}`
    throw new Error(typeof detail === 'string' ? detail : JSON.stringify(detail))
  }
  return data as T
}

const post = (path: string, body?: unknown) =>
  rpRequest<Record<string, any>>(path, {
    method: 'POST',
    body: JSON.stringify(body ?? {}),
  })

export const rpApi = {
  overview: () => rpRequest<Record<string, any>>('/api/rule-packages'),
  migrate: (activate: boolean) =>
    post('/api/rule-packages/migrate', { activate, version: '2.0.0' }),
  equivalence: () => post('/api/rule-packages/equivalence'),
  dualRun: () => post('/api/rule-packages/dual-run'),
  replayAudit: () => post('/api/rule-packages/replay-audit'),
  cutoverScenario: () => post('/api/rule-packages/cutover-scenario', { activate: true }),
  activate: (id: number) => post(`/api/rule-packages/${id}/activate`),
  rollback: () => post('/api/rule-packages/rollback'),
  scanLegacy: (text: string) =>
    post('/api/rule-packages/scan-legacy', { text, contract_name: '前端旧定义试扫' }),
  scanPackage: (text: string, packageId?: number) =>
    post('/api/rule-packages/scan-package', {
      text,
      package_id: packageId ?? null,
      contract_name: '前端规则包试扫',
    }),
}
