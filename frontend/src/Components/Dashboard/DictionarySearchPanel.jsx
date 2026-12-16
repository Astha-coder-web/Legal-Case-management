import { useEffect, useRef, useState } from 'react'
import { authRequest } from '../../Auth/authApi.js'

const HISTORY_KEY = 'legalsmart-dictionary-recent-v1'

function readHistory() {
  try {
    const value = JSON.parse(window.localStorage.getItem(HISTORY_KEY) || '[]')
    return Array.isArray(value) ? value.filter((item) => typeof item === 'string').slice(0, 5) : []
  } catch {
    return []
  }
}

function addHistory(term) {
  try {
    const next = [term, ...readHistory().filter((item) => item.toLocaleLowerCase() !== term.toLocaleLowerCase())].slice(0, 5)
    window.localStorage.setItem(HISTORY_KEY, JSON.stringify(next))
    return next
  } catch {
    return []
  }
}

function SourceAttribution({ result }) {
  const source = result.source || {}
  const extraSources = (result.sources || []).filter((item) => item?.url)
  const sourceUrl = source.entry_url || source.url
  return <footer className="dictionary-search-source">
    {sourceUrl && <a href={sourceUrl} rel="noreferrer" target="_blank" title={source.attribution || source.name || 'Original source'}>
      {source.name || 'Original source'} <span aria-hidden="true">↗</span>
    </a>}
    {source.license?.url && <a href={source.license.url} rel="noreferrer" target="_blank">{source.license.name || 'License'}</a>}
    {source.attribution && <small>{source.attribution}</small>}
    {source.last_revision_at && <small>Updated {String(source.last_revision_at).slice(0, 10)}</small>}
    {result.last_verified_at && <small>Verified {String(result.last_verified_at).slice(0, 10)}</small>}
    {result.verification_status && result.verification_status !== 'verified' && result.verification_status !== 'imported_snapshot' && <small>LegalSmart entry · review pending</small>}
    {result.verification_status === 'imported_snapshot' && <small>Statutory snapshot · check current source</small>}
    {extraSources.map((item) => <a href={item.url} key={`${item.name}-${item.url}`} rel="noreferrer" target="_blank">{item.name} ↗</a>)}
  </footer>
}

function SpeakerIcon() {
  return <svg aria-hidden="true" fill="none" height="16" viewBox="0 0 20 20" width="16">
    <path d="M3 8v4h3l4 3V5L6 8H3Z" stroke="currentColor" strokeLinejoin="round" strokeWidth="1.5" />
    <path d="M13 7a4 4 0 0 1 0 6m2-8a7 7 0 0 1 0 10" stroke="currentColor" strokeLinecap="round" strokeWidth="1.5" />
  </svg>
}

