import { useState } from 'react'
import { Link } from 'react-router-dom'
import { useAuth } from '../Auth/useAuth.js'

function Login() {
  const { user, notice, error, busy, login, showSignup } = useAuth()
  const [showPassword, setShowPassword] = useState(false)

  function handleSubmit(event) {
    event.preventDefault()
    const formData = new FormData(event.currentTarget)
    login({
      email: formData.get('email').trim(),
      password: formData.get('password'),
      rememberMe: formData.get('remember-me') === 'on',
    })
  }

  return (
    <div className="auth-form-wrap">
      <span className="eyebrow form-eyebrow">YOUR WORKSPACE AWAITS</span>
      <h2 className="form-title">Welcome back<span>.</span></h2>
      <p className="form-intro">Sign in to pick up right where you left off.</p>

      {notice && <p className="form-notice" role="status">{notice}</p>}
      {error && <p className="form-error" role="alert">{error}</p>}

      <form className="auth-form" onSubmit={handleSubmit}>
        <label className="field-label" htmlFor="login-email">Email address</label>
        <input
          className="auth-input"
          id="login-email"
          name="email"
          type="email"
          autoComplete="email"
          placeholder="you@example.com"
          defaultValue={user?.email || ''}
          required
        />

        <label className="field-label" htmlFor="login-password">Password</label>
        <div className="password-field">
          <input
            className="auth-input"
            id="login-password"
            name="password"
            type={showPassword ? 'text' : 'password'}
            autoComplete="current-password"
            placeholder="Enter your password"
            required
          />
          <button
            className="password-toggle text-button"
            type="button"
            aria-controls="login-password"
            aria-label={showPassword ? 'Hide password' : 'Show password'}
            aria-pressed={showPassword}
            onClick={() => setShowPassword((visible) => !visible)}
          >
            {showPassword ? 'Hide' : 'Show'}
          </button>
        </div>

        <label className="remember-me-option">
          <input name="remember-me" type="checkbox" />
          <span>Remember me on this device</span>
        </label>

        <button className="primary-button" type="submit" disabled={busy}>
          <span>{busy ? 'Signing in…' : 'Sign in to your account'}</span>
          <span aria-hidden="true">↗</span>
        </button>
      </form>

      <p className="form-switch">
        New to LegalSmart?{' '}
        <Link className="text-button switch-link" to="/register">
          Create an account <span aria-hidden="true">→</span>
        </Link>
      </p>
      <p className="demo-note">Your session uses a protected, HTTP-only cookie and is verified on the server.</p>
    </div>
  )
}

export default Login
