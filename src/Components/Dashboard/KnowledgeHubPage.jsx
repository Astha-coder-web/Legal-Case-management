import { useEffect, useState } from 'react'
import { authRequest } from '../../Auth/authApi.js'
import IndianCourtDirectory from './IndianCourtDirectory.jsx'
import './knowledgeHub.css'

const tabs = [
  ['laws', 'Indian laws'],
  ['saved', 'Saved & progress'],
  ['courts', 'Live Court Boards'],
]

const lawCategories = [
  'constitution', 'criminal-law', 'civil-law', 'family-law', 'property-law',
  'cyber-law', 'consumer-protection', 'corporate-law', 'employment-labour-law',
  'taxation', 'banking-finance', 'environmental-law', 'intellectual-property', 'other',
]

function Pagination({ offset, total, loading, onChange }) {
  if (total <= 20) return null
  return (
    <nav aria-label="Law results pages" className="knowledge-pagination">
      <button className="secondary-button" disabled={loading || offset === 0} onClick={() => onChange(-1)} type="button">Previous</button>
      <span>Page {Math.floor(offset / 20) + 1} of {Math.ceil(total / 20)}</span>
      <button className="secondary-button" disabled={loading || offset + 20 >= total} onClick={() => onChange(1)} type="button">Next</button>
    </nav>
  )
}

