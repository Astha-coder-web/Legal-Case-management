import { useMemo, useState } from 'react'
import {
  COURT_DIRECTORY_SOURCES,
  COURT_REGIONS,
  COURT_STATES,
  EXTERNAL_LINK_ATTRIBUTES,
  INDIAN_HIGH_COURTS,
  filterIndianHighCourts,
  getCourtServiceLinks,
} from '../../data/indianHighCourts.js'

const regionLabels = Object.fromEntries(COURT_REGIONS.map(({ id, label }) => [id, label]))

function ServiceLinkGroup({ court, service }) {
  return (
    <div className="court-service">
      <dt>{service.label}</dt>
      <dd>
        {service.links.length ? service.links.map((link) => (
          <a
            {...EXTERNAL_LINK_ATTRIBUTES}
            aria-label={service.label + ' for ' + court.name + (link.label ? ': ' + link.label : '') + ' (opens in a new tab)'}
            href={link.url}
            key={link.url}
          >
            <span>{link.label}</span>
            <span aria-hidden="true" className="court-service-arrow">↗</span>
          </a>
        )) : <span className="court-service-unavailable">Not available</span>}
      </dd>
    </div>
  )
}

function CourtCard({ court }) {
  const services = getCourtServiceLinks(court)

  return (
    <article className="content-card court-card">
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
        {services.map((service) => <ServiceLinkGroup court={court} key={service.id} service={service} />)}
      </dl>
    </article>
  )
}

export default function IndianCourtDirectory() {
  const [query, setQuery] = useState('')
  const [region, setRegion] = useState('all')
  const [stateName, setStateName] = useState('')
  const courts = useMemo(
    () => filterIndianHighCourts(INDIAN_HIGH_COURTS, query, region, stateName),
    [query, region, stateName],
  )

  function selectRegion(nextRegion) {
    setRegion(nextRegion)
    setStateName('')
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
            onChange={(event) => setQuery(event.target.value)}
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
            <select aria-label="Choose a state or Union territory" onChange={(event) => setStateName(event.target.value)} value={stateName}>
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
          {courts.map((court) => <CourtCard court={court} key={court.id} />)}
        </div>
      ) : (
        <div className="content-card knowledge-state court-directory-empty" role="status">
          <strong>No courts match your search.</strong>
          <span>Try a court name, state, city, or bench, or change the selected filter.</span>
        </div>
      )}
      <p className="court-directory-sources">
        Court list and seat information: <a {...EXTERNAL_LINK_ATTRIBUTES} href={COURT_DIRECTORY_SOURCES.seatsAndJurisdiction}>Supreme Court of India</a>
        {' · '}High Court directory: <a {...EXTERNAL_LINK_ATTRIBUTES} href={COURT_DIRECTORY_SOURCES.courtList}>eCommittee, Supreme Court of India</a>
        {' · '}Court services: <a {...EXTERNAL_LINK_ATTRIBUTES} href={COURT_DIRECTORY_SOURCES.courtServices}>eCourts High Court Services</a>
      </p>
    </section>
  )
}