function SearchResult({ result, cacheKey, onSaveBookmark }) {
  const [translation, setTranslation] = useState(null)
  const [translationError, setTranslationError] = useState('')
  const [translationLoading, setTranslationLoading] = useState(false)
  const [speaking, setSpeaking] = useState(false)
  const audioRef = useRef(null)
  const meanings = Array.isArray(result.meanings) ? result.meanings : []
  const hasSpeech = typeof window !== 'undefined' && Boolean(window.speechSynthesis && window.SpeechSynthesisUtterance)
  const recordedAudio = (result.phonetics || []).find((item) => typeof item?.audio === 'string' && item.audio.startsWith('https://'))?.audio
  const sourceLanguage = result.language === 'hi' ? 'hi' : 'en'
  const targetLanguage = sourceLanguage === 'hi' ? 'en' : 'hi'

  async function translate() {
    setTranslationError('')
    setTranslationLoading(true)
    try {
      const response = await authRequest(`/api/dictionary/search/${cacheKey}/translation`, {
        method: 'POST',
        body: JSON.stringify({ result_id: result.id, target_language: targetLanguage }),
      })
      setTranslation(response)
    } catch (error) {
      setTranslationError(error.message)
    } finally {
      setTranslationLoading(false)
    }
  }

  function speakWithBrowser() {
    if (!hasSpeech) return
    const utterance = new window.SpeechSynthesisUtterance(result.title)
    utterance.lang = sourceLanguage === 'hi' ? 'hi-IN' : 'en-US'
    utterance.onstart = () => setSpeaking(true)
    utterance.onend = () => setSpeaking(false)
    utterance.onerror = () => setSpeaking(false)
    window.speechSynthesis.cancel()
    window.speechSynthesis.speak(utterance)
  }

  function pronounce() {
    if (speaking) {
      audioRef.current?.pause()
      window.speechSynthesis?.cancel()
      setSpeaking(false)
      return
    }
    if (recordedAudio) {
      const audio = new Audio(recordedAudio)
      audioRef.current = audio
      let fallbackUsed = false
      const fallback = () => {
        if (fallbackUsed) return
        fallbackUsed = true
        speakWithBrowser()
      }
      audio.onended = () => setSpeaking(false)
      audio.onerror = fallback
      setSpeaking(true)
      audio.play().catch(fallback)
      return
    }
    speakWithBrowser()
  }

  return <article className={`dictionary-search-result is-${result.result_type || 'entry'}`}>
    <header className="dictionary-search-result-heading">
      <div className="dictionary-search-result-title">
        {result.category && <span className="dictionary-result-category">{result.category}</span>}
        {result.jurisdiction && <span className="dictionary-jurisdiction">{result.jurisdiction}</span>}
        <h3>{result.title}</h3>
        {result.phonetic && <span className="dictionary-search-phonetic">{result.phonetic}</span>}
      </div>
      {(recordedAudio || hasSpeech) && result.title && <button
        aria-label={`${speaking ? 'Stop' : 'Play'} pronunciation for ${result.title}`}
        className="dictionary-pronounce-button"
        onClick={pronounce}
        title={recordedAudio ? 'Recorded pronunciation, with speech fallback' : 'Browser spoken pronunciation'}
        type="button"
      ><SpeakerIcon /><span>{speaking ? 'Stop' : recordedAudio ? 'Listen' : 'Speak'}</span></button>}
      {result.result_type === 'curated_legal_term' && result.slug && onSaveBookmark && <button className="dictionary-pronounce-button" onClick={() => onSaveBookmark('term', result.slug)} type="button">Save</button>}
    </header>

    {result.result_type === 'encyclopedia_summary' && <section className="dictionary-search-section">
      <h4>Encyclopedia explanation</h4><p>{result.summary || result.definition}</p>
      <small className="dictionary-search-muted">Not a dictionary definition or legal authority.</small>
    </section>}
    {result.result_type === 'disambiguation' && <section className="dictionary-search-section">
      <p>This phrase has more than one topic. Choose a related topic to refine the search.</p>
      {result.related_terms?.length > 0 && <div className="dictionary-search-related">{result.related_terms.map((term) => <span key={term}>{term}</span>)}</div>}
    </section>}
    {result.result_type === 'law_reference_snapshot' && result.definition && <section className="dictionary-search-section" lang="en">
      <h4>{result.section_number ? `Section ${result.section_number}${result.section_title ? ` · ${result.section_title}` : ''}` : 'Statutory text'}</h4>
      <p>{result.definition}</p>
      {result.notice && <small className="dictionary-search-muted">{result.notice}</small>}
    </section>}
    {result.result_type === 'curated_legal_term' && <>
      {result.definition && <section className="dictionary-search-section"><h4>Legal meaning</h4><p>{result.definition}</p></section>}
      {result.simple_explanation && <section className="dictionary-search-section"><h4>In simple terms</h4><p>{result.simple_explanation}</p></section>}
      {result.hindi_meaning && <section className="dictionary-search-section" lang="hi"><h4>Hindi meaning</h4><p>{result.hindi_meaning}{result.hindi_romanized && <span className="dictionary-search-transliteration">{result.hindi_romanized}</span>}</p>{result.hindi_verification_status && <small>{result.hindi_verification_status === 'verified' ? 'Hindi reviewed' : 'Hindi translation needs review'}</small>}</section>}
      {result.example && <section className="dictionary-search-section"><h4>Example</h4><p>{result.example}</p></section>}
      {result.legal_context && <section className="dictionary-search-section"><h4>Legal context</h4><p>{result.legal_context}</p></section>}
      {result.related_acts?.length > 0 && <p className="dictionary-search-related-words"><strong>Related Acts:</strong> {result.related_acts.join(', ')}</p>}
      {result.related_terms?.length > 0 && <p className="dictionary-search-related-words"><strong>Related terms:</strong> {result.related_terms.join(', ')}</p>}
    </>}
    {meanings.length > 0 && <section className="dictionary-search-section" lang={sourceLanguage}>
      <h4>{sourceLanguage === 'hi' ? 'Hindi meaning' : result.category === 'Legal' ? 'Legal meaning' : 'Definition'}</h4>
      {meanings.map((meaning, index) => <div className="dictionary-search-meaning" key={`${meaning.part_of_speech || 'meaning'}-${index}`}>
        {meaning.part_of_speech && <span className="dictionary-search-part">{meaning.part_of_speech}</span>}
        <ol>{(meaning.definitions || []).map((definition, definitionIndex) => <li key={`${definition.definition}-${definitionIndex}`}>
          <p>{definition.definition}</p>
          {definition.example && <blockquote>{definition.example}</blockquote>}
          {(definition.synonyms?.length > 0 || definition.antonyms?.length > 0) && <p className="dictionary-search-related-words">
            {definition.synonyms?.length > 0 && <span><strong>Synonyms:</strong> {definition.synonyms.join(', ')}</span>}
            {definition.antonyms?.length > 0 && <span><strong>Antonyms:</strong> {definition.antonyms.join(', ')}</span>}
          </p>}
        </li>)}</ol>
        {meaning.synonyms?.length > 0 && <p className="dictionary-search-related-words"><strong>Related words:</strong> {meaning.synonyms.join(', ')}</p>}
      </div>)}
    </section>}
    {result.simple_explanation && result.result_type !== 'curated_legal_term' && <section className="dictionary-search-section"><h4>In simple terms</h4><p>{result.simple_explanation}</p></section>}
    {result.hindi_meaning && result.result_type !== 'curated_legal_term' && <section className="dictionary-search-section" lang="hi"><h4>Hindi meaning</h4><p>{result.hindi_meaning}</p></section>}
    {result.origin && <section className="dictionary-search-section"><h4>Word origin</h4><p>{result.origin}</p></section>}
    {translation && <section className="dictionary-search-translation" lang={translation.target_language}>
      <h4>{translation.target_language === 'hi' ? 'Hindi translation' : 'English translation'}</h4>
      {translation.translations.map((item, index) => <p key={`${index}-${item}`}>{item}</p>)}
      <small>{translation.note}</small>
    </section>}
    {translationError && <p className="dictionary-search-inline-error" role="status">{translationError}</p>}
    {(meanings.length > 0 || result.summary || result.definition) && <button aria-busy={translationLoading} className="dictionary-search-translate" disabled={translationLoading} onClick={translate} type="button">
      <svg aria-hidden="true" fill="none" height="17" viewBox="0 0 20 20" width="17"><path d="M3 4.5h8M7 3v1.5m3.7 0C9.9 8.1 7 10.8 3.5 12m1-5.5c.8 1.8 2.2 3.4 4.2 4.5M11 16.5l3-7 3 7m-4.9-2h3.8" stroke="currentColor" strokeLinecap="round" strokeLinejoin="round" strokeWidth="1.5" /></svg>
      <span>{translationLoading ? 'Translating…' : `Translate to ${targetLanguage === 'hi' ? 'Hindi' : 'English'}`}</span>
    </button>}
    <SourceAttribution result={result} />
  </article>
}

