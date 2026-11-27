import { useEffect, useState } from 'react'
import { Navigate, Route, Routes } from 'react-router-dom'
import { useAuth } from './Auth/useAuth.js'
import { authRequest } from './Auth/authApi.js'
import Login from './Components/Login.jsx'
import Signup from './Components/Signup.jsx'
import ThemeToggle from './Components/ThemeToggle.jsx'
import Dashboard from './Components/Dashboard/Dashboard.jsx'
import PublicPaymentPage from './Components/PublicPaymentPage.jsx'
import './App.css'

function App() {
  const { page, user, isCheckingSession } = useAuth()
  const [themeMode, setThemeMode] = useState(() => {
// ---------------------------------------------------------------------------
// Theme
// ---------------------------------------------------------------------------
function useTheme() {
  const [theme, setTheme] = useState(() => {
    try {
      const stored = window.localStorage.getItem('legalsmart-theme')
      return ['light', 'dark', 'system'].includes(stored) ? stored : 'system'
    } catch {
      return 'system'
    }
  })
  const [systemDark, setSystemDark] = useState(() => window.matchMedia?.('(prefers-color-scheme: dark)').matches || false)
  const [settings, setSettings] = useState(null)
  const [settingsOwner, setSettingsOwner] = useState('')
  const [settingsReloadKey, setSettingsReloadKey] = useState(0)
  const [settingsError, setSettingsError] = useState('')
  const settingsLoaded = Boolean(user?.email && settingsOwner === user.email)
  const currentSettings = settingsLoaded ? settings : null
  const theme = themeMode === 'system' ? (systemDark ? 'dark' : 'light') : themeMode
  const publicPaymentMatch = window.location.pathname.match(/^\/pay\/([A-Za-z0-9_-]{40,100})\/?$/)

  function applyThemeMode(mode, ownerEmail = '') {
    setThemeMode(mode)
    try {
      const key = ownerEmail ? `legalsmart-theme:${ownerEmail.trim().toLowerCase()}` : 'legalsmart-theme'
      window.localStorage.setItem(key, mode)
    } catch {
      // Keep the selected theme for this session when storage is unavailable.
    }
  }

  async function toggleTheme() {
    const mode = theme === 'dark' ? 'light' : 'dark'
    applyThemeMode(mode, page === 'dashboard' ? user?.email : '')
    if (page !== 'dashboard') return
    try {
      const saved = await authRequest('/api/settings/appearance', {
        method: 'PUT',
        body: JSON.stringify({ theme: mode }),
      })
      setSettings((current) => ({ ...(current || {}), appearance_preferences: { theme: saved.theme }, appearance_configured: true }))
      setSettingsError('')
    } catch (saveError) {
      setSettingsError(`Theme changed on this device, but could not be saved to your account: ${saveError.message}`)
    }
  }

  useEffect(() => {
    document.documentElement.dataset.theme = theme
    document.documentElement.style.colorScheme = theme
    try {
      window.localStorage.setItem('legalsmart-theme', theme)
    } catch {
      // The selected theme still applies for this session when storage is unavailable.
    }
  }, [theme])

  useEffect(() => {
    const query = window.matchMedia?.('(prefers-color-scheme: dark)')
    if (!query) return undefined
    const update = (event) => setSystemDark(event.matches)
    query.addEventListener?.('change', update)
    return () => query.removeEventListener?.('change', update)
  }, [])

  useEffect(() => {
    let mounted = true
    if (page !== 'dashboard' || !user?.email) return undefined
    authRequest('/api/settings').then((loaded) => {
      if (!mounted) return
      setSettingsError('')
      setSettings(loaded)
      setSettingsOwner(user.email)
      if (loaded.appearance_configured && loaded.appearance_preferences?.theme) {
        applyThemeMode(loaded.appearance_preferences.theme, user.email)
      } else {
        let accountTheme = 'system'
        try {
          accountTheme = window.localStorage.getItem(`legalsmart-theme:${user.email.trim().toLowerCase()}`) || 'system'
        } catch {
          // System appearance remains the fallback when browser storage is unavailable.
        }
        applyThemeMode(accountTheme, user.email)
      }
    }).catch((loadError) => {
      if (!mounted) return
      setSettings(null)
      setSettingsError(`Settings could not be loaded: ${loadError.message}`)
      setSettingsOwner(user.email)
      let accountTheme = 'system'
      try {
        accountTheme = window.localStorage.getItem(`legalsmart-theme:${user.email.trim().toLowerCase()}`) || 'system'
      } catch {
        // System appearance remains the fallback when browser storage is unavailable.
      }
      applyThemeMode(accountTheme, user.email)
    })
    return () => { mounted = false }
  }, [page, user?.email, settingsReloadKey])

  function updateSettings(updates) {
    setSettings((current) => ({ ...(current || {}), ...updates }))
    setSettingsError('')
  }

  function setAppearance(mode) {
    applyThemeMode(mode, user?.email)
  }

  function retrySettings() {
    setSettings(null)
    setSettingsOwner('')
    setSettingsError('')
    setSettingsReloadKey((current) => current + 1)
  }

  useEffect(() => {
    document.title = page === 'dashboard'
      ? 'Dashboard | LegalSmart'
      : page === 'signup'
        ? 'Create account | LegalSmart'
        : 'Sign in | LegalSmart'
  }, [page])

  if (isCheckingSession) {
    return <main className="session-loading" aria-live="polite">Checking your secure session…</main>
  }

  if (page === 'dashboard') {
    return <Dashboard onToggleTheme={toggleTheme} theme={theme} />
  }

  return (
    <main className="auth-page">
      <aside className="auth-visual" aria-label="LegalSmart introduction">
        <div className="visual-topline">
          <a className="brand brand-on-dark" href="#home" aria-label="LegalSmart home">
            <span className="brand-mark" aria-hidden="true">L</span>
            <span>Legal<span className="brand-light">Smart</span></span>
          </a>
          <span className="secure-label"><span aria-hidden="true">✳</span> YOUR SPACE, SECURED</span>
        </div>
        <div className="visual-copy" id="home">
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
      <section className="auth-panel">
        <div className="auth-panel-top">
          <span>WELCOME TO LEGALSMART</span>
          <span className="panel-dot" aria-hidden="true"></span>
          <ThemeToggle onToggle={toggleTheme} theme={theme} />
        </div>
        {children}
        <footer className="auth-footer">
          <span>© 2025 LEGALSMART</span>
          <span>MADE FOR PEACE OF MIND</span>
        </footer>
      </section>
    </main>
  )
}

// ---------------------------------------------------------------------------
// App root
// ---------------------------------------------------------------------------
function App() {
  const [theme, toggleTheme] = useTheme()
  const { isAuthenticated, isCheckingSession } = useAuth()

  if (isCheckingSession) {
    return <main className="session-loading" aria-live="polite">Checking your secure session…</main>
  }

  return (
    <Routes>
      {/* Login */}
      <Route
        path="/login"
        element={
          <RequireGuest>
            <AuthShell theme={theme} toggleTheme={toggleTheme}>
              <Login />
            </AuthShell>
          </RequireGuest>
        }
      />

      {/* Register */}
      <Route
        path="/register"
        element={
          <RequireGuest>
            <AuthShell theme={theme} toggleTheme={toggleTheme}>
              <Signup />
            </AuthShell>
          </RequireGuest>
        }
      />

      {/* Dashboard — all sub-routes handled inside Dashboard */}
      <Route
        path="/dashboard/*"
        element={
          <RequireAuth>
            <Dashboard theme={theme} onToggleTheme={toggleTheme} />
          </RequireAuth>
        }
      />

      {/* Root and anything else → redirect based on auth state */}
      <Route
        path="*"
        element={
          isAuthenticated
            ? <Navigate to="/dashboard" replace />
            : <Navigate to="/login" replace />
        }
      />
    </Routes>
  )
}

export default App
