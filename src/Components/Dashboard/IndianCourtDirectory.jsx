import { useEffect, useMemo, useState } from 'react'
import { useSearchParams } from 'react-router-dom'
import {
  consumeCourtDirectoryReturnState,
  COURT_DIRECTORY_SOURCES,
  COURT_REGIONS,
  COURT_STATES,
  INDIAN_HIGH_COURTS,
  filterIndianHighCourts,
  getCourtServiceLinks,
  saveCourtDirectoryReturnState,
} from '../../data/indianHighCourts.js'

const regionLabels = Object.fromEntries(COURT_REGIONS.map(({ id, label }) => [id, label]))

function ServiceLinkGroup({ court, service, onCourtNavigation }) {
  return (
    <div className="court-service">
      <dt>{service.label}</dt>
      <dd>
        {service.links.length ? service.links.map((link) => (
          <a
            aria-label={service.label + ' for ' + court.name + (link.label ? ': ' + link.label : '')}
            href={link.url}
            key={link.url}
            onClick={() => onCourtNavigation(court.id)}
          >
            <span>{link.label}</span>
            <span aria-hidden="true" className="court-service-arrow">↗</span>
          </a>
        )) : <span className="court-service-unavailable">Not available</span>}
      </dd>
    </div>
  )
}

function CourtCard({ court, selected, onCourtNavigation }) {
  const services = getCourtServiceLinks(court)

  return (
    <article aria-current={selected ? 'location' : undefined} className={`content-card court-card${selected ? ' is-selected' : ''}`}>
      <header className="court-card-heading">
        <div>
          <span className="knowledge-badge">{regionLabels[court.region]}</span>
          <h3>{court.name}</h3>
        </div>
      </header>
      <dl className="court-card-details">
        <div>
          <dt>Jurisdiction</dt>
          <dd>{court.states.join(', ')}</dd>
        </div>
        <div>
          <dt>Principal seat</dt>
          <dd>{court.principalSeat}</dd>
        </div>
        {court.benches.length > 0 && (
          <div>
            <dt>Benches</dt>
            <dd>{court.benches.join(', ')}</dd>
          </div>
        )}
      </dl>
      <dl className="court-services">
        {services.map((service) => <ServiceLinkGroup court={court} key={service.id} onCourtNavigation={onCourtNavigation} service={service} />)}
      </dl>
    </article>
  )
}

export default function IndianCourtDirectory() {
  const [searchParams, setSearchParams] = useSearchParams()
  const query = searchParams.get('courtQuery') || ''
  const requestedRegion = searchParams.get('courtRegion')
  const region = COURT_REGIONS.some(({ id }) => id === requestedRegion) ? requestedRegion : 'all'
  const stateName = region === 'state' ? searchParams.get('courtState') || '' : ''
  const [selectedCourtId, setSelectedCourtId] = useState(() => searchParams.get('court') || '')
  const courts = useMemo(
    () => filterIndianHighCourts(INDIAN_HIGH_COURTS, query, region, stateName),
    [query, region, stateName],
  )

  useEffect(() => {
    const currentUrl = () => `${window.location.pathname}${window.location.search}`
    const savePosition = () => {
      try {
        saveCourtDirectoryReturnState(window.sessionStorage, currentUrl(), window.scrollY)
      } catch {
        // Browser storage may be disabled; the URL still preserves the selected filters.
      }
    }
    const restorePosition = (event) => {
      try {
        const saved = consumeCourtDirectoryReturnState(window.sessionStorage, currentUrl())
        if (saved && !event?.persisted) {
          window.requestAnimationFrame(() => window.scrollTo(0, saved.scrollY))
        }
      } catch {
        // Keep the browser's native scroll restoration when storage is unavailable.
      }
    }

    window.addEventListener('pagehide', savePosition)
    window.addEventListener('pageshow', restorePosition)
    restorePosition()
    return () => {
      window.removeEventListener('pagehide', savePosition)
      window.removeEventListener('pageshow', restorePosition)
    }
  }, [])

  function updateFilters(updates) {
    const next = new URLSearchParams(window.location.search)
    next.set('hub', 'courts')
    next.delete('court')
    for (const [key, value] of Object.entries(updates)) {
      if (value) next.set(key, value)
      else next.delete(key)
    }
    setSelectedCourtId('')
    setSearchParams(next, { replace: true })
  }

  function selectRegion(nextRegion) {
    updateFilters({ courtRegion: nextRegion, courtState: '' })
  }

  function rememberCourtNavigation(courtId) {
    const url = new URL(window.location.href)
    url.searchParams.set('hub', 'courts')
    if (courtId) url.searchParams.set('court', courtId)
    else url.searchParams.delete('court')
    window.history.replaceState(window.history.state, '', `${url.pathname}${url.search}${url.hash}`)
    setSelectedCourtId(courtId || '')
  }

  return (
    <section aria-label="Indian Court Directory" className="court-directory">
      <p className="court-directory-note">
        This directory contains official links only. LegalSmart does not fetch, scrape, or display live court data.
        The eCourts links open the official High Court Services portal, where you can choose a court and bench.
      </p>
      <div className="court-directory-controls">
        <label className="dictionary-search court-directory-search">
          <span aria-hidden="true">⌕</span>
          <input
            aria-label="Search by court name, state, city, or bench"
            maxLength={100}
            onChange={(event) => updateFilters({ courtQuery: event.target.value })}
            placeholder="Search a court, state, city, or bench…"
            type="search"
            value={query}
          />
        </label>
        <div aria-label="Filter courts by region or state" className="court-region-filters" role="group">
          {COURT_REGIONS.map(({ id, label }) => (
            <button
              aria-pressed={region === id}
              className={region === id ? 'is-active' : ''}
              key={id}
              onClick={() => selectRegion(id)}
              type="button"
            >
              {label}
            </button>
          ))}
        </div>
        {region === 'state' && (
          <label className="knowledge-select court-state-select">
            Choose a state or Union territory
            <select aria-label="Choose a state or Union territory" onChange={(event) => updateFilters({ courtState: event.target.value })} value={stateName}>
              <option value="">All states and Union territories</option>
              {COURT_STATES.map((state) => <option key={state} value={state}>{state}</option>)}
            </select>
          </label>
        )}
        <p aria-live="polite" className="court-directory-count">
          Showing {courts.length} of {INDIAN_HIGH_COURTS.length} High Courts
        </p>
      </div>
      {courts.length > 0 ? (
        <div className="court-directory-grid">
          {courts.map((court) => <CourtCard court={court} key={court.id} onCourtNavigation={rememberCourtNavigation} selected={selectedCourtId === court.id} />)}
        </div>
      ) : (
        <div className="content-card knowledge-state court-directory-empty" role="status">
          <strong>No courts match your search.</strong>
          <span>Try a court name, state, city, or bench, or change the selected filter.</span>
        </div>
      )}
      <p className="court-directory-sources">
        Court list and seat information: <a href={COURT_DIRECTORY_SOURCES.seatsAndJurisdiction} onClick={() => rememberCourtNavigation('')}>Supreme Court of India</a>
        {' · '}High Court directory: <a href={COURT_DIRECTORY_SOURCES.courtList} onClick={() => rememberCourtNavigation('')}>eCommittee, Supreme Court of India</a>
        {' · '}Court services: <a href={COURT_DIRECTORY_SOURCES.courtServices} onClick={() => rememberCourtNavigation('')}>eCourts High Court Services</a>
      </p>
    </section>
  )
}
