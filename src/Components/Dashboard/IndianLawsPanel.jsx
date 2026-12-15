import { useEffect, useState } from 'react'
import { authRequest } from '../../Auth/authApi.js'

const topicLabels = {
  purpose: 'Purpose and objectives',
  provisions: 'Provisions and sections',
  amendments: 'Amendments',
  history: 'Historical background',
}

export default function IndianLawsPanel() {
  const [query, setQuery] = useState('')
  const [results, setResults] = useState([])
  const [suggestion, setSuggestion] = useState('')
  const [article, setArticle] = useState(null)
  const [saved, setSaved] = useState([])
  const [progress, setProgress] = useState('0')
  const [loading, setLoading] = useState(false)
  const [detailLoading, setDetailLoading] = useState(false)
  const [error, setError] = useState('')
  const [message, setMessage] = useState('')

  useEffect(() => {
    let active = true
    authRequest('/api/knowledge/laws/saved')
      .then((response) => { if (active) setSaved(response.items || []) })
      .catch((requestError) => { if (active) setError(requestError.message) })
    return () => { active = false }
  }, [])

  const savedArticle = article && saved.find((item) => item.page_id === article.page_id)

  useEffect(() => {
    setProgress(String(savedArticle?.progress_percent || 0))
  }, [article?.page_id, savedArticle?.progress_percent])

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
      if (!response.items?.length) setMessage('No matching Wikipedia articles were found. Try a different title or spelling.')
    } catch (requestError) {
      setResults([])
      setSuggestion('')
      setError(requestError.message)
    } finally { setLoading(false) }
  }

  async function openArticle(item) {
    setDetailLoading(true)
    setError('')
    setMessage('')
    try {
      const response = await authRequest(`/api/knowledge/laws/articles/${item.page_id}`)
      setArticle(response)
    } catch (requestError) { setError(requestError.message) }
    finally { setDetailLoading(false) }
  }

  async function saveArticle() {
    if (!article) return
    setError('')
    try {
      const item = await authRequest('/api/knowledge/laws/saved', {
        method: 'PUT',
        body: JSON.stringify({ page_id: article.page_id, title: article.title, wikipedia_url: article.wikipedia_url }),
      })
      setSaved((items) => [item, ...items.filter((savedItem) => savedItem.page_id !== item.page_id)])
      setMessage('Saved to your private law list.')
    } catch (requestError) { setError(requestError.message) }
  }

  async function updateProgress() {
    if (!savedArticle) return
    setError('')
    try {
      const item = await authRequest(`/api/knowledge/laws/saved/${article.page_id}/progress`, {
        method: 'PATCH',
        body: JSON.stringify({ progress_percent: Number(progress) }),
      })
      setSaved((items) => items.map((savedItem) => savedItem.page_id === item.page_id ? item : savedItem))
      setMessage('Reading progress saved.')
    } catch (requestError) { setError(requestError.message) }
  }

  async function removeSaved(pageId) {
    setError('')
    try {
      await authRequest(`/api/knowledge/laws/saved/${pageId}`, { method: 'DELETE' })
      setSaved((items) => items.filter((item) => item.page_id !== pageId))
      setMessage('Removed from your saved laws.')
    } catch (requestError) { setError(requestError.message) }
  }

  return (
    <section className="knowledge-section indian-laws-panel">
      <div className="knowledge-panel content-card">
        <span className="eyebrow">INDIAN LAWS · WIKIPEDIA SEARCH</span>
        <h3>Explore Indian laws and legal topics</h3>
        <p>Search Wikipedia articles for Acts, rules, constitutional articles and legal topics.</p>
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
            {loading ? 'Searching…' : 'Search'}
          </button>
        </form>
      </div>

      <p className="indian-laws-disclaimer">Wikipedia content is an informational summary, not official statutory text. Coverage and amendment details can be incomplete or out of date. Verify current law through India Code or the eGazette.</p>
      {error && <p className="workspace-alert workspace-error" role="alert">{error}</p>}
      {message && <p className="workspace-alert workspace-success" role="status">{message}</p>}
      {suggestion && <p className="indian-laws-suggestion">Did you mean <button onClick={() => { setQuery(suggestion); void search(null, suggestion) }} type="button">{suggestion}</button>?</p>}

      {loading && <div className="content-card knowledge-state" role="status">Searching Wikipedia…</div>}
      {!loading && results.length > 0 && <div className="knowledge-results">
        {results.map((item) => (
          <article className="content-card knowledge-result indian-law-result" key={item.page_id}>
            <div className="indian-law-result-heading">
              <div><span className="knowledge-badge">Wikipedia article</span>{item.year && <span className="knowledge-badge">{item.year}</span>}</div>
              <span className="indian-law-relevance">{Math.round(item.relevance * 100)}% match</span>
            </div>
            <h4>{item.title}</h4>
            {item.snippet && <p>{item.snippet}</p>}
            <button className="secondary-button" disabled={detailLoading} onClick={() => openArticle(item)} type="button">
              {detailLoading ? 'Loading…' : 'Read in LegalSmart'}
            </button>
          </article>
        ))}
      </div>}
      {!loading && message && results.length === 0 && <div className="content-card knowledge-state">Try the full Act name, a constitutional article, or a legal topic.</div>}

      {article && <article className="content-card indian-law-article">
        <div className="indian-law-article-heading">
          <div><span className="eyebrow">WIKIPEDIA INFORMATIONAL SUMMARY{article.year ? ` · ${article.year}` : ''}</span><h3>{article.title}</h3></div>
          <button className="secondary-button" onClick={() => setArticle(null)} type="button">Close</button>
        </div>
        {article.is_disambiguation && <p className="indian-laws-disclaimer">This is a disambiguation page. Choose a more specific search result.</p>}
        <p className="indian-law-introduction">{article.introduction || 'An introduction is not available in the current Wikipedia response.'}</p>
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
          {article.article_text ? <pre>{article.article_text}</pre> : <p>Wikipedia did not return article text for this page.</p>}
        </details>
        <div className="indian-law-source-links">
          <a href={article.wikipedia_url} rel="noreferrer" target="_blank">Wikipedia reference ↗</a>
          {article.official_links.map((link) => <a href={link.url} key={link.url} rel="noreferrer" target="_blank">{link.label} ↗</a>)}
          <small>{article.attribution}. <a href={article.license_url} rel="noreferrer" target="_blank">CC BY-SA 4.0</a>{article.last_updated ? ` · Article revision ${article.last_updated.slice(0, 10)}` : ''}</small>
        </div>
        <p className="indian-laws-disclaimer">{article.notice}</p>
        {savedArticle ? <div className="indian-law-progress">
          <label htmlFor="indian-law-progress">Reading progress</label>
          <select id="indian-law-progress" onChange={(event) => setProgress(event.target.value)} value={progress}>
            <option value="0">Not started</option><option value="25">25%</option><option value="50">50%</option><option value="75">75%</option><option value="100">Read</option>
          </select>
          <button className="secondary-button" onClick={updateProgress} type="button">Save progress</button>
        </div> : <button className="compact-button" onClick={saveArticle} type="button">Save this law</button>}
      </article>}

      <details className="content-card indian-law-saved">
        <summary>Saved laws and reading progress ({saved.length})</summary>
        {saved.length ? <div className="knowledge-results">{saved.map((item) => (
          <article className="indian-law-saved-item" key={item.page_id}>
            <button className="indian-law-saved-title" onClick={() => openArticle(item)} type="button">{item.title}</button>
            <span>{item.progress_percent}% read</span>
            <button className="knowledge-remove" onClick={() => removeSaved(item.page_id)} type="button">Remove</button>
          </article>
        ))}</div> : <p className="knowledge-state">Save an article to keep its reference and reading progress here.</p>}
      </details>
    </section>
  )
}
