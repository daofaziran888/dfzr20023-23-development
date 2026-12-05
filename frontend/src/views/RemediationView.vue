<template>
  <section class="remediation-page" data-testid="remediation-page">
    <header class="page-head">
      <div>
        <h2>整改闭环 · 现场验收联单</h2>
        <p class="page-desc">
          东区 E5 环境评估申请下 P1/P2 两个取样点：对照整改要求收证、真实验签、经办结论，
          合规凭两份验签点位证明签出整改闭环回执。
        </p>
      </div>
      <div class="page-actions">
        <button class="btn" data-testid="refresh" type="button" :disabled="loading" @click="reload">
          {{ loading ? '刷新中…' : '重新进入原申请 / 刷新' }}
        </button>
        <RouterLink class="btn ghost" to="/env_assess">环境评估原模块</RouterLink>
        <RouterLink class="btn ghost" to="/audit_check">合规检查模块</RouterLink>
      </div>
    </header>

    <p v-if="errorMessage" class="banner error" data-testid="page-error">{{ errorMessage }}</p>
    <p v-else-if="notice" class="banner ok" data-testid="page-notice">{{ notice }}</p>

    <div v-if="board" class="stat-row">
      <article class="stat-card"><span class="stat-label">整改案件</span><strong class="stat-value">{{ board.board.cases }}</strong></article>
      <article class="stat-card"><span class="stat-label">点位就绪</span><strong class="stat-value">{{ board.board.points_ready }}/{{ board.board.points_total }}</strong></article>
      <article class="stat-card"><span class="stat-label">未完成班组任务</span><strong class="stat-value">{{ board.board.open_tasks }}</strong></article>
      <article class="stat-card"><span class="stat-label">待领取验签</span><strong class="stat-value">{{ board.board.unclaimed_verify_tasks }}</strong></article>
      <article class="stat-card"><span class="stat-label">已签闭环回执</span><strong class="stat-value">{{ board.board.receipts_issued }}</strong></article>
    </div>

    <!-- 班组待办：谁还需操作 -->
    <section class="panel" data-testid="team-board">
      <div class="panel-head">
        <h3>班组待办 · 谁还需操作</h3>
        <span class="muted">断线后重新进入本页即接着处理原申请 E5</span>
      </div>
      <div v-if="board && board.who_still_needs_action.length" class="actor-list">
        <article v-for="(actor, idx) in board.who_still_needs_action" :key="`${actor.task_id}-${idx}`" class="actor-card"
                 :data-testid="`actor-${actor.task_id}`">
          <div class="actor-main">
            <span class="actor-point">{{ actor.point_code ?? '全案' }}</span>
            <div>
              <p class="actor-action">{{ actor.action }}</p>
              <p class="actor-who">经办人：<strong>{{ actor.who }}</strong></p>
            </div>
          </div>
          <span class="tag" :class="{ warn: actor.unclaimed }">{{ actor.channel ?? actor.task_id }}</span>
        </article>
      </div>
      <p v-else class="empty-state">所有操作均已完成。</p>

      <div class="table-scroll">
        <table class="data-table compact">
          <thead>
            <tr><th>任务号</th><th>点位</th><th>类型</th><th>事项</th><th>经办人</th><th>状态</th><th>操作</th></tr>
          </thead>
          <tbody>
            <tr v-for="task in board?.tasks ?? []" :key="task.task_id" :data-testid="`task-row-${task.task_id}`">
              <td>{{ task.task_id }}</td>
              <td>{{ task.point_code ?? '—' }}</td>
              <td>{{ task.kind }}</td>
              <td class="task-title">{{ task.title }}</td>
              <td>{{ task.assignee || '待领取 / 终端回填' }}</td>
              <td><span class="tag" :class="taskStatusClass(task.status)">{{ task.status }}</span></td>
              <td class="row-actions">
                <button v-if="task.status === '待领取' && task.kind === '验签'"
                        class="link" type="button" :data-testid="`claim-${task.task_id}`"
                        :disabled="busy === task.task_id" @click="claimTask(task)">
                  合规接班领取
                </button>
                <span v-else-if="task.status === '已完成' && task.verification_id" class="muted">{{ task.verification_id }}</span>
                <span v-else class="muted">—</span>
              </td>
            </tr>
          </tbody>
        </table>
      </div>
    </section>

    <div v-if="detail" class="case-wrap" :data-testid="`case-${detail.case_code}`">
      <!-- 原申请对照 -->
      <section class="panel" data-testid="original-application">
        <div class="panel-head">
          <div>
            <h3>{{ detail.title }}</h3>
            <p class="muted">
              案件代码 <strong>{{ detail.case_code }}</strong> ｜ 联单号 {{ detail.acceptance_form_no }}
              ｜ {{ detail.zone }} · {{ detail.team }}（班长 {{ detail.team_leader }}）
              ｜ 检查负责人 {{ detail.inspection_lead }} ｜ 合规人员 {{ detail.compliance_officer }}
            </p>
          </div>
          <span class="tag" :class="caseStatusClass(detail.status)" data-testid="case-status">{{ detail.status }}</span>
        </div>
        <dl v-if="detail.application" class="app-grid">
          <div><dt>评估日期</dt><dd>{{ str(detail.application['评估日期']) }}</dd></div>
          <div><dt>评估区域</dt><dd>{{ str(detail.application['评估区域']) }}</dd></div>
          <div><dt>评估指标</dt><dd>{{ str(detail.application['评估指标']) }}</dd></div>
          <div><dt>评估机构</dt><dd>{{ str(detail.application['评估机构']) }}</dd></div>
          <div class="span-2"><dt>评估结论</dt><dd>{{ str(detail.application['评估结论']) }}</dd></div>
          <div class="span-2 requirement"><dt>整改要求（对照基准）</dt><dd>{{ str(detail.application['整改要求']) }}</dd></div>
        </dl>
        <dl v-if="detail.compliance" class="app-grid">
          <div><dt>合规检查记录</dt><dd>#{{ detail.compliance['id'] }} · {{ str(detail.compliance['检查部门']) }}</dd></div>
          <div><dt>检查日期</dt><dd>{{ str(detail.compliance['检查日期']) }}</dd></div>
          <div><dt>检查记录状态</dt><dd>
            <span class="tag" :class="detail.compliance['status'] === '已确认' ? 'ok' : 'warn'">
              {{ str(detail.compliance['status']) }}
            </span>
            ｜ 闭环状态：{{ str(detail.compliance['闭环状态'] ?? '整改中') }}
          </dd></div>
          <div><dt>整改通知</dt><dd>{{ str(detail.compliance['整改通知']) }}</dd></div>
          <div class="span-2"><dt>检查结论</dt><dd>{{ str(detail.compliance['检查结论']) }}</dd></div>
        </dl>
      </section>

      <!-- 两个点位：同一列表展开收证与验签 -->
      <div class="points-grid">
        <article v-for="point in detail.points" :key="point.point_code"
                 class="panel point-card"
                 :id="`point-${point.point_code}`"
                 :class="{ highlight: highlightPoint === point.point_code }"
                 :data-testid="`point-${point.point_code}`">
          <div class="point-head">
            <div>
              <h3><span class="point-code">{{ point.point_code }}</span> {{ point.point_name }}</h3>
              <p class="muted">经办人：{{ point.responsible }}（{{ point.role }}）</p>
            </div>
            <span class="tag" :class="pointStatusClass(point.gate.status)" data-testid="point-status">{{ point.gate.status }}</span>
          </div>

          <p class="requirement-box"><strong>整改要求：</strong>{{ point.requirement }}</p>

          <ul class="gate-list" data-testid="gate-list">
            <li :class="{ done: point.gate.has_evidence }">
              <span class="gate-dot"></span>收证：
              <template v-if="point.gate.evidence_no">{{ point.gate.evidence_no }}（首次受理 {{ point.gate.first_accepted_at }}）</template>
              <template v-else>尚未收到现场证据</template>
            </li>
            <li :class="{ done: point.gate.sign_verified }">
              <span class="gate-dot"></span>验签：
              <template v-if="point.gate.sign_verified">
                真实 HMAC 校验通过（{{ point.gate.verification_id }}）
              </template>
              <template v-else>未验签（上传完成不代表验签）</template>
            </li>
            <li :class="{ done: point.gate.conclusion_done }">
              <span class="gate-dot"></span>经办结论：
              <template v-if="point.gate.conclusion_done">
                {{ point.concluded_by }} 于 {{ point.concluded_at }} 确认「{{ point.conclusion_result }}」
              </template>
              <template v-else>尚未出具经办结论</template>
            </li>
          </ul>

          <!-- 收证与验签展开区 -->
          <details class="expand-block" open data-testid="evidence-expand">
            <summary>展开收证与验签（{{ point.evidence.length }} 份证据）</summary>
            <div v-if="!point.evidence.length" class="empty-state">暂无证据，现场人员请先提交照片。</div>
            <article v-for="ev in point.evidence" :key="ev.evidence_no" class="evidence-card"
                     :data-testid="`evidence-${ev.evidence_no}`">
              <div class="evidence-media">
                <a :href="ev.photo_url" target="_blank" rel="noopener" :data-testid="`photo-link-${point.point_code}`">
                  <img v-if="ev.has_photo" :src="ev.photo_url" :alt="ev.file_name" class="photo-thumb"
                       :data-testid="`photo-${point.point_code}`" />
                  <div v-else class="photo-placeholder">无照片原件</div>
                </a>
              </div>
              <div class="evidence-meta">
                <p><strong>{{ ev.file_name }}</strong></p>
                <p class="mono">{{ ev.evidence_no }}</p>
                <p class="muted">内容哈希 {{ ev.content_hash.slice(0, 26) }}… ｜ {{ ev.size }} 字节 ｜ {{ ev.operator }} 提交</p>
                <p class="muted">第一次受理时间：<strong>{{ ev.first_accepted_at }}</strong> ｜ 提交记录 {{ ev.upload_attempts.length }} 次</p>
                <p v-if="ev.note" class="muted">备注：{{ ev.note }}</p>
                <div class="verify-line" :data-testid="`verify-result-${point.point_code}`">
                  <span class="tag" :class="ev.signature_valid ? 'ok' : (ev.sign_status === '验签失败' ? 'bad' : 'warn')">
                    验签状态：{{ ev.sign_status }}
                  </span>
                  <span v-if="ev.latest_verification" class="muted mono sig-text" :title="ev.latest_verification.signature">
                    {{ ev.latest_verification.channel }} ｜ {{ ev.latest_verification.algorithm }} ｜
                    {{ ev.latest_verification.signature.slice(0, 16) }}…
                  </span>
                </div>
                <details v-if="ev.verifications && ev.verifications.length" class="verify-details">
                  <summary>验签记录（{{ ev.verifications.length }}）</summary>
                  <div v-for="vf in ev.verifications" :key="vf.verification_id" class="vf-record">
                    <p class="mono">{{ vf.verification_id }} · {{ vf.channel }} · {{ vf.verified_at }}</p>
                    <p :class="vf.valid ? 'ok-text' : 'bad-text'">{{ vf.result }}</p>
                    <p class="mono sig-text">signature={{ vf.signature }}</p>
                  </div>
                </details>
              </div>
            </article>
          </details>

          <!-- 现场上传 -->
          <div class="action-block" data-testid="upload-block">
            <label class="field">
              <span>现场照片</span>
              <input type="file" accept="image/*" :data-testid="`file-${point.point_code}`"
                     @change="onPickFile(point.point_code, $event)" />
            </label>
            <label class="field inline">
              <span>经办人</span>
              <input v-model="forms[point.point_code].operator" :data-testid="`operator-${point.point_code}`" />
            </label>
            <div class="row-actions wrap">
              <button class="btn primary" type="button" :data-testid="`upload-${point.point_code}`"
                      :disabled="busy === `upload-${point.point_code}` || !forms[point.point_code].b64"
                      @click="uploadEvidence(point.point_code, false)">
                {{ busy === `upload-${point.point_code}` ? '提交中…' : '提交照片（收证）' }}
              </button>
              <button class="btn" type="button" :data-testid="`resubmit-${point.point_code}`"
                      :disabled="!forms[point.point_code].b64"
                      @click="uploadEvidence(point.point_code, true)">
                中断后重交同一份
              </button>
              <button class="btn" type="button" :data-testid="`verify-${point.point_code}`"
                      :disabled="busy === `verify-${point.point_code}` || !point.evidence.length"
                      @click="verifyOnline(point.point_code)">
                验收端异步出验签
              </button>
              <button class="btn" type="button" :data-testid="`terminal-${point.point_code}`"
                      :disabled="busy === `terminal-${point.point_code}` || !point.evidence.length"
                      @click="terminalVerify(point.point_code)">
                离线终端回填验签
              </button>
              <button v-if="verifyTask(point) && verifyTask(point)?.status === '待领取'"
                      class="btn ghost" type="button" :data-testid="`claim-${point.point_code}`"
                      :disabled="busy === `claim-${point.point_code}`"
                      @click="claimPointTask(point.point_code)">
                合规接班领取核验
              </button>
            </div>
          </div>

          <!-- 经办结论 -->
          <div class="action-block">
            <label class="field">
              <span>对照整改要求的经办结论</span>
              <textarea v-model="conclusions[point.point_code]" rows="2"
                        :placeholder="point.conclusion ?? '例如：已按整改要求完成，现场证据与要求一致，同意办结。'"
                        :data-testid="`conclusion-text-${point.point_code}`"></textarea>
            </label>
            <div class="row-actions wrap">
              <label class="field inline">
                <span>经办人</span>
                <input v-model="conclusionOperators[point.point_code]" />
              </label>
              <button class="btn primary" type="button" :data-testid="`conclusion-${point.point_code}`"
                      :disabled="busy === `conclusion-${point.point_code}` || !point.evidence.length"
                      @click="submitConclusion(point.point_code)">
                确认证据并出具经办结论
              </button>
            </div>
          </div>
        </article>
      </div>

      <!-- 检查负责人结案请求（竞态 / 先到） -->
      <section class="panel race-panel" data-testid="close-request-panel">
        <div class="panel-head">
          <h3>检查负责人提交结案请求</h3>
          <button class="btn" type="button" data-testid="close-request" :disabled="busy === 'close-request'"
                  @click="submitCloseRequest">
            {{ busy === 'close-request' ? '提交中…' : `以 ${detail.inspection_lead} 名义提交结案请求` }}
          </button>
        </div>
        <p class="muted">结案请求可能早于 P2 验签到达；系统先登记并核对各点真实完成情况，未完成则回到原申请交接。</p>
        <div v-if="closeResult" :class="['race-result', closeResult.closable ? 'ok' : 'warn']"
             data-testid="close-request-result">
          <p>{{ closeResult.message }}</p>
          <div v-if="!closeResult.closable" class="handoff">
            <p><strong>未完成点位与实际经办人：</strong></p>
            <ul>
              <li v-for="g in closeResult.unfinished_points" :key="g.point_code"
                  :data-testid="`handoff-${g.point_code}`">
                {{ g.point_code }}：缺 {{ g.missing.join(' / ') }} ｜ 责任人 {{ g.responsible }}
                <button class="link" type="button" :data-testid="`back-to-${g.point_code}`"
                        @click="jumpToPoint(g.point_code)">回到原申请处理 {{ g.point_code }} →</button>
              </li>
            </ul>
          </div>
        </div>
      </section>

      <!-- 合规办理结案 / 回执 -->
      <section class="panel compliance-panel" data-testid="compliance-close">
        <div class="panel-head">
          <div>
            <h3>合规检查记录 #{{ detail.audit_check_id }} 办理结案</h3>
            <p class="muted">合规人员须在检查记录上实际选择「办理结案」，系统用 P1、P2 两个验签后的点位证明签出整改闭环回执；
              任一点位未真实验签或无经办结论都会被拒绝，P1 证明不能顶替 P2。</p>
          </div>
          <button class="btn primary" type="button" data-testid="compliance-close-action"
                  :disabled="busy === 'compliance-close' || !!detail.receipt"
                  @click="complianceClose">
            {{ detail.receipt ? '已签出闭环回执' : (busy === 'compliance-close' ? '签出中…' : '办理结案并签回执') }}
          </button>
        </div>

        <article v-if="detail.receipt" class="receipt-card" data-testid="receipt-card">
          <div class="receipt-head">
            <h4>整改闭环回执 {{ detail.receipt.receipt_no }}</h4>
            <span class="tag ok" data-testid="receipt-valid">回执签名{{ detail.receipt.signature_valid ? '有效' : '无效' }}</span>
          </div>
          <p class="muted">签出时间 {{ detail.receipt.issued_at }} ｜ 签发人 {{ detail.receipt.issuer }}（{{ detail.receipt.issuer_role }}）
            ｜ 联单号 {{ detail.receipt.acceptance_form_no }}</p>
          <table class="data-table compact">
            <thead><tr><th>点位</th><th>证据号</th><th>验签记录</th><th>签名校验</th><th>经办结论</th></tr></thead>
            <tbody>
              <tr v-for="proof in detail.receipt.point_proofs" :key="proof.point_code"
                  :data-testid="`receipt-proof-${proof.point_code}`">
                <td>{{ proof.point_code }}</td>
                <td class="mono">{{ proof.evidence_no }}</td>
                <td class="mono">{{ proof.verification_id }}</td>
                <td><span class="tag" :class="proof.signature_valid ? 'ok' : 'bad'">{{ proof.signature_valid ? '真实验签通过' : '校验失败' }}</span></td>
                <td>{{ proof.conclusion_by }} · {{ proof.concluded_at }}</td>
              </tr>
            </tbody>
          </table>
          <p class="mono sig-text">回执签名：{{ detail.receipt.signature }}</p>
          <p class="ok-text">合规检查记录已凭本回执同步为「已确认 / 已闭环」，并离开合规待办。</p>
        </article>
      </section>

      <!-- 流转事件 -->
      <section class="panel">
        <div class="panel-head"><h3>原申请流转记录（断线续办依据）</h3></div>
        <ol class="event-list" data-testid="event-list">
          <li v-for="event in [...detail.events].reverse()" :key="event.seq">
            <span class="event-at">{{ event.at }}</span>
            <span class="tag">{{ event.type }}</span>
            <span>{{ event.actor }}：{{ event.message }}</span>
          </li>
        </ol>
      </section>
    </div>

    <div v-else-if="!loading" class="panel empty-state">未加载到整改案件。</div>
  </section>
