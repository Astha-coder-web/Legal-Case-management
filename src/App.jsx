import { useEffect, useState } from 'react'
import { Navigate, Route, Routes } from 'react-router-dom'
import { useAuth } from './Auth/useAuth.js'
import Login from './Components/Login.jsx'
import Signup from './Components/Signup.jsx'
import ThemeToggle from './Components/ThemeToggle.jsx'
import Dashboard from './Components/Dashboard/Dashboard.jsx'
import './App.css'

// ---------------------------------------------------------------------------
// Theme
// ---------------------------------------------------------------------------
function useTheme() {
  const [theme, setTheme] = useState(() => {
    try {
      return window.localStorage.getItem('legalsmart-theme') === 'dark' ? 'dark' : 'light'
    } catch {
      return 'light'
    }
  })

  useEffect(() => {
    document.documentElement.dataset.theme = theme
    document.documentElement.style.colorScheme = theme
    try {
      window.localStorage.setItem('legalsmart-theme', theme)
    } catch {
      // Theme still applies for this session
    }
  }, [theme])

  const toggle = () => setTheme((t) => (t === 'dark' ? 'light' : 'dark'))
  return [theme, toggle]
}

// ---------------------------------------------------------------------------
// Route guards
// ---------------------------------------------------------------------------
function RequireAuth({ children }) {
  const { isAuthenticated, isCheckingSession } = useAuth()
  if (isCheckingSession) {
    return <main className="session-loading" aria-live="polite">Checking your secure session…</main>
  }
  if (!isAuthenticated) {
    return <Navigate to="/login" replace />
  }
  return children
}

function RequireGuest({ children }) {
  const { isAuthenticated, isCheckingSession } = useAuth()
  if (isCheckingSession) {
    return <main className="session-loading" aria-live="polite">Checking your secure session…</main>
  }
  if (isAuthenticated) {
    return <Navigate to="/dashboard" replace />
  }
  return children
}

// ---------------------------------------------------------------------------
// Auth page shell — wraps Login and Signup with the visual left panel
// ---------------------------------------------------------------------------
function AuthShell({ theme, toggleTheme, children }) {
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
