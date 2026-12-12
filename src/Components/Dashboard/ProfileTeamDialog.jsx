import { useCallback, useEffect, useState } from 'react'
import { authRequest } from '../../Auth/authApi.js'

const permissionOptions = [
  ['no_access', 'No Access'],
  ['read_only', 'Read Only'],
  ['read_write', 'Read + Write'],
]

const permissionSelectClass = (value = 'no_access') =>
  `permission-select permission-${value.replaceAll('_', '-')}`

const defaultPermissions = {
  case_permission: 'read_only',
  client_permission: 'read_only',
  payment_permission: 'no_access',
}

export default function ProfileTeamDialog({ profileId, profileName, open, onClose, onChanged }) {
  const [query, setQuery] = useState('')
  const [matches, setMatches] = useState([])
  const [members, setMembers] = useState([])
  const [selected, setSelected] = useState(null)
  const [permissions, setPermissions] = useState(defaultPermissions)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')

  const loadMembers = useCallback(async () => {
    if (!profileId) return
    const result = await authRequest(`/api/profiles/${profileId}/members`)
    setMembers(result.items || [])
  }, [profileId])

  useEffect(() => {
    if (!open || !profileId) return undefined
    let active = true
    authRequest(`/api/profiles/${profileId}/members`)
      .then((result) => {
        if (active) setMembers(result.items || [])
      })
      .catch((loadError) => {
        if (active) setError(loadError.message)
      })
    return () => { active = false }
  }, [open, profileId])

  useEffect(() => {
    if (!open || query.trim().length < 2) {
      return undefined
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
        body: JSON.stringify({ user_id: selected.id, ...permissions }),
      })
      setSelected(null)
      setPermissions(defaultPermissions)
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

  async function updateMember(member, field, value) {
    setBusy(true)
    setError('')
    try {
      await authRequest(`/api/profiles/${profileId}/team-members/${member.id}`, {
        method: 'PUT',
        body: JSON.stringify({
          case_permission: field === 'case_permission' ? value : member.case_permission,
          client_permission: field === 'client_permission' ? value : member.client_permission,
          payment_permission: field === 'payment_permission' ? value : member.payment_permission,
          role: member.role || 'member',
        }),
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
            onChange={(event) => {
              const nextQuery = event.target.value
              setQuery(nextQuery)
              setSelected(null)
              if (nextQuery.trim().length < 2) setMatches([])
            }}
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
          <div className="profile-member-permissions">
            {[
              ['case_permission', 'Case access'],
              ['client_permission', 'Client access'],
              ['payment_permission', 'Payment access'],
            ].map(([field, label]) => (
              <label key={field}>
                <span>{label}</span>
                <select
                  className={permissionSelectClass(permissions[field])}
                  onChange={(event) => setPermissions((current) => ({ ...current, [field]: event.target.value }))}
                  value={permissions[field]}
                >
                  {permissionOptions.map(([value, text]) => <option key={value} value={value}>{text}</option>)}
                </select>
              </label>
            ))}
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
              {[
                ['case_permission', 'Cases'],
                ['client_permission', 'Clients'],
                ['payment_permission', 'Payments'],
              ].map(([field, label]) => (
                <label key={field}>
                  <span>{label}</span>
                  <select
                    className={permissionSelectClass(member[field] || 'no_access')}
                    disabled={busy}
                    onChange={(event) => updateMember(member, field, event.target.value)}
                    value={member[field] || 'no_access'}
                  >
                    {permissionOptions.map(([value, text]) => <option key={value} value={value}>{text}</option>)}
                  </select>
                </label>
              ))}
              <button className="case-delete-button" disabled={busy} onClick={() => removeMember(member)} type="button">Remove</button>
            </article>
          ))}
        </div>
      </section>
    </div>
  )
}