</template>

<script setup lang="ts">
import { nextTick, onMounted, reactive, ref, watch } from 'vue'
import { RouterLink, useRoute, useRouter } from 'vue-router'

import {
  hmacSha256Hex,
  fileToBase64,
  remediationApi,
  type BoardData,
  type CaseData,
  type TaskItem,
} from '@/api/remediation'

const route = useRoute()
const router = useRouter()

const loading = ref(false)
const busy = ref('')
const errorMessage = ref('')
const notice = ref('')
const detail = ref<CaseData | null>(null)
const board = ref<BoardData | null>(null)
const closeResult = ref<{ ok: boolean; message: string; closable: boolean; unfinished_points: { point_code: string; missing: string[]; responsible?: string }[] } | null>(null)
const highlightPoint = ref<string | null>(null)

const forms = reactive<Record<string, { b64: string; fileName: string; operator: string }>>({
  P1: { b64: '', fileName: '', operator: '黄志强' },
  P2: { b64: '', fileName: '', operator: '黄志强' },
})
const conclusions = reactive<Record<string, string>>({ P1: '', P2: '' })
const conclusionOperators = reactive<Record<string, string>>({ P1: '黄志强', P2: '黄志强' })

function str(value: unknown): string {
  if (value === null || value === undefined || value === '') return '—'
  return String(value)
}

