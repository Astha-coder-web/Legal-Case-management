import { useState } from 'react'

function ClientForm({ initial, onSubmit, onCancel, busy, submitLabel }) {
  return (
    <form className="workspace-form content-card compact-form" onSubmit={onSubmit}>
      <label className="workspace-field">
        <span>Full name</span>
        <input
          autoComplete="name"
          defaultValue={initial?.name || ''}
          maxLength={100}
          name="name"
          required
        />
      </label>
      <div className="form-field-row">
        <label className="workspace-field">
          <span>Email address</span>
          <input
            autoComplete="email"
            defaultValue={initial?.email || ''}
            maxLength={254}
            name="email"
            type="email"
          />
        </label>
        <label className="workspace-field">
          <span>Phone number</span>
          <input
            autoComplete="tel"
            defaultValue={initial?.phone || ''}
            maxLength={40}
            name="phone"
            type="tel"
          />
        </label>
      </div>
      <label className="workspace-field">
        <span>Notes</span>
        <textarea defaultValue={initial?.notes || ''} maxLength={2000} name="notes" rows={2} />
      </label>
      <div className="form-actions">
        {onCancel && (
          <button className="secondary-button" onClick={onCancel} type="button">Cancel</button>
        )}
        <button className="primary-button compact-button" disabled={busy} type="submit">
          <span>{busy ? 'Saving…' : submitLabel}</span>
          <span aria-hidden="true">↗</span>
        </button>
      </div>
    </form>
  )
}

function readForm(form) {
  return {
    name:  form.get('name').trim(),
    email: form.get('email').trim(),
    phone: form.get('phone').trim(),
    notes: form.get('notes').trim(),
  }
}

