'use client'

import React, { useEffect, useState } from 'react'
import Link from 'next/link'
import { useRouter } from 'next/navigation'
import { api, type RecordData as D } from './api'
import './textbook.css'

const states: Record<string, string> = {
  parsing: '解析中',
  ready: '待选择页码',
  pending: '待确认',
  failed: '失败',
  confirmed: '已确认',
  review: '需核对',
  removed: '已移除',
}
const matches: Record<string, string> = {
  reuse: '复用已有',
  new: '建议新增',
  duplicate: '疑似重复',
  conflict: '存在冲突',
}
const base = (id: string) => '/courses/' + id + '/textbooks'
const home = (id: string) => '/education/teacher/courses/' + id
const message = (e: unknown) => (e instanceof Error ? e.message : '请求失败')
const sample = ['关系表达式', '逻辑或', '分支判断顺序', '温度分档覆盖']

function useBook(url: string) {
  const [result, set] = useState<{ url: string; data: D }>(),
    [error, fail] = useState(''),
    [rev, refresh] = useState(0)
  useEffect(() => {
    let disposed = false,
      timer: number
    async function read() {
      try {
        const r = await api(url)
        if (disposed) return
        set({ url, data: r })
        fail('')
        if (r.status === 'parsing' || r.books?.some((x: D) => x.status === 'parsing'))
          timer = window.setTimeout(read, 1700)
      } catch (e) {
        if (!disposed) fail(message(e))
      }
    }
    read()
    return () => {
      disposed = true
      clearTimeout(timer)
    }
  }, [url, rev])
  return {
    data: result?.url === url ? result.data : undefined,
    error,
    reload: () => refresh((x) => x + 1),
  }
}

