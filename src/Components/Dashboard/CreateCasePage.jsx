import { useEffect, useState } from 'react'
import { authBlobRequest, utcToLocalInput, localInputToISO } from '../../Auth/authApi.js'
import { createCasePdf } from './casePdf.js'

const CASE_TYPES = ['criminal', 'civil', 'family', 'corporate', 'property', 'labor', 'consumer', 'other']

export default function CreateCasePage({ clients, members = [], canManageAccess = false, onSave, onCancel, busy, caseItem }) {
  const isEditing = Boolean(caseItem)
  const hasSavedClient = clients.some((c) => c.name === caseItem?.client_name)
  const [caseType, setCaseType] = useState(CASE_TYPES.includes(caseItem?.case_type) ? caseItem.case_type : 'other')
  const [otherCaseType, setOtherCaseType] = useState(caseItem?.case_type_other || (caseItem?.case_type && !CASE_TYPES.includes(caseItem.case_type) ? caseItem.case_type : ''))
  const [creationIdempotencyKey] = useState(() => (
    window.crypto?.randomUUID?.()
    || `${Date.now().toString(36)}-${Math.random().toString(36).slice(2)}`
  ))

  const [useCustomClient, setUseCustomClient] = useState(
    Boolean(caseItem?.client_name && !hasSavedClient),
  )
  const [teamSearch, setTeamSearch] = useState('')
  const [clientSearch, setClientSearch] = useState('')
  const [teamAccess, setTeamAccess] = useState(() => ({ ...(caseItem?.team_access || {}) }))
  const [clientAccess, setClientAccess] = useState(() => ({ ...(caseItem?.client_access || {}) }))
  const [paymentAccess, setPaymentAccess] = useState(() => ({ ...(caseItem?.payment_access || {}) }))
  const [downloadingCase, setDownloadingCase] = useState(false)
  const [downloadError, setDownloadError] = useState('')
  const [paymentAccessOpen, setPaymentAccessOpen] = useState(false)

  // When caseItem changes (switching from create → edit) reset the custom
  // client toggle and per-case permissions so the form reflects the stored case.
  useEffect(() => {
    setUseCustomClient(Boolean(caseItem?.client_name && !hasSavedClient))
    setCaseType(CASE_TYPES.includes(caseItem?.case_type) ? caseItem.case_type : 'other')
    setOtherCaseType(caseItem?.case_type_other || (caseItem?.case_type && !CASE_TYPES.includes(caseItem.case_type) ? caseItem.case_type : ''))
    setTeamAccess({ ...(caseItem?.team_access || {}) })
    setClientAccess({ ...(caseItem?.client_access || {}) })
    setPaymentAccess({ ...(caseItem?.payment_access || {}) })
    setPaymentAccessOpen(false)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [caseItem?.id])

  useEffect(() => {
    document.title = `${isEditing ? 'Edit case' : 'Create a case'} | LegalSmart`
  }, [isEditing])

  function handleSubmit(event) {
    event.preventDefault()
    const form = new FormData(event.currentTarget)
    const hearingDate = form.get('hearing-at')
    const existingHearingTime = utcToLocalInput(caseItem?.hearing_at).slice(11, 16)
    const localHearing = hearingDate ? `${hearingDate}T${existingHearingTime || '09:00'}` : ''
    const nextHearingDate = form.get('next-hearing-date')
    const clientChoice = form.get('client-choice')

    // Store a date-only entry at 9 AM locally, preserving an existing time on edit.
    const hearingAtISO = localInputToISO(localHearing)
    if (!hearingAtISO) {
      return // form validation will catch this
    }

    onSave({
      case_name:        form.get('case-name').trim(),
      client_name:      clientChoice === '__custom__'
                          ? form.get('client-name').trim()
                          : clientChoice,
      case_number:      form.get('case-number').trim(),
      crn_number:      form.get('crn-number').trim(),
      case_type:        caseType,
      case_type_other:  caseType === 'other' ? form.get('case-type-other').trim() : '',
      court_name:       form.get('court-name').trim(),
      status:           form.get('status'),
      hearing_at:       hearingAtISO,
      next_hearing_at:  nextHearingDate ? localInputToISO(`${nextHearingDate}T09:00`) : null,
      next_hearing_note: form.get('next-hearing-note')?.trim() || '',
      // Always send the browser's current IANA timezone name.
      // On edit we preserve this; the backend stores it and echoes it back.
      hearing_timezone: Intl.DateTimeFormat().resolvedOptions().timeZone || 'UTC',
      notes: form.get('notes').trim(),
      team_access: canManageAccess ? teamAccess : undefined,
      client_access: canManageAccess ? clientAccess : undefined,
      payment_access: canManageAccess ? paymentAccess : undefined,
      attachments: form.getAll('attachments').filter((file) => file.size > 0),
      creation_idempotency_key: creationIdempotencyKey,
    })
  }

  async function downloadCase() {
    if (!caseItem?.id || downloadingCase) return
    setDownloadingCase(true)
    setDownloadError('')
    try {
      let blob
      try {
        blob = await authBlobRequest(
          `/api/cases/${encodeURIComponent(caseItem.id)}/pdf`,
          'The case PDF could not be downloaded. Try again.',
        )
      } catch (error) {
        if (error.message !== 'Not Found') throw error
        blob = createCasePdf(caseItem)
      }
      const url = URL.createObjectURL(blob)
      const link = document.createElement('a')
      const filename = String(caseItem.case_name || 'case')
        .toLocaleLowerCase()
        .replace(/[^a-z0-9]+/g, '-')
        .replace(/^-|-$/g, '')
      link.href = url
      link.download = `LegalSmart-${filename || 'case'}.pdf`
      document.body.append(link)
      link.click()
      link.remove()
      window.setTimeout(() => URL.revokeObjectURL(url), 1000)
    } catch (error) {
      setDownloadError(error.message)
    } finally {
      setDownloadingCase(false)
    }
  }

  const filteredMembers = members.filter((member) =>
    `${member.name || ''} ${member.email || ''}`.toLowerCase().includes(teamSearch.trim().toLowerCase()),
  )
  const filteredClients = clients.filter((client) =>
    `${client.name || ''} ${client.email || ''}`.toLowerCase().includes(clientSearch.trim().toLowerCase()),
  )
  const configuredPaymentAccessCount = Object.values(paymentAccess)
    .filter((permission) => permission && permission !== 'no_access').length

  return (
    <div className="workspace-page">
      <div className={`page-heading${isEditing ? ' page-heading-row case-edit-heading' : ''}`}>
        <div>
          <span className="eyebrow">{isEditing ? 'UPDATE YOUR MATTER' : 'A NEW MATTER'}</span>
          <h2>{isEditing ? 'Edit case' : 'Create a case'}<span>.</span></h2>
          <p>Add the key details and we'll remind you when the hearing is due.</p>
        </div>
        {isEditing && <div className="case-edit-actions">
          <button
            className="primary-button compact-button"
            disabled={downloadingCase}
            onClick={downloadCase}
            type="button"
          >
            {downloadingCase ? 'Preparing PDF…' : 'Download case ↓'}
          </button>
          {downloadError && <p className="case-download-error" role="alert">{downloadError}</p>}
        </div>}
      </div>

      <form className="workspace-form content-card" onSubmit={handleSubmit}>
        {/* Case name */}
        <label className="workspace-field">
          <span>Case name</span>
          <input
            autoComplete="off"
            defaultValue={caseItem?.case_name || ''}
            maxLength={160}
            name="case-name"
            placeholder="e.g. Patel v. Northwind"
            required
          />
        </label>

        <div className="form-field-row">
          {/* Case number */}
          <label className="workspace-field">
            <span>Case number <small>Optional</small></span>
            <input
              autoComplete="off"
              defaultValue={caseItem?.case_number || ''}
              maxLength={80}
              name="case-number"
              placeholder="e.g. 2026-CV-00123"
            />
          </label>
          {/* Court name */}
          <label className="workspace-field">
            <span>Court name <small>Optional</small></span>
            <input
              autoComplete="off"
              defaultValue={caseItem?.court_name || ''}
              maxLength={160}
              name="court-name"
              placeholder="e.g. District Court"
            />
          </label>
        </div>

        <label className="workspace-field">
          <span>CRN number <small>Optional</small></span>
          <input
            autoComplete="off"
            defaultValue={caseItem?.crn_number || ''}
            maxLength={80}
            name="crn-number"
            placeholder="Enter the CRN number"
          />
        </label>

        <div className="form-field-row">
          {/* Case type */}
          <label className="workspace-field">
            <span>Case type</span>
            <select name="case-type" onChange={(event) => setCaseType(event.target.value)} required value={caseType}>
              <option value="criminal">Criminal</option>
              <option value="civil">Civil</option>
              <option value="family">Family</option>
              <option value="corporate">Corporate</option>
              <option value="property">Property</option>
              <option value="labor">Labor</option>
              <option value="consumer">Consumer</option>
              <option value="other">Other</option>
            </select>
          </label>
          {/* Case status */}
          <label className="workspace-field">
            <span>Case status</span>
            <select defaultValue={caseItem?.status || 'active'} name="status" required>
              <option value="active">Active</option>
              <option value="pending">Pending</option>
              <option value="closed">Closed</option>
            </select>
          </label>
        </div>
        {caseType === 'other' && (
          <label className="workspace-field">
            <span>Other case type</span>
            <input
              autoComplete="off"
              maxLength={100}
              name="case-type-other"
              onChange={(event) => setOtherCaseType(event.target.value)}
              placeholder="Enter the case type"
              required
              value={otherCaseType}
            />
          </label>
        )}

        {/* Client name */}
        <label className="workspace-field">
          <span>Client name</span>
          <select
            defaultValue={useCustomClient ? '__custom__' : caseItem?.client_name || ''}
            name="client-choice"
            onChange={(e) => setUseCustomClient(e.target.value === '__custom__')}
            required
          >
            <option disabled value="">Choose a client</option>
            {clients.map((c) => (
              <option key={c.id} value={c.name}>{c.name}</option>
            ))}
            <option value="__custom__">Enter a client name</option>
          </select>
          {useCustomClient && (
            <input
              autoComplete="off"
              defaultValue={hasSavedClient ? '' : caseItem?.client_name || ''}
              maxLength={100}
              name="client-name"
              placeholder="Enter client name"
              required
            />
          )}
        </label>

        {/* Hearing date — stored in the existing timezone-aware hearing field */}
        <div className="form-field-row">
          <label className="workspace-field">
            <span>Hearing date</span>
            <input
              defaultValue={utcToLocalInput(caseItem?.hearing_at).slice(0, 10)}
              name="hearing-at"
              type="date"
              required
            />
            <small>
              {caseItem?.hearing_at
                ? 'The existing hearing time is preserved when you edit this date.'
                : 'Reminders are scheduled for 9:00 AM in your local time.'}
            </small>
          </label>
        </div>

        {isEditing && <div className="hearing-follow-up-section">
          <h3>Add next hearing</h3>
          <div className="form-field-row">
            <label className="workspace-field">
              <span>Next hearing date <small>Optional</small></span>
              <input name="next-hearing-date" type="date" />
            </label>
            <label className="workspace-field">
              <span>Note for this hearing <small>Optional</small></span>
              <textarea maxLength={2000} name="next-hearing-note" placeholder="Add a note about the next hearing" rows={2} />
            </label>
          </div>
        </div>}

        {/* Notes */}
        <label className="workspace-field">
          <span>Notes <small>Optional</small></span>
          <textarea
            defaultValue={caseItem?.notes || ''}
            maxLength={4000}
            name="notes"
            placeholder="Add a note about this matter…"
            rows={4}
          />
        </label>

        {/* Existing attachments */}
        {caseItem?.attachments?.length > 0 && (
          <div className="workspace-field">
            <span>Attached files</span>
            <div className="attached-image-list">
              {caseItem.attachments.map((att) => (
                <a
                  href={`/api/cases/${caseItem.id}/attachments/${att.id}`}
                  key={att.id}
                  rel="noreferrer"
                  target="_blank"
                >
                  {att.filename}
                </a>
              ))}
            </div>
          </div>
        )}

        {/* New file upload — images and documents */}
        <label className="workspace-field">
          <span>{isEditing ? 'Attach more files' : 'Attach files'} <small>Optional</small></span>
          <input accept="image/*,.pdf,.docx" multiple name="attachments" type="file" />
          <small>
            Supported: JPG, PNG, WEBP, PDF, DOCX.
            Images up to 10 MB, documents up to 25 MB.
          </small>
        </label>

        {canManageAccess && <section className="case-access-section" aria-label="Case permissions">
          <div className="case-access-heading">
            <div>
              <span className="eyebrow">PERMISSIONS</span>
              <h3>Team access</h3>
              <p>Choose which team members can view or update this case.</p>
            </div>
            <span className="case-access-count">{members.length} {members.length === 1 ? 'member' : 'members'}</span>
          </div>

          <div className="case-access-category">
            <div className="case-access-toolbar">
              <div>
                <h4>Team members</h4>
                <p>Use the profile default or set access for this case.</p>
              </div>
              {members.length > 0 && (
                <input
                  aria-label="Search team members"
                  onChange={(event) => setTeamSearch(event.target.value)}
                  placeholder="Search members"
                  type="search"
                  value={teamSearch}
                />
              )}
            </div>
            {members.length === 0 && <p className="case-access-empty">No team members yet. Add a registered lawyer from the Team button above.</p>}
            {members.length > 0 && filteredMembers.length === 0 && <p className="case-access-empty">No team members match your search.</p>}
            {filteredMembers.map((member) => {
              const hasCaseOverride = Boolean(teamAccess[member.user_id])
              const profilePermission = member.case_permission || 'read_only'
              return (
                <div className="case-access-row" key={member.user_id || member.id}>
                  <label className="case-access-member-choice">
                    <input
                      checked={hasCaseOverride}
                      onChange={(event) => setTeamAccess((current) => {
                        const updated = { ...current }
                        if (event.target.checked) updated[member.user_id] = profilePermission
                        else delete updated[member.user_id]
                        return updated
                      })}
                      type="checkbox"
                    />
                    <span className="case-access-member">
                      <strong>{member.name || member.email}</strong>
                      <small>{member.email}</small>
                    </span>
                  </label>
                  <span className="case-access-permission">
                    <span>{hasCaseOverride ? 'Case permission' : `Using profile default · ${profilePermission.replaceAll('_', ' ')}`}</span>
                    <select
                      aria-label={`Case access for ${member.name || member.email}`}
                      className={`permission-select ${hasCaseOverride ? `permission-${teamAccess[member.user_id].replaceAll('_', '-')}` : ''}`}
                      disabled={!hasCaseOverride}
                      onChange={(event) => setTeamAccess((current) => ({ ...current, [member.user_id]: event.target.value }))}
                      value={hasCaseOverride ? teamAccess[member.user_id] : profilePermission}
                    >
                      <option value="no_access">No Access</option>
                      <option value="read_only">Read Only</option>
                      <option value="read_write">Read + Write</option>
                    </select>
                  </span>
                </div>
              )
            })}
          </div>

          <div className="case-access-category">
            <div className="case-access-toolbar">
              <div>
                <h4>Client access</h4>
                <p>Control which linked clients can view or update this case.</p>
              </div>
              {clients.length > 0 && (
                <input
                  aria-label="Search clients"
                  onChange={(event) => setClientSearch(event.target.value)}
                  placeholder="Search clients"
                  type="search"
                  value={clientSearch}
                />
              )}
            </div>
            {clients.length === 0 && <p className="case-access-empty">No clients in this profile yet.</p>}
            {clients.length > 0 && filteredClients.length === 0 && <p className="case-access-empty">No clients match your search.</p>}
            {filteredClients.map((client) => (
              <label className="case-access-row" key={client.id}>
                <span className="case-access-member">
                  <strong>{client.name}</strong>
                  <small>{client.email}</small>
                </span>
                <span className="case-access-permission">
                  <span>Client permission</span>
                  <select
                    aria-label={`Client access for ${client.name}`}
                    className={`permission-select permission-${(clientAccess[client.id] || 'no_access').replaceAll('_', '-')}`}
                    onChange={(event) => setClientAccess((current) => ({ ...current, [client.id]: event.target.value }))}
                    value={clientAccess[client.id] || 'no_access'}
                  >
                    <option value="no_access">No Access</option>
                    <option value="read_only">Read Only</option>
                    <option value="read_write">Read + Write</option>
                  </select>
                </span>
              </label>
            ))}
          </div>

          <div className="case-payment-access">
            <button
              aria-controls="case-payment-access-options"
              aria-expanded={paymentAccessOpen}
              className="case-payment-toggle"
              onClick={() => setPaymentAccessOpen((open) => !open)}
              type="button"
            >
              <span>
                <strong>Payment access <small>Optional</small></strong>
                <span>Manage who can view or update payment details.</span>
              </span>
              <span className="case-payment-toggle-action">
                {paymentAccessOpen ? 'Hide options' : configuredPaymentAccessCount > 0 ? `${configuredPaymentAccessCount} set · Manage` : 'Set access'}
                <span aria-hidden="true">{paymentAccessOpen ? '−' : '+'}</span>
              </span>
            </button>
            {paymentAccessOpen && (
              <div className="case-payment-options" id="case-payment-access-options">
                {members.length === 0 && <p className="case-access-empty">Add team members before setting payment access.</p>}
                {filteredMembers.map((member) => (
                  <label className="case-access-row" key={member.user_id || member.id}>
                    <span className="case-access-member">
                      <strong>{member.name || member.email}</strong>
                      <small>{member.email}</small>
                    </span>
                    <span className="case-access-permission">
                      <span>Payment permission</span>
                      <select
                        aria-label={`Payment access for ${member.name || member.email}`}
                        className={`permission-select permission-${(paymentAccess[member.user_id] || 'no_access').replaceAll('_', '-')}`}
                        onChange={(event) => setPaymentAccess((current) => ({ ...current, [member.user_id]: event.target.value }))}
                        value={paymentAccess[member.user_id] || 'no_access'}
                      >
                        <option value="no_access">No Access</option>
                        <option value="read_only">Read Only</option>
                        <option value="read_write">Read + Write</option>
                      </select>
                    </span>
                  </label>
                ))}
              </div>
            )}
          </div>
        </section>}

        <div className="form-actions">
          <button className="secondary-button" onClick={onCancel} type="button">Cancel</button>
          <button className="primary-button compact-button" disabled={busy} type="submit">
            <span>{busy ? 'Saving case…' : isEditing ? 'Save changes' : 'Save case & reminder'}</span>
            <span aria-hidden="true">↗</span>
          </button>
        </div>
      </form>

      <p className="privacy-note">
        {canManageAccess
          ? 'Case access is limited to your profile team and the permissions selected above.'
          : 'Case access follows the permissions granted by the profile owner.'}
      </p>
    </div>
  )
}
