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

  const login = useCallback(async ({ email, password }) => {
    setBusy(true)
    setError('')
    setNotice('')
    try {
      const authenticatedUser = await authRequest('/api/auth/login', {
        method: 'POST',
        body: JSON.stringify({ email, password }),
      })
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
      setNotice('')
      setBusy(false)
    }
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
    clearMessages,
  }), [user, notice, error, busy, isCheckingSession, login, signup, logout, clearMessages])

  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>
}
