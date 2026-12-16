import { useCallback, useEffect, useState } from 'react'
import { authRequest } from '../../Auth/authApi.js'
import { formatUserDate } from './formatUserDate.js'

function formatDate(value, region) {
  return formatUserDate(value, region, {
    dateStyle: 'medium',
    timeStyle: 'short',
  })
}

export default function SecuritySettingsPage({ region }) {
  const [sessions, setSessions] = useState([])
  const [loading, setLoading] = useState(true)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')
  const [pendingAction, setPendingAction] = useState(null)
  const [passwordsVisible, setPasswordsVisible] = useState(false)
  const [passwords, setPasswords] = useState({ current: '', next: '', confirm: '' })

  const loadSessions = useCallback(async () => {
    try {
      setSessions(await authRequest('/api/auth/sessions'))
      setError('')
    } catch (loadError) {
      setError(loadError.message)
    } finally {
      setLoading(false)
    }
  }, [])

  useEffect(() => {
    let mounted = true
    async function loadInitialSessions() {
      try {
        const result = await authRequest('/api/auth/sessions')
        if (mounted) {
          setSessions(result)
          setError('')
        }
      } catch (loadError) {
        if (mounted) setError(loadError.message)
      } finally {
        if (mounted) setLoading(false)
      }
    }
    loadInitialSessions()
    return () => {
      mounted = false
    }
  }, [])

  async function revokeSession(sessionId) {
    setPendingAction({ type: 'revoke', sessionId })
  }

  async function signOutEverywhere() {
    setPendingAction({ type: 'all' })
  }

  async function executePendingAction() {
    if (!pendingAction) return
    setBusy(true)
    setError('')
    try {
      if (pendingAction.type === 'revoke') {
        await authRequest(`/api/auth/sessions/${encodeURIComponent(pendingAction.sessionId)}`, { method: 'DELETE' })
        setNotice('That device has been signed out.')
        await loadSessions()
      } else if (pendingAction.type === 'all') {
        await authRequest('/api/auth/logout-all', { method: 'POST' })
        window.dispatchEvent(new CustomEvent('legalsmart:session-ended', { detail: 'You have been signed out on all devices.' }))
      } else {
        await authRequest('/api/auth/password', {
          method: 'POST',
          body: JSON.stringify({ current_password: passwords.current, new_password: passwords.next }),
        })
        window.dispatchEvent(new CustomEvent('legalsmart:session-ended', {
          detail: 'Your password was changed. Sign in with the new password.',
        }))
      }
      setPendingAction(null)
      setPasswords({ current: '', next: '', confirm: '' })
    } catch (actionError) {
      setError(actionError.message)
      setBusy(false)
    }
  }

  async function changePassword(event) {
    event.preventDefault()
    if (passwords.next !== passwords.confirm) {
      setError('The new passwords do not match.')
      return
    }
    if (passwords.next.length < 8) {
      setError('Choose a password with at least 8 characters.')
      return
    }
    setError('')
    setPendingAction({ type: 'password' })
  }

  const strength = passwords.next.length < 8 ? 'Add at least 8 characters' :
    [/[a-z]/.test(passwords.next), /[A-Z]/.test(passwords.next), /\d/.test(passwords.next), /[^A-Za-z0-9]/.test(passwords.next)].filter(Boolean).length >= 3 ? 'Strong password' : 'Use a mix of letters, numbers, or symbols'

  return (
    <div className="workspace-page security-settings-page">
      <div className="page-intro">
        <div className="page-intro-copy">
          <span className="eyebrow">ACCOUNT PROTECTION</span>
          <h2>Security settings</h2>
          <p>Review signed-in devices, update your password, or end sessions you no longer use.</p>
        </div>
      </div>

      {error && <p className="workspace-alert workspace-error" role="alert">{error}</p>}
      {notice && <p className="workspace-alert workspace-success" role="status">{notice}</p>}

      <section className="security-card" aria-labelledby="active-sessions-title">
        <div className="security-card-heading">
          <div>
            <span className="eyebrow">CURRENT ACCESS</span>
            <h3 id="active-sessions-title">Active sessions</h3>
          </div>
          <button className="secondary-button" disabled={busy} onClick={signOutEverywhere} type="button">
            Sign out all devices
          </button>
        </div>
        <p className="security-help">Sessions expire after 30 minutes of inactivity, or after 7 days for remembered devices. Each session also has a maximum lifetime.</p>

        {loading ? <p className="security-empty">Loading sessions…</p> : sessions.length === 0 ? (
          <p className="security-empty">No active sessions were found.</p>
        ) : (
          <ul className="security-session-list">
            {sessions.map((session) => (
              <li className="security-session" key={session.id}>
                <div className="security-session-copy">
                  <strong>{session.current ? 'This device' : 'Signed-in device'}{session.current ? ' · Current session' : ''}</strong>
                  <span className="security-device">{session.device}</span>
                  <small>Last active {formatDate(session.last_activity_at, region)} · Expires {formatDate(session.expires_at, region)}</small>
                </div>
                {!session.current && (
                  <button
                    className="secondary-button"
                    disabled={busy}
                    onClick={() => revokeSession(session.id)}
                    type="button"
                  >
                    Revoke session
                  </button>
                )}
              </li>
            ))}
          </ul>
        )}
      </section>

      <section className="security-card" aria-labelledby="password-title">
        <div className="security-card-heading">
          <div>
            <span className="eyebrow">PASSWORD</span>
            <h3 id="password-title">Change your password</h3>
          </div>
        </div>
        <form className="security-password-form" onSubmit={changePassword}>
          <label className="workspace-field">Current password
            <input autoComplete="current-password" maxLength={128} onChange={(event) => setPasswords((value) => ({ ...value, current: event.target.value }))} required type={passwordsVisible ? 'text' : 'password'} value={passwords.current} />
          </label>
          <label className="workspace-field">New password
            <input autoComplete="new-password" minLength={8} maxLength={128} onChange={(event) => setPasswords((value) => ({ ...value, next: event.target.value }))} required type={passwordsVisible ? 'text' : 'password'} value={passwords.next} />
          </label>
          <label className="workspace-field">Confirm new password
            <input autoComplete="new-password" minLength={8} maxLength={128} onChange={(event) => setPasswords((value) => ({ ...value, confirm: event.target.value }))} required type={passwordsVisible ? 'text' : 'password'} value={passwords.confirm} />
          </label>
          <label className="security-visibility-toggle"><input checked={passwordsVisible} onChange={(event) => setPasswordsVisible(event.target.checked)} type="checkbox" /> Show passwords</label>
          <p className="security-password-strength">{strength}</p>
          <button className="primary-button" disabled={busy} type="submit">
            <span>{busy ? 'Updating…' : 'Update password'}</span><span aria-hidden="true">→</span>
          </button>
          <p className="security-help">Changing your password signs out every active device.</p>
        </form>
      </section>

      {pendingAction && <div className="settings-dialog-backdrop" onMouseDown={(event) => { if (event.target === event.currentTarget) { setPendingAction(null); setPasswords({ current: '', next: '', confirm: '' }) } }}>
        <section aria-labelledby="security-confirm-title" aria-modal="true" className="settings-dialog" role="alertdialog">
          <span className="eyebrow">CONFIRM SECURITY CHANGE</span>
          <h3 id="security-confirm-title">{pendingAction.type === 'password' ? 'Change your password?' : pendingAction.type === 'all' ? 'Sign out all devices?' : 'Revoke this session?'}</h3>
          <p>{pendingAction.type === 'password' ? 'Your current sessions will be ended. You will need to sign in again with the new password.' : pendingAction.type === 'all' ? 'Every active browser session for this account will be revoked, including this one.' : 'This browser session will be revoked immediately.'}</p>
          <div><button className="secondary-button" disabled={busy} onClick={() => { setPendingAction(null); setPasswords({ current: '', next: '', confirm: '' }) }} type="button">Cancel</button><button className="primary-button" disabled={busy} onClick={executePendingAction} type="button">{busy ? 'Working…' : 'Confirm'}</button></div>
        </section>
      </div>}
    </div>
  )
}
