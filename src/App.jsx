import { useEffect, useState } from 'react'
import { Navigate, Route, Routes, useLocation, useParams } from 'react-router-dom'
import { useAuth } from './Auth/useAuth.js'
import { authRequest } from './Auth/authApi.js'
import { onForegroundMessage } from './notifications/firebaseClient.js'
import Login from './Components/Login.jsx'
import Signup from './Components/Signup.jsx'
import ThemeToggle from './Components/ThemeToggle.jsx'
import Dashboard from './Components/Dashboard/Dashboard.jsx'
import PublicPaymentPage from './Components/PublicPaymentPage.jsx'
import './App.css'

const authLayoutClasses = {
  page: [
    'auth-page grid min-h-screen',
    'grid-cols-[minmax(380px,1.04fr)_minmax(460px,0.96fr)]',
    'max-[900px]:grid-cols-[minmax(300px,0.85fr)_minmax(400px,1.15fr)]',
    'max-[760px]:block',
  ].join(' '),
  visual: [
    'auth-visual min-h-screen',
    'px-[clamp(36px,6.3vw,96px)] pt-[46px] pb-8',
    'max-[900px]:px-[34px]',
    'max-[760px]:min-h-0 max-[760px]:px-[25px] max-[760px]:pt-5 max-[760px]:pb-3',
    'max-[370px]:px-[19px]',
  ].join(' '),
  panel: [
    'auth-panel flex min-h-screen flex-col',
    'px-[clamp(36px,7vw,104px)] pt-[46px] pb-[29px]',
    'max-[900px]:px-[42px]',
    'max-[760px]:min-h-0 max-[760px]:px-[25px] max-[760px]:pt-[18px] max-[760px]:pb-5',
    'max-[370px]:px-[19px]',
  ].join(' '),
}

function AuthShell({ children, theme, onToggleTheme }) {
  return (
    <main className={authLayoutClasses.page}>
      <aside className={authLayoutClasses.visual} aria-label="LegalSmart introduction">
        <div className="visual-topline">
          <a className="brand brand-on-dark" href="/" aria-label="LegalSmart home">
            <span className="brand-mark" aria-hidden="true">L</span>
            <span>Legal<span className="brand-light">Smart</span></span>
          </a>
          <span className="secure-label"><span aria-hidden="true">✳</span> YOUR SPACE, SECURED</span>
        </div>
        <div className="visual-copy">
          <span className="eyebrow visual-eyebrow">CLARITY IN EVERY CASE</span>
          <h1>Make room<br />for <em>what matters.</em></h1>
          <p>Bring your legal work into focus. A thoughtful workspace for your cases, documents, and the people behind them.</p>
          <div className="visual-rule"><span></span><span></span><span></span></div>
          <span className="visual-caption">A little more clarity. A lot more confidence.</span>
        </div>
        <div className="visual-bottom">
          <span>BUILT FOR YOUR NEXT CHAPTER</span>
          <span>01 — 03</span>
        </div>
      </aside>
      <section className={authLayoutClasses.panel}>
        <div className="auth-panel-top">
          <span>WELCOME TO LEGALSMART</span>
          <span className="panel-dot" aria-hidden="true"></span>
          <ThemeToggle onToggle={onToggleTheme} theme={theme} />
        </div>
        {children}
        <footer className="auth-footer">
          <span>© 2026 LEGALSMART</span>
          <span>MADE FOR PEACE OF MIND</span>
        </footer>
      </section>
    </main>
  )
}

function PublicPaymentRoute() {
  const { token } = useParams()
  return <PublicPaymentPage token={token} />
}

function dashboardDestination(state) {
  const from = state?.from
  if (
    typeof from?.pathname === 'string'
    && (from.pathname === '/dashboard' || from.pathname.startsWith('/dashboard/'))
  ) {
    return `${from.pathname}${from.search || ''}${from.hash || ''}`
  }
  return '/dashboard'
}

