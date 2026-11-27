import { useCallback, useEffect, useMemo, useState } from 'react'
import AuthContext from './authContextValue.js'
import { authRequest } from './authApi.js'

export function AuthProvider({ children }) {
  const [user, setUser] = useState(null)
  const [notice, setNotice] = useState('')
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const [isCheckingSession, setIsCheckingSession] = useState(true)

  // On mount: restore session from the existing access cookie
  useEffect(() => {
    let mounted = true
    async function restoreSession() {
      let restoredUser
      let lastError

      try {
        for (let attempt = 0; attempt < 3; attempt += 1) {
          try {
            restoredUser = await authRequest('/api/auth/me', {
              signal: AbortSignal.timeout(5000),
            })
            lastError = null
            break
          } catch (sessionError) {
            lastError = sessionError
            const retryable = !sessionError.status || sessionError.status >= 500
            if (!retryable || attempt === 2) break
            await new Promise((resolve) => setTimeout(resolve, 500 * (attempt + 1)))
          }
        }

        if (mounted && restoredUser) {
          setUser(restoredUser)
          setPage('dashboard')
          setError('')
        } else if (mounted && lastError?.status !== 401 && lastError) {
          setError(lastError.message)
      try {
        const restoredUser = await authRequest('/api/auth/me')
        if (mounted) setUser(restoredUser)
      } catch (sessionError) {
        // 401 is expected when not logged in — silence it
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
  }, [])

  const login = useCallback(async ({ email, password, rememberMe = false }) => {
    setBusy(true)
    setError('')
    setNotice('')
    try {
      await authRequest('/api/auth/login', {
        method: 'POST',
        body: JSON.stringify({ email, password, remember_me: rememberMe }),
      })
      let authenticatedUser
      try {
        authenticatedUser = await authRequest('/api/auth/me')
      } catch (sessionError) {
        if (sessionError.status === 401) {
          throw new Error('Sign-in completed, but the session could not be verified. Check your browser cookie settings and try again.')
        }
        throw sessionError
      }
      setUser(authenticatedUser)
    } catch (loginError) {
      setError(loginError.message)
    } finally {
      setBusy(false)
    }
  }, [])

  const signup = useCallback(async ({ name, email, password }) => {
    setBusy(true)
    setError('')
    setNotice('')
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
  }, [])

  const logout = useCallback(async () => {
    setBusy(true)
    setError('')
    try {
      await authRequest('/api/auth/logout', { method: 'POST' })
    } catch {
      // Even on failure we clear local state so the user can re-authenticate
    } finally {
      setUser(null)
      setNotice('You have signed out of LegalSmart.')
      setBusy(false)
    }
  }, [])

  const updateUser = useCallback((updates) => {
    setUser((current) => current ? { ...current, ...updates } : current)
  }, [])

  const updateUser = useCallback((updates) => {
    setUser((current) => current ? { ...current, ...updates } : current)
  }, [])

  const clearMessages = useCallback(() => {
    setError('')
    setNotice('')
  }, [])

  const value = useMemo(() => ({
    user,
    notice,
    error,
    busy,
    isCheckingSession,
    isAuthenticated: Boolean(user),
    login,
    signup,
    logout,
    updateUser,
    showLogin,
    showSignup,
  }), [
    page,
    user,
    notice,
    error,
    busy,
    isCheckingSession,
    login,
    signup,
    logout,
    updateUser,
    showLogin,
    showSignup,
  ])
    clearMessages,
  }), [user, notice, error, busy, isCheckingSession, login, signup, logout, clearMessages])

  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>
}