function pointStatusClass(status: string): string {
  if (status === '已办结') return 'ok'
  if (status === '整改未通过') return 'bad'
  if (status === '待验签') return 'warn'
  return 'muted-tag'
}

function caseStatusClass(status: string): string {
  if (status === '已结案') return 'ok'
  if (status === '待合规结案') return 'warn'
  return 'muted-tag'
}

function taskStatusClass(status: string): string {
  if (status === '已完成') return 'ok'
  if (status === '待领取' || status === '等待前置点位') return 'warn'
  if (status === '处理中') return 'info'
  return 'muted-tag'
}

function verifyTask(point: { tasks: TaskItem[]; point_code: string }): TaskItem | undefined {
  return point.tasks.find((t) => t.kind === '验签')
}

async function reload() {
  loading.value = true
  errorMessage.value = ''
  try {
    const refCode = (route.params.caseRef as string | undefined) ?? 'E5'
    const [caseResp, boardResp] = await Promise.all([
      remediationApi.caseDetail(refCode),
      remediationApi.board(),
    ])
    detail.value = caseResp.case
    board.value = boardResp
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '整改闭环数据加载失败'
  } finally {
    loading.value = false
  }
}

onMounted(reload)
watch(() => route.params.caseRef, () => {
  closeResult.value = null
  void reload()
})

