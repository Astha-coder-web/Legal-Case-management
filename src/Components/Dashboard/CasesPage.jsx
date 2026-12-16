import { useState } from 'react'
import { formatUserDate } from './formatUserDate.js'

function formatDateTime(value, region) {
  return formatUserDate(value, region, {
    dateStyle: 'medium',
    timeStyle: 'short',
  })
}

export default function CasesPage({ cases, clients = [], profiles = [], canCreateCase = true, onCreate, onEdit, onDelete, region }) {
  const [query, setQuery] = useState('')
  const [statusFilter, setStatusFilter] = useState('all')
  const [profileFilter, setProfileFilter] = useState('all')
  const searchTerm = query.trim().toLocaleLowerCase()
  const filteredCases = cases.filter((item) => {
    const matchesProfile = profileFilter === 'all'
      || item.profile_id === profileFilter
      || item.profile_name === profileFilter
    const matchesStatus = statusFilter === 'all'
      || (item.status || 'active').toLocaleLowerCase() === statusFilter
    const matchesSearch = [
      item.case_name,
      item.case_number,
      item.crn_number,
      item.client_name,
      item.case_type,
      item.case_type_other,
      item.court_name,
      item.status,
      item.notes,
      item.profile_name,
    ].some((value) => value?.toLocaleLowerCase().includes(searchTerm))

    return matchesProfile && matchesStatus && matchesSearch
  })
  const visibleProfiles = profileFilter === 'all'
    ? profiles
    : profiles.filter((profile) => profile.id === profileFilter || profile.name === profileFilter)
  const visibleClients = profileFilter === 'all'
    ? clients
    : clients.filter((client) => client.profile_id === profileFilter)

  return (
    <div className="workspace-page">
      <div className="page-heading page-heading-row">
        <div>
          <span className="eyebrow">YOUR MATTERS</span>
          <h2>All cases<span>.</span></h2>
          <p>Showing {filteredCases.length} of {cases.length} matters across {profiles.length} profiles.</p>
        </div>
        <div className="case-page-actions">
          <label className="case-status-filter">
            <span className="sr-only">Filter cases by status</span>
            <select
              aria-label="Filter cases by status"
              onChange={(event) => setStatusFilter(event.target.value)}
              value={statusFilter}
            >
              <option value="all">All statuses</option>
              <option value="active">Active</option>
              <option value="pending">Pending</option>
              <option value="closed">Closed</option>
            </select>
          </label>
          {canCreateCase && <button className="primary-button compact-button" onClick={onCreate} type="button">
            <span>New case</span><span aria-hidden="true">+</span>
          </button>}
        </div>
      </div>
      <div className="profile-category-tabs" aria-label="Filter by profile">
        <button
          className={profileFilter === 'all' ? 'is-active' : ''}
          onClick={() => setProfileFilter('all')}
          type="button"
        >
          All Profiles
        </button>
        {profiles.map((profile) => (
          <button
            className={profileFilter === profile.id ? 'is-active' : ''}
            key={profile.id}
            onClick={() => setProfileFilter(profile.id)}
            type="button"
          >
            {profile.name}
          </button>
        ))}
      </div>
      <div className="profile-overview-strip">
        <div><strong>{filteredCases.length}</strong><span>Visible cases</span></div>
        <div><strong>{visibleClients.length}</strong><span>Visible clients</span></div>
        {visibleProfiles.slice(0, 4).map((profile) => (
          <div key={profile.id}>
            <strong>{profile.total_cases ?? 0}</strong>
            <span>{profile.name}</span>
          </div>
        ))}
      </div>
      {cases.length > 0 && (
        <label className="directory-search">
          <span aria-hidden="true">⌕</span>
          <input
            aria-label="Search cases"
            onChange={(event) => setQuery(event.target.value)}
            placeholder="Search by case, number, CRN, client, court, or notes"
            type="search"
            value={query}
          />
          {query && <button aria-label="Clear case search" onClick={() => setQuery('')} type="button">×</button>}
        </label>
      )}
      {filteredCases.length ? (
        <div className="case-list">
          {filteredCases.map((item) => (
            <article className="content-card case-card" key={item.id}>
              <div className="case-card-top">
                <span className="case-tag">{item.case_number || item.crn_number || 'CASE'}</span>
                  <time dateTime={item.hearing_at}>{formatDateTime(item.hearing_at, region)}</time>
              </div>
              <h3>{item.case_name}</h3>
              <p className="case-client"><span aria-hidden="true">♧</span> {item.client_name}</p>
              <div className="case-meta">
                {item.profile_name && <span>{item.profile_name}</span>}
                <span>{item.case_type_other || item.case_type || 'Other'}</span>
                <span>{item.status || 'Active'}</span>
                {item.court_name && <span>{item.court_name}</span>}
                {item.crn_number && <span>CRN: {item.crn_number}</span>}
              </div>
              {item.notes && <p className="case-notes">{item.notes}</p>}
              {item.attachments?.length > 0 && (
                <div className="case-attachments">
                  {item.attachments.map((attachment) => (
                    <a
                      href={`/api/cases/${item.id}/attachments/${attachment.id}`}
                      key={attachment.id}
                      rel="noreferrer"
                      target="_blank"
                    >
                      <span aria-hidden="true">▧</span> {attachment.filename}
                    </a>
                  ))}
                </div>
              )}
              <div className="case-actions">
                {item.can_edit !== false && <button className="secondary-button" onClick={() => onEdit(item)} type="button">Edit case</button>}
                {item.can_delete !== false && <button className="case-delete-button" onClick={() => onDelete(item)} type="button">Delete case</button>}
              </div>
            </article>
          ))}
        </div>
      ) : cases.length ? (
        <div className="content-card empty-state">
          <span className="empty-mark" aria-hidden="true">⌕</span>
          <h4>No matching cases found.</h4>
          <p>Try a different case name, number, client, court, or search term.</p>
          <button
            className="secondary-button"
            onClick={() => {
              setQuery('')
              setStatusFilter('all')
            }}
            type="button"
          >
            Clear filters
          </button>
        </div>
      ) : (
        <div className="content-card empty-state">
          <span className="empty-mark" aria-hidden="true">✳</span>
          <h4>{canCreateCase ? 'Your cases will find a home here.' : 'No cases have been shared with you yet.'}</h4>
          <p>{canCreateCase ? 'Create a case to add its details and schedule a hearing reminder.' : 'Ask the profile owner to share a case with your account.'}</p>
          {canCreateCase && <button className="primary-button compact-button" onClick={onCreate} type="button">
            <span>Create your first case</span><span aria-hidden="true">↗</span>
          </button>}
        </div>
      )}
      {visibleProfiles.length > 0 && (
        <section className="profile-client-section" aria-label="Profile clients">
          <div className="profile-client-heading">
            <span className="eyebrow">CLIENTS BY PROFILE</span>
            <span>{visibleClients.length} total</span>
          </div>
          {visibleProfiles.map((profile) => (
            <div className="profile-client-group" key={profile.id}>
              <div>
                <strong>{profile.name}</strong>
                <span>{profile.total_clients ?? profile.clients?.length ?? 0} clients</span>
              </div>
              <div className="profile-client-list">
                {(profile.clients || []).length ? profile.clients.map((client) => (
                  <span className="profile-client-row" key={client.id}>
                    <span>{client.name}</span>
                    <b className={`permission-badge ${
                      client.permission === 'read_write'
                        ? 'permission-write'
                        : client.permission === 'read_only'
                          ? 'permission-read'
                          : 'permission-none'
                    }`}>
                      {client.permission === 'read_write'
                        ? 'Read + Write'
                        : client.permission === 'read_only'
                          ? 'Read Only'
                          : 'Not Invited'}
                    </b>
                  </span>
                )) : <span className="profile-client-empty">No clients</span>}
              </div>
            </div>
          ))}
        </section>
      )}
    </div>
  )
}
