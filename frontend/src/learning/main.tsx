import { lazy, StrictMode, Suspense } from 'react'
import { createRoot } from 'react-dom/client'
import { CodeAtlas } from './CodeAtlas'

const LiveAtlas = lazy(() => import('./LiveAtlas'))
const live = new URLSearchParams(window.location.search).get('mode') === 'live'
createRoot(document.getElementById('root')!).render(<StrictMode>{live ? <Suspense fallback={<p className="reference-source-empty">正在连接实时请求…</p>}><LiveAtlas /></Suspense> : <CodeAtlas />}</StrictMode>)
