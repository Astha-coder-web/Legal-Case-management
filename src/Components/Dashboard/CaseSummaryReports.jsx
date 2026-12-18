import { useEffect, useMemo, useRef, useState } from 'react'
import { authBlobRequest, authRequest } from '../../Auth/authApi.js'
import './caseReports.css'

const PERIODS = [
  ['daily', 'Daily'],
  ['weekly', 'Weekly'],
  ['monthly', 'Monthly'],
]

function dateInTimezone(timezone) {
  const parts = new Intl.DateTimeFormat('en-CA', {
    timeZone: timezone || 'Asia/Kolkata',
    year: 'numeric', month: '2-digit', day: '2-digit',
  }).formatToParts(new Date())
  const get = (type) => parts.find((part) => part.type === type)?.value
  return `${get('year')}-${get('month')}-${get('day')}`
}

function defaultProfileId(profiles) {
  try {
    const activeProfileId = window.localStorage.getItem('legalsmart-active-profile')
    if (profiles.some((profile) => profile.id === activeProfileId)) return activeProfileId
  } catch {
    // Fall back to the first available profile when browser storage is unavailable.
  }
  return profiles[0]?.id || ''
}

function reportUrl(period, selected, profileId, pdf = false, client = '', caseIds = null) {
  const params = new URLSearchParams({ selected, profile_id: profileId })
  if (client) params.set('client', client)
  caseIds?.forEach((id) => params.append('case_ids', id))
  return `/api/cases/reports/${period}${pdf ? '/pdf' : ''}?${params}`
}

