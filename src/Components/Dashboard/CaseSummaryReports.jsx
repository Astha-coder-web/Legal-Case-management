import { useEffect, useMemo, useRef, useState } from 'react'
import { authBlobRequest, authRequest } from '../../Auth/authApi.js'
import { formatUserDate } from './formatUserDate.js'
import './caseReports.css'

const PERIODS = [
  ['daily', 'Daily Summary'],
  ['weekly', 'Weekly Summary'],
  ['monthly', 'Monthly Summary'],
]

function dateInTimezone(timezone) {
  const parts = new Intl.DateTimeFormat('en-CA', {
    timeZone: timezone || 'Asia/Kolkata',
    year: 'numeric', month: '2-digit', day: '2-digit',
  }).formatToParts(new Date())
  const get = (type) => parts.find((part) => part.type === type)?.value
  return `${get('year')}-${get('month')}-${get('day')}`
}

function moveDate(value, period, direction) {
  if (period === 'monthly') {
    const [year, month] = value.split('-').map(Number)
    return new Date(Date.UTC(year, month - 1 + direction, 1)).toISOString().slice(0, 10)
  }
  const anchor = new Date(`${value}T12:00:00Z`)
  anchor.setUTCDate(anchor.getUTCDate() + direction * (period === 'weekly' ? 7 : 1))
  return anchor.toISOString().slice(0, 10)
}

function dateLabel(value, preferences) {
  const locale = preferences?.language === 'hi' ? 'hi-IN' : 'en-GB'
  return new Intl.DateTimeFormat(locale, {
    dateStyle: 'full',
    timeZone: 'UTC',
  }).format(new Date(`${value}T00:00:00Z`))
}

function requestPath(period, selected, filters) {
  const params = new URLSearchParams({ selected })
  if (filters.profileId) params.set('profile_id', filters.profileId)
  if (filters.client) params.set('client', filters.client)
  if (filters.status !== 'all') params.set('status', filters.status)
  if (filters.court) params.set('court', filters.court)
  if (filters.caseType !== 'all') params.set('case_type', filters.caseType)
  if (filters.search) params.set('search', filters.search)
  if (filters.hearingDate) params.set('hearing_date', filters.hearingDate)
  return `/api/cases/reports/${period}${filters.pdf ? '/pdf' : ''}?${params}`
}

