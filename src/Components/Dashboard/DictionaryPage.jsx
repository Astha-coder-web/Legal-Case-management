import { useEffect, useState } from 'react'
import { authRequest } from '../../Auth/authApi.js'

const dictionaryTabs = [
  ['english', 'General English'],
  ['legal', 'Indian Legal'],
]

const emptyForm = {
  term: '',
  alternative_terms: '',
  simple_explanation: '',
  english_definition: '',
  hindi_equivalent: '',
  hindi_romanized: '',
  hindi_verification_status: 'not_available',
  example: '',
  legal_context: '',
  related_terms: '',
  related_acts: '',
  legal_category: 'general law',
  sources: '',
  official_source_url: '',
  source_publisher: '',
  verification_status: 'draft',
  verification_notes: '',
}

function listInput(value) {
  return value.split(',').map((item) => item.trim()).filter(Boolean)
}

function parseSources(value) {
  return value.split('\n').map((row) => row.trim()).filter(Boolean).map((row) => {
    const separator = row.indexOf('|')
    if (separator < 1) throw new Error('Add each source as “Label | https://source-url”.')
    return { label: row.slice(0, separator).trim(), url: row.slice(separator + 1).trim() }
  })
}

function LegalTermEditor({ entry, onCancel, onSaved }) {
  const [form, setForm] = useState(() => entry ? {
    term: entry.term || '',
    alternative_terms: (entry.alternative_terms || []).join(', '),
    simple_explanation: entry.simple_explanation || '',
    english_definition: entry.english_definition || '',
    hindi_equivalent: entry.hindi_equivalent || '',
    hindi_romanized: entry.hindi_romanized || '',
    hindi_verification_status: entry.hindi_verification_status || (entry.hindi_equivalent ? 'needs_manual_review' : 'not_available'),
    example: entry.example || '',
    legal_context: entry.legal_context || '',
    related_terms: (entry.related_terms || []).join(', '),
    related_acts: (entry.related_acts || []).join(', '),
    legal_category: entry.legal_category || 'general law',
    sources: (entry.sources || []).map(({ label, url }) => `${label} | ${url}`).join('\n'),
    official_source_url: entry.official_source_url || '',
    source_publisher: entry.source_publisher || '',
    verification_status: entry.verification_status || 'draft',
    verification_notes: entry.verification_notes || '',
  } : emptyForm)
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState('')

  function update(field, value) {
    setForm((current) => ({
      ...current,
      [field]: value,
      ...(field === 'hindi_equivalent' ? { hindi_verification_status: value.trim() ? 'needs_manual_review' : 'not_available' } : {}),
    }))
  }

  async function submit(event) {
    event.preventDefault()
    setSaving(true)
    setError('')
    try {
      const body = {
        ...form,
        alternative_terms: listInput(form.alternative_terms),
        related_terms: listInput(form.related_terms),
        related_acts: listInput(form.related_acts),
        sources: parseSources(form.sources),
        hindi_equivalent: form.hindi_equivalent.trim() || null,
        hindi_romanized: form.hindi_romanized.trim() || null,
      }
      const endpoint = entry ? `/api/admin/dictionary/legal/${encodeURIComponent(entry.slug)}` : '/api/admin/dictionary/legal'
      await authRequest(endpoint, {
        method: entry ? 'PUT' : 'POST',
        body: JSON.stringify(body),
      })
      onSaved()
    } catch (requestError) {
      setError(requestError.message)
    } finally {
      setSaving(false)
    }
  }

  return (
    <form className="content-card dictionary-editor" onSubmit={submit}>
      <div className="dictionary-editor-heading">
        <div><span className="eyebrow">ADMIN CURATION</span><h3>{entry ? `Edit ${entry.term}` : 'Add legal term'}</h3></div>
        <button className="secondary-button" onClick={onCancel} type="button">Close</button>
      </div>
      {error && <p className="workspace-alert workspace-error" role="alert">{error}</p>}
      <div className="dictionary-editor-grid">
        <label className="workspace-field">Term<input maxLength={120} onChange={(event) => update('term', event.target.value)} required value={form.term} /></label>
        <label className="workspace-field">Category<input maxLength={80} onChange={(event) => update('legal_category', event.target.value)} required value={form.legal_category} /></label>
        <label className="workspace-field">Alternative terms<input onChange={(event) => update('alternative_terms', event.target.value)} placeholder="Comma-separated" value={form.alternative_terms} /></label>
        <label className="workspace-field">Related terms<input onChange={(event) => update('related_terms', event.target.value)} placeholder="Comma-separated" value={form.related_terms} /></label>
        <label className="workspace-field dictionary-editor-wide">Plain-language explanation<textarea maxLength={3000} onChange={(event) => update('simple_explanation', event.target.value)} required rows={3} value={form.simple_explanation} /></label>
        <label className="workspace-field dictionary-editor-wide">Legal definition<textarea maxLength={8000} onChange={(event) => update('english_definition', event.target.value)} required rows={4} value={form.english_definition} /></label>
        <label className="workspace-field">Hindi equivalent<input onChange={(event) => update('hindi_equivalent', event.target.value)} value={form.hindi_equivalent} /></label>
        <label className="workspace-field">Hindi transliteration<input onChange={(event) => update('hindi_romanized', event.target.value)} value={form.hindi_romanized} /></label>
        <label className="workspace-field">Hindi review status<select onChange={(event) => update('hindi_verification_status', event.target.value)} value={form.hindi_verification_status}><option value="not_available">Not available</option><option value="needs_manual_review">Needs manual review</option><option value="verified">Verified</option></select></label>
        <label className="workspace-field">Entry review status<select onChange={(event) => update('verification_status', event.target.value)} value={form.verification_status}><option value="draft">Draft</option><option value="needs_manual_review">Needs manual review</option><option value="verified">Verified</option></select></label>
        <label className="workspace-field dictionary-editor-wide">Example<input maxLength={2000} onChange={(event) => update('example', event.target.value)} value={form.example} /></label>
        <label className="workspace-field dictionary-editor-wide">Legal context<textarea maxLength={3000} onChange={(event) => update('legal_context', event.target.value)} rows={3} value={form.legal_context} /></label>
        <label className="workspace-field">Related Acts<input onChange={(event) => update('related_acts', event.target.value)} placeholder="Comma-separated" value={form.related_acts} /></label>
        <label className="workspace-field">Verification notes<input maxLength={2000} onChange={(event) => update('verification_notes', event.target.value)} value={form.verification_notes} /></label>
        <label className="workspace-field dictionary-editor-wide">Source citations<textarea onChange={(event) => update('sources', event.target.value)} placeholder={'One per line: Source label | https://official-source.gov.in/...'} rows={3} value={form.sources} /></label>
        <label className="workspace-field">Official source URL<input onChange={(event) => update('official_source_url', event.target.value)} placeholder="https://..." value={form.official_source_url} /></label>
        <label className="workspace-field">Source publisher<input maxLength={180} onChange={(event) => update('source_publisher', event.target.value)} placeholder="Legislative Department, India Code…" value={form.source_publisher} /></label>
      </div>
      <div className="dictionary-editor-actions"><p>Verified entries require at least one HTTPS source citation. Hindi terms remain flagged until reviewed separately.</p><button className="compact-button" disabled={saving} type="submit">{saving ? 'Saving…' : entry ? 'Save changes' : 'Create term'}</button></div>
    </form>
  )
}