export function BooksPanel({ id, generator = false }: { id: string; generator?: boolean }) {
  const { data, error, reload } = useBook(base(id))
  const [busy, setBusy] = useState(false),
    [problem, setProblem] = useState('')
  const books: D[] = (data?.books || []).filter((b: D) => !generator || b.confirmed_count)
  async function upload(file: File) {
    if (file.size > 10 * 1024 * 1024) {
      setProblem('文件大于 10 MB，请按章节拆分。')
      return
    }
    setBusy(true)
    setProblem('')
    try {
      const pdf_base64 = await new Promise<string>((resolve, reject) => {
        const reader = new FileReader()
        reader.onload = () => resolve(String(reader.result).split(',')[1])
        reader.onerror = () => reject(new Error('文件无法读取'))
        reader.readAsDataURL(file)
      })
      await api(base(id), {
        method: 'POST',
        body: { title: file.name.replace(/\.pdf$/i, ''), pdf_base64 },
      })
      reload()
    } catch (e) {
      setProblem(message(e))
    } finally {
      setBusy(false)
    }
  }
  if (generator && !books.length) return null
  return (
    <section className="tb edu-stack">
      <header>
        <h2>{generator ? '按已确认的教材知识点出题' : '教材导入'}</h2>
        {!generator && (
          <label className="tb-primary">
            {busy ? '正在上传…' : '导入教材'}
            <input
              type="file"
              className="sr-only"
              disabled={busy}
              accept=".pdf"
              onChange={(e) => {
                const f = e.target.files?.[0]
                if (f) upload(f)
                e.target.value = ''
              }}
            />
          </label>
        )}
      </header>
      {!generator && <p>请选择 10 MB 以内的文字版 PDF。上传后先核对章节和页码，再提取知识点。</p>}
      {(error || problem) && (
        <p role="alert">
          {error || problem} <button onClick={reload}>刷新</button>
        </p>
      )}
      {!!books.length && (
        <div className="edu-table-wrap">
          <table className="edu-table">
            <thead>
              <tr>
                {['教材名称', '章节', '待确认', '已确认', '进度', '操作'].map((t) => (
                  <th key={t}>{t}</th>
                ))}
              </tr>
            </thead>
            <tbody>
              {books.map((b) => (
                <tr key={b.id}>
                  <td>
                    {b.title}
                    {b.error && <p role="alert">{b.error}</p>}
                  </td>
                  <td>{b.chapter_count || '—'}</td>
                  <td>{b.pending_count}</td>
                  <td>{b.confirmed_count}</td>
                  <td>
                    {states[b.status]} {b.status === 'parsing' && b.progress + '%'}
                  </td>
                  <td>
                    <Link href={home(id) + '/textbooks/' + b.id + (generator ? '/quiz' : '')}>
                      {generator
                        ? '选择知识点'
                        : b.status === 'parsing'
                          ? '查看进度'
                          : '查看解析结果'}
                    </Link>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </section>
  )
}

function Range({ book, send }: { book: D; send: (d: D) => void }) {
  const [chapters, set] = useState<D[]>(book.chapters),
    [live, choose] = useState(false)
  return (
    <form
      className="edu-stack"
      onChange={(e) => {
        if (e.target instanceof HTMLInputElement && e.target.name === 'paid') return
        const box = e.currentTarget.querySelector<HTMLInputElement>('[name=paid]')
        if (box) box.checked = false
      }}
      onSubmit={(e) => {
        e.preventDefault()
        const f = new FormData(e.currentTarget)
        send({
          action: 'extract',
          chapters,
          start: Number(f.get('start')),
          end: Number(f.get('end')),
          mode: live ? 'live' : 'saved',
          confirm_paid: f.has('paid'),
          budget_limit: Number(f.get('budget')),
        })
      }}
    >
      <h2>核对章节范围</h2>
      <a target="_blank" rel="noreferrer" href={book.pdf_url}>
        查看原 PDF ↗
      </a>
      {chapters.map((c, i) => (
        <div className="tb-line" key={i}>
          {['title', 'start', 'end'].map((k, j) => (
            <label key={k}>
              {['章节名', '起始页', '结束页'][j]}
              <input
                type={j ? 'number' : 'text'}
                min={1}
                max={book.page_count}
                required
                value={c[k]}
                onChange={(e) =>
                  set(
                    chapters.map((v, n) =>
                      n !== i ? v : { ...v, [k]: j ? Number(e.target.value) : e.target.value }
                    )
                  )
                }
              />
            </label>
          ))}
          {chapters.length > 1 && (
            <button type="button" onClick={() => set(chapters.filter((_, n) => n !== i))}>
              删去此章
            </button>
          )}
        </div>
      ))}
      <div className="tb-line">
        <button
          type="button"
          onClick={() =>
            set([...chapters, { title: '', start: book.page_count, end: book.page_count }])
          }
        >
          补充章节
        </button>
        <label>
          本次从
          <input
            type="number"
            name="start"
            min={1}
            max={book.page_count}
            defaultValue={chapters[0].start}
            required
          />
          页
        </label>
        <label>
          至
          <input
            type="number"
            name="end"
            min={1}
            max={book.page_count}
            defaultValue={book.page_count}
            required
          />
          页
        </label>
      </div>
      <div className="tb-line">
        <select
          aria-label="提取方式"
          value={live ? 'live' : 'saved'}
          onChange={(e) => choose(e.target.value === 'live')}
        >
          <option value="saved">回放第 5 章实测结果（免费）</option>
          <option value="live">调用模型提取</option>
        </select>
        {live && (
          <>
            <label>
              预算（元）
              <input name="budget" type="number" min=".000001" step=".000001" required />
            </label>
            <label>
              <input type="checkbox" key={JSON.stringify(chapters)} name="paid" required />
              同意发送选定教材内容并承担费用
            </label>
          </>
        )}
        <button className="tb-primary">提取知识点</button>
      </div>
    </form>
  )
}

function Quiz({ course, book }: { course: D; book: D }) {
  const router = useRouter()
  const [selected, set] = useState<string[]>([]),
    [live, choose] = useState(false),
    [busy, wait] = useState(false),
    [error, fail] = useState('')
  const rows: D[] = book.confirmed
  const points = selected.map((id) => rows.find((r) => r.id === id)!)
  const ready = points.length === 4 && points.every((p, i) => p.name === sample[i])
  const [section, pick] = useState(rows[0]?.chapter)
  async function submit(e: React.FormEvent<HTMLFormElement>) {
    e.preventDefault()
    const f = new FormData(e.currentTarget)
    wait(true)
    fail('')
    try {
      const task = await api('/courses/' + course.course.id + '/generation-runs', {
        method: 'POST',
        etag: course.etag,
        body: {
          ...(live
            ? {
                mode: 'course_generator',
                run_mode: 'execute',
                confirm_paid: f.has('paid'),
                itemwise: true,
                resource_kind: 'exercise',
                max_calls: 4,
                difficulty: 'standard',
              }
            : { mode: 'rule_template', saved_assessment: 'textbook-luna' }),
          knowledge_point_ids: points.map((p) => p.knowledge_point_id),
          textbook_selection: Object.fromEntries(points.map((p) => [p.knowledge_point_id, p.id])),
          source_version_id: book.source_version_id,
          policy_version_id: course.policy_version_id,
          requirement: String(f.get('requirement') || '导入教材四题初测'),
          budget_limit: Number(f.get('budget')),
          max_attempts: 1,
          assessment: {
            kind: 'exercise',
            difficulty: 'standard',
            sections: ['single_choice', 'boolean', 'short_answer', 'code_text'].map((type, i) => ({
              type,
              count: 1,
              points: [2, 4, 4, 10][i],
            })),
          },
        },
      })
      router.push(
        '/education/teacher/' +
          (task.result_refs?.resource_id
            ? 'resources/' + task.result_refs.resource_id
            : 'tasks/' + task.id)
      )
    } catch (e) {
      fail(message(e))
      wait(false)
    }
  }
  if (!rows.length) return <p>请先确认知识点。</p>
  return (
    <form
      className="edu-stack"
      onSubmit={submit}
      onChange={(e) => {
        const el = e.target
        if (!(el instanceof HTMLInputElement && el.name === 'paid')) {
          const box = e.currentTarget.querySelector<HTMLInputElement>('[name=paid]')
          if (box) box.checked = false
        }
      }}
    >
      <h2>四题初测 · 20 分</h2>
      <p>按勾选顺序分配单选 2 分、判断 4 分、简答 4 分、编程 10 分。选不足 4 个时循环使用。</p>
      <select
        aria-label="选择出题章节"
        value={section}
        onChange={(e) => {
          pick(Number(e.target.value))
          set([])
        }}
      >
        {book.chapters.map((c: D, i: number) => (
          <option key={i} value={i + 1}>
            {c.title}
          </option>
        ))}
      </select>
      {rows
        .filter((p) => p.chapter === section)
        .map((p) => (
          <label key={p.id}>
            <input
              type="checkbox"
              checked={selected.includes(p.id)}
              disabled={
                !selected.includes(p.id) &&
                (selected.length >= 4 ||
                  points.some((x) => x.knowledge_point_id === p.knowledge_point_id))
              }
              onChange={(e) =>
                set(e.target.checked ? [...selected, p.id] : selected.filter((id) => id !== p.id))
              }
            />{' '}
            {p.name} · 第 {p.page} 页第 {p.paragraph} 段{' '}
            {selected.includes(p.id) && '（顺序 ' + (selected.indexOf(p.id) + 1) + '）'}
          </label>
        ))}
      <select
        aria-label="出题方式"
        value={live ? 'live' : 'saved'}
        onChange={(e) => choose(e.target.value === 'live')}
      >
        <option value="saved">导入已生成初测（免费）</option>
        <option value="live">调用模型重新出题</option>
      </select>
      {live ? (
        <>
          <textarea required name="requirement" placeholder="补充出题要求" />
          <label>
            预算（元）
            <input name="budget" type="number" min=".000001" step=".000001" required />
          </label>
          <label>
            <input type="checkbox" name="paid" required />
            同意发送选定教材原文，最多 16 次请求，可能计费
          </label>
        </>
      ) : (
        <p>
          第 5 章样例请依次选择{sample.join('、')}。第 3 题审核记录未通过版本校验，第 4
          题的学生适切性尚未确定，请教师复核。
        </p>
      )}
      {error && <p role="alert">{error}</p>}
      <button className="tb-primary" disabled={busy || !points.length || (!live && !ready)}>
        {live ? '生成初测' : '导入初测草稿'}
      </button>
    </form>
  )
}

type Send = (d: D) => void
function Drawer({
  row,
  book,
  path,
  course,
  close,
  send,
}: {
  row: D
  book: D
  path: string
  course: D
  close: () => void
  send: Send
}) {
  const [page, pick] = useState(row.page || 1),
    [paragraph, mark] = useState(row.paragraph || 1),
    [quote, set] = useState(row.quote || '')
  const [support, setSupport] = useState<number[]>(row.supporting_paragraphs || [])
  const { data, error } = useBook(path + '/pages/' + page)
  const all = useBook(path + '/export')
  const [dirty, markDirty] = useState(false)
  const locked = ['confirmed', 'removed'].includes(row.status)
  return (
    <dialog
      className="tb-drawer"
      ref={(d) => {
        if (d && !d.open) d.showModal()
      }}
      onCancel={close}
    >
      <header>
        <h2>{row.name || '补充知识点'}</h2>
        <button onClick={close}>关闭</button>
      </header>
      <p>
        {matches[row.match]} {row.label || row.match_label}{' '}
        {row.id && (row.verified ? ' · 原文已定位' : ' · 请修正出处')}
      </p>
      <form
        className="edu-stack"
        onChange={() => markDirty(true)}
        onSubmit={(e) => {
          e.preventDefault()
          const f = new FormData(e.currentTarget)
          send({
            action: row.id ? 'edit' : 'add',
            id: row.id,
            name: f.get('name'),
            description: f.get('description'),
            page,
            paragraph,
            quote,
            supporting_paragraphs: support.filter((n) => n !== paragraph),
            confirm_source: f.has('confirm_source'),
          })
        }}
      >
        <fieldset disabled={locked} className="edu-stack">
          <label>
            名称
            <input name="name" required defaultValue={row.name} />
          </label>
          <label>
            解释
            <textarea name="description" required defaultValue={row.description} />
          </label>
          <div className="tb-line">
            <label>
              页码
              <input
                type="number"
                min={1}
                max={book.page_count}
                value={page}
                onChange={(e) => { pick(Number(e.target.value)); setSupport([]) }}
              />
            </label>
            <label>
              段落
              <input
                type="number"
                min={1}
                value={paragraph}
                onChange={(e) => mark(Number(e.target.value))}
              />
            </label>
          </div>
          <label>
            摘录
            <textarea required value={quote} onChange={(e) => set(e.target.value)} />
          </label>
          {row.id && !row.verified && !locked && (
            <label>
              <input type="checkbox" name="confirm_source" key={page + '-' + paragraph + '-' + quote} />
              我已对照原文，确认该段落支持此知识点
            </label>
          )}
          <p>在下方点击主段落，勾选同页辅助段落。保存后，出题将引用所选原文。</p>
          {!locked && <button>保存修改</button>}
        </fieldset>
      </form>
      <a href={book.pdf_url + '#page=' + page} target="_blank" rel="noreferrer">
        打开原 PDF 第 {page} 页 ↗
      </a>
      <div className="tb-source">
        {error ||
          data?.paragraphs.map((p: D) => (
            <div key={p.number}>
              <label>
                <input type="checkbox" disabled={locked || p.number === paragraph}
                  checked={p.number !== paragraph && support.includes(p.number)}
                  onChange={(e) => {
                    markDirty(true)
                    setSupport(e.target.checked ? [...support, p.number] : support.filter((n) => n !== p.number))
                  }} />
                辅助段落 {p.number}
              </label>
            <button
              disabled={locked}
              aria-pressed={paragraph === p.number}
              onClick={() => {
                markDirty(true)
                mark(p.number)
                set(p.text)
              }}
            >
              {p.number}　{p.text}
            </button>
            </div>
          ))}
      </div>
      {!locked && row.id && (
        <>
          <form
            onSubmit={(e) => {
              e.preventDefault()
              send({
                action: 'confirm',
                id: row.id,
                knowledge_point_id: new FormData(e.currentTarget).get('point') || null,
              })
            }}
          >
            <p>按已保存的内容确认。修改后请先保存。</p>
            <select
              name="point"
              aria-label="确认方式"
              defaultValue={row.match === 'reuse' ? row.match_id : ''}
            >
              <option value="">新增课程知识点</option>
              {course.knowledge_points.map((p: D) => (
                <option key={p.id} value={p.id}>
                  复用 {p.label} · {p.code}
                </option>
              ))}
            </select>
            <button className="tb-primary" disabled={!row.verified || dirty}>
              确认此项
            </button>
          </form>
          <form
            className="tb-line"
            onSubmit={(e) => {
              e.preventDefault()
              send({
                action: 'merge',
                id: row.id,
                target_id: new FormData(e.currentTarget).get('target'),
              })
            }}
          >
            <select name="target" aria-label="合并目标" required defaultValue="">
              <option value="">选择保留项</option>
              {all.data?.items
                .filter((p: D) => p.id !== row.id && p.status !== 'removed')
                .map((p: D) => (
                  <option key={p.id} value={p.id}>
                    {p.name} · {p.page} 页 {p.paragraph} 段
                  </option>
                ))}
            </select>
            <button disabled={dirty}>合并</button>
            <button
              type="button"
              onClick={() => {
                if (confirm('仅移除此候选，不影响课程已有知识点。'))
                  send({ action: 'remove', id: row.id })
              }}
            >
              移除
            </button>
          </form>
        </>
      )}
    </dialog>
  )
}

export function Textbook({ id, task, quiz }: { id: string; task: string; quiz: boolean }) {
  const path = base(id) + '/' + task,
    link = home(id) + '/textbooks/' + task
  const [filter, change] = useState({ chapter: 0, q: '', status: '' }),
    [size, limit] = useState(20),
    [page, go] = useState(1)
  const [selected, select] = useState<D[]>([]),
    [drawer, open] = useState<D>(),
    [busy, wait] = useState(false),
    [error, fail] = useState('')
  const course = useBook('/courses/' + id)
  const { chapter, q, status } = filter
  const query =
    path +
    '?chapter=' +
    chapter +
    '&q=' +
    encodeURIComponent(q) +
    '&status=' +
    status +
    '&size=' +
    size +
    '&page=' +
    page
  const { data: b, error: problem, reload } = useBook(query)
  const back = <Link href={home(id) + '/resources'}>← 返回课程资料</Link>
  if (!b || !course.data || problem || course.error)
    return (
      <section className="tb">
        {back}
        <p>{problem || course.error || '正在读取教材…'}</p>
      </section>
    )
  const rows: D[] = b.items,
    pages = Math.max(1, Math.ceil(b.total / size))
  const checked = (r: D) => selected.some((x) => x.id === r.id)
  const candidates = rows.filter((r) => ['review', 'pending'].includes(r.status))
  const all = !!candidates.length && candidates.every(checked)
  function apply(next: D) {
    if (selected.length && !confirm('切换范围将清空已选 ' + selected.length + ' 项，继续吗？'))
      return
    change({ ...filter, ...next })
    select([])
    go(1)
  }
  async function send(body: D) {
    if (busy) return
    wait(true)
    fail('')
    try {
      await api(path + '/actions', { method: 'POST', etag: b!.etag, body })
      open(undefined)
      select([])
      reload()
      course.reload()
      if (page > 1 && (body.action === 'batch' || rows.length === 1)) go(1)
    } catch (e) {
      fail(message(e))
      open(undefined)
    } finally {
      wait(false)
    }
  }
  function batch(byId: boolean) {
    const scope = byId ? '跨页已选' : chapter ? '本章' : '全书'
    const count = byId ? selected.filter((x) => x.status === 'pending').length : b!.eligible_count
    const total = byId ? selected.length : b!.filtered_count
    if (
      !confirm(
        scope +
          ' · 当前筛选范围内待处理 ' +
          total +
          ' 项，将确认 ' +
          count +
          ' 项，跳过 ' +
          (total - count) +
          ' 项。' +
          (count ? '继续吗？' : '请逐条核对。')
      ) ||
      !count
    )
      return
    send({ action: 'batch', ...filter, ...(byId ? { ids: selected.map((x) => x.id) } : {}) })
  }
  return (
    <section className="tb edu-stack">
      <header>
        {back}
        <span>
          {states[b.status]} · {b.progress}%
        </span>
      </header>
      <h2>
        {b.title} · {quiz ? '按教材出题' : '教材解析与确认'}
      </h2>
      <p>
        版本 {b.version.slice(0, 12)} · 共 {b.page_count} 页 · 已确认 {b.confirmed_count} 项 ·
        待确认 {b.pending_count} 项 {b.blanks.length ? ' · 空白页 ' + b.blanks.join('、') : ''}
      </p>
      {(error || b.error) && (
        <p role="alert">
          {error || b.error}{' '}
          <button
            onClick={() => {
              reload()
              course.reload()
              fail('')
            }}
          >
            刷新
          </button>
        </p>
      )}
      {quiz ? (
        <Quiz book={b} course={course.data} />
      ) : (
        <fieldset disabled={busy}>
          {b.can_extract && <Range book={b} send={send} />}
          {b.status === 'parsing' && <progress max={100} value={b.progress} />}
          {b.status === 'pending' && (
            <div className="tb-grid">
              <aside>
                <h3>章节目录</h3>
                {['全部章节', ...b.chapters.map((c: D) => c.title)].map((t, i) => (
                  <button
                    key={i}
                    aria-pressed={chapter === i}
                    onClick={() => {
                      if (i !== chapter) apply({ chapter: i })
                    }}
                  >
                    {t}
                  </button>
                ))}
              </aside>
              <div className="edu-stack">
                <form
                  className="tb-line"
                  onSubmit={(e) => {
                    e.preventDefault()
                    apply({ q: String(new FormData(e.currentTarget).get('q')).trim() })
                  }}
                >
                  <input
                    type="search"
                    name="q"
                    defaultValue={q}
                    maxLength={200}
                    placeholder="搜索知识点"
                  />
                  <button>搜索</button>
                  <select
                    aria-label="筛选状态"
                    value={status}
                    onChange={(e) => apply({ status: e.target.value })}
                  >
                    <option value="">所有有效条目</option>
                    {['pending', 'review', 'confirmed', 'removed'].map((k) => (
                      <option key={k} value={k}>
                        {k === 'pending' ? '可批量确认' : states[k]}
                      </option>
                    ))}
                  </select>
                  <button
                    type="button"
                    onClick={() => open({ page: b.chapters[chapter - 1]?.start || 1 })}
                  >
                    补充知识点
                  </button>
                  <a href={'/api/v1/education' + path + '/export'} download="textbook.json">
                    导出清单
                  </a>
                  {!!b.confirmed_count && <Link href={link + '/quiz'}>按已确认项出题 →</Link>}
                </form>
                <div className="tb-line">
                  共 {b.total} 条 {q && ' · 搜索“' + q + '”'} · 已选 {selected.length} 项
                  <button disabled={!selected.length} onClick={() => batch(true)}>
                    确认已选
                  </button>
                  <button disabled={!chapter} onClick={() => batch(false)}>
                    确认本章无争议项
                  </button>
                  <button disabled={!!chapter} onClick={() => batch(false)}>
                    确认全书无争议项
                  </button>
                </div>
                <div className="edu-table-wrap">
                  <table className="edu-table">
                    <thead>
                      <tr>
                        <th>
                          <input
                            type="checkbox"
                            aria-label="全选当前页"
                            disabled={!candidates.length}
                            checked={all}
                            onChange={() =>
                              select(
                                all
                                  ? selected.filter((x) => !candidates.some((r) => r.id === x.id))
                                  : [...selected, ...candidates.filter((r) => !checked(r))]
                              )
                            }
                          />
                        </th>
                        {['知识点', '出处', '匹配建议', '状态', '操作'].map((x) => (
                          <th key={x}>{x}</th>
                        ))}
                      </tr>
                    </thead>
                    <tbody>
                      {rows.map((r) => (
                        <tr key={r.id}>
                          <td>
                            {candidates.includes(r) && (
                              <input
                                type="checkbox"
                                aria-label={r.name}
                                checked={checked(r)}
                                onChange={() =>
                                  select(
                                    checked(r)
                                      ? selected.filter((x) => x.id !== r.id)
                                      : [...selected, r]
                                  )
                                }
                              />
                            )}
                          </td>
                          <td>{r.name}</td>
                          <td>
                            {r.page} 页 {r.paragraph} 段
                          </td>
                          <td>{matches[r.match]}</td>
                          <td>{r.verified ? states[r.status] : '出处待核对'}</td>
                          <td>
                            <button onClick={() => open(r)}>查看</button>
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
                <div className="tb-line">
                  <select
                    aria-label="每页条数"
                    value={size}
                    onChange={(e) => {
                      limit(Number(e.target.value))
                      go(1)
                    }}
                  >
                    {[20, 50, 100].map((n) => (
                      <option key={n} value={n}>
                        每页 {n} 条
                      </option>
                    ))}
                  </select>
                  <button disabled={page <= 1} onClick={() => go(page - 1)}>
                    上一页
                  </button>
                  {page} / {pages}
                  <button disabled={page >= pages} onClick={() => go(page + 1)}>
                    下一页
                  </button>
                </div>
              </div>
            </div>
          )}
          {drawer && (
            <Drawer
              row={drawer}
              book={b}
              course={course.data}
              path={path}
              close={() => open(undefined)}
              send={send}
            />
          )}
        </fieldset>
      )}
    </section>
  )
}
