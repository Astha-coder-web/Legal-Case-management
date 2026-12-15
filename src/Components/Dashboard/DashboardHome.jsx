import { useState } from 'react'
import { formatUserDate } from './formatUserDate.js'
import CaseSummaryReports from './CaseSummaryReports.jsx'

// ---------------------------------------------------------------------------
// Date helpers
// ---------------------------------------------------------------------------

/** "YYYY-MM-DD" key from a Date object using LOCAL wall-clock date. */
function dateKey(date) {
  return [
    date.getFullYear(),
    String(date.getMonth() + 1).padStart(2, '0'),
    String(date.getDate()).padStart(2, '0'),
  ].join('-')
}

/**
 * Convert a UTC ISO string from the server to a local date key.
 *
 * Fix: previously `new Date(isoString)` was used directly in dateKey(), which
 * works correctly — JS Date always parses ISO strings as UTC and getFullYear()
 * etc. return LOCAL values.  Keeping explicit for clarity.
 */
function utcISOToLocalDateKey(isoString) {
  return dateKey(new Date(isoString))
}

function formatDate(value, region, options = { dateStyle: 'medium' }) {
  return formatUserDate(value, region, options)
}

function caseColor(item, hearingDay, today) {
  if (item.status === 'closed') return 'previous'
  if (hearingDay < today) return 'missed'
  return item.status === 'pending' ? 'pending' : 'active'
}

function calendarColor(item, hearingDay, today, isCurrent = true) {
  if (hearingDay < today) return 'missed'
  return isCurrent ? caseColor(item, hearingDay, today) : 'previous'
}

function calendarStatusLabel(item, hearingDay, today, isCurrent = true) {
  if (hearingDay < today) return 'Past hearing date'
  return isCurrent ? statusLabel(item, hearingDay, today) : 'Previous hearing date'
}

function statusLabel(item, hearingDay, today) {
  const color = caseColor(item, hearingDay, today)
  if (color === 'previous') return 'Closed'
  if (color === 'missed') return 'Hearing date passed'
  return color === 'pending' ? 'Pending' : 'Active'
}

// ---------------------------------------------------------------------------
// Component
// ---------------------------------------------------------------------------