function flash(text: string) {
  notice.value = text
  window.setTimeout(() => {
    if (notice.value === text) notice.value = ''
  }, 6000)
}

async function onPickFile(code: string, event: Event) {
  const input = event.target as HTMLInputElement
  const file = input.files?.[0]
  if (!file) return
  try {
    forms[code].b64 = await fileToBase64(file)
    forms[code].fileName = file.name
    flash(`已读取照片 ${file.name}（${file.size} 字节），点击「提交照片」完成收证；上传完成不等于已验签。`)
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '照片读取失败'
  }
}

async function uploadEvidence(code: string, resubmit: boolean) {
  const form = forms[code]
  if (!form.b64) {
    errorMessage.value = '请先选择现场照片'
    return
  }
  busy.value = `upload-${code}`
  errorMessage.value = ''
  try {
    const result = await remediationApi.uploadEvidence('E5', code, {
      operator: form.operator || '黄志强',
      file_name: form.fileName || `E5-${code}-整改现场照片.png`,
      content_base64: form.b64,
      interrupted: resubmit,
      note: resubmit ? '上传中断后重复提交同一份证据（应合并为同一证据号）' : '现场人员提交整改照片',
    })
    flash(result.message)
    await reload()
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '证据上传失败'
  } finally {
    busy.value = ''
  }
}

