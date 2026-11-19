import { useEffect, useState } from 'react'
import { Link, useNavigate } from 'react-router-dom'
import { useAuth } from '../Auth/useAuth.js'

function Signup() {
  const [localError, setLocalError] = useState('')
  const { signup, clearMessages, error: requestError, notice, busy } = useAuth()
  const navigate = useNavigate()

  useEffect(() => {
    document.title = 'Create account | LegalSmart'
    clearMessages()
  }, [clearMessages])

  // After successful signup the backend returns a notice; redirect to login
  useEffect(() => {
    if (notice) {
      const timer = setTimeout(() => navigate('/login', { replace: true }), 1200)
      return () => clearTimeout(timer)
    }
  }, [notice, navigate])

  function handleSubmit(event) {
    event.preventDefault()
    const formData = new FormData(event.currentTarget)
    const password = formData.get('password')
    const confirmPassword = formData.get('confirm-password')

    if (password !== confirmPassword) {
      setLocalError('Those passwords do not match. Please try again.')
      return
    }

    setLocalError('')
    signup({
      name: formData.get('full-name').trim(),
      email: formData.get('email').trim(),
      password,
    })
  }

  return (
    <div className="auth-form-wrap signup-wrap">
      <span className="eyebrow form-eyebrow">A FRESH START</span>
      <h2 className="form-title">Create your<br />account<span>.</span></h2>
      <p className="form-intro">Set up your LegalSmart workspace in just a moment.</p>

      {notice && <p className="form-notice" role="status">{notice}</p>}
      {(localError || requestError) && (
        <p className="form-error" role="alert">{localError || requestError}</p>
      )}

      <form className="auth-form signup-form" onSubmit={handleSubmit}>
        <label className="field-label" htmlFor="signup-name">Full name</label>
        <input
          className="auth-input"
          id="signup-name"
          name="full-name"
          type="text"
          autoComplete="name"
          placeholder="Your name"
          required
        />

        <label className="field-label" htmlFor="signup-email">Email address</label>
        <input
          className="auth-input"
          id="signup-email"
          name="email"
          type="email"
          autoComplete="email"
          placeholder="you@example.com"
          required
        />

        <label className="field-label" htmlFor="signup-password">Create password</label>
        <input
          className="auth-input"
          id="signup-password"
          name="password"
          type="password"
          autoComplete="new-password"
          placeholder="At least 8 characters"
          minLength={8}
          required
        />

        <label className="field-label" htmlFor="confirm-password">Confirm password</label>
        <input
          className="auth-input"
          id="confirm-password"
          name="confirm-password"
          type="password"
          autoComplete="new-password"
          placeholder="Enter your password again"
          minLength={8}
          required
        />

        <button className="primary-button" type="submit" disabled={busy}>
          <span>{busy ? 'Creating account…' : 'Create your account'}</span>
          <span aria-hidden="true">↗</span>
        </button>
      </form>

      <p className="form-switch">
        Already have an account?{' '}
        <Link className="text-button switch-link" to="/login">
          Sign in <span aria-hidden="true">→</span>
        </Link>
      </p>
      <p className="demo-note">Your password is securely hashed before it is stored.</p>
    </div>
  )
}

export default Signup
