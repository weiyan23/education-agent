'use client'

import React, { useState } from 'react'
import Link from 'next/link'
import { Panel, StatusPill, Button, INPUT, buttonClass } from '@/design'
import { date, type RecordData as D } from './api'

const queueNames = {
  review: '待复核',
  grade: '待批阅',
  graded: '已评分',
  missing: '未提交',
} as const
type Queue = keyof typeof queueNames

function queueFor(row: D): Queue {
  if (row.pending_review) return 'review'
  return row.effective_grade ? 'graded' : 'grade'
}

function SubmissionRow({ row, number, href }: { row: D; number: number; href: string }) {
  const queue = queueFor(row)
  const grade = row.effective_grade
  return (
    <div className="edu-inline justify-between gap-2 py-2">
      <span className="edu-small edu-muted">第 {number} 次提交 · {date(row.accepted_at)}</span>
      <div className="edu-inline gap-2">
        {grade && <strong>{grade.score} / {grade.maximum_score} 分</strong>}
        <StatusPill status={queue === 'graded' ? 'success' : 'warning'}>{queueNames[queue]}</StatusPill>
        <Link className={buttonClass(queue === 'graded' ? 'secondary' : 'primary', 'sm')} href={href}>
          {queue === 'review' ? '处理复核' : queue === 'grade' ? '去批阅' : '查看评分'}
        </Link>
      </div>
    </div>
  )
}

export function TeacherSubmissions({
  binding, rows, submissionHref, learnerHref,
}: {
  binding: D
  rows: D[]
  submissionHref: (id: string) => string
  learnerHref: (studentId: number) => string
}) {
  const [filter, setFilter] = useState<Queue | 'all'>('all')
  // Only this binding's recipients count. A personal practice is never due for the entire class.
  const roster = new Map<number, { name: string; entries: D[] }>()
  for (const recipient of binding.recipients || []) {
    roster.set(recipient.student_id, {
      name: recipient.display_name || '学生 ' + recipient.student_id,
      entries: [],
    })
  }
  // The API returns newest submissions first. Score corrections never add an attempt.
  for (const row of rows) {
    if (!roster.has(row.student_id)) {
      roster.set(row.student_id, { name: '学生 ' + row.student_id, entries: [] })
    }
    roster.get(row.student_id)!.entries.push(row)
  }
  const counts = { grade: 0, review: 0, graded: 0, missing: 0 }
  const groups = Array.from(roster, ([id, student]) => {
    const queues = student.entries.map(queueFor)
    if (queues.length === 0) queues.push('missing')
    for (const queue of queues) counts[queue]++
    return { ...student, queues, id }
  })
  const shown = groups.filter(({ queues }) => filter === 'all' || queues.includes(filter))
  const priority = (queues: Queue[]) => queues.includes('review') ? 0 : queues.includes('grade') ? 1 : 2
  shown.sort((a, b) => priority(a.queues) - priority(b.queues))
  return (
    <Panel padded>
      <div className="edu-inline justify-between gap-2">
        <h2>学生提交</h2>
        <StatusPill status="neutral">{binding.personal_practice ? '个人补练' : '班级作业'}</StatusPill>
      </div>
      <div className="edu-inline gap-3 mt-3">
        <strong>{groups.length - counts.missing} / {groups.length} 人已提交</strong>
        <span>待批阅 {counts.grade} 份</span>
        <span>待复核 {counts.review} 份</span>
        <span>已评分 {counts.graded} 份</span>
      </div>
      <div className="edu-inline justify-between gap-3 mt-3">
        <p className="edu-small edu-muted">按学生分组，仅统计正式提交。待复核的作答保留原分数。</p>
        <select aria-label="筛选提交状态" className={INPUT + ' !w-auto'}
          value={filter} onChange={(e) => setFilter(e.target.value as Queue | 'all')}>
          <option value="all">全部学生</option>
          {Object.entries(queueNames).map(([code, label]) => (
            <option key={code} value={code}>{label}</option>
          ))}
        </select>
      </div>
      {shown.length === 0 && <p className="mt-4 edu-muted">没有符合条件的记录。</p>}
      {shown.map(({ name, entries, id }) => (
        <section key={id} className="border-b border-lh-border py-lh-stack last:border-0">
          <div className="edu-inline justify-between">
            <div className="edu-inline gap-2">
              <h3 className="break-words">{name}</h3>
              <Link className={buttonClass('secondary', 'sm')} href={learnerHref(id)}>查看学情</Link>
            </div>
            {entries.length ? <span className="edu-small edu-muted">共提交 {entries.length} 次</span>
              : <StatusPill status="neutral">未提交</StatusPill>}
          </div>
          {entries.map((row, index) => filter === 'all' || filter === queueFor(row) ? (
            <SubmissionRow row={row} number={entries.length - index} key={row.submission_id}
              href={submissionHref(row.submission_id)} />
          ) : null)}
        </section>
      ))}
    </Panel>
  )
}

