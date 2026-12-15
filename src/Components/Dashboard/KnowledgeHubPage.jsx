import { useEffect, useState } from 'react'
import { authRequest } from '../../Auth/authApi.js'
import IndianCourtDirectory from './IndianCourtDirectory.jsx'
import IndianLawsPanel from './IndianLawsPanel.jsx'
import './knowledgeHub.css'

const tabs = [
  ['laws', 'Indian laws'],
  ['saved', 'Saved & progress'],
  ['courts', 'Live Court Boards'],
]

export default function KnowledgeHubPage() {
  const [tab, setTab] = useState('overview')
  const [lessons, setLessons] = useState([])
  const [bookmarks, setBookmarks] = useState([])
  const [progress, setProgress] = useState([])
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')

  const hubFeatures = [
    {
      id: 'laws',
      title: 'Indian laws',
      description: 'Search live Wikipedia summaries for Indian laws and legal topics.',
    },
    {
      id: 'saved',
      title: 'Saved & progress',
      description: 'Review saved words and track your legal learning progress.',
    },
    {
      id: 'courts',
      title: 'Live Court Boards',
      description: 'Open official High Court and court service directories.',
    },
  ]

  function openFeature(featureId) {
    setTab(featureId)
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

      {tab === 'laws' && <IndianLawsPanel />}

      {tab === 'saved' && (
        <section className="knowledge-section"><div className="knowledge-panel content-card"><span className="eyebrow">YOUR PRIVATE SPACE</span><h3>Saved words and progress</h3><p>Only you can see your saved vocabulary and lesson progress.</p></div>
          <div className="knowledge-learning-layout"><div><h3>Saved items</h3>{loading ? <div className="content-card knowledge-state">Loading saved items…</div> : bookmarks.length ? <div className="knowledge-results">{bookmarks.map((saved) => <article className="content-card knowledge-result" key={`${saved.item_type}-${saved.item_id}`}><span className="knowledge-badge">{saved.item_type}</span><h3>{saved.item?.term || saved.item?.title || saved.item_id}</h3><p>{saved.item?.simple_english || saved.item?.summary_en || 'Saved to your personal list.'}</p><button className="knowledge-remove" onClick={() => removeBookmark(saved.item_type, saved.item_id)} type="button">Remove from saved</button></article>)}</div> : <div className="content-card knowledge-state">No saved words yet. Save a dictionary entry to keep it here.</div>}</div><div><h3>Lesson progress</h3>{progress.length ? <div className="knowledge-results">{progress.map((item) => <article className="content-card knowledge-result" key={item.lesson_key}><h4>{lessons.find((lesson) => lesson.lesson_key === item.lesson_key)?.title || item.lesson_key}</h4><p>Latest score: {item.score}/{item.question_count} · {item.completed ? 'Completed' : 'In progress'} · {item.attempts} attempt(s)</p></article>)}</div> : <div className="content-card knowledge-state">No lesson progress has been recorded.</div>}</div></div>
        </section>
      )}
    </div>
  )
}