export default function App() {
  const { user, isCheckingSession } = useAuth()
  const location = useLocation()
  const [themeMode, setThemeMode] = useState(() => {
    try {
      const saved = window.localStorage.getItem('legalsmart-theme')
      return ['light', 'dark', 'system'].includes(saved) ? saved : 'system'
    } catch {
      return 'system'
    }
  })
  const [systemDark, setSystemDark] = useState(
    () => window.matchMedia?.('(prefers-color-scheme: dark)').matches || false,
  )
  const [settingsState, setSettingsState] = useState({
    userId: null,
    data: null,
    loaded: false,
    error: '',
  })
  const [settingsReloadKey, setSettingsReloadKey] = useState(0)
  const settings = user && settingsState.userId === user.id ? settingsState.data : null
  const settingsLoaded = Boolean(user && settingsState.userId === user.id && settingsState.loaded)
  const settingsError = user && settingsState.userId === user.id ? settingsState.error : ''
  const theme = themeMode === 'system' ? (systemDark ? 'dark' : 'light') : themeMode

  useEffect(() => {
    document.documentElement.dataset.theme = theme
    document.documentElement.style.colorScheme = theme
    try {
      window.localStorage.setItem('legalsmart-theme', themeMode)
    } catch {
      // Keep the selected appearance for this session when storage is unavailable.
    }
  }, [theme, themeMode])

  useEffect(() => {
    const query = window.matchMedia?.('(prefers-color-scheme: dark)')
    if (!query) return undefined
    const update = (event) => setSystemDark(event.matches)
    query.addEventListener?.('change', update)
    return () => query.removeEventListener?.('change', update)
  }, [])

  useEffect(() => {
    document.title = user ? 'Dashboard | LegalSmart' : 'LegalSmart'
  }, [user])

  useEffect(() => {
    let active = true
    if (isCheckingSession || !user) return () => { active = false }
    authRequest('/api/settings').then((savedSettings) => {
      if (!active) return
      setSettingsState({
        userId: user.id,
        data: savedSettings,
        loaded: true,
        error: '',
      })
    }).catch((loadError) => {
      if (active) {
        setSettingsState({
          userId: user.id,
          data: null,
          loaded: true,
          error: loadError.message,
        })
      }
    })
    return () => { active = false }
  }, [isCheckingSession, settingsReloadKey, user])

  useEffect(() => {
    if (!user) return undefined
    let active = true
    let unsubscribe
    onForegroundMessage((payload) => {
      if (!active || Notification.permission !== 'granted') return
      const title = payload.notification?.title || 'LegalSmart Reminder'
      const body = payload.notification?.body || 'Open LegalSmart to view your reminder.'
      const data = payload.data || {}
      navigator.serviceWorker.ready.then((registration) => (
        registration.showNotification(title, {
          body,
          icon: '/favicon.svg',
          tag: `legalsmart-${data.notification_id || 'reminder'}`,
          data: { targetPath: data.target_path || '/dashboard' },
        })
      )).catch((notificationError) => {
        console.error('Could not display a foreground push notification:', notificationError.message)
      })
    }).then((stopListening) => {
      if (active) unsubscribe = stopListening
      else stopListening()
    }).catch((listenError) => {
      if (active) console.error('Could not listen for foreground push notifications:', listenError.message)
    })
    return () => {
      active = false
      unsubscribe?.()
    }
  }, [user])

  async function toggleTheme() {
    const next = theme === 'dark' ? 'light' : 'dark'
    setThemeMode(next)
    if (!user) return
    try {
      await authRequest('/api/settings/appearance', {
        method: 'PUT',
        body: JSON.stringify({ theme: next }),
      })
    } catch (saveError) {
      console.error('Could not save appearance preference:', saveError.message)
    }
  }

  function updateSettings(updates) {
    setSettingsState((current) => (
      user && current.userId === user.id
        ? { ...current, data: { ...(current.data || {}), ...updates } }
        : current
    ))
  }

  function retrySettings() {
    setSettingsState((current) => (
      user && current.userId === user.id
        ? { ...current, loaded: false, error: '' }
        : current
    ))
    setSettingsReloadKey((current) => current + 1)
  }

  if (isCheckingSession) {
    return <main className="session-loading" aria-live="polite">Checking your secure session…</main>
  }

  return (
    <Routes>
      <Route path="/pay/:token" element={<PublicPaymentRoute />} />
      <Route path="/login" element={user
        ? <Navigate to={dashboardDestination(location.state)} replace />
        : <AuthShell onToggleTheme={toggleTheme} theme={theme}><Login /></AuthShell>} />
      <Route path="/register" element={user
        ? <Navigate to="/dashboard" replace />
        : <AuthShell onToggleTheme={toggleTheme} theme={theme}><Signup /></AuthShell>} />
      <Route path="/dashboard/*" element={user
        ? <Dashboard
          onAppearanceChange={setThemeMode}
          onSettingsChange={updateSettings}
          onRetrySettings={retrySettings}
          onToggleTheme={toggleTheme}
          settings={settings}
          settingsError={settingsError}
          settingsLoaded={settingsLoaded}
          theme={theme}
          themeMode={themeMode}
        />
        : <Navigate
          replace
          state={{ from: { pathname: location.pathname, search: location.search, hash: location.hash } }}
          to="/login"
        />} />
      <Route path="*" element={<Navigate to={user ? '/dashboard' : '/login'} replace />} />
    </Routes>
  )
}
