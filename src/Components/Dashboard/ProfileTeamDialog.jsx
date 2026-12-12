import { useEffect, useState } from 'react'
import { authRequest } from '../../Auth/authApi.js'

const permissionOptions = [
  ['no_access', 'No Access'],
  ['read_only', 'Read Only'],
  ['read_write', 'Read + Write'],
]

const permissionSelectClass = (value) =>
  `permission-select permission-${value.replaceAll('_', '-')}`

export default function ProfileTeamDialog({ profileId, profileName, open, onClose, onChanged }) {
  const [query, setQuery] = useState('')
  const [matches, setMatches] = useState([])
  const [members, setMembers] = useState([])
  const [selected, setSelected] = useState(null)
  const [casePermission, setCasePermission] = useState('read_only')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')

  async function loadMembers() {
    if (!profileId) return
    const result = await authRequest(`/api/profiles/${profileId}/members`)
    setMembers(result.items || [])
  }

  useEffect(() => {
    if (open && profileId) loadMembers().catch((loadError) => setError(loadError.message))
  }, [open, profileId])

  useEffect(() => {
    if (!open || query.trim().length < 2) {
      setMatches([])
      return
    }
    const timeout = window.setTimeout(async () => {
      try {
        const result = await authRequest(
          `/api/profiles/users/search?q=${encodeURIComponent(query.trim())}&profile_id=${encodeURIComponent(profileId)}`,
        )
        setMatches(result.items || [])
      } catch (searchError) {
        setError(searchError.message)
      }
    }, 250)
    return () => window.clearTimeout(timeout)
  }, [open, query, profileId])

  async function addMember() {
    if (!selected) return
    setBusy(true)
    setError('')
    try {
      await authRequest(`/api/profiles/${profileId}/members`, {
        method: 'POST',
        body: JSON.stringify({ user_id: selected.id, case_permission: casePermission }),
      })
      setSelected(null)
      setCasePermission('read_only')
      setQuery('')
      setMatches([])
      await loadMembers()
      onChanged?.()
    } catch (addError) {
      setError(addError.message)
    } finally {
      setBusy(false)
    }
  }

  async function updateMember(member, value) {
    setBusy(true)
    setError('')
    try {
      await authRequest(`/api/profiles/${profileId}/team-members/${member.id}`, {
        method: 'PUT',
        body: JSON.stringify({ case_permission: value }),
      })
      await loadMembers()
      onChanged?.()
    } catch (updateError) {
      setError(updateError.message)
    } finally {
      setBusy(false)
    }
  }

  async function removeMember(member) {
    setBusy(true)
    setError('')
    try {
      await authRequest(`/api/profiles/${profileId}/team-members/${member.id}`, { method: 'DELETE' })
      await loadMembers()
      onChanged?.()
    } catch (removeError) {
      setError(removeError.message)
    } finally {
      setBusy(false)
    }
  }

  if (!open) return null
  return (
    <div className="profile-team-backdrop" role="presentation">
      <section className="profile-team-dialog content-card" role="dialog" aria-modal="true" aria-label="Manage profile team">
        <div className="profile-team-heading">
          <div>
            <span className="eyebrow">PROFILE TEAM</span>
            <h2>{profileName || 'Profile'} team</h2>
          </div>
          <button aria-label="Close team management" onClick={onClose} type="button">×</button>
        </div>
        {error && <p className="workspace-alert workspace-error" role="alert">{error}</p>}
        <label className="workspace-field">
          <span>Search registered users</span>
          <input
            onChange={(event) => { setQuery(event.target.value); setSelected(null) }}
            placeholder="Search by name or registered email"
            type="search"
            value={query}
          />
        </label>
        {matches.length > 0 && (
          <div className="profile-user-results">
            {matches.map((match) => (
              <button
                className={selected?.id === match.id ? 'is-selected' : ''}
                key={match.id}
                onClick={() => setSelected(match)}
                type="button"
              >
                <strong>{match.name}</strong>
                <span>{match.email}</span>
              </button>
            ))}
          </div>
        )}
        {selected && (
          <div className="profile-member-permissions profile-member-permissions-single">
            <label>
              <span>Default case access</span>
              <select
                className={permissionSelectClass(casePermission)}
                onChange={(event) => setCasePermission(event.target.value)}
                value={casePermission}
              >
                {permissionOptions.map(([value, text]) => <option key={value} value={value}>{text}</option>)}
              </select>
            </label>
            <button className="primary-button compact-button" disabled={busy} onClick={addMember} type="button">
              {busy ? 'Adding…' : 'Add to profile'}
            </button>
          </div>
        )}
        <div className="profile-member-list">
          <h3>Active team members</h3>
          {members.length === 0 ? <p>No team members yet.</p> : members.map((member) => (
            <article key={member.id}>
              <div>
                <strong>{member.name || member.email}</strong>
                {member.email && <span>{member.email}</span>}
              </div>
              <label>
                <span>Default case access</span>
                <select
                  className={permissionSelectClass(member.case_permission)}
                  disabled={busy}
                  onChange={(event) => updateMember(member, event.target.value)}
                  value={member.case_permission}
                >
                  {permissionOptions.map(([value, text]) => <option key={value} value={value}>{text}</option>)}
                </select>
              </label>
              <button className="case-delete-button" disabled={busy} onClick={() => removeMember(member)} type="button">Remove</button>
            </article>
          ))}
        </div>
      </section>
    </div>
  )
}
