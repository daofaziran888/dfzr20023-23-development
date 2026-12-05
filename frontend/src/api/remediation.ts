/** 整改闭环（东区 E5 / P1 / P2）前端接口封装。 */
import { request } from './client'

export interface Gate {
  point_code: string
  point_name?: string
  status: string
  has_evidence: boolean
  evidence_no?: string | null
  content_hash?: string | null
  first_accepted_at?: string | null
  sign_verified: boolean
  signature_valid: boolean
  verification_id?: string | null
  conclusion_done: boolean
  conclusion_result?: string | null
  concluded_by?: string | null
  concluded_at?: string | null
  missing: string[]
  ready_for_closure: boolean
  responsible?: string
  next_task_id?: string | null
  return_to: string
}

export interface UploadAttempt {
  seq: number
  at: string
  actor?: string
  channel?: string
  status: string
  detail?: string
  interrupted?: boolean
}

export interface Verification {
  verification_id: string
  case_code: string
  point_code: string
  evidence_no: string
  channel: string
  verifier?: string
  terminal_id?: string | null
  operator?: string
  algorithm: string
  manifest: string
  signature: string
  status: string
  valid: boolean
  mode?: string
  signed_at?: string
  verified_at?: string
  result?: string
}

export interface EvidenceView {
  evidence_no: string
  case_code: string
  assessment_code?: string
  point_code: string
  file_name: string
  content_type: string
  content_hash: string
  size: number
  operator: string
  source: string
  note?: string
  idempotency_key?: string | null
  first_accepted_at: string
  accepted_at: string
  upload_attempts: UploadAttempt[]
  has_photo: boolean
  photo_url: string
  signature_valid: boolean
  sign_status: string
  latest_verification?: Verification | null
  verifications?: Verification[]
}

export interface PointView {
  point_code: string
  point_name: string
  requirement: string
  responsible: string
  role?: string
  status: string
  evidence_nos: string[]
  verification_ids: string[]
  conclusion_result: string | null
  conclusion: string | null
  concluded_by: string | null
  concluded_at: string | null
  gate: Gate
  evidence: EvidenceView[]
  tasks: TaskItem[]
}

export interface TaskItem {
  task_id: string
  case_code: string
  point_code?: string | null
  kind: string
  title: string
  assignee?: string | null
  role?: string
  candidates?: string[]
  terminal_id?: string
  status: string
  created_at?: string
  completed_at?: string | null
  claimed_at?: string
  verification_id?: string
  blocked_by?: string[]
  due?: string
}

export interface ReceiptProof {
  point_code: string
  point_name?: string
  evidence_no: string
  verification_id: string
  signature: string
  algorithm?: string
  signature_valid: boolean
  conclusion_by?: string | null
  concluded_at?: string | null
  conclusion?: string | null
  requirement?: string
}

export interface Receipt {
  receipt_no: string
  title: string
  case_code: string
  case_no?: string
  acceptance_form_no?: string
  issued_at: string
  issuer: string
  issuer_role?: string
  audit_check_id?: number | string
  point_proofs: ReceiptProof[]
  status: string
  manifest?: string
  signature: string
  algorithm?: string
  signature_valid: boolean
  note?: string
}

export interface CaseDetail {
  ok: boolean
  case: CaseData
}

export interface CaseData {
  id: number
  case_code: string
  case_no: string
  acceptance_form_no: string
  title: string
  zone: string
  team: string
  team_leader?: string
  assessment_code: string
  env_assess_id: number
  audit_check_id: number
  inspection_lead: string
  compliance_officer: string
  offline_terminal_id: string
  offline_terminal_operator: string
  compliance_successor: string
  status: string
  created_at: string
  updated_at: string
  points: PointView[]
  evidence: EvidenceView[]
  verifications: Verification[]
  tasks: TaskItem[]
  close_requests: Record<string, unknown>[]
  events: { seq: number; at: string; actor: string; type: string; message: string }[]
  receipt: Receipt | null
  gate: {
    all_points_ready: boolean
    points_total: number
    points_ready: number
    points: Gate[]
    unfinished_points: Gate[]
    ready_for_receipt: boolean
    receipt_issued: boolean
  }
  remaining_actors: RemainingActor[]
  return_to: string
  application_path: string
  compliance_check_path: string
  application: Record<string, unknown> | null
  compliance: Record<string, unknown> | null
}

export interface RemainingActor {
  point_code?: string | null
  action: string
  actor: string
  role?: string
  task_id: string
  channel?: string
  candidates?: string[]
  unclaimed?: boolean
  blocked_by?: string[]
}

export interface BoardData {
  ok: boolean
  board: {
    cases: number
    points_total: number
    points_ready: number
    open_tasks: number
    unclaimed_verify_tasks: number
    receipts_issued: number
  }
  cases: { case_code: string; title: string; team: string; status: string; gate: CaseData['gate']; receipt_no?: string | null }[]
  tasks: TaskItem[]
  open_tasks: TaskItem[]
  remaining_actors: RemainingActor[]
  who_still_needs_action: { who: string; point_code?: string | null; action: string; task_id: string; channel?: string; unclaimed?: boolean }[]
}

export interface ActionEnvelope {
  ok: boolean
  message: string
  [key: string]: unknown
}

