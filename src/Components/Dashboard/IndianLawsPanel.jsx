import { useEffect, useState } from 'react'
import { authRequest } from '../../Auth/authApi.js'
import IndianLawBookmarkButton from './IndianLawBookmarkButton.jsx'

const topicLabels = {
  purpose: 'Purpose and objectives',
  provisions: 'Provisions and sections',
  amendments: 'Amendments',
  history: 'Historical background',
}

export default function IndianLawsPanel({
  savedLaws = [],
  onSavedLawsChange = () => {},
  openLawRequest,
  onLawOpened = () => {},
}) {
  const [query, setQuery] = useState('')
  const [results, setResults] = useState([])
  const [suggestion, setSuggestion] = useState('')
  const [article, setArticle] = useState(null)
  const [progressDraft, setProgressDraft] = useState(null)
  const [pendingSaves, setPendingSaves] = useState(() => new Set())
  const [loading, setLoading] = useState(false)
  const [loadingPageId, setLoadingPageId] = useState(null)
  const [error, setError] = useState('')
  const [message, setMessage] = useState('')
  const [toast, setToast] = useState('')

  useEffect(() => {
    let active = true
    authRequest('/api/knowledge/laws/saved')
      .then((response) => { if (active) onSavedLawsChange(response.items || []) })
      .catch((requestError) => { if (active) setError(requestError.message) })
    return () => { active = false }
  }, [onSavedLawsChange])

  useEffect(() => {
    if (!toast) return undefined
    const timer = window.setTimeout(() => setToast(''), 2400)
    return () => window.clearTimeout(timer)
  }, [toast])

  useEffect(() => {
    if (!openLawRequest?.pageId) return undefined
    let active = true
    authRequest(`/api/knowledge/laws/articles/${openLawRequest.pageId}`)
      .then((response) => { if (active) { setError(''); setArticle(response) } })
      .catch((requestError) => { if (active) setError(requestError.message) })
      .finally(() => {
        if (active) {
          onLawOpened(null)
        }
      })
    return () => { active = false }
  }, [openLawRequest, onLawOpened])

  const savedArticle = article && savedLaws.find((item) => item.page_id === article.page_id)
  const progress = progressDraft && progressDraft.pageId === article?.page_id
    ? progressDraft.value
    : String(savedArticle?.progress_percent || 0)
  const detailLoading = Boolean(openLawRequest?.pageId || loadingPageId)

  async function search(event, term = query) {
    event?.preventDefault()
    const cleanQuery = term.trim()
    if (cleanQuery.length < 2) return
    setLoading(true)
    setError('')
    setMessage('')
    setArticle(null)
    try {
      const response = await authRequest(`/api/knowledge/laws/search?q=${encodeURIComponent(cleanQuery)}`)
      setResults(response.items || [])
      setSuggestion(response.suggestion || '')
      setQuery(cleanQuery)
      if (!response.items?.length) setMessage('No matching legislation or legal topics were found. Try a different title or spelling.')
    } catch (requestError) {
      setResults([])
      setSuggestion('')
      setError(requestError.message)
    } finally { setLoading(false) }
  }

  async function openArticle(item) {
    setArticle(null)
    setLoadingPageId(item.page_id)
    setError('')
    setMessage('')
    try {
      const response = await authRequest(`/api/knowledge/laws/articles/${item.page_id}`)
      setArticle(response)
    } catch (requestError) { setError(requestError.message) }
    finally { setLoadingPageId(null) }
  }

  async function toggleSaved(item) {
    const pageId = item.page_id
    if (pendingSaves.has(pageId)) return
    const existing = savedLaws.find((savedItem) => savedItem.page_id === pageId)
    setPendingSaves((current) => new Set(current).add(pageId))
    setError('')
    onSavedLawsChange((current) => existing
      ? current.filter((savedItem) => savedItem.page_id !== pageId)
      : [{ ...item, progress_percent: 0, saved_at: new Date().toISOString() }, ...current.filter((savedItem) => savedItem.page_id !== pageId)])
    try {
      if (existing) {
        await authRequest(`/api/knowledge/laws/saved/${pageId}`, { method: 'DELETE' })
        setToast('Removed from saved laws.')
      } else {
        const saved = await authRequest('/api/knowledge/laws/saved', {
          method: 'PUT',
          body: JSON.stringify({ page_id: pageId, title: item.title, wikipedia_url: item.wikipedia_url }),
        })
        onSavedLawsChange((current) => [saved, ...current.filter((savedItem) => savedItem.page_id !== pageId)])
        setToast('Law saved.')
      }
    } catch (requestError) {
      onSavedLawsChange((current) => existing
        ? [existing, ...current.filter((savedItem) => savedItem.page_id !== pageId)]
        : current.filter((savedItem) => savedItem.page_id !== pageId))
      setError(requestError.message)
    } finally {
      setPendingSaves((current) => {
        const next = new Set(current)
        next.delete(pageId)
        return next
      })
    }
  }

  async function updateProgress() {
    if (!savedArticle) return
    setError('')
    try {
      const item = await authRequest(`/api/knowledge/laws/saved/${article.page_id}/progress`, {
        method: 'PATCH',
        body: JSON.stringify({ progress_percent: Number(progress) }),
      })
      onSavedLawsChange((items) => items.map((savedItem) => savedItem.page_id === item.page_id ? item : savedItem))
      setProgressDraft(null)
      setToast('Reading progress saved.')
    } catch (requestError) { setError(requestError.message) }
  }

  return (
    <section className="knowledge-section indian-laws-panel">
      <div className="knowledge-panel content-card">
        <span className="eyebrow">INDIAN LAWS · LEGAL REFERENCE</span>
        <h3>Explore Indian laws and legal topics</h3>
        <p>Search Indian Acts, rules, regulations, constitutional articles and legal topics.</p>
        <form className="indian-laws-search" onSubmit={search} role="search">
          <label className="sr-only" htmlFor="indian-law-query">Search Indian laws</label>
          <input
            autoComplete="off"
            id="indian-law-query"
            maxLength={120}
            minLength={2}
            onChange={(event) => setQuery(event.target.value)}
            placeholder="Search Indian Acts, Rules, Regulations or Legal Provisions..."
            value={query}
          />
          <button className="compact-button" disabled={loading || query.trim().length < 2} type="submit">
            {loading ? 'Searching...' : 'Search'}
          </button>
        </form>
      </div>

      {error && <p className="workspace-alert workspace-error" role="alert">{error}</p>}
      {toast && <p className="indian-law-toast" role="status">{toast}</p>}
      {suggestion && <p className="indian-laws-suggestion">Did you mean <button onClick={() => { setQuery(suggestion); void search(null, suggestion) }} type="button">{suggestion}</button>?</p>}

      {loading && <div className="content-card knowledge-state" role="status">Searching legislation...</div>}
      {!loading && results.length > 0 && <>
        <p className="indian-law-note">Informational summary · Verify current law.</p>
        <div className="knowledge-results">
          {results.map((item) => {
            const isSaved = savedLaws.some((savedItem) => savedItem.page_id === item.page_id)
            return (
              <article className="content-card knowledge-result indian-law-result" key={item.page_id}>
                <div className="indian-law-result-heading">
                  <div><span className="knowledge-badge">Wikipedia summary</span>{item.year && <span className="knowledge-badge">{item.year}</span>}</div>
                  <div className="indian-law-result-actions">
                    <span className="indian-law-relevance">{Math.round(item.relevance * 100)}% match</span>
                    <IndianLawBookmarkButton
                      disabled={pendingSaves.has(item.page_id)}
                      onClick={() => void toggleSaved(item)}
                      saved={isSaved}
                    />
                  </div>
                </div>
                <h4>{item.title}</h4>
                {item.snippet && <p>{item.snippet}</p>}
                <button className="secondary-button" disabled={detailLoading} onClick={() => openArticle(item)} type="button">
                  {detailLoading ? 'Loading legal information...' : 'View details'}
                </button>
              </article>
            )
          })}
        </div>
      </>}
      {!loading && message && results.length === 0 && <div className="content-card knowledge-state">Try the full Act name, a constitutional article, or a legal topic.</div>}
      {detailLoading && !results.length && <div className="content-card knowledge-state" role="status">Loading legal information...</div>}

      {article && <article className="content-card indian-law-article">
        <div className="indian-law-article-heading">
          <div><span className="eyebrow">LEGAL REFERENCE SUMMARY{article.year ? ` · ${article.year}` : ''}</span><h3>{article.title}</h3></div>
          <button className="secondary-button" onClick={() => setArticle(null)} type="button">Close</button>
        </div>
        {!results.length && <p className="indian-law-note">Informational summary · Verify current law.</p>}
        {article.is_disambiguation && <p className="indian-law-note">This is a disambiguation page. Choose a more specific result.</p>}
        <p className="indian-law-introduction">{article.introduction || 'An introduction is not available in the current response.'}</p>
        {Object.entries(article.available_topics || {}).some(([, items]) => items.length > 0) && <div className="indian-law-topics">
          {Object.entries(article.available_topics).map(([key, items]) => items.length > 0 && (
            <section key={key}><h4>{topicLabels[key]}</h4><ul>{items.map((item) => <li key={item}>{item}</li>)}</ul></section>
          ))}
        </div>}
        {article.section_headings?.length > 0 && <details className="indian-law-outline">
          <summary>Article outline ({article.section_headings.length})</summary>
          <ul>{article.section_headings.map((item, index) => <li key={`${item.title}-${index}`} style={{ marginInlineStart: `${Math.max(0, item.level - 1) * 12}px` }}>{item.title}</li>)}</ul>
        </details>}
        <details className="indian-law-full-text">
          <summary>Available article text</summary>
          {article.article_text ? <pre>{article.article_text}</pre> : <p>Article text is not available for this page.</p>}
        </details>
        <div className="indian-law-source-links">
          <a href={article.wikipedia_url} rel="noreferrer" target="_blank">Source article ↗</a>
          {article.official_links.map((link) => <a href={link.url} key={link.url} rel="noreferrer" target="_blank">{link.label} ↗</a>)}
          <small>{article.attribution}. <a href={article.license_url} rel="noreferrer" target="_blank">CC BY-SA 4.0</a>{article.last_updated ? ` · Article revision ${article.last_updated.slice(0, 10)}` : ''}</small>
        </div>
        {savedArticle && <div className="indian-law-progress">
          <label htmlFor="indian-law-progress">Reading progress</label>
          <select id="indian-law-progress" onChange={(event) => setProgressDraft({ pageId: article.page_id, value: event.target.value })} value={progress}>
            <option value="0">Not started</option><option value="25">25%</option><option value="50">50%</option><option value="75">75%</option><option value="100">Read</option>
          </select>
          <button className="secondary-button" onClick={updateProgress} type="button">Save progress</button>
        </div>}
      </article>}
    </section>
  )
}