export default function DictionaryPage({ isAdmin = false, onSaveBookmark }) {
  const [tab, setTab] = useState('english')
  const [word, setWord] = useState('')
  const [englishEntry, setEnglishEntry] = useState(null)
  const [englishLoading, setEnglishLoading] = useState(false)
  const [englishError, setEnglishError] = useState('')
  const [legalQuery, setLegalQuery] = useState('')
  const [category, setCategory] = useState('')
  const [categories, setCategories] = useState([])
  const [terms, setTerms] = useState([])
  const [uncitedTerms, setUncitedTerms] = useState([])
  const [legalLoading, setLegalLoading] = useState(false)
  const [legalError, setLegalError] = useState('')
  const [selectedTerm, setSelectedTerm] = useState(null)
  const [relatedTerms, setRelatedTerms] = useState([])
  const [editor, setEditor] = useState(null)
  const [notice, setNotice] = useState('')
  const [copied, setCopied] = useState(false)

  useEffect(() => {
    let active = true
    authRequest('/api/dictionary/legal/categories')
      .then((response) => { if (active) setCategories(response.items || []) })
      .catch(() => {})
    return () => { active = false }
  }, [])

  useEffect(() => {
    if (tab !== 'legal') return undefined
    let active = true
    const timer = window.setTimeout(async () => {
      setLegalLoading(true)
      setLegalError('')
      try {
        const params = new URLSearchParams({ q: legalQuery, limit: '100' })
        if (category) params.set('category', category)
        const response = await authRequest(`/api/dictionary/legal/search?${params}`)
        if (active) setTerms(response.items || [])
      } catch (requestError) {
        if (active) setLegalError(requestError.message)
      } finally {
        if (active) setLegalLoading(false)
      }
    }, 180)
    return () => { active = false; window.clearTimeout(timer) }
  }, [category, legalQuery, tab])

  async function searchEnglish(event) {
    event.preventDefault()
    const searchWord = word.trim()
    if (!searchWord) return
    setEnglishLoading(true)
    setEnglishError('')
    setEnglishEntry(null)
    setCopied(false)
    try {
      const response = await authRequest(`/api/dictionary/english/${encodeURIComponent(searchWord)}`)
      setEnglishEntry(response)
    } catch (requestError) {
      setEnglishError(requestError.message)
    } finally {
      setEnglishLoading(false)
    }
  }

  async function openLegalTerm(term) {
    setLegalError('')
    setNotice('')
    try {
      const [detail, related] = await Promise.all([
        authRequest(`/api/dictionary/legal/${encodeURIComponent(term.slug)}`),
        authRequest(`/api/dictionary/legal/related/${encodeURIComponent(term.slug)}`),
      ])
      setSelectedTerm(detail)
      setRelatedTerms(related.items || [])
    } catch (requestError) {
      setLegalError(requestError.message)
    }
  }

  async function copyDefinition(text) {
    try {
      await navigator.clipboard.writeText(text)
      setCopied(true)
      window.setTimeout(() => setCopied(false), 1800)
    } catch {
      setEnglishError('Copy is not available in this browser context.')
    }
  }

  async function archiveTerm(term) {
    if (!window.confirm(`Archive “${term.term}”? The entry will remain in the database but leave public search.`)) return
    try {
      await authRequest(`/api/admin/dictionary/legal/${encodeURIComponent(term.slug)}`, { method: 'DELETE' })
      setTerms((items) => items.filter((item) => item.slug !== term.slug))
      if (selectedTerm?.slug === term.slug) setSelectedTerm(null)
      setNotice('The term was archived and removed from public search.')
    } catch (requestError) { setLegalError(requestError.message) }
  }

  async function loadUncitedTerms() {
    setLegalError('')
    try {
      const response = await authRequest('/api/admin/dictionary/legal/uncited')
      setUncitedTerms(response.items || [])
    } catch (requestError) { setLegalError(requestError.message) }
  }

  async function reloadLegal() {
    setEditor(null)
    setSelectedTerm(null)
    setNotice('Dictionary entry saved.')
    const params = new URLSearchParams({ q: legalQuery, limit: '100' })
    if (category) params.set('category', category)
    try {
      const response = await authRequest(`/api/dictionary/legal/search?${params}`)
      setTerms(response.items || [])
      const categoryResponse = await authRequest('/api/dictionary/legal/categories')
      setCategories(categoryResponse.items || [])
      setUncitedTerms([])
    } catch (requestError) { setLegalError(requestError.message) }
  }

  return (
    <section aria-label="Dictionary">
      <div className="dictionary-inner-tabs" role="tablist" aria-label="Dictionary type">
        {dictionaryTabs.map(([id, label]) => <button aria-selected={tab === id} className={tab === id ? 'is-active' : ''} key={id} onClick={() => { setTab(id); setNotice('') }} role="tab" type="button">{label}</button>)}
      </div>

      {tab === 'english' && <div className="dictionary-workspace">
        <div className="content-card dictionary-intro"><span className="eyebrow">GENERAL ENGLISH</span><h3>Find a word and its meaning</h3><p>Definitions, pronunciation, usage examples, and related words from the Free Dictionary API.</p></div>
        <form className="dictionary-lookup-form" onSubmit={searchEnglish}>
          <label className="dictionary-search"><span aria-hidden="true">⌕</span><input aria-label="Search an English word" autoComplete="off" maxLength={80} onChange={(event) => setWord(event.target.value)} placeholder="Enter an English word…" value={word} /></label>
          <button className="compact-button" disabled={englishLoading || !word.trim()} type="submit">{englishLoading ? 'Searching…' : 'Search'}</button>
        </form>
        {englishError && <p className="workspace-alert workspace-error" role="alert">{englishError}</p>}
        {englishLoading && <div className="content-card knowledge-state" role="status">Looking up “{word.trim()}”…</div>}
        {!englishEntry && !englishLoading && !englishError && <div className="content-card dictionary-empty-hint"><strong>Search one word to begin.</strong><span>Try a word such as “appeal” or “justice”.</span></div>}
        {englishEntry && <article className="content-card dictionary-word-card">
          <header className="dictionary-word-heading"><div><span className="eyebrow">ENGLISH ENTRY</span><h3>{englishEntry.word}</h3>{englishEntry.phonetic && <span className="dictionary-phonetic">{englishEntry.phonetic}</span>}</div><button className="secondary-button" onClick={() => copyDefinition(englishEntry.meanings.flatMap((meaning) => meaning.definitions.map((item) => item.definition)).join('\n'))} type="button">{copied ? 'Copied' : 'Copy definitions'}</button></header>
          {englishEntry.phonetics?.some((item) => item.audio) && <div className="dictionary-audio-list">{englishEntry.phonetics.filter((item) => item.audio).map((item, index) => <div key={`${item.audio}-${index}`}>{item.text && <span>{item.text}</span>}<audio aria-label={`Pronunciation ${index + 1}`} controls preload="none" src={item.audio} /></div>)}</div>}
          {englishEntry.origin && <p className="dictionary-origin"><strong>Origin</strong> {englishEntry.origin}</p>}
          <div className="dictionary-meanings">{englishEntry.meanings.map((meaning, index) => <section className="dictionary-meaning" key={`${meaning.part_of_speech}-${index}`}><span className="knowledge-badge">{meaning.part_of_speech || 'Meaning'}</span><ol>{meaning.definitions.map((definition, definitionIndex) => <li key={`${definition.definition}-${definitionIndex}`}><p>{definition.definition}</p>{definition.example && <blockquote>{definition.example}</blockquote>}{(definition.synonyms.length > 0 || definition.antonyms.length > 0) && <div className="dictionary-word-relations">{definition.synonyms.length > 0 && <span><strong>Synonyms:</strong> {definition.synonyms.join(', ')}</span>}{definition.antonyms.length > 0 && <span><strong>Antonyms:</strong> {definition.antonyms.join(', ')}</span>}</div>}</li>)}</ol></section>)}</div>
          <p className="dictionary-attribution">Source: <a href={englishEntry.source.url} rel="noreferrer" target="_blank">{englishEntry.source.name}</a> · <a href={englishEntry.source.entry_url} rel="noreferrer" target="_blank">View source entry</a>{englishEntry.cached && <span> · Cached for up to 7 days</span>}</p>
        </article>}
      </div>}

      {tab === 'legal' && <div className="dictionary-workspace">
        <div className="content-card dictionary-intro"><span className="eyebrow">INDIAN LEGAL TERMS</span><h3>Understand legal language in context</h3><p>Definitions include their source citations and review status. Check the linked law for the operative meaning.</p><div className="dictionary-reference-links"><a href="https://www.legislative.gov.in/legal-glossary" rel="noreferrer" target="_blank">Legislative Department Legal Glossary ↗</a><a href="https://judicialdatacollaborative.in/legal-definitions-wiki/" rel="noreferrer" target="_blank">Justice Definitions Project ↗</a></div><small>External references are linked for research; their definitions are not copied into this dictionary. Draft entries require legal administrator review.</small></div>
        {notice && <p className="workspace-alert workspace-success" role="status">{notice}</p>}
        {legalError && <p className="workspace-alert workspace-error" role="alert">{legalError}</p>}
        {isAdmin && <div className="dictionary-admin-actions"><span className="knowledge-badge">Administrator curation</span><div><button className="secondary-button" onClick={loadUncitedTerms} type="button">Review source gaps</button> <button className="compact-button" onClick={() => setEditor({ mode: 'new' })} type="button">Add legal term</button></div></div>}
        {uncitedTerms.length > 0 && <div className="content-card dictionary-source-gaps"><strong>Draft entries without source citations</strong>{uncitedTerms.map((term) => <button key={term.slug} onClick={() => setEditor(term)} type="button">Add a source for {term.term}</button>)}</div>}
        {editor && <LegalTermEditor entry={editor.mode === 'new' ? null : editor} onCancel={() => setEditor(null)} onSaved={reloadLegal} />}
        {!editor && <>
          <div className="knowledge-filters dictionary-filters">
            <label className="dictionary-search"><span aria-hidden="true">⌕</span><input aria-label="Search legal terms" onChange={(event) => setLegalQuery(event.target.value)} placeholder="Search term, definition, or Hindi…" value={legalQuery} /></label>
            <label className="knowledge-select">Category<select onChange={(event) => setCategory(event.target.value)} value={category}><option value="">All categories</option>{categories.map((item) => <option key={item} value={item}>{item.replaceAll('-', ' ')}</option>)}</select></label>
          </div>
          {legalLoading ? <div className="content-card knowledge-state" role="status">Searching legal terms…</div> : terms.length ? <div className="knowledge-term-grid dictionary-term-grid">{terms.map((term) => <article className="content-card knowledge-term dictionary-legal-card" key={term.slug}>
            <div className="knowledge-term-title"><div><span className="knowledge-badge">{term.legal_category}</span><h3>{term.term}</h3></div><div className="dictionary-card-tools">{isAdmin && <><button aria-label={`Edit ${term.term}`} className="text-button" onClick={() => setEditor(term)} type="button">Edit</button><button aria-label={`Archive ${term.term}`} className="text-button" onClick={() => archiveTerm(term)} type="button">Archive</button></>}</div></div>
            <p className="dictionary-status"><span className={`dictionary-status-dot is-${term.verification_status || 'draft'}`} />{(term.verification_status || 'draft').replaceAll('_', ' ')}</p>
            {term.last_verified_at && <small className="knowledge-verified">Verified {String(term.last_verified_at).slice(0, 10)}</small>}
            <p>{term.simple_explanation}</p>
            {term.hindi_equivalent && <p className="knowledge-hindi" lang="hi">{term.hindi_equivalent}{term.hindi_romanized && <span>{term.hindi_romanized}</span>}<small>{term.hindi_verification_status === 'verified' ? 'Hindi reviewed' : 'Hindi needs review'}</small></p>}
            <button className="dictionary-read-link" onClick={() => openLegalTerm(term)} type="button">Open full entry ↗</button>
            {onSaveBookmark && <button className="secondary-button" onClick={() => onSaveBookmark('term', term.slug)} type="button">Save</button>}
          </article>)}</div> : <div className="content-card knowledge-state">No matching legal terms. Try a broader search or another category.</div>}
        </>}
        {selectedTerm && <article className="content-card dictionary-detail"><div className="dictionary-word-heading"><div><span className="knowledge-badge">{selectedTerm.legal_category}</span><h3>{selectedTerm.term}</h3><p className="dictionary-status"><span className={`dictionary-status-dot is-${selectedTerm.verification_status || 'draft'}`} />{(selectedTerm.verification_status || 'draft').replaceAll('_', ' ')}</p></div><button className="secondary-button" onClick={() => setSelectedTerm(null)} type="button">Close</button></div>
          {selectedTerm.alternative_terms?.length > 0 && <p><strong>Also known as:</strong> {selectedTerm.alternative_terms.join(', ')}</p>}
          <p className="dictionary-detail-definition">{selectedTerm.english_definition}</p><p>{selectedTerm.simple_explanation}</p>
          {selectedTerm.hindi_equivalent && <p className="knowledge-hindi" lang="hi">{selectedTerm.hindi_equivalent}{selectedTerm.hindi_romanized && <span>{selectedTerm.hindi_romanized}</span>}<small>{selectedTerm.hindi_verification_status === 'verified' ? 'Hindi reviewed' : 'Hindi needs review'}</small></p>}
          {selectedTerm.example && <p><strong>Example:</strong> {selectedTerm.example}</p>}{selectedTerm.legal_context && <p><strong>Legal context:</strong> {selectedTerm.legal_context}</p>}
          {selectedTerm.related_acts?.length > 0 && <p><strong>Related Acts:</strong> {selectedTerm.related_acts.join(', ')}</p>}
          {selectedTerm.related_terms?.length > 0 && <p><strong>Related terms:</strong> {selectedTerm.related_terms.join(', ')}</p>}
          {selectedTerm.verification_notes && <p><strong>Review note:</strong> {selectedTerm.verification_notes}</p>}
          {selectedTerm.source_publisher && <p><strong>Source publisher:</strong> {selectedTerm.source_publisher}</p>}
          {selectedTerm.last_verified_at && <small className="knowledge-verified">Last verified {String(selectedTerm.last_verified_at).slice(0, 10)}{selectedTerm.verified_by ? ` by ${selectedTerm.verified_by}` : ''}</small>}
          {!selectedTerm.official_source_url && <p className="dictionary-source-warning">No official-source URL is recorded. This entry remains a draft until an administrator reviews its citations.</p>}
          {(selectedTerm.official_source_url || selectedTerm.sources?.length > 0) && <div className="knowledge-sources"><strong>Sources</strong>{selectedTerm.official_source_url && <a href={selectedTerm.official_source_url} rel="noreferrer" target="_blank">Official source ↗</a>}{selectedTerm.sources?.map((source) => <a href={source.url} key={`${source.label}-${source.url}`} rel="noreferrer" target="_blank">{source.label} ↗</a>)}</div>}
          {relatedTerms.length > 0 && <div className="dictionary-related"><strong>Related entries</strong>{relatedTerms.map((term) => <button key={term.slug} onClick={() => openLegalTerm(term)} type="button">{term.term}</button>)}</div>}
        </article>}
        <p className="privacy-note">For general information only. Definitions do not replace the applicable Act, rules, court order, or advice from a qualified legal professional.</p>
      </div>}
    </section>
  )
}
