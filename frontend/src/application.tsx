import { StrictMode } from 'react'
import { createRoot } from 'react-dom/client'
import { App } from './App'
import { CommerceApp } from './commerce/CommerceApp'
import './styles.css'

createRoot(document.getElementById('root')!).render(<StrictMode>{window.location.pathname.startsWith('/app') || window.location.pathname.startsWith('/demo/app') ? <CommerceApp /> : <App />}</StrictMode>)