async function getJson<T>(path: string): Promise<T> {
  const response = await request(path)
  if (!response.ok) {
    let detail = `接口返回 ${response.status}`
    try {
      const body = await response.json()
      if (body?.detail) detail = String(body.detail)
      if (body?.message) detail = String(body.message)
    } catch {
      /* ignore */
    }
    throw new Error(detail)
  }
  return (await response.json()) as T
}

async function postJson<T>(path: string, body: unknown = {}): Promise<T> {
  const response = await request(path, { method: 'POST', body: JSON.stringify(body) })
  const data = (await response.json()) as T & { detail?: string }
  if (!response.ok) throw new Error(data.detail ?? `接口返回 ${response.status}`)
  return data
}

export const remediationApi = {
  cases: () => getJson<{ ok: boolean; items: { case_code: string; title: string; status: string; points: unknown[] }[]; total: number }>('/api/remediation/cases'),
  caseDetail: (ref: string) => getJson<CaseDetail>(`/api/remediation/cases/${encodeURIComponent(ref)}`),
  board: () => getJson<BoardData>('/api/remediation/board'),
  tasks: (caseCode = 'E5') => getJson<{ ok: boolean; items: TaskItem[]; total: number }>(`/api/remediation/tasks?case_code=${encodeURIComponent(caseCode)}`),
  complianceTodo: () => getJson<{ ok: boolean; items: Record<string, unknown>[]; total: number }>('/api/remediation/compliance-todo'),
  uploadEvidence: (caseRef: string, pointCode: string, body: Record<string, unknown>) =>
    postJson<ActionEnvelope & { evidence_no: string; duplicated: boolean; first_accepted_at: string; evidence: EvidenceView; point_gate: Gate }>(
      `/api/remediation/cases/${caseRef}/points/${pointCode}/evidence`, body),
  signPoint: (caseRef: string, pointCode: string, body: Record<string, unknown> = {}) =>
    postJson<ActionEnvelope & { verification: Verification; evidence: EvidenceView; point_gate: Gate }>(
      `/api/remediation/cases/${caseRef}/points/${pointCode}/verify`, body),
  submitConclusion: (caseRef: string, pointCode: string, body: Record<string, unknown>) =>
    postJson<ActionEnvelope & { point_gate: Gate; case_gate: CaseData['gate'] }>(
      `/api/remediation/cases/${caseRef}/points/${pointCode}/conclusion`, body),
  closeRequest: (caseRef: string, body: Record<string, unknown>) =>
    postJson<ActionEnvelope & { closable: boolean; return_to: string; unfinished_points: Gate[]; handoff: unknown[] }>(
      `/api/remediation/cases/${caseRef}/close-request`, body),
  issueReceipt: (caseRef: string, body: Record<string, unknown> = {}) =>
    postJson<ActionEnvelope & { receipt: Receipt; case: CaseData; audit?: Record<string, unknown> }>(
      `/api/remediation/cases/${caseRef}/receipt`, body),
  claimTask: (taskId: string, assignee: string) =>
    postJson<ActionEnvelope & { task: TaskItem }>(`/api/remediation/tasks/${taskId}/claim`, { assignee }),
  manifest: (evidenceNo: string) =>
    getJson<{ ok: boolean; evidence_no: string; manifest: string; algorithm: string }>(
      `/api/remediation/evidence/${encodeURIComponent(evidenceNo)}/manifest`),
  terminalBackfill: (terminalId: string, body: Record<string, unknown>) =>
    postJson<ActionEnvelope & { verification: Verification }>(
      `/api/remediation/terminals/${encodeURIComponent(terminalId)}/backfill`, body),
  auditAction: (auditId: number, body: Record<string, unknown>) =>
    postJson<{ ok: boolean; message: string; entry: Record<string, unknown> | null }>(
      `/api/audit_check/${auditId}/actions`, body),
}

/**
 * 离线复核终端演示密钥（与后端 REMEDIATION_SIGNING_KEY 默认值一致）。
 * 真实部署中终端持有独立预置密钥；这里用 WebCrypto 产出真实 HMAC-SHA256 签名，
 * 后端会重算并以恒定时间比对，伪造/错配签名会被拒绝。
 */
const OFFLINE_TERMINAL_KEY = 'e5-remediation-shared-key-2026-12'

export async function hmacSha256Hex(manifest: string): Promise<string> {
  const key = await crypto.subtle.importKey(
    'raw',
    new TextEncoder().encode(OFFLINE_TERMINAL_KEY),
    { name: 'HMAC', hash: 'SHA-256' },
    false,
    ['sign'],
  )
  const signature = await crypto.subtle.sign('HMAC', key, new TextEncoder().encode(manifest))
  return Array.from(new Uint8Array(signature))
    .map((byte) => byte.toString(16).padStart(2, '0'))
    .join('')
}

export function fileToBase64(file: File): Promise<string> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader()
    reader.onload = () => {
      const result = String(reader.result ?? '')
      const comma = result.indexOf(',')
      resolve(comma >= 0 ? result.slice(comma + 1) : result)
    }
    reader.onerror = () => reject(reader.error ?? new Error('照片读取失败'))
    reader.readAsDataURL(file)
  })
}