async function verifyOnline(code: string) {
  busy.value = `verify-${code}`
  errorMessage.value = ''
  try {
    const result = await remediationApi.signPoint('E5', code, { operator: '验收端自动验签服务' })
    if (!result.ok) throw new Error(result.message)
    flash(result.message)
    await reload()
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '验签失败'
  } finally {
    busy.value = ''
  }
}

async function terminalVerify(code: string) {
  const point = detail.value?.points.find((p) => p.point_code === code)
  const evidenceNo = point?.gate.evidence_no ?? point?.evidence.at(-1)?.evidence_no
  if (!evidenceNo || !detail.value) {
    errorMessage.value = `${code} 暂无证据可核验`
    return
  }
  busy.value = `terminal-${code}`
  errorMessage.value = ''
  try {
    const manifestResp = await remediationApi.manifest(evidenceNo)
    const signature = await hmacSha256Hex(manifestResp.manifest)
    const result = await remediationApi.terminalBackfill(detail.value.offline_terminal_id, {
      case_code: detail.value.case_code,
      point_code: code,
      evidence_no: evidenceNo,
      operator: `${detail.value.offline_terminal_operator}（${detail.value.offline_terminal_id}）`,
      signature,
      verdict: '通过',
    })
    if (!result.ok) throw new Error(result.message)
    flash(`离线复核终端 ${detail.value.offline_terminal_id} 回填验签成功：${result.verification.verification_id}`)
    await reload()
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '离线终端验签回填失败'
  } finally {
    busy.value = ''
  }
}