export default function DictionarySearchPanel({ onSaveBookmark }) {
  const [query, setQuery] = useState('')
  const [result, setResult] = useState(null)
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState('')
  const [suggestionData, setSuggestionData] = useState({ term: '', items: [] })
  const [suggestionsOpen, setSuggestionsOpen] = useState(false)
  const [activeSuggestion, setActiveSuggestion] = useState(-1)
  const [history, setHistory] = useState(() => readHistory())
  const requestId = useRef(0)
  const suggestionBox = useRef(null)
  const lastSubmittedTerm = useRef('')
  const suggestions = suggestionData.term === query.trim() ? suggestionData.items : []

  useEffect(() => {
    const trimmed = query.trim()
    if (trimmed.length < 2 || lastSubmittedTerm.current === trimmed) return undefined
    let active = true
    const timer = window.setTimeout(async () => {
      try {
        const params = new URLSearchParams({ q: trimmed })
        const response = await authRequest(`/api/dictionary/suggestions?${params}`)
        if (active) {
          setSuggestionData({ term: trimmed, items: Array.isArray(response.items) ? response.items : [] })
          setSuggestionsOpen(true)
        }
      } catch {
        if (active) setSuggestionData({ term: trimmed, items: [] })
      }
    }, 260)
    return () => { active = false; window.clearTimeout(timer) }
  }, [query])

  useEffect(() => {
    if (!suggestionsOpen) return undefined
    function dismiss(event) {
      if (!suggestionBox.current?.contains(event.target)) setSuggestionsOpen(false)
    }
    window.addEventListener('pointerdown', dismiss)
    return () => window.removeEventListener('pointerdown', dismiss)
  }, [suggestionsOpen])

  async function search(term = query) {
    const clean = term.trim().replace(/\s+/g, ' ')
    if (!clean) return
    lastSubmittedTerm.current = clean
    const currentRequest = ++requestId.current
    setQuery(clean)
    setLoading(true)
    setError('')
    setResult(null)
    setSuggestionsOpen(false)
    setActiveSuggestion(-1)
    try {
      const params = new URLSearchParams({ q: clean, language: 'auto' })
      const response = await authRequest(`/api/dictionary/search?${params}`)
      if (currentRequest !== requestId.current) return
      setResult(response)
      setHistory(addHistory(clean))
    } catch (requestError) {
      if (currentRequest === requestId.current) setError(requestError.message)
    } finally {
      if (currentRequest === requestId.current) setLoading(false)
    }
  }

  function submit(event) {
    event.preventDefault()
    if (activeSuggestion >= 0 && suggestions[activeSuggestion]) search(suggestions[activeSuggestion].text)
    else search()
  }

  function handleKeyDown(event) {
    if (event.key === 'ArrowDown' && suggestions.length) {
      event.preventDefault()
      setSuggestionsOpen(true)
      setActiveSuggestion((current) => (current + 1) % suggestions.length)
    } else if (event.key === 'ArrowUp' && suggestions.length) {
      event.preventDefault()
      setActiveSuggestion((current) => (current <= 0 ? suggestions.length - 1 : current - 1))
    } else if (event.key === 'Escape') {
      setSuggestionsOpen(false)
      setActiveSuggestion(-1)
    }
  }

  function clearSearch() {
    requestId.current += 1
    setQuery('')
    setResult(null)
    setError('')
    setSuggestionsOpen(false)
    setLoading(false)
  }

  function clearHistory() {
    try { window.localStorage.removeItem(HISTORY_KEY) } catch { /* storage can be disabled */ }
    setHistory([])
  }

  const results = (result?.results || []).filter((item) => item.result_type !== 'reference_link')

  return <div className="dictionary-workspace dictionary-multisource">
    <form className="dictionary-multisource-form" onSubmit={submit}>
      <div className="dictionary-multisource-query" ref={suggestionBox}>
        <label className="dictionary-search">
          <span aria-hidden="true" className="dictionary-search-icon"><svg aria-hidden="true" fill="none" height="18" viewBox="0 0 20 20" width="18"><circle cx="8.8" cy="8.8" r="5.8" stroke="currentColor" strokeWidth="1.6" /><path d="m13.2 13.2 4 4" stroke="currentColor" strokeLinecap="round" strokeWidth="1.6" /></svg></span>
          <input
            aria-activedescendant={activeSuggestion >= 0 ? `dictionary-suggestion-${activeSuggestion}` : undefined}
            aria-autocomplete="list"
            aria-controls="dictionary-search-suggestions"
            aria-expanded={suggestionsOpen && suggestions.length > 0}
            aria-label="Search words, phrases, or concepts"
            autoComplete="off"
            maxLength={120}
            onChange={(event) => { lastSubmittedTerm.current = ''; setQuery(event.target.value); setSuggestionsOpen(false); setActiveSuggestion(-1) }}
            onFocus={() => suggestions.length && setSuggestionsOpen(true)}
            onKeyDown={handleKeyDown}
            placeholder="Search words, legal terms, phrases or concepts..."
            value={query}
          />
          {query && <button aria-label="Clear search" className="dictionary-clear-button" onClick={clearSearch} type="button">×</button>}
        </label>
        {suggestionsOpen && suggestions.length > 0 && <ul className="dictionary-autocomplete" id="dictionary-search-suggestions" role="listbox">
          {suggestions.map((item, index) => <li id={`dictionary-suggestion-${index}`} key={`${item.text}-${index}`} role="option" aria-selected={activeSuggestion === index}>
            <button onClick={() => search(item.text)} type="button"><span>{item.text}</span></button>
          </li>)}
        </ul>}
      </div>
      <button aria-label={loading ? 'Searching' : 'Search dictionary'} className="dictionary-submit-button" disabled={loading || !query.trim()} type="submit">
        <svg aria-hidden="true" fill="none" height="16" viewBox="0 0 20 20" width="16"><circle cx="8.8" cy="8.8" r="5.8" stroke="currentColor" strokeWidth="1.6" /><path d="m13.2 13.2 4 4" stroke="currentColor" strokeLinecap="round" strokeWidth="1.6" /></svg>
        <span>{loading ? 'Searching…' : 'Search'}</span>
      </button>
    </form>

    {history.length > 0 && <div className="dictionary-recent-searches" aria-label="Recent dictionary searches">
      <span>Recent</span>{history.map((term) => <button key={term} onClick={() => search(term)} type="button">{term}</button>)}
      <button className="dictionary-clear-history" onClick={clearHistory} type="button">Clear</button>
    </div>}
    {error && <p className="workspace-alert workspace-error" role="alert">{error}</p>}
    {loading && <p className="dictionary-loading" role="status">Searching…</p>}
    {!result && !loading && !error && <p className="dictionary-empty-hint">Enter a word or phrase to see definitions and related meanings.</p>}
    {result && <div className="dictionary-search-results" aria-live="polite">
      <div className="dictionary-search-summary"><strong>Results for “{result.corrected_query || result.query}”</strong></div>
      {result.corrected_query && <p className="dictionary-correction-note" role="status">Showing results for <strong>{result.corrected_query}</strong>.</p>}
      {result.did_you_mean && <p className="dictionary-correction-note" role="status">Did you mean <button onClick={() => search(result.did_you_mean)} type="button">{result.did_you_mean}</button>?</p>}
      {result.temporary_error && <p className="workspace-alert workspace-error" role="status">{result.message || 'Dictionary search could not confirm this term right now. Try again shortly.'}</p>}
      {result.no_verified_result && !result.temporary_error && <p className="dictionary-no-result" role="status">{result.message || 'No verified definition was found. Try another spelling.'}</p>}
      {results.map((item) => <SearchResult cacheKey={result.cache_key} key={item.id} onSaveBookmark={onSaveBookmark} result={item} />)}
      {result.legal_references?.length > 0 && <p className="dictionary-legal-attribution">
        Related legal sources: {result.legal_references.map((item, index) => <span key={`${item.label}-${item.url}`}>
        {index > 0 && ' · '}<a href={item.url} rel="noreferrer" target="_blank">{item.jurisdiction === 'United States' ? `${item.label} (US)` : item.label} ↗</a>
        </span>)}
      </p>}
      {result.suggestions?.length > 0 && !result.did_you_mean && <div className="dictionary-suggested-terms" aria-label="Related terms">
        {result.suggestions.map((term) => <button key={term} onClick={() => search(term)} type="button">{term}</button>)}
      </div>}
    </div>}
    <p className="privacy-note">Dictionary and legal information are provided for reference. Verify applicable laws and official sources before relying on them.</p>
  </div>
}