const trendText: Record<string, string> = {
  first_round: '首次作答', stable_good: '近期表现稳定', improving: '近期有改善',
  persistent_error: '同类问题再次出现', regressing: '近期错误增加',
  stable: '表现稳定', declining: '近期回落', insufficient_evidence: '暂时无法比较',
}

export function trendLabel(value: string) {
  return trendText[value] || '暂时无法比较'
}

const guidance: Record<string, string> = {
  boundary_omission: '请学生分别代入小于、等于、大于临界值的输入，核对每种输出。',
  branch_logic_error: '请学生画出各分支的执行路径，再用一个反例检查分支顺序。',
  concept_misconception: '先请学生解释概念，再换一道基础判断题验证理解。',
  incomplete_key_point: '对照评分要求，请学生补全缺少的要点并说明理由。',
  misread_prompt: '请学生圈出题目的限制条件，再复述解题要求。',
  output_format_error: '请学生逐行对照样例，检查输出格式和空格。',
  syntax_error: '请学生先检查语法，再说明程序的判断逻辑。',
}

export function TeacherFocus({
  state, issues, progress, allowed, pointName, onEvidence,
}: {
  state: D
  issues: D[]
  progress: D[]
  allowed: Set<string>
  pointName: (id: string) => string
  onEvidence: (id: string) => void
}) {
  const short = state.profile_dimensions?.short_term_state
  const latest = new Set<string>(short?.evidence_ids || [])
  // Older errors remain available in the history. Do not call them current after a retest.
  const visible = latest.size > 0 && [...latest].every((id) => allowed.has(id))
  if (!visible) {
    const point = [...progress].sort((a, b) =>
      Date.parse(b.rounds.at(-1).submitted_at) - Date.parse(a.rounds.at(-1).submitted_at))[0]
    if (!point) return null
    return (
      <Panel padded className="edu-stack">
        <h2>教学重点 · {point.label}</h2>
        <p>{point.summary}</p>
        <p><strong>下一步 </strong>{point.suggestion}</p>
      </Panel>
    )
  }
  const current = issues.filter((i) => latest.has(i.evidence_id))
  const focus = new Map<string, D>()
  for (const issue of current) {
    const key = [issue.concept_code || issue.knowledge_point_id, issue.error_subtype || issue.status].join('/')
    if (!focus.has(key)) focus.set(key, issue)
  }
  const trend = state.profile_dimensions.long_term_performance?.overall_trend
  return (
    <Panel padded className="edu-stack">
      <div className="edu-inline justify-between gap-2">
        <h2>本次教学重点</h2>
        {trend && <StatusPill status="neutral">{trendLabel(trend)}</StatusPill>}
      </div>
      <div className="edu-inline gap-2">
        <strong>{short.latest_assignment_title || '最近一次已评分作答'}</strong>
        {short.latest_score != null && short.latest_max_score != null &&
          <span>{short.latest_score} / {short.latest_max_score} 分</span>}
      </div>
      {!focus.size && (
        <p>{short.summary_text || '最近一次作答暂无明确的错误记录。'} 建议换一道题，检查能否独立运用。</p>
      )}
      {[...focus].map(([key, issue]) => {
        const point = pointName(issue.knowledge_point_id || issue.concept_code)
        const confirmed = issue.status === 'Bad' && issue.error_subtype !== 'insufficient_evidence'
        return (
          <div key={key} className="border-t border-lh-border pt-lh-stack">
            <div className="edu-inline justify-between gap-2">
              <h3>{point} · {confirmed ? issue.error_subtype_label || '需要巩固' : '错因待确认'}</h3>
              <Button onClick={() => onEvidence(issue.evidence_id)}>核对作答</Button>
            </div>
            <p className="mt-2"><strong>下一步 </strong>{confirmed && guidance[issue.error_subtype]
              || '当前仅观察到错误结果或证据不足，请先核对原题、作答和逐题评分，再补充评语决定是否安排补练。'}</p>
          </div>
        )
      })}
    </Panel>
  )
}