export default function ClientsPage({
  clients,
  onSave,
  onUpdate,
  onDelete,
  busy,
  canRead = true,
  canWrite = true,
  canDelete = true,
}) {
  const [isAdding, setIsAdding] = useState(false)
  const [editingId, setEditingId] = useState(null)
  const [confirmDeleteId, setConfirmDeleteId] = useState(null)
  const [query, setQuery] = useState('')

  const searchTerm = query.trim().toLocaleLowerCase()
  const filteredClients = clients.filter((c) =>
    [c.name, c.email, c.phone, c.notes].some((v) =>
      v?.toLocaleLowerCase().includes(searchTerm),
    ),
  )

  function handleAdd(event) {
    event.preventDefault()
    onSave(readForm(new FormData(event.currentTarget)), () => setIsAdding(false))
  }

  function handleEdit(event, clientId) {
    event.preventDefault()
    onUpdate(clientId, readForm(new FormData(event.currentTarget)), () =>
      setEditingId(null),
    )
  }

  function handleDeleteConfirm(clientId) {
    onDelete(clientId, () => setConfirmDeleteId(null))
  }

  return (
    <div className="workspace-page">
      <div className="page-heading page-heading-row">
        <div>
          <span className="eyebrow">THE PEOPLE BEHIND THE MATTERS</span>
          <h2>All clients<span>.</span></h2>
          <p>
            Showing {filteredClients.length} of {clients.length}{' '}
            {clients.length === 1 ? 'client' : 'clients'} in your private directory.
          </p>
        </div>
        {canRead && canWrite && <button
          className="primary-button compact-button"
          onClick={() => { setIsAdding((v) => !v); setEditingId(null) }}
          type="button"
        >
          <span>{isAdding ? 'Close form' : 'Add client'}</span>
          <span aria-hidden="true">{isAdding ? '−' : '+'}</span>
        </button>}
      </div>

      {!canRead ? (
        <div className="content-card empty-state">
          <span className="empty-mark" aria-hidden="true">♧</span>
          <h4>You do not have access to clients in this profile.</h4>
          <p>Ask the profile owner to grant client read or write access for your account.</p>
        </div>
      ) : (
        <>

      {/* Search */}
      {clients.length > 0 && (
        <label className="directory-search">
          <span aria-hidden="true">⌕</span>
          <input
            aria-label="Search clients"
            onChange={(e) => setQuery(e.target.value)}
            placeholder="Search by name, email, phone, or notes"
            type="search"
            value={query}
          />
          {query && (
            <button aria-label="Clear search" onClick={() => setQuery('')} type="button">×</button>
          )}
        </label>
      )}

      {/* Add form */}
      {isAdding && (
        <ClientForm
          busy={busy}
          onCancel={() => setIsAdding(false)}
          onSubmit={handleAdd}
          submitLabel="Save client"
        />
      )}

      {/* Client list */}
      {filteredClients.length > 0 ? (
        <div className="client-list">
          {filteredClients.map((client) => (
            <article className="content-card client-card" key={client.id}>
              {editingId === client.id ? (
                <div style={{ width: '100%' }}>
                  <ClientForm
                    busy={busy}
                    initial={client}
                    onCancel={() => setEditingId(null)}
                    onSubmit={(e) => handleEdit(e, client.id)}
                    submitLabel="Save changes"
                  />
                </div>
              ) : confirmDeleteId === client.id ? (
                <div className="client-delete-confirm" style={{ width: '100%' }}>
                  <p>
                    Remove <strong>{client.name}</strong> from your directory?
                    This will fail if they have active cases.
                  </p>
                  <div className="form-actions">
                    <button
                      className="secondary-button"
                      onClick={() => setConfirmDeleteId(null)}
                      type="button"
                    >
                      Keep client
                    </button>
                    <button
                      className="case-delete-button"
                      disabled={busy}
                      onClick={() => handleDeleteConfirm(client.id)}
                      type="button"
                    >
                      {busy ? 'Removing…' : 'Yes, remove'}
                    </button>
                  </div>
                </div>
              ) : (
                <>
                  <span className="client-avatar" aria-hidden="true">
                    {client.name.charAt(0).toUpperCase()}
                  </span>
                  <div className="client-details">
                    <h3>{client.name}</h3>
                    {client.email && <a href={`mailto:${client.email}`}>{client.email}</a>}
                    {client.phone && <a href={`tel:${client.phone}`}>{client.phone}</a>}
                    {client.notes && <p>{client.notes}</p>}
                  </div>
                  {(canWrite || canDelete) && <div className="case-actions" style={{ marginLeft: 'auto', alignSelf: 'flex-start' }}>
                    {canWrite && <button
                      className="secondary-button"
                      onClick={() => { setEditingId(client.id); setIsAdding(false) }}
                      type="button"
                    >
                      Edit
                    </button>}
                    {canDelete && <button
                      className="case-delete-button"
                      onClick={() => setConfirmDeleteId(client.id)}
                      type="button"
                    >
                      Remove
                    </button>}
                  </div>}
                </>
              )}
            </article>
          ))}
        </div>
      ) : clients.length > 0 ? (
        <div className="content-card empty-state">
          <span className="empty-mark" aria-hidden="true">⌕</span>
          <h4>No matching clients found.</h4>
          <p>Try a different name, email address, phone number, or search term.</p>
          <button className="secondary-button" onClick={() => setQuery('')} type="button">
            Clear search
          </button>
        </div>
      ) : (
        !isAdding && (
          <div className="content-card empty-state">
            <span className="empty-mark" aria-hidden="true">♧</span>
            <h4>Your client directory starts here.</h4>
            <p>{canWrite ? 'Add a client to keep their contact details close to their matters.' : 'Clients shared with you will appear here.'}</p>
            {canWrite && <button
              className="primary-button compact-button"
              onClick={() => setIsAdding(true)}
              type="button"
            >
              <span>Add your first client</span>
              <span aria-hidden="true">↗</span>
            </button>}
          </div>
        )
      )}
        </>
      )}
    </div>
  )
}