export default function CaseSummaryReports({ profiles = [], region = {}, onSelectCase, initialState = null }) {
  const restoreSelection = useRef(initialState?.selectedCaseIds ?? null)
  const [period, setPeriod] = useState(() => initialState?.period || 'daily')
  const [anchorDate, setAnchorDate] = useState(() => initialState?.anchorDate || dateInTimezone(region?.time_zone))
  const [profileId, setProfileId] = useState(() => initialState?.profileId || defaultProfileId(profiles))
  const [client, setClient] = useState(() => initialState?.client || '')
  const [report, setReport] = useState(null)
  const [completedQuery, setCompletedQuery] = useState('')
  const [selectedCaseIds, setSelectedCaseIds] = useState(() => initialState?.selectedCaseIds || [])
  const [downloading, setDownloading] = useState(false)
  const [error, setError] = useState('')
  const [errorQuery, setErrorQuery] = useState('')

  const selected = period === 'monthly' ? anchorDate.slice(0, 7) : anchorDate
  const query = useMemo(() => (
    profileId && selected ? reportUrl(period, selected, profileId) : ''
  ), [period, selected, profileId])
  const loading = Boolean(query) && completedQuery !== query
  const currentReport = !loading && completedQuery === query ? report : null
  const clientOptions = useMemo(() => [...new Set(
    (currentReport?.items || []).map((item) => item.client_name).filter(Boolean),
  )].sort((a, b) => a.localeCompare(b)), [currentReport])
  const visibleItems = useMemo(() => (
    (currentReport?.items || []).filter((item) => !client || item.client_name === client)
  ), [currentReport, client])
  const visibleIds = useMemo(() => visibleItems.map((item) => item.id), [visibleItems])
  const reportError = errorQuery === query ? error : ''

  useEffect(() => {
    if (!query) {
      // eslint-disable-next-line react/set-state-in-effect
      setReport(null)
      setCompletedQuery('')
      setSelectedCaseIds([])
      return undefined
    }

    const controller = new AbortController()
    let active = true
    authRequest(query, { signal: controller.signal })
      .then((result) => {
        if (!active) return
        setReport(result)
        setCompletedQuery(query)
        setError('')
      })
      .catch((requestError) => {
        if (!active) return
        setReport(null)
        setCompletedQuery(query)
        setError(requestError.message)
        setErrorQuery(query)
      })
    return () => {
      active = false
      controller.abort()
    }
  }, [query])

  useEffect(() => {
    if (!currentReport) {
      // eslint-disable-next-line react/set-state-in-effect
      setSelectedCaseIds([])
      return
    }
    if (restoreSelection.current !== null) {
      setSelectedCaseIds(visibleIds.filter((id) => restoreSelection.current.includes(id)))
      restoreSelection.current = null
      return
    }
    setSelectedCaseIds(visibleIds)
  }, [currentReport, visibleIds])

  function updatePeriod(value) {
    setPeriod(value)
    setClient('')
    if (value === 'monthly') setAnchorDate((date) => `${date.slice(0, 7)}-01`)
    else if (anchorDate.length === 7) setAnchorDate(`${anchorDate}-01`)
  }

  function updateDate(value) {
    setAnchorDate(period === 'monthly' ? `${value}-01` : value)
    setClient('')
  }

  function updateProfile(value) {
    setProfileId(value)
    setClient('')
  }

  function toggleCase(caseId) {
    setSelectedCaseIds((ids) => ids.includes(caseId)
      ? ids.filter((id) => id !== caseId)
      : [...ids, caseId])
  }

  function reportState() {
    return { period, anchorDate, profileId, client, selectedCaseIds }
  }

  async function downloadReport() {
    setDownloading(true)
    setError('')
    try {
      const blob = await authBlobRequest(
        reportUrl(
          period,
          selected,
          profileId,
          true,
          client,
          selectedCaseIds.length ? selectedCaseIds : null,
        ),
        'The case report PDF could not be downloaded. Try again.',
      )
      const url = URL.createObjectURL(blob)
      const link = document.createElement('a')
      link.href = url
      link.download = `legalsmart-${period}-${selected.replaceAll('-', '')}.pdf`
      document.body.append(link)
      link.click()
      link.remove()
      window.setTimeout(() => URL.revokeObjectURL(url), 1000)
    } catch (downloadError) {
      setError(downloadError.message)
      setErrorQuery(query)
    } finally {
      setDownloading(false)
    }
  }

  return (
    <section aria-labelledby="case-report-heading" className="case-reports content-card">
      <div className="case-reports-heading">
        <div>
          <span className="eyebrow">CASE REPORTING</span>
          <h3 id="case-report-heading">Download case reports</h3>
          <p>Choose a report period, date, and profile. Weekly reports start on Monday.</p>
        </div>
        <button
          className="primary-button case-report-download"
          disabled={!currentReport || loading || downloading}
          onClick={downloadReport}
          type="button"
        >
          {downloading ? 'Preparing PDF…' : `Download ${period} PDF`}
        </button>
      </div>

      <div aria-label="Report period" className="case-report-periods" role="tablist">
        {PERIODS.map(([value, label]) => (
          <button
            aria-selected={period === value}
            className={period === value ? 'is-active' : ''}
            key={value}
            onClick={() => updatePeriod(value)}
            role="tab"
            type="button"
          >{label}</button>
        ))}
      </div>

      <div className="case-report-controls">
        <label className="case-report-field">
          <span>{period === 'monthly' ? 'Month' : period === 'weekly' ? 'Date in week' : 'Date'}</span>
          <input
            aria-label={period === 'monthly' ? 'Select report month' : `Select ${period} report date`}
            onChange={(event) => updateDate(event.target.value)}
            required
            type={period === 'monthly' ? 'month' : 'date'}
            value={selected}
          />
        </label>
        <label className="case-report-field">
          <span>Profile</span>
          <select onChange={(event) => updateProfile(event.target.value)} required value={profileId}>
            <option value="">Choose a profile</option>
            {profiles.map((profile) => (
              <option key={profile.id} value={profile.id}>{profile.name}</option>
            ))}
          </select>
        </label>
        <label className="case-report-field">
          <span>Client <small>Optional</small></span>
          <select
            disabled={!currentReport || clientOptions.length === 0}
            onChange={(event) => setClient(event.target.value)}
            value={client}
          >
            <option value="">All clients</option>
            {clientOptions.map((name) => <option key={name} value={name}>{name}</option>)}
          </select>
        </label>
      </div>

      {loading && <p className="case-report-message" role="status">Finding cases for this period…</p>}
      {reportError && <p className="workspace-alert workspace-error" role="alert">{reportError}</p>}
      {currentReport && (
        <div className="case-report-selection" aria-live="polite">
          <div className="case-report-selection-heading">
            <div>
              <h4>{currentReport.title}</h4>
              <p>{currentReport.range.start_date} to {currentReport.range.end_date} · {currentReport.profile_name}</p>
            </div>
            <span>{visibleItems.length} {visibleItems.length === 1 ? 'case' : 'cases'}</span>
          </div>

          {visibleItems.length === 0 ? (
            <p className="case-report-message">No cases are scheduled for this selection.</p>
          ) : (
            <fieldset className="case-report-case-list">
              <legend>{visibleItems.length > 1 ? 'Choose cases to include' : 'Case for this report'}</legend>
              {visibleItems.map((item) => (
                <div className="case-report-case" key={item.id}>
                  <label className="case-report-case-choice">
                    <input
                      checked={selectedCaseIds.includes(item.id)}
                      onChange={() => toggleCase(item.id)}
                      type="checkbox"
                    />
                    <span>
                      <strong>{item.case_name}</strong>
                      <span className="case-report-case-meta">
                        {item.case_number && `No. ${item.case_number} · `}{item.crn_number && `CRN: ${item.crn_number} · `}{item.client_name} · {item.case_type_other || item.case_type}
                        {item.court_name && ` · ${item.court_name}`}
                      </span>
                      <span className="case-report-case-meta">
                        Hearing: {item.local_hearing_date} at {item.local_hearing_time} {item.hearing_timezone} · {item.status}
                      </span>
                      {item.notes && <span className="case-report-case-notes">{item.notes}</span>}
                    </span>
                  </label>
                  {onSelectCase && (
                    <button className="case-report-view" onClick={() => onSelectCase(item, reportState())} type="button">
                      View case
                    </button>
                  )}
                </div>
              ))}
            </fieldset>
          )}
        </div>
      )}
      {!profileId && <p className="case-report-message">Choose a profile to find cases for the selected date.</p>}
    </section>
  )
}
