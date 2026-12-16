import { useCallback, useEffect, useState } from 'react'
import { authRequest } from '../../Auth/authApi.js'

const permissionOptions = [
  ['no_access', 'No Access'],
  ['read_only', 'Read Only'],
  ['read_write', 'Read + Write'],
]

const defaultPermissions = {
  case_permission: 'no_access',
  client_permission: 'no_access',
  payment_permission: 'no_access',
}

function initials(value = '') {
  return value.trim().split(/[\s@._-]+/).filter(Boolean).slice(0, 2).map((part) => part[0]).join('').toUpperCase() || '?'
}

function permissionClass(value) {
  return `profile-access-badge profile-access-${(value || 'no_access').replaceAll('_', '-')}`
}

export default function ProfileTeamDialog({ profileId, profileName, open, onClose, onChanged }) {
  const [members, setMembers] = useState([])
  const [membersLoadedFor, setMembersLoadedFor] = useState('')
  const [addOpen, setAddOpen] = useState(false)
  const [query, setQuery] = useState('')
  const [matches, setMatches] = useState([])
  const [searching, setSearching] = useState(false)
  const [selected, setSelected] = useState(null)
  const [permissions, setPermissions] = useState(defaultPermissions)
  const [editingMember, setEditingMember] = useState(null)
  const [editPermissions, setEditPermissions] = useState(defaultPermissions)
  const [memberToRemove, setMemberToRemove] = useState(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')
  const loadingMembers = open && Boolean(profileId) && membersLoadedFor !== profileId

  const closeTeamDialog = useCallback(() => {
    setAddOpen(false)
    setEditingMember(null)
    setMemberToRemove(null)
    setNotice('')
    setError('')
    onClose()
  }, [onClose])

  useEffect(() => {
    if (!open || !profileId) return undefined
    const controller = new AbortController()
    authRequest(`/api/profiles/${profileId}/members`, { signal: controller.signal })
      .then((result) => {
        if (controller.signal.aborted) return
        setMembers(result.items || [])
        setMembersLoadedFor(profileId)
      })
      .catch((loadError) => {
        if (controller.signal.aborted) return
        setError(loadError.message)
        setMembersLoadedFor(profileId)
      })
    return () => controller.abort()
  }, [open, profileId])

  useEffect(() => {
    if (!addOpen || query.trim().length < 2) return undefined
    const controller = new AbortController()
    const timeout = window.setTimeout(() => {
      setSearching(true)
      authRequest(
        `/api/profiles/users/search?q=${encodeURIComponent(query.trim())}&profile_id=${encodeURIComponent(profileId)}`,
        { signal: controller.signal },
      )
        .then((result) => setMatches(result.items || []))
        .catch((searchError) => {
          if (!controller.signal.aborted) setError(searchError.message)
        })
        .finally(() => {
          if (!controller.signal.aborted) setSearching(false)
        })
    }, 250)
    return () => {
      window.clearTimeout(timeout)
      controller.abort()
    }
  }, [addOpen, profileId, query])

  useEffect(() => {
    if (!open) return undefined
    function onKeyDown(event) {
      if (event.key !== 'Escape') return
      event.stopPropagation()
      if (memberToRemove) setMemberToRemove(null)
      else if (editingMember) setEditingMember(null)
      else if (addOpen) setAddOpen(false)
      else closeTeamDialog()
    }
    window.addEventListener('keydown', onKeyDown)
    return () => window.removeEventListener('keydown', onKeyDown)
  }, [open, memberToRemove, editingMember, addOpen, closeTeamDialog])

  function notifyWorkspaceChanged() {
    Promise.resolve(onChanged?.()).catch(() => {})
  }

  function openAddMember() {
    setQuery('')
    setMatches([])
    setSelected(null)
    setSearching(false)
    setPermissions({ ...defaultPermissions })
    setError('')
    setNotice('')
    setAddOpen(true)
  }

  function closeAddMember() {
    setAddOpen(false)
    setQuery('')
    setMatches([])
    setSelected(null)
    setPermissions({ ...defaultPermissions })
  }

  async function addMember() {
    if (!selected || busy) return
    setBusy(true)
    setError('')
    try {
      const member = await authRequest(`/api/profiles/${profileId}/members`, {
        method: 'POST',
        body: JSON.stringify({ user_id: selected.id, ...permissions }),
      })
      setMembers((current) => [...current, member])
      setNotice(`${member.name || member.email} was added to ${profileName || 'this profile'}.`)
      closeAddMember()
      notifyWorkspaceChanged()
    } catch (addError) {
      setError(addError.message)
    } finally {
      setBusy(false)
    }
  }

  function startPermissionEdit(member, event) {
    event.currentTarget.closest('details')?.removeAttribute('open')
    setError('')
    setEditPermissions({
      case_permission: member.case_permission || member.permission || 'no_access',
      client_permission: member.client_permission || 'no_access',
      payment_permission: member.payment_permission || 'no_access',
    })
    setEditingMember(member)
  }

  async function savePermissions() {
    if (!editingMember || busy) return
    setBusy(true)
    setError('')
    try {
      const updated = await authRequest(`/api/profiles/${profileId}/team-members/${editingMember.id}`, {
        method: 'PUT',
        body: JSON.stringify(editPermissions),
      })
      setMembers((current) => current.map((member) => (
        member.id === editingMember.id ? { ...member, ...updated } : member
      )))
      setNotice(`${editingMember.name || editingMember.email} permissions were updated.`)
      setEditingMember(null)
      notifyWorkspaceChanged()
    } catch (updateError) {
      setError(updateError.message)
    } finally {
      setBusy(false)
    }
  }

  async function saveMemberPermission(member, field, value) {
    if (busy) return
    setBusy(true)
    setError('')
    try {
      const updated = await authRequest(`/api/profiles/${profileId}/team-members/${member.id}`, {
        method: 'PUT',
        body: JSON.stringify({ [field]: value }),
      })
      setMembers((current) => current.map((item) => (
        item.id === member.id ? { ...item, ...updated } : item
      )))
      setNotice(`${member.name || member.email} permissions were updated.`)
      notifyWorkspaceChanged()
    } catch (updateError) {
      setError(updateError.message)
    } finally {
      setBusy(false)
    }
  }

  async function confirmRemoveMember() {
    if (!memberToRemove || busy) return
    setBusy(true)
    setError('')
    try {
      await authRequest(`/api/profiles/${profileId}/team-members/${memberToRemove.id}`, { method: 'DELETE' })
      const removedName = memberToRemove.name || memberToRemove.email
      setMembers((current) => current.filter((member) => member.id !== memberToRemove.id))
      setMemberToRemove(null)
      setNotice(`${removedName} was removed from ${profileName || 'this profile'}.`)
      notifyWorkspaceChanged()
    } catch (removeError) {
      setError(removeError.message)
    } finally {
      setBusy(false)
    }
  }

  if (!open) return null

  return (
    <div
      className="profile-team-backdrop"
      onMouseDown={(event) => {
        if (event.target === event.currentTarget) closeTeamDialog()
      }}
      role="presentation"
    >
      <section
        aria-labelledby="profile-team-title"
        aria-modal="true"
        className="profile-team-dialog"
        role="dialog"
      >
        <header className="profile-team-heading">
          <div>
            <span className="eyebrow">TEAM MEMBERS</span>
            <h2 id="profile-team-title">{profileName || 'Profile'} team</h2>
            <p>Manage members and permissions for this profile.</p>
          </div>
          <button aria-label="Close team management" className="profile-team-close" onClick={closeTeamDialog} type="button">×</button>
        </header>

        {error && <p className="workspace-alert workspace-error" role="alert">{error}</p>}
        {notice && <p className="workspace-alert workspace-success" role="status">{notice}</p>}

        <div className="profile-team-toolbar">
          <span>{members.length} {members.length === 1 ? 'member' : 'members'}</span>
          <button className="primary-button compact-button" disabled={busy} onClick={openAddMember} type="button">
            + Add Member
          </button>
        </div>

        {loadingMembers ? (
          <p className="profile-team-empty" role="status">Loading team members…</p>
        ) : members.length === 0 ? (
          <div className="profile-team-empty">
            <span className="profile-team-empty-icon" aria-hidden="true">＋</span>
            <strong>No team members yet</strong>
            <span>Add a registered LegalSmart user to collaborate on this profile.</span>
          </div>
        ) : (
          <div className="profile-team-table-wrap">
            <table className="profile-team-table">
              <thead>
                <tr>
                  <th scope="col">Team member</th>
                  <th scope="col">Case access</th>
                  <th scope="col">Client access</th>
                  <th scope="col">Payment access</th>
                  <th scope="col"><span className="sr-only">Actions</span></th>
                </tr>
              </thead>
              <tbody>
                {members.map((member) => {
                  const casePermission = member.case_permission || member.permission || 'no_access'
                  const clientPermission = member.client_permission || 'no_access'
                  const paymentPermission = member.payment_permission || 'no_access'
                  return (
                    <tr key={member.id}>
                      <td data-label="Team member">
                        <div className="profile-team-member">
                          <span className="profile-team-avatar" aria-hidden="true">{initials(member.name || member.email)}</span>
                          <span>
                            <strong>{member.name || member.email}</strong>
                            <small>{member.email}</small>
                          </span>
                        </div>
                      </td>
                  <td data-label="Case access">
                    <label className="sr-only" htmlFor={`case-access-${member.id}`}>Case access for {member.name || member.email}</label>
                    <select
                      className={`profile-team-permission-select ${permissionClass(casePermission)}`}
                      disabled={busy}
                      id={`case-access-${member.id}`}
                      onChange={(event) => saveMemberPermission(member, 'case_permission', event.target.value)}
                      value={casePermission}
                    >
                      {permissionOptions.map(([value, label]) => <option key={value} value={value}>{label}</option>)}
                    </select>
                  </td>
                  <td data-label="Client access">
                    <label className="sr-only" htmlFor={`client-access-${member.id}`}>Client access for {member.name || member.email}</label>
                    <select
                      className={`profile-team-permission-select ${permissionClass(clientPermission)}`}
                      disabled={busy}
                      id={`client-access-${member.id}`}
                      onChange={(event) => saveMemberPermission(member, 'client_permission', event.target.value)}
                      value={clientPermission}
                    >
                      {permissionOptions.map(([value, label]) => <option key={value} value={value}>{label}</option>)}
                    </select>
                  </td>
                  <td data-label="Payment access">
                    <label className="sr-only" htmlFor={`payment-access-${member.id}`}>Payment access for {member.name || member.email}</label>
                    <select
                      className={`profile-team-permission-select ${permissionClass(paymentPermission)}`}
                      disabled={busy}
                      id={`payment-access-${member.id}`}
                      onChange={(event) => saveMemberPermission(member, 'payment_permission', event.target.value)}
                      value={paymentPermission}
                    >
                      {permissionOptions.map(([value, label]) => <option key={value} value={value}>{label}</option>)}
                    </select>
                  </td>
                      <td className="profile-team-action-cell" data-label="Actions">
                        <details className="profile-member-actions">
                          <summary aria-label={`Actions for ${member.name || member.email}`} title="Member actions">⋯</summary>
                          <div className="profile-member-action-menu" role="menu">
                            <button onClick={(event) => startPermissionEdit(member, event)} role="menuitem" type="button">Edit permissions</button>
                            <button onClick={(event) => {
                              event.currentTarget.closest('details')?.removeAttribute('open')
                              setMemberToRemove(member)
                            }} role="menuitem" type="button">Remove member</button>
                          </div>
                        </details>
                      </td>
                    </tr>
                  )
                })}
              </tbody>
            </table>
          </div>
        )}
      </section>

      {addOpen && (
        <div
          className="profile-team-submodal-backdrop"
          onMouseDown={(event) => {
            if (event.target === event.currentTarget) closeAddMember()
          }}
          role="presentation"
        >
          <section aria-labelledby="profile-add-member-title" aria-modal="true" className="profile-team-submodal" role="dialog">
            <header className="profile-team-submodal-heading">
              <div>
                <span className="eyebrow">PROFILE TEAM</span>
                <h3 id="profile-add-member-title">Add a member</h3>
              </div>
              <button aria-label="Close add member" className="profile-team-close" onClick={closeAddMember} type="button">×</button>
            </header>
            <p className="profile-team-submodal-copy">Search for a registered LegalSmart account. Access starts immediately after adding.</p>
            <label className="profile-team-search">
              <span>Name or email</span>
              <input
                autoComplete="off"
                onChange={(event) => {
                  setQuery(event.target.value)
                  setMatches([])
                  setSearching(false)
                  setSelected(null)
                  setError('')
                }}
                placeholder="Search by name or email"
                type="search"
                value={query}
              />
            </label>
            {query.trim().length < 2 ? (
              <p className="profile-team-search-hint">Enter at least two characters to search.</p>
            ) : searching ? (
              <p className="profile-team-search-hint" role="status">Searching registered users…</p>
            ) : matches.length > 0 ? (
              <div className="profile-user-results" aria-label="Search results">
                {matches.map((match) => (
                  <button
                    aria-pressed={selected?.id === match.id}
                    className={selected?.id === match.id ? 'is-selected' : ''}
                    key={match.id}
                    onClick={() => setSelected(match)}
                    type="button"
                  >
                    <span className="profile-team-avatar" aria-hidden="true">{initials(match.name || match.email)}</span>
                    <span><strong>{match.name || match.email}</strong><small>{match.email}</small></span>
                    {selected?.id === match.id && <span className="profile-user-selected" aria-hidden="true">✓</span>}
                  </button>
                ))}
              </div>
            ) : (
              <p className="profile-team-search-hint">No registered users found.</p>
            )}

            {selected && (
              <>
                <div className="profile-team-selected-user">
                  <span className="profile-team-avatar" aria-hidden="true">{initials(selected.name || selected.email)}</span>
                  <span><strong>{selected.name || selected.email}</strong><small>{selected.email}</small></span>
                </div>
                <div className="profile-team-permission-grid">
                  {[
                    ['case_permission', 'Case access'],
                    ['client_permission', 'Client access'],
                    ['payment_permission', 'Payment access'],
                  ].map(([field, label]) => (
                    <label key={field}>
                      <span>{label}</span>
                      <select
                        className={permissionClass(permissions[field])}
                        onChange={(event) => setPermissions((current) => ({ ...current, [field]: event.target.value }))}
                        value={permissions[field]}
                      >
                        {permissionOptions.map(([value, text]) => <option key={value} value={value}>{text}</option>)}
                      </select>
                    </label>
                  ))}
                </div>
              </>
            )}

            <div className="profile-team-modal-actions">
              <button className="secondary-button compact-button" disabled={busy} onClick={closeAddMember} type="button">Cancel</button>
              <button className="primary-button compact-button" disabled={busy || !selected} onClick={addMember} type="button">
                {busy ? 'Adding…' : 'Add Member'}
              </button>
            </div>
          </section>
        </div>
      )}

      {editingMember && (
        <div className="profile-team-submodal-backdrop" role="presentation">
          <section aria-labelledby="profile-edit-permissions-title" aria-modal="true" className="profile-team-submodal" role="dialog">
            <header className="profile-team-submodal-heading">
              <div>
                <span className="eyebrow">TEAM MEMBER</span>
                <h3 id="profile-edit-permissions-title">Edit permissions</h3>
              </div>
              <button aria-label="Close permissions" className="profile-team-close" onClick={() => setEditingMember(null)} type="button">×</button>
            </header>
            <p className="profile-team-submodal-copy">{editingMember.name || editingMember.email} · permissions apply only to this profile.</p>
            <div className="profile-team-permission-grid">
              {[
                ['case_permission', 'Case access'],
                ['client_permission', 'Client access'],
                ['payment_permission', 'Payment access'],
              ].map(([field, label]) => (
                <label key={field}>
                  <span>{label}</span>
                  <select
                    className={permissionClass(editPermissions[field])}
                    onChange={(event) => setEditPermissions((current) => ({ ...current, [field]: event.target.value }))}
                    value={editPermissions[field]}
                  >
                    {permissionOptions.map(([value, text]) => <option key={value} value={value}>{text}</option>)}
                  </select>
                </label>
              ))}
            </div>
            <div className="profile-team-modal-actions">
              <button className="secondary-button compact-button" disabled={busy} onClick={() => setEditingMember(null)} type="button">Cancel</button>
              <button className="primary-button compact-button" disabled={busy} onClick={savePermissions} type="button">
                {busy ? 'Saving…' : 'Save permissions'}
              </button>
            </div>
          </section>
        </div>
      )}

      {memberToRemove && (
        <div className="profile-team-submodal-backdrop" role="presentation">
          <section aria-labelledby="profile-remove-member-title" aria-modal="true" className="profile-team-submodal profile-team-confirm" role="alertdialog">
            <span className="eyebrow">REMOVE ACCESS</span>
            <h3 id="profile-remove-member-title">Remove {memberToRemove.name || memberToRemove.email}?</h3>
            <p>The member will lose access to this profile and its authorized cases immediately.</p>
            {error && <p className="workspace-alert workspace-error" role="alert">{error}</p>}
            <div className="profile-team-modal-actions">
              <button className="secondary-button compact-button" disabled={busy} onClick={() => setMemberToRemove(null)} type="button">Cancel</button>
              <button className="profile-team-remove-confirm compact-button" disabled={busy} onClick={confirmRemoveMember} type="button">
                {busy ? 'Removing…' : 'Remove member'}
              </button>
            </div>
          </section>
        </div>
      )}
    </div>
  )
}