async function claimTask(task: TaskItem) {
  busy.value = task.task_id
  errorMessage.value = ''
  try {
    const result = await remediationApi.claimTask(task.task_id, detail.value?.compliance_successor ?? '合规接班')
    flash(result.message)
    await reload()
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '领取任务失败'
  } finally {
    busy.value = ''
  }
}

async function claimPointTask(code: string) {
  const taskId = `T-E5-${code}-VERIFY`
  const task = board.value?.tasks.find((t) => t.task_id === taskId)
  if (task) await claimTask(task)
}

async function submitConclusion(code: string) {
  busy.value = `conclusion-${code}`
  errorMessage.value = ''
  try {
    const result = await remediationApi.submitConclusion('E5', code, {
      operator: conclusionOperators[code] || '黄志强',
      result: '完成',
      conclusion: conclusions[code] || undefined,
    })
    if (!result.ok) throw new Error(result.message)
    flash(result.message)
    conclusions[code] = ''
    await reload()
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '经办结论提交失败'
  } finally {
    busy.value = ''
  }
}

async function submitCloseRequest() {
  busy.value = 'close-request'
  errorMessage.value = ''
  try {
    const result = await remediationApi.closeRequest('E5', {
      operator: detail.value?.inspection_lead ?? '检查负责人',
      note: '检查负责人在同一窗口提交 P2 补报与结案请求',
    })
    closeResult.value = result as unknown as typeof closeResult.value
    flash(result.message)
    await reload()
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '结案请求提交失败'
  } finally {
    busy.value = ''
  }
}