export default function DashboardHome({
  cases,
  clients,
  payments,
  invoices = [],
  onNavigate,
  onEditCase,
  initialReportState = null,
  profiles = [],
  canCreateCase = true,
  region,
}) {
  const [now] = useState(() => new Date())
  const [displayedMonth, setDisplayedMonth] = useState(
    () => new Date(now.getFullYear(), now.getMonth(), 1),
  )
  const [selectedDate, setSelectedDate] = useState('')
  const [selectedCase, setSelectedCase] = useState(null)
  const [selectedCaseReportState, setSelectedCaseReportState] = useState(null)

  function showCase(item, reportState = null) {
    setSelectedCase(item)
    setSelectedCaseReportState(reportState)
  }

  function closeCase() {
    setSelectedCase(null)
    setSelectedCaseReportState(null)
  }

  const today = dateKey(now)

  // Build the 42-cell calendar grid
  const monthStart = new Date(displayedMonth.getFullYear(), displayedMonth.getMonth(), 1)
  const gridStart  = new Date(
    monthStart.getFullYear(),
    monthStart.getMonth(),
    1 - monthStart.getDay(),
  )
  const calendarDays = Array.from({ length: 42 }, (_, i) => {
    const date = new Date(gridStart.getFullYear(), gridStart.getMonth(), gridStart.getDate() + i)
    return { date, key: dateKey(date), inMonth: date.getMonth() === displayedMonth.getMonth() }
  })

  // Keep every hearing date on the calendar, including passed dates.
  const casesByDate = cases.reduce((acc, item) => {
    const hearings = item.hearing_history?.length
      ? item.hearing_history
      : [{ hearing_at: item.hearing_at, note: '' }]
    hearings.forEach((hearing, index) => {
      const key = utcISOToLocalDateKey(hearing.hearing_at)
      acc[key] = [...(acc[key] || []), {
        caseItem: item,
        hearing,
        eventKey: `${item.id}-${index}`,
        isCurrent: index === hearings.length - 1,
      }]
    })
    return acc
  }, {})

  const selectedDateCases = casesByDate[selectedDate] || []
  const pendingByCurrency = payments
    .filter((payment) => payment.status === 'pending')
    .reduce((totals, payment) => ({
      ...totals,
      [payment.currency]: (totals[payment.currency] || 0) + payment.amount_cents,
    }), {})
  const invoiceOutstanding = invoices.reduce((total, invoice) => total + Number(invoice.outstanding_amount_paise || 0), 0)
  if (invoiceOutstanding > 0) pendingByCurrency.INR = (pendingByCurrency.INR || 0) + invoiceOutstanding
  const pendingDisplay = Object.keys(pendingByCurrency).length
    ? Object.entries(pendingByCurrency).map(([currency, cents]) => new Intl.NumberFormat(region?.number_format || 'en-IN', {
      style: 'currency', currency, maximumFractionDigits: 0,
    }).format(cents / 100)).join(' · ')
    : new Intl.NumberFormat(region?.number_format || 'en-IN', {
      style: 'currency', currency: region?.currency || 'INR', maximumFractionDigits: 0,
    }).format(0)
  const pendingCents = payments
    .filter((p) => p.status === 'pending')
    .reduce((sum, p) => sum + p.amount_cents, 0)

  function moveMonth(offset) {
    setDisplayedMonth((m) => new Date(m.getFullYear(), m.getMonth() + offset, 1))
    setSelectedDate('')
  }

  function selectDate(key) {
    setSelectedDate(key)
    const dateCases = casesByDate[key] || []
    if (dateCases.length === 1) showCase(dateCases[0].caseItem)
  }

  return (
    <div className="workspace-page overview-page">
      {/* Header */}
      <div className="page-intro">
        <div className="page-intro-copy">
          <span className="eyebrow">YOUR MATTERS</span>
          <h2>Case calendar</h2>
          <p>Hearings and case dates at a glance. Select a date or case to view details.</p>
        </div>
        {canCreateCase && <button className="primary-button compact-button" onClick={() => onNavigate('create-case')} type="button">
          <span>New case</span><span aria-hidden="true">+</span>
        </button>}
      </div>

      {/* Calendar */}
      <section aria-label="Case calendar" className="content-card case-calendar">
        <div className="calendar-toolbar">
          <div>
            <span className="eyebrow">SCHEDULE</span>
            <h3>{formatDate(displayedMonth, region, { month: 'long', year: 'numeric' })}</h3>
          </div>
          <div className="calendar-navigation">
            <button aria-label="Previous month" onClick={() => moveMonth(-1)} type="button">‹</button>
            <button onClick={() => { setDisplayedMonth(new Date(now.getFullYear(), now.getMonth(), 1)); setSelectedDate('') }} type="button">Today</button>
            <button aria-label="Next month" onClick={() => moveMonth(1)} type="button">›</button>
          </div>
        </div>

        <div className="calendar-legend" aria-label="Case status legend">
          <span><i className="calendar-dot calendar-dot-active" />Active</span>
          <span><i className="calendar-dot calendar-dot-missed" />Past hearing date</span>
          <span><i className="calendar-dot calendar-dot-pending" />Pending</span>
          <span><i className="calendar-dot calendar-dot-previous" />Closed / previous</span>
        </div>

        <div className="calendar-grid-scroll">
          <div className="calendar-grid" role="grid" aria-label={formatDate(displayedMonth, region, { month: 'long', year: 'numeric' })}>
            {['Sun', 'Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat'].map((d) => (
              <div className="calendar-weekday" key={d} role="columnheader">{d}</div>
            ))}
            {calendarDays.map(({ date, key, inMonth }) => {
              const dayCases = casesByDate[key] || []
              return (
                <div
                  aria-selected={selectedDate === key}
                  className={[
                    'calendar-day',
                    !inMonth && 'is-outside',
                    key === today && 'is-today',
                    selectedDate === key && 'is-selected',
                  ].filter(Boolean).join(' ')}
                  key={key}
                  role="gridcell"
                >
                  <button
                    aria-label={`${formatDate(date, region)}${dayCases.length ? `, ${dayCases.length} ${dayCases.length === 1 ? 'case' : 'cases'}` : ''}`}
                    className="calendar-date-button"
                    onClick={() => selectDate(key)}
                    type="button"
                  >
                    {date.getDate()}
                  </button>
                  <div className="calendar-day-cases">
                    {dayCases.slice(0, 2).map((event) => {
                      const { caseItem: item, eventKey, isCurrent } = event
                      const color = calendarColor(item, key, today, isCurrent)
                      return (
                        <button
                          className={`calendar-case calendar-case-${color}`}
                          key={eventKey}
                          onClick={() => showCase(item)}
                          title={`${item.case_name} · ${calendarStatusLabel(item, key, today, isCurrent)}`}
                          type="button"
                        >
                          <i aria-hidden="true" className={`calendar-dot calendar-dot-${color}`} />
                          <span className="calendar-case-label">{item.case_number ? `${item.case_number} · ` : ''}{item.case_name}</span>
                        </button>
                      )
                    })}
                    {dayCases.length > 2 && (
                      <button className="calendar-more" onClick={() => selectDate(key)} type="button">
                        +{dayCases.length - 2} more
                      </button>
                    )}
                  </div>
                </div>
              )
            })}
          </div>
        </div>

        {selectedDate && selectedDateCases.length > 1 && (
          <div className="selected-day-cases">
            <div>
              <span className="eyebrow">CASES ON THIS DATE</span>
              <h4>{formatDate(new Date(`${selectedDate}T12:00:00`, region))}</h4>
            </div>
            {selectedDateCases.map(({ caseItem: item, hearing, eventKey, isCurrent }) => (
              <button className="selected-day-case" key={eventKey} onClick={() => showCase(item)} type="button">
                <span className={`calendar-dot calendar-dot-${calendarColor(item, selectedDate, today, isCurrent)}`} />
                <span>{item.case_number ? `${item.case_number} · ` : ''}{item.case_name}</span>
                <span>{formatDate(hearing.hearing_at, region, { timeStyle: 'short' })}</span>
              </button>
            ))}
          </div>
        )}
        {selectedDate && selectedDateCases.length === 0 && (
          <p className="calendar-no-cases">
            {formatDate(new Date(`${selectedDate}T12:00:00`, region))} · No cases scheduled.
          </p>
        )}
      </section>

      <CaseSummaryReports
        initialState={initialReportState}
        onSelectCase={showCase}
        profiles={profiles}
        region={region}
      />

      {/* Stats */}
      <div className="overview-stats">
        <article className="stat-card">
          <span className="stat-label">ALL CASES</span>
          <strong>{cases.length}</strong>
          <button type="button" onClick={() => onNavigate('cases')}>View all cases <span aria-hidden="true">→</span></button>
        </article>
        <article className="stat-card">
          <span className="stat-label">CLIENTS</span>
          <strong>{clients.length}</strong>
          <button type="button" onClick={() => onNavigate('clients')}>View directory <span aria-hidden="true">→</span></button>
        </article>
        <article className="stat-card">
          <span className="stat-label">PENDING PAYMENTS</span>
          <strong>{pendingDisplay}</strong>
          <strong>
            {new Intl.NumberFormat(undefined, {
              style: 'currency',
              currency: 'USD',
              maximumFractionDigits: 0,
            }).format(pendingCents / 100)}
          </strong>
          <button type="button" onClick={() => onNavigate('payments')}>Open ledger <span aria-hidden="true">→</span></button>
        </article>
      </div>

      {/* Case detail dialog */}
      {selectedCase && (
        <div className="case-dialog-backdrop" onClick={closeCase}>
          <section
            aria-labelledby="case-dialog-title"
            aria-modal="true"
            className="case-dialog content-card"
            onClick={(e) => e.stopPropagation()}
            role="dialog"
          >
            <div className="case-dialog-header">
              <div>
                <span className="eyebrow">CASE DETAILS</span>
                <h3 id="case-dialog-title">{selectedCase.case_name}</h3>
              </div>
              <button aria-label="Close case details" className="case-dialog-close" onClick={closeCase} type="button">×</button>
            </div>
            <dl className="case-detail-grid">
              {selectedCase.profile_name && <div><dt>Profile</dt><dd>{selectedCase.profile_name}</dd></div>}
              {selectedCase.case_number && <div><dt>Case number</dt><dd>{selectedCase.case_number}</dd></div>}
              {selectedCase.crn_number && <div><dt>CRN number</dt><dd>{selectedCase.crn_number}</dd></div>}
              <div><dt>Client</dt><dd>{selectedCase.client_name}</dd></div>
              <div><dt>Case type</dt><dd style={{ textTransform: 'capitalize' }}>{selectedCase.case_type_other || selectedCase.case_type || 'Other'}</dd></div>
              <div><dt>Status</dt><dd style={{ textTransform: 'capitalize' }}>{statusLabel(selectedCase, utcISOToLocalDateKey(selectedCase.hearing_at), today)}</dd></div>
              {selectedCase.court_name && <div><dt>Court</dt><dd>{selectedCase.court_name}</dd></div>}
              {selectedCase.updated_at && (
                <div><dt>Last updated</dt><dd>{formatDate(selectedCase.updated_at, region, { dateStyle: 'medium', timeStyle: 'short' })}</dd></div>
              )}
              {selectedCase.notes && (
                <div className="case-detail-notes"><dt>Notes</dt><dd>{selectedCase.notes}</dd></div>
              )}
            </dl>
            <div className="case-hearing-history">
              <strong>Hearing dates</strong>
              <ol>
                {(selectedCase.hearing_history?.length
                  ? selectedCase.hearing_history
                  : [{ hearing_at: selectedCase.hearing_at, note: '' }]
                ).map((hearing, index, history) => (
                  <li key={`${hearing.hearing_at}-${index}`}>
                    <span>{index === history.length - 1
                      ? utcISOToLocalDateKey(hearing.hearing_at) < today ? 'Latest hearing' : 'Next hearing'
                      : 'Previous hearing'}</span>
                    <time dateTime={hearing.hearing_at}>{formatDate(hearing.hearing_at, region, { dateStyle: 'medium' })}</time>
                    {hearing.note && <p>{hearing.note}</p>}
                  </li>
                ))}
              </ol>
            </div>
            {selectedCase.attachments?.length > 0 && (
              <div className="case-detail-attachments">
                <strong>Attachments</strong>
                {selectedCase.attachments.map((att) => (
                  <a href={`/api/cases/${selectedCase.id}/attachments/${att.id}`} key={att.id} rel="noreferrer" target="_blank">
                    {att.filename}
                  </a>
                ))}
              </div>
            )}
            <div className="form-actions">
              <button className="secondary-button" onClick={closeCase} type="button">Close</button>
              {selectedCase.can_edit !== false && (
                <button
                  className="primary-button compact-button"
                  onClick={() => { onEditCase(selectedCase, selectedCaseReportState); closeCase() }}
                  type="button"
                >
                  Edit case
                </button>
              )}
            </div>
          </section>
        </div>
      )}
    </div>
  )
}
