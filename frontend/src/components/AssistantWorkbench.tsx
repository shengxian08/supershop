import { useState } from 'react'
import type { ReactNode } from 'react'
import type { SessionPage, SessionSummary } from '../api/contracts'
import { Icon } from './Icon'
import type { IconName } from './Icon'
import { ResponsivePanel } from './ResponsivePanel'

export interface WorkbenchOptions {
  accountName: string
  storeName: string
  roleLabel?: string
  onTasks: () => void
  onSwitchIdentity: () => void
  onOpenAssistant?: () => void
  businessView?: { active: boolean; content: ReactNode }
  navigation?: { id: string; label: string; icon: IconName; active: boolean; select: () => void }[]
  notice?: ReactNode
  approvalBar?: ReactNode
  environmentNotice?: string
}
export type Guide = 'knowledge' | 'operations' | 'settings'
export type BusinessTaskState = 'confirmed' | 'pending' | 'applied' | 'accepted' | 'rejected' | 'expired' | 'stale'
export type TaskStateReporter = (runId: string, state: BusinessTaskState | null) => void

export function dayLabel(value: string, now = new Date()) {
  const date = new Date(value), today = new Date(now.getFullYear(), now.getMonth(), now.getDate())
  const day = new Date(date.getFullYear(), date.getMonth(), date.getDate())
  const days = Math.round((today.getTime() - day.getTime()) / 86400000)
  return days === 0 ? '今天' : days === 1 ? '昨天' : `${date.getMonth() + 1} 月 ${date.getDate()} 日`
}
export const shortTime = (value: string) => new Date(value).toLocaleTimeString('zh-CN', { hour: '2-digit', minute: '2-digit', hour12: false })

export function WorkbenchSidebar({ sessions, selected, merchant, loading, busy, blocked, deleting, error, options, choose, remove, load, guide }: {
  sessions: SessionPage; selected: string | null; merchant: boolean; loading: boolean; busy: boolean; blocked: boolean; deleting: string | null; error: string | null
  options: WorkbenchOptions; choose: (id: string | null) => void; remove: (session: SessionSummary) => void; load: (cursor?: string) => void; guide: (name: Guide) => void
}) {
  const [searching, setSearching] = useState(false), [query, setQuery] = useState('')
  const groups = new Map<string, SessionSummary[]>()
  for (const session of sessions.sessions.filter(item => (item.title || '未命名会话').toLowerCase().includes(query.trim().toLowerCase()))) {
    const key = dayLabel(session.last_activity_at)
    groups.set(key, [...(groups.get(key) ?? []), session])
  }
  const businessActive = options.businessView?.active
  return <aside className={`session-sidebar workbench-sidebar${businessActive ? ' workbench-business-sidebar' : ''}`} aria-label={businessActive ? '工作台导航' : '会话'}>
    {businessActive ? <>
      <div className="workbench-navigation-heading"><small>商枢工作台</small><h2>{merchant ? '店铺经营' : '我的购物'}</h2><p>{merchant ? '商品、订单与店铺服务' : '挑选好物，跟进每一笔订单'}</p></div>
      <nav className="workbench-side-nav" aria-label="工作台栏目">
        {options.navigation?.map(item => <button key={item.id} className={item.active ? 'active' : undefined} aria-current={item.active ? 'page' : undefined} aria-label={`前往${item.label}`} onClick={item.select}><Icon name={item.icon} />{item.label}</button>)}
        <button onClick={options.onOpenAssistant}><Icon name="chat" />{merchant ? '店铺助手' : '购物助手'}</button>
      </nav>
      <nav className="workbench-side-nav workbench-business-tools" aria-label="工作台帮助">
        <button onClick={() => guide('knowledge')}><Icon name="book" />知识中心</button>
        <button onClick={() => guide('operations')}><Icon name="audit" />标准操作</button>
        <button onClick={() => guide('settings')}><Icon name="settings" />设置</button>
      </nav>
      <div className="sidebar-brand-image"><strong>用好商品<br />创造更好的生活</strong><small>A Better Life</small></div>
    </> : <>
    <button className="new-session" aria-label="新建会话" disabled={blocked} onClick={() => choose(null)}><Icon name="plus" />新建对话</button>
    <nav className="workbench-side-nav" aria-label="助手功能">
      <button className={options.businessView?.active ? undefined : 'active'} aria-current={options.businessView?.active ? undefined : 'page'} onClick={() => { options.onOpenAssistant?.(); document.getElementById('message-input')?.focus() }}><Icon name="chat" />{merchant ? '店铺助手' : '购物助手'}</button>
      <button onClick={options.onTasks}><Icon name="order" />我的任务</button>
      <button onClick={() => guide('knowledge')}><Icon name="book" />知识中心</button>
      <button onClick={() => guide('operations')}><Icon name="audit" />标准操作</button>
      <button onClick={() => guide('settings')}><Icon name="settings" />设置</button>
    </nav>
    <div className="workbench-history-heading"><h2>历史对话</h2><button aria-label="搜索历史对话" aria-expanded={searching} onClick={() => { setSearching(value => !value); setQuery('') }}><Icon name="search" /></button></div>
    {searching && <input className="history-search" autoFocus type="search" value={query} placeholder="搜索对话标题" aria-label="搜索历史对话" onChange={event => setQuery(event.target.value)} />}
    <div className="session-list" aria-busy={loading}>
      {[...groups].map(([day, items]) => <section className="session-group" key={day}><h3>{day}</h3>{items.map(session => <div className="session-item" key={session.session_id}>
        <button className={`session-row ${session.session_id === selected ? 'selected' : ''}`} aria-label={`打开会话 ${session.session_id}`} aria-pressed={session.session_id === selected}
          disabled={deleting !== null || blocked} onClick={() => choose(session.session_id)}>
          <Icon name="chat" /><strong className="session-title">{session.title || '未命名会话'}</strong><time dateTime={session.last_activity_at}>{shortTime(session.last_activity_at)}</time>
        </button>
        <button className="session-delete" title="删除会话" aria-label={`删除会话 ${session.session_id}`} disabled={deleting !== null || blocked || busy && session.session_id === selected} onClick={() => remove(session)}><Icon name="archive" /></button>
      </div>)}</section>)}
      {!loading && !groups.size && <p className="empty-note">{query ? '没有匹配的对话。' : '还没有对话，从第一条消息开始。'}</p>}
      {error && <p role="alert" className="safe-error">{error}</p>}
    </div>
    <div className="sidebar-actions">{sessions.has_more && <button className="subtle" disabled={loading} onClick={() => load(sessions.next_cursor ?? undefined)}>加载更多会话</button>}
      <button className="subtle refresh-list" disabled={loading} onClick={() => load()}>刷新会话列表</button></div>
    <div className="sidebar-brand-image"><strong>用好商品<br />创造更好的生活</strong><small>A Better Life</small></div>
    </>}
  </aside>
}