export default function KnowledgeHubPage({ featureAccess = {}, adminExempt = false, onUpgrade }) {
  const [tab, setTab] = useState('overview')
  const [lessons, setLessons] = useState([])
  const [bookmarks, setBookmarks] = useState([])
  const [progress, setProgress] = useState([])
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')

  const [lawQuery, setLawQuery] = useState('')
  const [jurisdiction, setJurisdiction] = useState('')
  const [stateName, setStateName] = useState('')
  const [lawCategory, setLawCategory] = useState('')
  const [yearFrom, setYearFrom] = useState('')
  const [yearTo, setYearTo] = useState('')
  const [laws, setLaws] = useState([])
  const [lawOffset, setLawOffset] = useState(0)
  const [lawTotal, setLawTotal] = useState(0)
  const [lawLoading, setLawLoading] = useState(true)
  const [lawSearched, setLawSearched] = useState(false)
  const [selectedLaw, setSelectedLaw] = useState(null)
  const [sections, setSections] = useState([])
  const [chapterOptions, setChapterOptions] = useState([])
  const [sectionTotal, setSectionTotal] = useState(0)
  const [sectionOffset, setSectionOffset] = useState(0)
  const [sectionQuery, setSectionQuery] = useState('')
  const [sectionChapter, setSectionChapter] = useState('')
  const [sectionAsOf, setSectionAsOf] = useState('')
  const [lawHistory, setLawHistory] = useState([])
  const [historyOffset, setHistoryOffset] = useState(0)
  const [historyTotal, setHistoryTotal] = useState(0)
  const [detailLoading, setDetailLoading] = useState(false)
  const hubAccess = adminExempt || Boolean(featureAccess?.legal_knowledge_hub)

  const hubFeatures = [
    {
      id: 'laws',
      feature: 'all_laws',
      title: 'Indian laws',
      description: 'Search Acts and regulations, provisions, amendments, and official sources.',
    },
    {
      id: 'saved',
      feature: 'legal_knowledge_hub',
      title: 'Saved & progress',
      description: 'Review saved words and track your legal learning progress.',
    },
    {
      id: 'courts',
      feature: 'live_court_board',
      title: 'Live Court Boards',
      description: 'Open official High Court and court service directories.',
    },
  ]

  function openFeature(featureId, requiredFeature) {
    const hasAccess = hubAccess || Boolean(featureAccess?.[requiredFeature])
    if (!hasAccess) {
      onUpgrade?.(requiredFeature)
      return
    }
    setTab(featureId)
    setError('')
    setNotice('')
  }

  useEffect(() => {
    if (tab !== 'laws' || lawSearched) return undefined
    let active = true
    authRequest('/api/laws?limit=20')
      .then((response) => {
        if (!active) return
        setLaws(response.items || [])
        setLawTotal(response.total || 0)
      })
      .catch((requestError) => { if (active) setError(requestError.message) })
      .finally(() => { if (active) setLawLoading(false) })
    return () => { active = false }
  }, [lawSearched, tab])

  useEffect(() => {
    if (tab !== 'saved') return undefined
    let active = true
    async function loadSavedData() {
      setLoading(true)
      setError('')
      try {
        const [lessonResponse, progressResponse, bookmarkResponse] = await Promise.all([
          authRequest('/api/knowledge/lessons'),
          authRequest('/api/knowledge/progress'),
          authRequest('/api/knowledge/bookmarks'),
        ])
        if (!active) return
        setLessons(lessonResponse.items || [])
        setProgress(progressResponse.items || [])
        setBookmarks(bookmarkResponse.items || [])
      } catch (requestError) {
        if (active) setError(requestError.message)
      } finally {
        if (active) setLoading(false)
      }
    }
    void loadSavedData()
    return () => { active = false }
  }, [tab])

  async function removeBookmark(itemType, itemId) {
    try {
      await authRequest(`/api/knowledge/bookmarks/${itemType}/${itemId}`, { method: 'DELETE' })
      setBookmarks((items) => items.filter((item) => !(item.item_type === itemType && item.item_id === itemId)))
      setNotice('Removed from your saved list.')
    } catch (requestError) { setError(requestError.message) }
  }

  async function browseLaws(event, offset = 0) {
    event?.preventDefault()
    setLawSearched(true)
    setLawLoading(true)
    setError('')
    const params = new URLSearchParams({ limit: '20', offset: String(offset) })
    if (lawQuery.trim()) params.set('q', lawQuery.trim())
    if (jurisdiction) params.set('jurisdiction', jurisdiction)
    if (jurisdiction === 'state' && stateName.trim()) params.set('state', stateName.trim())
    if (lawCategory) params.set('category', lawCategory)
    if (yearFrom) params.set('year_from', yearFrom)
    if (yearTo) params.set('year_to', yearTo)
    try {
      const endpoint = lawQuery.trim().length >= 2 ? '/api/laws/search' : '/api/laws'
      const response = await authRequest(`${endpoint}?${params}`)
      setLaws(response.items || [])
      setLawOffset(offset)
      setLawTotal(response.total || 0)
    } catch (requestError) {
      setLaws([])
      setError(requestError.message)
    } finally { setLawLoading(false) }
  }

  async function openLaw(law) {
    setSelectedLaw(law)
    setSectionQuery('')
    setSectionChapter('')
    setSectionAsOf('')
    setSectionOffset(0)
    setDetailLoading(true)
    setError('')
    try {
      const [lawResponse, sectionResponse, chapterResponse, historyResponse] = await Promise.all([
        authRequest(`/api/laws/${encodeURIComponent(law.act_id)}`),
        authRequest(`/api/laws/${encodeURIComponent(law.act_id)}/sections?limit=100&offset=0`),
        authRequest(`/api/laws/${encodeURIComponent(law.act_id)}/chapters`),
        authRequest(`/api/laws/${encodeURIComponent(law.act_id)}/history?limit=50&offset=0`),
      ])
      setSelectedLaw(lawResponse)
      setSections(sectionResponse.items || [])
      setChapterOptions(chapterResponse.items || [])
      setSectionTotal(sectionResponse.total || 0)
      setLawHistory(historyResponse.items || [])
      setHistoryOffset(0)
      setHistoryTotal(historyResponse.total || 0)
    } catch (requestError) {
      setSections([])
      setChapterOptions([])
      setSectionTotal(0)
      setLawHistory([])
      setHistoryTotal(0)
      setError(requestError.message)
    } finally { setDetailLoading(false) }
  }

  async function searchSections(event) {
    event.preventDefault()
    if (!selectedLaw) return
    setDetailLoading(true)
    setError('')
    try {
      const params = new URLSearchParams({ limit: '100' })
      if (sectionQuery.trim()) params.set('q', sectionQuery.trim())
      if (sectionChapter) params.set('chapter', sectionChapter)
      if (sectionAsOf) params.set('as_of', sectionAsOf)
      const response = await authRequest(`/api/laws/${encodeURIComponent(selectedLaw.act_id)}/sections?${params}`)
      setSections(response.items || [])
      setSectionOffset(0)
      setSectionTotal(response.total || 0)
    } catch (requestError) {
      setError(requestError.message)
    } finally { setDetailLoading(false) }
  }

  async function changeSectionPage(direction) {
    if (!selectedLaw) return
    const nextOffset = Math.max(0, sectionOffset + direction * 100)
    if (nextOffset >= sectionTotal) return
    setDetailLoading(true)
    setError('')
    try {
      const params = new URLSearchParams({ limit: '100', offset: String(nextOffset) })
      if (sectionQuery.trim()) params.set('q', sectionQuery.trim())
      if (sectionChapter) params.set('chapter', sectionChapter)
      if (sectionAsOf) params.set('as_of', sectionAsOf)
      const response = await authRequest(`/api/laws/${encodeURIComponent(selectedLaw.act_id)}/sections?${params}`)
      setSections(response.items || [])
      setSectionOffset(nextOffset)
    } catch (requestError) { setError(requestError.message) }
    finally { setDetailLoading(false) }
  }

  async function changeHistoryPage(direction) {
    if (!selectedLaw) return
    const nextOffset = Math.max(0, historyOffset + direction * 50)
    if (nextOffset >= historyTotal) return
    setDetailLoading(true)
    setError('')
    try {
      const response = await authRequest(`/api/laws/${encodeURIComponent(selectedLaw.act_id)}/history?limit=50&offset=${nextOffset}`)
      setLawHistory(response.items || [])
      setHistoryOffset(nextOffset)
    } catch (requestError) { setError(requestError.message) }
    finally { setDetailLoading(false) }
  }

  function changeLawPage(direction) {
    const nextOffset = Math.max(0, lawOffset + direction * 20)
    if (nextOffset < lawTotal) void browseLaws(null, nextOffset)
  }

  return (
    <div className="workspace-page knowledge-page">
      <div className="page-heading">
        <span className="eyebrow">{tab === 'courts' ? 'OFFICIAL COURT LINKS' : tab === 'overview' ? 'RESEARCH AND REFERENCE' : 'LOOK UP AND SAVE'}</span>
        <h2>{tab === 'courts' ? 'Indian Court Directory' : <>Legal knowledge hub<span>.</span></>}</h2>
        <p>{tab === 'courts' ? 'Search official High Court websites and court service links.' : 'Explore legal research tools and learning resources.'}</p>
      </div>
      <div className="knowledge-tabs" role="tablist" aria-label="Knowledge Hub sections">
        <button aria-selected={tab === 'overview'} className={tab === 'overview' ? 'is-active' : ''} onClick={() => setTab('overview')} role="tab" type="button">Overview</button>
        {tabs.map(([id, label]) => (
          <button aria-selected={tab === id} className={tab === id ? 'is-active' : ''} key={id} onClick={() => openFeature(id, id === 'courts' ? 'live_court_board' : id === 'laws' ? 'all_laws' : 'legal_knowledge_hub')} role="tab" type="button">{label}</button>
        ))}
      </div>
      {error && <p className="workspace-alert workspace-error" role="alert">{error}</p>}
      {notice && <p className="workspace-alert workspace-success" role="status">{notice}</p>}

      {tab === 'overview' && (
        <section className="knowledge-feature-grid" aria-label="Legal Knowledge Hub features">
          {hubFeatures.map((feature) => {
            const hasAccess = hubAccess || Boolean(featureAccess?.[feature.feature])
            return (
              <article className="content-card knowledge-feature-card" key={feature.id}>
                <div className="knowledge-feature-heading">
                  <span className="knowledge-badge">{feature.feature === 'live_court_board' ? 'Court services' : feature.feature === 'all_laws' ? 'Legislation' : 'Learning'}</span>
                  {!hasAccess && <span className="knowledge-feature-lock" aria-label="Plan access required">Pro plan</span>}
                </div>
                <h3>{feature.title}</h3>
                <p>{feature.description}</p>
                <button className="secondary-button" onClick={() => openFeature(feature.id, feature.feature)} type="button">
                  {hasAccess ? 'Open feature' : 'View plan details'}
                </button>
              </article>
            )
          })}
        </section>
      )}

      {tab === 'courts' && <IndianCourtDirectory />}

      {tab === 'laws' && (
        <section className="knowledge-section">
          <div className="knowledge-panel content-card">
            <span className="eyebrow">INDIAN LEGISLATION LIBRARY</span>
            <h3>Search Acts and regulations</h3>
            <p>Search the imported legislation snapshot by title, provision text, jurisdiction, category, or year.</p>
            <form className="knowledge-search-form" onSubmit={(event) => browseLaws(event)}>
              <label className="workspace-field">Title or text<input maxLength={160} onChange={(event) => setLawQuery(event.target.value)} placeholder="e.g. Bharatiya Nyaya Sanhita" value={lawQuery} /></label>
              <label className="workspace-field">Jurisdiction<select onChange={(event) => setJurisdiction(event.target.value)} value={jurisdiction}><option value="">All jurisdictions</option><option value="central">Central</option><option value="state">State</option><option value="union-territory">Union territory</option><option value="regulator">Regulations</option></select></label>
              {jurisdiction === 'state' && <label className="workspace-field">State<input maxLength={80} onChange={(event) => setStateName(event.target.value)} placeholder="State name" value={stateName} /></label>}
              <label className="workspace-field">Suggested category<select onChange={(event) => setLawCategory(event.target.value)} value={lawCategory}><option value="">All categories</option>{lawCategories.map((item) => <option key={item} value={item}>{item.replaceAll('-', ' ')}</option>)}</select></label>
              <label className="workspace-field">Year from<input max="2200" min="1700" onChange={(event) => setYearFrom(event.target.value)} type="number" value={yearFrom} /></label>
              <label className="workspace-field">Year to<input max="2200" min="1700" onChange={(event) => setYearTo(event.target.value)} type="number" value={yearTo} /></label>
              <button className="compact-button" disabled={lawLoading} type="submit">{lawLoading ? 'Searching…' : 'Search legislation'}</button>
              {lawSearched && <button className="secondary-button" disabled={lawLoading} onClick={() => { setLawQuery(''); setJurisdiction(''); setStateName(''); setLawCategory(''); setYearFrom(''); setYearTo(''); setLawSearched(false); setLawOffset(0) }} type="button">Clear filters</button>}
            </form>
          </div>
          <p className="privacy-note">Data from the <a href="https://github.com/Vaquill-AI/open-india-law" rel="noreferrer" target="_blank">Open India Law snapshot by Vaquill AI</a>, licensed under <a href="https://creativecommons.org/licenses/by/4.0/" rel="noreferrer" target="_blank">CC BY 4.0</a>. This independent dataset is not a Government of India API. Its categories are title-based suggestions, not official classifications. Verify operative wording and commencement against the official source.</p>
          {lawLoading && <div className="content-card knowledge-state" role="status">Loading legislation…</div>}
          {!lawLoading && laws.length > 0 && <div className="knowledge-results">{laws.map((law) => <article className="content-card knowledge-result" key={law.act_id}>
            <span className="knowledge-badge">{law.jurisdiction_type === 'regulator' ? 'Regulation' : law.jurisdiction_type}</span>
            <h3>{law.title}</h3>
            <p>{[law.year, law.act_number && `Act No. ${law.act_number}`, law.state, law.ministry].filter(Boolean).join(' · ')}</p>
            <p>{law.section_count ?? 0} provisions · {(law.categories || []).map((item) => item.replaceAll('-', ' ')).join(', ')}</p>
            <button className="secondary-button" onClick={() => openLaw(law)} type="button">View Act and provisions</button>
          </article>)}</div>}
          {!lawLoading && lawSearched && laws.length === 0 && <div className="content-card knowledge-state">No matching legislation records were found.</div>}
          {!lawLoading && lawSearched && <Pagination loading={lawLoading} offset={lawOffset} onChange={changeLawPage} total={lawTotal} />}
          {!lawSearched && !lawLoading && laws.length === 0 && <div className="content-card knowledge-state">No imported legislation is available yet.</div>}
          {selectedLaw && <article className="content-card knowledge-provision">
            <div className="knowledge-term-title"><div><span className="eyebrow">{selectedLaw.jurisdiction_type} · {selectedLaw.year || 'Year not listed'}</span><h3>{selectedLaw.title}</h3></div><button className="secondary-button" onClick={() => { setSelectedLaw(null); setSections([]); setLawHistory([]) }} type="button">Close Act</button></div>
            <p>{selectedLaw.short_title} · {selectedLaw.act_status || 'Status not listed'} · {selectedLaw.section_count ?? sections.length} provisions</p>
            <dl className="knowledge-metadata">{[['Jurisdiction', selectedLaw.jurisdiction], ['Act number', selectedLaw.act_number], ['Bill introduction date', selectedLaw.bill_introduction_date], ['Bill passage date', selectedLaw.bill_passage_date], ['Assent date', selectedLaw.assent_date], ['Enactment date', selectedLaw.enactment_date], ['Gazette publication date', selectedLaw.gazette_publication_date], ['Commencement date', selectedLaw.commencement_date], ['Commencement notification date', selectedLaw.commencement_notification_date], ['Effective from', selectedLaw.effective_from], ['Effective to', selectedLaw.effective_to], ['Amendments listed', selectedLaw.amendment_count], ['Source publisher', selectedLaw.source_publisher], ['Last official review', selectedLaw.last_verified_at], ['Snapshot imported', selectedLaw.last_imported_at]].map(([label, value]) => <div key={label}><dt>{label}</dt><dd>{value ? String(value).slice(0, 10) : 'Not provided'}</dd></div>)}</dl>
            {selectedLaw.educational_summary ? <aside className="content-card legal-education-summary"><strong>Educational summary · not authoritative statutory wording</strong><p>{selectedLaw.educational_summary}</p></aside> : <aside className="content-card legal-education-summary"><strong>Plain-English explanation unavailable</strong><p>This snapshot does not provide an educational summary for this Act. The text below is statutory source wording; no paraphrase is generated.</p></aside>}
            {selectedLaw.source_url && <p><a className="knowledge-source-link" href={selectedLaw.source_url} rel="noreferrer" target="_blank">{selectedLaw.source_is_official ? 'Open official source ↗' : 'Open source document ↗'}</a></p>}
            {selectedLaw.mirror_url && <p><a className="knowledge-source-link" href={selectedLaw.mirror_url} rel="noreferrer" target="_blank">Open dataset record ↗</a></p>}
            <form className="knowledge-search-form" onSubmit={searchSections}><label className="workspace-field">Chapter<select onChange={(event) => setSectionChapter(event.target.value)} value={sectionChapter}><option value="">All chapters</option>{chapterOptions.map((chapter) => <option key={chapter} value={chapter}>{chapter}</option>)}</select></label><label className="workspace-field">Search provisions<input maxLength={160} onChange={(event) => setSectionQuery(event.target.value)} placeholder="Search provision text" value={sectionQuery} /></label><label className="workspace-field">Wording applicable on date<input onChange={(event) => setSectionAsOf(event.target.value)} type="date" value={sectionAsOf} /></label><button className="compact-button" disabled={detailLoading} type="submit">Search provisions</button></form>
            {detailLoading ? <div className="knowledge-state" role="status">Loading Act details…</div> : sections.length ? <div className="knowledge-results">{sections.map((section) => <section className="content-card knowledge-result" key={section.section_id}><span className="knowledge-badge">Section {section.provision_number || section.section_number}</span>{section.section_status && <span className="knowledge-badge">{section.section_status.replaceAll('_', ' ')}</span>}<h4>{section.section_title || section.chapter || 'Provision'}</h4>{section.chapter && <p>{section.chapter}</p>}<strong>{section.as_of ? `Snapshot wording on ${String(section.as_of).slice(0, 10)}` : section.last_verified_at ? `Official-source review ${String(section.last_verified_at).slice(0, 10)}` : 'Imported snapshot wording · not verified as current'}</strong><pre className="knowledge-provision-text">{section.current_text ?? section.original_text}</pre>{section.historical_snapshot_limit && <small className="knowledge-verified">{section.historical_snapshot_limit}</small>}{section.original_section_text !== undefined && section.original_section_text !== section.current_text && <details><summary>View original statutory wording</summary><pre className="knowledge-provision-text">{section.original_section_text ?? section.original_text}</pre></details>}<small className="knowledge-verified">{section.last_verified_at ? `Official-source review ${String(section.last_verified_at).slice(0, 10)}` : 'No direct official-source review recorded for this provision'}</small>{section.source_url && <a className="knowledge-source-link" href={section.source_url} rel="noreferrer" target="_blank">{section.source_is_official ? 'Official provision source ↗' : 'Provision source ↗'}</a>}</section>)}</div> : <div className="knowledge-state">No provisions matched this search.</div>}
            {sectionTotal > 100 && <nav className="knowledge-pagination" aria-label="Provision pages"><button className="secondary-button" disabled={detailLoading || sectionOffset === 0} onClick={() => changeSectionPage(-1)} type="button">Previous</button><span>Provisions {sectionOffset + 1}–{Math.min(sectionOffset + sections.length, sectionTotal)} of {sectionTotal}</span><button className="secondary-button" disabled={detailLoading || sectionOffset + 100 >= sectionTotal} onClick={() => changeSectionPage(1)} type="button">Next</button></nav>}
            <h4>Published amendment history</h4>
            {lawHistory.length ? <div className="knowledge-results">{lawHistory.map((version) => <article className="content-card knowledge-result" key={version.version_key}><span className="knowledge-badge">Verification: {version.verification_status}</span><span className="knowledge-badge">Publication: {version.publication_status}</span><h4>Section {version.section_number} · effective {String(version.effective_from || '').slice(0, 10)}</h4><p>{version.amendment_description || version.amendment_act_title || 'Administrator verified update'}</p><details><summary>View complete wording history</summary><pre className="knowledge-provision-text">Original: {version.original_section_text ?? 'Not separately available'}{'\n\n'}Previous: {version.previous_section_text ?? version.previous_text}{'\n\n'}Amended: {version.amended_section_text ?? version.updated_text}</pre></details>{(version.official_pdf_url || version.official_notification_url || version.source_url) && <a className="knowledge-source-link" href={version.official_pdf_url || version.official_notification_url || version.source_url} rel="noreferrer" target="_blank">Official amendment source ↗</a>}</article>)}</div> : <p>No published amendments have been recorded.</p>}
            {historyTotal > 50 && <nav className="knowledge-pagination" aria-label="Amendment history pages"><button className="secondary-button" disabled={detailLoading || historyOffset === 0} onClick={() => changeHistoryPage(-1)} type="button">Previous</button><span>Versions {historyOffset + 1}–{Math.min(historyOffset + lawHistory.length, historyTotal)} of {historyTotal}</span><button className="secondary-button" disabled={detailLoading || historyOffset + 50 >= historyTotal} onClick={() => changeHistoryPage(1)} type="button">Next</button></nav>}
          </article>}
        </section>
      )}

      {tab === 'saved' && (
        <section className="knowledge-section"><div className="knowledge-panel content-card"><span className="eyebrow">YOUR PRIVATE SPACE</span><h3>Saved words and progress</h3><p>Only you can see your saved vocabulary and lesson progress.</p></div>
          <div className="knowledge-learning-layout"><div><h3>Saved items</h3>{loading ? <div className="content-card knowledge-state">Loading saved items…</div> : bookmarks.length ? <div className="knowledge-results">{bookmarks.map((saved) => <article className="content-card knowledge-result" key={`${saved.item_type}-${saved.item_id}`}><span className="knowledge-badge">{saved.item_type}</span><h3>{saved.item?.term || saved.item?.title || saved.item_id}</h3><p>{saved.item?.simple_english || saved.item?.summary_en || 'Saved to your personal list.'}</p><button className="knowledge-remove" onClick={() => removeBookmark(saved.item_type, saved.item_id)} type="button">Remove from saved</button></article>)}</div> : <div className="content-card knowledge-state">No saved words yet. Save a dictionary entry to keep it here.</div>}</div><div><h3>Lesson progress</h3>{progress.length ? <div className="knowledge-results">{progress.map((item) => <article className="content-card knowledge-result" key={item.lesson_key}><h4>{lessons.find((lesson) => lesson.lesson_key === item.lesson_key)?.title || item.lesson_key}</h4><p>Latest score: {item.score}/{item.question_count} · {item.completed ? 'Completed' : 'In progress'} · {item.attempts} attempt(s)</p></article>)}</div> : <div className="content-card knowledge-state">No lesson progress has been recorded.</div>}</div></div>
        </section>
      )}
    </div>
  )
}