export default function CaseSummaryReports({ profiles = [], region = {}, onSelectCase, initialState = null }) {
  const [period, setPeriod] = useState(() => initialState?.period || 'daily')
  const [anchorDate, setAnchorDate] = useState(() => initialState?.anchorDate || dateInTimezone(region?.time_zone))
  const initialTimezone = useRef(region?.time_zone || 'Asia/Kolkata')
  const [profileId, setProfileId] = useState(() => initialState?.profileId || '')
  const [client, setClient] = useState(() => initialState?.client || '')
  const [status, setStatus] = useState(() => initialState?.status || 'all')
  const [court, setCourt] = useState(() => initialState?.court || '')
  const [caseType, setCaseType] = useState(() => initialState?.caseType || 'all')
  const [search, setSearch] = useState(() => initialState?.search || '')
  const [hearingDate, setHearingDate] = useState(() => initialState?.hearingDate || '')
  const [report, setReport] = useState(null)
  const [availableProfiles, setAvailableProfiles] = useState(profiles)
  const [completedQuery, setCompletedQuery] = useState('')
  const [downloading, setDownloading] = useState(false)
  const [requestError, setRequestError] = useState('')
  const [requestErrorQuery, setRequestErrorQuery] = useState('')
  const [downloadError, setDownloadError] = useState('')

  useEffect(() => {
    const timezone = region?.time_zone || 'Asia/Kolkata'
    if (timezone !== initialTimezone.current) {
      initialTimezone.current = timezone
      setAnchorDate(dateInTimezone(timezone))
    }
  }, [region?.time_zone])

  const selected = period === 'monthly' ? anchorDate.slice(0, 7) : anchorDate
  const filters = useMemo(() => ({
    profileId, client: client.trim(), status, court: court.trim(),
    caseType, search: search.trim(), hearingDate,
  }), [profileId, client, status, court, caseType, search, hearingDate])
  const query = useMemo(() => requestPath(period, selected, filters), [period, selected, filters])
  const loading = completedQuery !== query
  const currentReport = loading ? null : report
  const error = downloadError || (requestErrorQuery === query ? requestError : '')

  useEffect(() => {
    const controller = new AbortController()
    let active = true
    authRequest(query, { signal: controller.signal })
      .then((result) => {
        if (!active) return
        setReport(result)
        setAvailableProfiles(result.available_profiles || profiles)
        setCompletedQuery(query)
      })
      .catch((loadError) => {
        if (active) {
          setReport(null)
          setRequestError(loadError.message)
          setRequestErrorQuery(query)
          setCompletedQuery(query)
        }
      })
    return () => {
      active = false
      controller.abort()
    }
  }, [query, profiles])

  function changePeriod(nextPeriod) {
    setPeriod(nextPeriod)
    if (nextPeriod === 'monthly') setAnchorDate((value) => `${value.slice(0, 7)}-01`)
    else if (anchorDate.length === 7) setAnchorDate(`${anchorDate}-01`)
  }

  async function downloadReport() {
    setDownloading(true)
    setDownloadError('')
    try {
      const blob = await authBlobRequest(
        requestPath(period, selected, { ...filters, pdf: true }),
        'The case summary PDF could not be downloaded. Try again.',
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
      setDownloadError(downloadError.message)
    } finally {
      setDownloading(false)
    }
  }

  function handleDateChange(value) {
    setAnchorDate(period === 'monthly' ? `${value}-01` : value)
    setHearingDate('')
  }

  function openCase(item) {
    onSelectCase?.(item, {
      period,
      anchorDate,
      profileId,
      client,
      status,
      court,
      caseType,
      search,
      hearingDate,
    })
  }

  const currentCount = currentReport?.summary?.total_cases ?? 0
  const statusCounts = currentReport?.summary?.status_counts ?? {}

  return (
    <section aria-labelledby="case-report-heading" className="case-reports content-card">
      <div className="case-reports-heading">
        <div>
          <span className="eyebrow">CASE REPORTING</span>
          <h3 id="case-report-heading">Case summaries</h3>
          <p>Hearings scheduled within the selected calendar period.</p>
        </div>
        <button
          className="secondary-button case-report-download"
          disabled={loading || downloading}
          onClick={downloadReport}
          type="button"
        >
          {downloading ? 'Preparing PDF…' : `Download ${period} report`}
        </button>
      </div>

      <div aria-label="Summary period" className="case-report-periods" role="tablist">
        {PERIODS.map(([value, label]) => (
          <button
            aria-selected={period === value}
            className={period === value ? 'is-active' : ''}
            key={value}
            onClick={() => changePeriod(value)}
            role="tab"
            type="button"
          >
            {label}
          </button>
        ))}
      </div>

      <div className="case-report-toolbar">
        <div className="case-report-date-control">
          <button aria-label={`Previous ${period} period`} onClick={() => setAnchorDate((value) => moveDate(value, period, -1))} type="button">‹</button>
          <label>
            <span className="sr-only">{period === 'monthly' ? 'Select month' : 'Select date'}</span>
            <input
              aria-label={period === 'monthly' ? 'Select report month' : `Select ${period === 'weekly' ? 'week date' : 'report date'}`}
              onChange={(event) => handleDateChange(event.target.value)}
              type={period === 'monthly' ? 'month' : 'date'}
              value={period === 'monthly' ? selected : anchorDate}
            />
          </label>
          <button aria-label={`Next ${period} period`} onClick={() => setAnchorDate((value) => moveDate(value, period, 1))} type="button">›</button>
        </div>
        <label className="case-report-filter">
          <span>Profile</span>
          <select onChange={(event) => setProfileId(event.target.value)} value={profileId}>
            <option value="">All Profiles</option>
            {availableProfiles.map((profile) => (
              <option key={profile.id} value={profile.id}>{profile.name}</option>
            ))}
          </select>
        </label>
      </div>

      <div className="case-report-filters" aria-label="Filter report cases">
        <label className="case-report-filter">
          <span>Client</span>
          <input maxLength="100" onChange={(event) => setClient(event.target.value)} placeholder="Any client" value={client} />
        </label>
        <label className="case-report-filter">
          <span>Status</span>
          <select onChange={(event) => setStatus(event.target.value)} value={status}>
            <option value="all">All statuses</option>
            <option value="active">Active</option>
            <option value="pending">Pending</option>
            <option value="closed">Closed</option>
          </select>
        </label>
        <label className="case-report-filter">
          <span>Court</span>
          <input maxLength="160" onChange={(event) => setCourt(event.target.value)} placeholder="Any court" value={court} />
        </label>
        <label className="case-report-filter">
          <span>Case type</span>
          <select onChange={(event) => setCaseType(event.target.value)} value={caseType}>
            <option value="all">All types</option>
            {['criminal', 'civil', 'family', 'corporate', 'property', 'labor', 'consumer', 'other'].map((value) => (
              <option key={value} value={value}>{value[0].toUpperCase() + value.slice(1)}</option>
            ))}
          </select>
        </label>
        <label className="case-report-filter">
          <span>Hearing date</span>
          <input
            onChange={(event) => setHearingDate(event.target.value)}
            type="date"
            value={hearingDate}
          />
        </label>
        <label className="case-report-filter case-report-search">
          <span>Search</span>
          <input maxLength="200" onChange={(event) => setSearch(event.target.value)} placeholder="Case, number, client, court, notes" value={search} />
        </label>
      </div>

      {error && <p className="workspace-alert workspace-error" role="alert">{error}</p>}
      {currentReport && (
        <div className="case-report-result" aria-live="polite">
          <div className="case-report-range">
            <div>
              <h4>{currentReport.title}</h4>
              <p>
                {currentReport.range.start_date === currentReport.range.end_date
                  ? dateLabel(currentReport.range.start_date, region)
                  : `${dateLabel(currentReport.range.start_date, region)} – ${dateLabel(currentReport.range.end_date, region)}`}
                {' · '}{currentReport.range.timezone}
              </p>
            </div>
            <div className="case-report-total"><strong>{currentCount}</strong><span>relevant {currentCount === 1 ? 'case' : 'cases'}</span></div>
          </div>
          <div className="case-report-stats" aria-label="Case totals by status">
            <span><b>{statusCounts.active || 0}</b> Active</span>
            <span><b>{statusCounts.pending || 0}</b> Pending</span>
            <span><b>{statusCounts.closed || 0}</b> Closed</span>
            <span><b>{currentReport.summary.upcoming_hearings || 0}</b> Upcoming hearings</span>
          </div>
          {loading ? (
            <p className="case-report-loading" role="status">Loading this report…</p>
          ) : currentCount ? (
            <div className="case-report-groups">
              {currentReport.groups.map((group) => (
                <section aria-label={`Cases for ${group.date}`} className="case-report-group" key={group.date}>
                  <h5>{dateLabel(group.date, region)} <span>{group.items.length} {group.items.length === 1 ? 'case' : 'cases'}</span></h5>
                  <div className="case-report-items">
                    {group.items.map((item) => (
                      <button className="case-report-item" key={item.id} onClick={() => openCase(item)} type="button">
                        <span className="case-report-item-heading">
                          <strong>{item.case_name}</strong>
                          <span>{item.local_hearing_time} {item.hearing_timezone}</span>
                        </span>
                        <span className="case-report-item-meta">
                          {item.case_number && <span>{item.case_number}</span>}
                          <span>{item.client_name}</span>
                          <span>{item.case_type}</span>
                          {item.court_name && <span>{item.court_name}</span>}
                          <span className={`case-report-status status-${item.status}`}>{item.status}</span>
                          {!profileId && <span>{item.profile_name}</span>}
                          {item.updated_at && <span>Updated {formatUserDate(item.updated_at, region)}</span>}
                        </span>
                        {item.notes && <span className="case-report-note">{item.notes}</span>}
                      </button>
                    ))}
                  </div>
                </section>
              ))}
            </div>
          ) : (
            <div className="case-report-empty">
              <strong>No matching cases</strong>
              <p>No cases with hearings match this period and its filters.</p>
            </div>
          )}
        </div>
      )}
      {loading && !currentReport && <p className="case-report-loading" role="status">Loading your case summary…</p>}
    </section>
  )
}
