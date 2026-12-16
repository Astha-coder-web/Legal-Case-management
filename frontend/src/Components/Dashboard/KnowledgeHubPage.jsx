import { useEffect, useState } from 'react'
import { useSearchParams } from 'react-router-dom'
import { authRequest } from '../../Auth/authApi.js'
import IndianCourtDirectory from './IndianCourtDirectory.jsx'
import IndianLawBookmarkButton from './IndianLawBookmarkButton.jsx'
import IndianLawsPanel from './IndianLawsPanel.jsx'
import './knowledgeHub.css'

const tabs = [
  ['laws', 'Indian laws'],
  ['saved', 'Saved & progress'],
  ['courts', 'Live Court Boards'],
]

async function loadSavedLaws() {
  try {
    return await authRequest('/api/knowledge/laws/saved/summaries')
  } catch (error) {
    if (![404, 405].includes(error.status)) throw error
    return authRequest('/api/knowledge/laws/saved')
  }
}

export default function KnowledgeHubPage() {
  const [searchParams, setSearchParams] = useSearchParams()
  const requestedTab = searchParams.get('hub')
  const tab = ['laws', 'saved', 'courts'].includes(requestedTab) ? requestedTab : 'overview'
  const [lessons, setLessons] = useState([])
  const [bookmarks, setBookmarks] = useState([])
  const [savedLaws, setSavedLaws] = useState([])
  const [progress, setProgress] = useState([])
  const [openLawRequest, setOpenLawRequest] = useState(null)
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')

  const hubFeatures = [
    {
      id: 'laws',
      title: 'Indian laws',
      description: 'Search Indian laws and legal topics with source-linked summaries.',
    },
    {
      id: 'saved',
      title: 'Saved & progress',
      description: 'Review saved vocabulary, legislation, and reading progress.',
    },
    {
      id: 'courts',
      title: 'Live Court Boards',
      description: 'Open official High Court and court service directories.',
    },
  ]

  function openFeature(featureId) {
    const next = new URLSearchParams(window.location.search)
    if (featureId === 'overview') next.delete('hub')
    else next.set('hub', featureId)
    setSearchParams(next, { replace: true })
    setError('')
    setNotice('')
  }

  useEffect(() => {
    if (tab !== 'saved') return undefined
    let active = true
    async function loadSavedData() {
      setLoading(true)
      setError('')
      try {
        const [lessonResponse, progressResponse, bookmarkResponse, savedLawResponse] = await Promise.all([
          authRequest('/api/knowledge/lessons'),
          authRequest('/api/knowledge/progress'),
          authRequest('/api/knowledge/bookmarks'),
          loadSavedLaws().catch((requestError) => {
            if (active) setError(requestError.message)
            return { items: [] }
          }),
        ])
        if (!active) return
        setLessons(lessonResponse.items || [])
        setProgress(progressResponse.items || [])
        setBookmarks(bookmarkResponse.items || [])
        setSavedLaws(savedLawResponse.items || [])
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

  async function removeSavedLaw(pageId) {
    try {
      await authRequest(`/api/knowledge/laws/saved/${pageId}`, { method: 'DELETE' })
      setSavedLaws((items) => items.filter((item) => item.page_id !== pageId))
      setNotice('Removed from saved legislation.')
    } catch (requestError) { setError(requestError.message) }
  }

  function openSavedLaw(item) {
    setOpenLawRequest({ pageId: item.page_id })
    openFeature('laws')
  }

  return (
    <div className="workspace-page knowledge-page">
      <div className="page-heading">
        <span className="eyebrow">{tab === 'courts' ? 'OFFICIAL COURT LINKS' : tab === 'overview' ? 'RESEARCH AND REFERENCE' : 'LOOK UP AND SAVE'}</span>
        <h2>{tab === 'courts' ? 'Indian Court Directory' : <>Legal knowledge hub<span>.</span></>}</h2>
        <p>{tab === 'courts' ? 'Search official High Court websites and court service links.' : 'Explore legal research tools and learning resources.'}</p>
      </div>
      <div className="knowledge-tabs" role="tablist" aria-label="Knowledge Hub sections">
        <button aria-selected={tab === 'overview'} className={tab === 'overview' ? 'is-active' : ''} onClick={() => openFeature('overview')} role="tab" type="button">Overview</button>
        {tabs.map(([id, label]) => (
          <button aria-selected={tab === id} className={tab === id ? 'is-active' : ''} key={id} onClick={() => openFeature(id)} role="tab" type="button">{label}</button>
        ))}
      </div>
      {error && <p className="workspace-alert workspace-error" role="alert">{error}</p>}
      {notice && <p className="workspace-alert workspace-success" role="status">{notice}</p>}

      {tab === 'overview' && (
        <section className="knowledge-feature-grid" aria-label="Legal Knowledge Hub features">
          {hubFeatures.map((feature) => (
              <article className="content-card knowledge-feature-card" key={feature.id}>
                <div className="knowledge-feature-heading">
                  <span className="knowledge-badge">{feature.id === 'courts' ? 'Court services' : feature.id === 'laws' ? 'Legislation' : 'Learning'}</span>
                </div>
                <h3>{feature.title}</h3>
                <p>{feature.description}</p>
                <button className="secondary-button" onClick={() => openFeature(feature.id)} type="button">Open feature</button>
              </article>
          ))}
        </section>
      )}

      {tab === 'courts' && <IndianCourtDirectory />}

      {tab === 'laws' && <IndianLawsPanel onLawOpened={setOpenLawRequest} onSavedLawsChange={setSavedLaws} openLawRequest={openLawRequest} savedLaws={savedLaws} />}

      {tab === 'saved' && (
        <section className="knowledge-section"><div className="knowledge-panel content-card"><span className="eyebrow">YOUR PRIVATE SPACE</span><h3>Saved items and progress</h3><p>Only you can see your saved vocabulary, legislation, and learning progress.</p></div>
          <section className="indian-law-saved-list" aria-labelledby="saved-legislation-heading">
            <h3 id="saved-legislation-heading">Saved legislation</h3>
            {loading ? <div className="content-card knowledge-state">Loading saved legislation...</div> : savedLaws.length ? <div className="indian-law-saved-grid">{savedLaws.map((item) => (
              <article className="content-card indian-law-saved-card" key={item.page_id}>
                <div className="indian-law-saved-card-heading"><span className="knowledge-badge">Wikipedia summary</span><IndianLawBookmarkButton onClick={() => void removeSavedLaw(item.page_id)} saved /></div>
                <h4>{item.title}</h4>
                <p>{item.description || 'Summary unavailable. Open the reference to load current details.'}</p>
                <div className="indian-law-saved-meta"><span>Saved {new Date(item.saved_at).toLocaleDateString(undefined, { year: 'numeric', month: 'short', day: 'numeric' })}</span><span>{item.progress_percent || 0}% read</span><a href={item.wikipedia_url} rel="noreferrer" target="_blank">Source ↗</a></div>
                <button className="secondary-button" onClick={() => openSavedLaw(item)} type="button">Open legislation</button>
              </article>
            ))}</div> : <div className="content-card knowledge-state">No saved legislation yet. Bookmark a result in Indian Laws to keep it here.</div>}
          </section>
          <div className="knowledge-learning-layout"><div><h3>Saved vocabulary</h3>{loading ? <div className="content-card knowledge-state">Loading saved items...</div> : bookmarks.length ? <div className="knowledge-results">{bookmarks.map((saved) => <article className="content-card knowledge-result" key={`${saved.item_type}-${saved.item_id}`}><span className="knowledge-badge">{saved.item_type}</span><h3>{saved.item?.term || saved.item?.title || saved.item_id}</h3><p>{saved.item?.simple_english || saved.item?.summary_en || 'Saved to your personal list.'}</p><button className="knowledge-remove" onClick={() => removeBookmark(saved.item_type, saved.item_id)} type="button">Remove from saved</button></article>)}</div> : <div className="content-card knowledge-state">No saved words yet. Save a dictionary entry to keep it here.</div>}</div><div><h3>Lesson progress</h3>{progress.length ? <div className="knowledge-results">{progress.map((item) => <article className="content-card knowledge-result" key={item.lesson_key}><h4>{lessons.find((lesson) => lesson.lesson_key === item.lesson_key)?.title || item.lesson_key}</h4><p>Latest score: {item.score}/{item.question_count} · {item.completed ? 'Completed' : 'In progress'} · {item.attempts} attempt(s)</p></article>)}</div> : <div className="content-card knowledge-state">No lesson progress has been recorded.</div>}</div></div>
        </section>
      )}
    </div>
  )
}