async function jumpToPoint(code: string) {
  highlightPoint.value = code
  if (route.params.caseRef !== 'E5') {
    await router.push('/remediation/cases/E5')
  }
  await nextTick()
  document.getElementById(`point-${code}`)?.scrollIntoView({ behavior: 'smooth', block: 'center' })
  window.setTimeout(() => { highlightPoint.value = null }, 4000)
}

async function complianceClose() {
  if (!detail.value) return
  busy.value = 'compliance-close'
  errorMessage.value = ''
  try {
    // 合规人员在检查记录 #6 上实际选择「办理结案」；后端核对 P1/P2 两份验签证明并签回执。
    const result = await remediationApi.auditAction(detail.value.audit_check_id, {
      action: '办理结案',
      operator: detail.value.compliance_officer,
      case_code: detail.value.case_code,
    })
    if (!result.ok) throw new Error(result.message)
    flash(result.message)
    closeResult.value = null
    await reload()
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '合规办理结案失败'
  } finally {
    busy.value = ''
  }
}
</script>

<style scoped>
.remediation-page { display: flex; flex-direction: column; gap: 12px; }
.banner { border-radius: 8px; padding: 10px 14px; font-size: 13px; margin: 0; }
.banner.ok { background: #ecfdf3; border: 1px solid #86efac; color: #166534; }
.banner.error { background: #fef3f2; border: 1px solid #fda29b; color: #b42318; }
.panel { background: #fff; border: 1px solid var(--border); border-radius: 10px; padding: 14px 16px; }
.panel-head { display: flex; justify-content: space-between; align-items: flex-start; gap: 12px; margin-bottom: 10px; }
.panel-head h3 { margin: 0 0 4px; font-size: 15px; }
.muted { color: var(--muted); font-size: 12px; margin: 2px 0; }
.mono { font-family: ui-monospace, SFMono-Regular, Menlo, monospace; font-size: 12px; word-break: break-all; }
.ok-text { color: #15803d; font-size: 12px; }
.bad-text { color: #b42318; font-size: 12px; }
.wrap { flex-wrap: wrap; }
.tag { display: inline-block; padding: 2px 8px; border-radius: 999px; font-size: 12px; border: 1px solid var(--border); background: #f1f5f9; color: #334155; white-space: nowrap; }
.tag.ok { background: #ecfdf3; border-color: #86efac; color: #166534; }
.tag.warn { background: #fffbeb; border-color: #fcd34d; color: #92400e; }
.tag.bad { background: #fef3f2; border-color: #fda29b; color: #b42318; }
.tag.info { background: #eff6ff; border-color: #93c5fd; color: #1d4ed8; }
.tag.muted-tag { background: #f1f5f9; color: #64748b; }
.actor-list { display: flex; flex-direction: column; gap: 8px; margin-bottom: 12px; }
.actor-card { display: flex; justify-content: space-between; align-items: center; gap: 12px; border: 1px dashed var(--border); border-radius: 8px; padding: 8px 12px; background: #fafbfd; }
.actor-main { display: flex; gap: 10px; align-items: flex-start; }
.actor-point { background: #101828; color: #fff; border-radius: 6px; padding: 2px 8px; font-size: 12px; font-weight: 700; }
.actor-action { margin: 0; font-size: 13px; font-weight: 600; }
.actor-who { margin: 2px 0 0; font-size: 12px; color: var(--muted); }
.data-table.compact th, .data-table.compact td { padding: 6px 8px; font-size: 12px; }
.task-title { max-width: 320px; }
.app-grid { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 8px 16px; margin: 0; }
.app-grid > div { border-bottom: 1px solid #f0f2f5; padding: 4px 0; }
.app-grid .span-2 { grid-column: span 2; }
.app-grid dt { font-size: 12px; color: var(--muted); }
.app-grid dd { margin: 2px 0 0; font-size: 13px; }
.requirement dd { background: #fffbeb; border-radius: 6px; padding: 6px 8px; }
.points-grid { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 12px; align-items: start; }
.point-card { display: flex; flex-direction: column; gap: 10px; transition: box-shadow .2s, outline .2s; }
.point-card.highlight { outline: 3px solid #f59e0b; box-shadow: 0 0 0 4px rgb(245 158 11 / 18%); }
.point-head { display: flex; justify-content: space-between; align-items: flex-start; gap: 8px; }
.point-head h3 { margin: 0; font-size: 15px; display: flex; align-items: center; gap: 8px; }
.point-code { background: var(--brand); color: #fff; border-radius: 6px; padding: 2px 8px; font-size: 13px; }
.requirement-box { margin: 0; font-size: 13px; background: #f8fafc; border-left: 3px solid var(--brand); padding: 8px 10px; border-radius: 4px; }
.gate-list { list-style: none; margin: 0; padding: 0; display: flex; flex-direction: column; gap: 6px; font-size: 13px; }
.gate-list li { display: flex; align-items: baseline; gap: 8px; color: #94a3b8; }
.gate-list li.done { color: #1f2937; }
.gate-dot { width: 10px; height: 10px; border-radius: 50%; background: #cbd5e1; display: inline-block; flex: none; transform: translateY(1px); }
.gate-list li.done .gate-dot { background: #22c55e; }
.expand-block { border: 1px solid var(--border); border-radius: 8px; padding: 8px 10px; }
.expand-block summary { cursor: pointer; font-size: 13px; font-weight: 600; }
.evidence-card { display: flex; gap: 10px; border-top: 1px solid #f0f2f5; padding: 10px 0; }
.evidence-media { flex: none; }
.photo-thumb { width: 96px; height: 72px; object-fit: cover; border: 1px solid var(--border); border-radius: 6px; background: #f1f5f9; }
.photo-placeholder { width: 96px; height: 72px; display: grid; place-items: center; font-size: 11px; color: var(--muted); border: 1px dashed var(--border); border-radius: 6px; }
.evidence-meta { min-width: 0; flex: 1; }
.evidence-meta p { margin: 2px 0; font-size: 12px; }
.verify-line { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; margin-top: 4px; }
.sig-text { max-width: 100%; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; display: inline-block; vertical-align: bottom; }
.verify-details { margin-top: 4px; }
.vf-record { background: #f8fafc; border-radius: 6px; padding: 6px 8px; margin-top: 6px; }
.vf-record p { margin: 2px 0; }
.action-block { border-top: 1px dashed var(--border); padding-top: 10px; display: flex; flex-direction: column; gap: 8px; }
.field { display: flex; flex-direction: column; gap: 4px; font-size: 12px; color: var(--muted); }
.field.inline { flex-direction: row; align-items: center; gap: 8px; }
.field input, .field textarea { border: 1px solid var(--border); border-radius: 6px; padding: 7px 9px; font-size: 13px; font-family: inherit; width: 100%; color: #1f2937; }
.field.inline input { width: 120px; }
.row-actions { display: flex; gap: 8px; }
.race-panel { border-color: #fcd34d; }
.race-result { border-radius: 8px; padding: 10px 12px; font-size: 13px; }
.race-result.ok { background: #ecfdf3; border: 1px solid #86efac; }
.race-result.warn { background: #fffbeb; border: 1px solid #fcd34d; }
.handoff ul { margin: 6px 0 0; padding-left: 18px; display: flex; flex-direction: column; gap: 6px; }
.receipt-card { border: 1px solid #86efac; background: #f6fef9; border-radius: 8px; padding: 12px; margin-top: 10px; }
.receipt-head { display: flex; justify-content: space-between; align-items: center; }
.receipt-head h4 { margin: 0; font-size: 15px; color: #166534; }
.event-list { list-style: none; margin: 0; padding: 0; display: flex; flex-direction: column; gap: 6px; }
.event-list li { display: flex; gap: 10px; align-items: baseline; font-size: 13px; border-bottom: 1px solid #f0f2f5; padding-bottom: 6px; }
.event-at { color: var(--muted); font-family: monospace; font-size: 12px; flex: none; }
@media (max-width: 1100px) { .points-grid { grid-template-columns: 1fr; } .app-grid { grid-template-columns: 1fr; } .app-grid .span-2 { grid-column: span 1; } }
</style>