const knowledge = [
  ['商品查询', '搜索商品并了解价格、描述与当前状态。'],
  ['订单与物流', '提供订单号后，核对订单及物流进度。'],
  ['操作提案', '助手先准备方案，查看具体变更后再确认执行。'],
]
export function WorkbenchGuide({ name, close, options, merchant, fill }: { name: Guide; close: () => void; options: WorkbenchOptions; merchant: boolean; fill: (prompt: string) => void }) {
  const title = name === 'knowledge' ? '知识中心' : name === 'operations' ? '标准操作' : '账户设置'
  return <ResponsivePanel label={title} modal close={close} side="right"><div className="workbench-guide">
    {name === 'knowledge' && <>{knowledge.map(([heading, detail]) => <section key={heading}><h3>{heading}</h3><p>{detail}</p></section>)}<p>查询以系统返回的业务记录为准，商品修改、购物车调整与发货均需核对后确认。</p></>}
    {name === 'operations' && <><p>选择一个操作模板，在输入框中核对内容后发送。</p>{(merchant ? [
      ['调整商品价格', '把青岚降噪耳机的价格改为 329 元，准备商品修改提案。'],
      ['准备发货方案', '为待发货订单准备发货提案，使用模拟承运商，并为每笔订单自动生成独立模拟运单号。'],
      ['查询商品', '搜索耳机。'],
    ] : [['查找商品', '搜索耳机。'], ['调整购物车', '把青岚降噪耳机的购物车数量改为 2。'], ['查询订单', '请帮我查询我的订单与物流']]).map(([label, prompt]) => <button key={label} onClick={() => { close(); fill(prompt) }}>{label}<Icon name="arrow" /></button>)}</>}
    {name === 'settings' && <><dl><dt>当前账户</dt><dd>{options.accountName}</dd><dt>身份</dt><dd>{merchant ? '商家用户' : '顾客用户'}</dd><dt>工作空间</dt><dd>{options.storeName}</dd></dl><button onClick={options.onSwitchIdentity}>退出并切换身份<Icon name="arrow" /></button></>}
  </div></ResponsivePanel>
}
