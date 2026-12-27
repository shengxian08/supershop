import { useEffect, useState } from 'react'
import type { ApiClient } from '../api/client'
import type { DemoConfig } from '../api/contracts'
import { Icon } from './Icon'

export function StatusHeader({ api }: { api: ApiClient }) {
  const [config, setConfig] = useState<DemoConfig | null>(null)
  const [configFailed, setConfigFailed] = useState(false)
  const [health, setHealth] = useState({ live: '检查中', ready: '检查中' })
  useEffect(() => {
    const controller = new AbortController()
    void api.config(controller.signal).then(value => {
      if (!controller.signal.aborted) setConfig(value)
    }).catch(() => { if (!controller.signal.aborted) setConfigFailed(true) })
    for (const kind of ['live', 'ready'] as const) {
      void api.health(kind, controller.signal).then(ok => {
        if (!controller.signal.aborted) setHealth(old => ({ ...old, [kind]: ok ? '正常' : '异常' }))
      }).catch(() => {
        if (!controller.signal.aborted) setHealth(old => ({ ...old, [kind]: '异常' }))
      })
    }
    return () => controller.abort()
  }, [api])
  return <>
    <header className="status-header">
      <a className="brand" href="/" aria-label="电商 Agent 首页">
        <svg viewBox="0 0 40 40" width="40" height="40" aria-hidden="true">
          <path fill="#16a5b2" d="M20 1 39 11 39 29 20 39 1 29 1 11z" />
          <path fill="#fff" d="m2 20 18-10 18 10-18 10z" />
        </svg><span>电商 Agent</span>
      </a>
      <div className="status-items"><strong className="demo-tag">{config ? config.deterministic ? '离线演示' : '真实模型演示' : '模式检查中'}</strong>
        <details className="service-status"><summary><i className={`dot ${Object.values(health).every(value => value === '正常') ? 'good' : ''}`} />服务状态</summary>
          <div className="service-popover">{(['live', 'ready'] as const).map(kind => <span key={kind} className="health-status">
            {kind === 'live' ? '服务进程' : '数据库连接'}<strong>{health[kind]}</strong>
          </span>)}</div>
        </details>
      </div>
    </header>
    <div className="mode-notice" role="status"><Icon name="info" />
      {config?.notice ?? (configFailed ? '无法读取演示配置，请检查服务是否就绪。' : '正在读取演示模式…')}
      {Object.values(health).includes('异常') && <span className="service-warning">服务连接异常，请检查服务状态</span>}
    </div>
  </>
}
