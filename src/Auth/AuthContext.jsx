import { useCallback, useEffect, useMemo, useState } from 'react'
import { useLocation, useNavigate } from 'react-router-dom'
import AuthContext from './authContextValue.js'
import { authRequest } from './authApi.js'

function dashboardPath(page) {
  return page === 'overview' || page === 'dashboard'
    ? '/dashboard'
    : `/dashboard/${page}`
}

export function AuthProvider({ children }) {
  const [user, setUser] = useState(null)
  const [notice, setNotice] = useState('')
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const [isCheckingSession, setIsCheckingSession] = useState(true)
  const navigate = useNavigate()
  const location = useLocation()
  const page = location.pathname.startsWith('/dashboard')
    ? 'dashboard'
    : location.pathname === '/register' ? 'signup' : 'login'

  const setPage = useCallback((target) => {
    if (target === 'login') navigate('/login')
    else if (target === 'signup') navigate('/register')
    else navigate(dashboardPath(target))
  }, [navigate])

  const clearMessages = useCallback(() => {
    setError('')
    setNotice('')
  }, [])

  useEffect(() => {
    let mounted = true
    async function restoreSession() {
      try {
        const restoredUser = await authRequest('/api/auth/me')
        if (mounted) setUser(restoredUser)
      } catch (sessionError) {
        if (mounted && sessionError.status !== 401) {
          setError(sessionError.message)
        }
      } finally {
        if (mounted) setIsCheckingSession(false)
      }
    }
    restoreSession()
    return () => { mounted = false }
  }, [])

  useEffect(() => {
    function handleExpiredSession() {
      setUser(null)
      setPage('login')
      setNotice('')
      setError('Your session expired. Sign in again to continue.')
      setBusy(false)
    }

    function handleEndedSession(event) {
      setUser(null)
      setPage('login')
      setError('')
      setNotice(event.detail || 'You have been signed out.')
      setBusy(false)
    }

    window.addEventListener('legalsmart:session-expired', handleExpiredSession)
    window.addEventListener('legalsmart:session-ended', handleEndedSession)
    return () => {
      window.removeEventListener('legalsmart:session-expired', handleExpiredSession)
      window.removeEventListener('legalsmart:session-ended', handleEndedSession)
    }
  }, [setPage])

  const login = useCallback(async ({ email, password, rememberMe = false }) => {
    setBusy(true)
    clearMessages()
    try {
      const authenticatedUser = await authRequest('/api/auth/login', {
        method: 'POST',
        body: JSON.stringify({ email, password, remember_me: rememberMe }),
      })
      setUser(authenticatedUser)
      const from = location.state?.from
      const destination = typeof from?.pathname === 'string'
        && (from.pathname === '/dashboard' || from.pathname.startsWith('/dashboard/'))
        ? `${from.pathname}${from.search || ''}${from.hash || ''}`
        : '/dashboard'
      navigate(destination, { replace: true })
    } catch (loginError) {
      setError(loginError.message)
    } finally {
      setBusy(false)
    }
  }, [clearMessages, location.state, navigate])

  const signup = useCallback(async ({ name, email, password }) => {
    setBusy(true)
    clearMessages()
    try {
      await authRequest('/api/auth/signup', {
        method: 'POST',
        body: JSON.stringify({ name, email, password }),
      })
      setNotice('Your account is ready. Sign in to continue.')
    } catch (signupError) {
      setError(signupError.message)
    } finally {
      setBusy(false)
    }
  }, [clearMessages])

  const logout = useCallback(async () => {
    setBusy(true)
    clearMessages()
    try {
      await authRequest('/api/auth/logout', { method: 'POST' })
      setNotice('You have signed out of LegalSmart.')
    } catch (logoutError) {
      setError(`You were signed out on this device, but the server could not revoke the session: ${logoutError.message}`)
    } finally {
      setUser(null)
      navigate('/login', { replace: true })
      setBusy(false)
    }
  }, [clearMessages, navigate])

  const updateUser = useCallback((updates) => {
    setUser((current) => current ? { ...current, ...updates } : current)
  }, [])
  const showLogin = useCallback(() => setPage('login'), [setPage])
  const showSignup = useCallback(() => setPage('signup'), [setPage])

  const value = useMemo(() => ({
    user,
    page,
    notice,
    error,
    busy,
    isCheckingSession,
    isAuthenticated: Boolean(user),
    login,
    signup,
    logout,
    updateUser,
    clearMessages,
    setPage,
    showLogin,
    showSignup,
  }), [
    user, page, notice, error, busy, isCheckingSession, login, signup,
    logout, updateUser, clearMessages, setPage, showLogin, showSignup,
  ])

  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>
}
