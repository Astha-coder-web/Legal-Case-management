import { useCallback, useEffect, useRef, useState } from 'react'
import { authRequest } from '../../Auth/authApi.js'

const REVIEW_STATES = ['', 'pending', 'manual_review', 'verified', 'approved', 'scheduled', 'published', 'rejected']
const LEGAL_DATE_FIELDS = [
  'bill_introduction_date', 'bill_passage_date', 'assent_date', 'enactment_date',
  'gazette_publication_date', 'commencement_date', 'commencement_notification_date',
  'effective_from', 'effective_to',
]
const RECORD_FIELDS = [
  ['notification_title', 'Notification title'], ['notification_number', 'Notification number'],
  ['gazette_number', 'Gazette number'], ['gazette_part', 'Gazette part'], ['gazette_section', 'Gazette section'],
  ['amendment_act_title', 'Amendment Act title'], ['amendment_act_number', 'Amendment Act number'],
  ['amendment_act_year', 'Amendment Act year'], ['related_amendment_act', 'Related amendment Act'],
  ['official_notification_url', 'Official notification URL'], ['official_pdf_url', 'Official PDF URL'],
  ['source_publisher', 'Source publisher'], ['source_document_hash', 'Source document SHA-256'],
]
const EMPTY_DRAFT = {
  act_id: '', act_title: '', amendment_act: '', source_url: '', review_note: '', scheduled_publication_date: '',
  ...Object.fromEntries(LEGAL_DATE_FIELDS.map((field) => [field, ''])),
  ...Object.fromEntries(RECORD_FIELDS.map(([field]) => [field, ''])),
  affected_sections: [],
}

function dateValue(value) {
  return value ? String(value).slice(0, 10) : ''
}

function candidateDraft(candidate) {
  return {
    act_id: candidate.act_id || '',
    act_title: candidate.act_title || candidate.proposed_law?.title || '',
    amendment_act: candidate.amendment_act || '',
    source_url: candidate.source_url || '',
    scheduled_publication_date: candidate.scheduled_publication_date ? String(candidate.scheduled_publication_date).slice(0, 16) : '',
    ...Object.fromEntries(LEGAL_DATE_FIELDS.map((field) => [field, dateValue(field === 'gazette_publication_date' ? candidate[field] || candidate.publication_date : candidate[field])])),
    ...Object.fromEntries(RECORD_FIELDS.map(([field]) => [field, candidate[field] ?? ''])),
    review_note: candidate.review_note || '',
    affected_sections: (candidate.affected_sections || []).map((section) => ({ ...section })),
  }
}

function DiffPreview({ previousText = '', proposedText = '' }) {
  if (previousText === proposedText && previousText) return <p className="legal-diff">The extracted text is unchanged. Confirm whether this candidate contains any legal wording change.</p>
  let prefixLength = 0
  while (prefixLength < previousText.length && prefixLength < proposedText.length
    && previousText[prefixLength] === proposedText[prefixLength]) prefixLength += 1
  let suffixLength = 0
  while (suffixLength < previousText.length - prefixLength && suffixLength < proposedText.length - prefixLength
    && previousText[previousText.length - suffixLength - 1] === proposedText[proposedText.length - suffixLength - 1]) suffixLength += 1
  const prefix = previousText.slice(0, prefixLength)
  const previousChange = previousText.slice(prefixLength, previousText.length - suffixLength)
  const proposedChange = proposedText.slice(prefixLength, proposedText.length - suffixLength)
  const suffix = suffixLength ? previousText.slice(previousText.length - suffixLength) : ''
  if (!previousText && !proposedText) return <p>No statutory text was extracted. Enter and verify it manually.</p>
  return <div className="legal-diff" aria-label="Text difference preview">
    <p><strong>Previous</strong><br />{prefix}<del>{previousChange || '∅'}</del>{suffix}</p>
    <p><strong>Proposed</strong><br />{prefix}<ins>{proposedChange || '∅'}</ins>{suffix}</p>
    <small>The highlighted middle is the text difference; confirm the full text against the official instrument.</small>
  </div>
}

export default function LegalDataReviewPage() {
  const [status, setStatus] = useState(null)
  const [candidates, setCandidates] = useState([])
  const [runs, setRuns] = useState([])
  const [filter, setFilter] = useState('')
  const [selectedId, setSelectedId] = useState('')
  const selectedIdRef = useRef('')
  const [draft, setDraft] = useState(EMPTY_DRAFT)
  const [rejectionReason, setRejectionReason] = useState('')
  const [source, setSource] = useState('egazette')
  const [loading, setLoading] = useState(true)
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')

  const loadData = useCallback(async (reviewStatus = filter) => {
    try {
      const params = new URLSearchParams({ limit: '100' })
      if (reviewStatus) params.set('review_status', reviewStatus)
      const [statusResponse, candidateResponse, runResponse] = await Promise.all([
        authRequest('/api/law-updates/status'),
        authRequest(`/api/admin/law-updates?${params}`),
        authRequest('/api/admin/law-update-runs?limit=30'),
      ])
      setStatus(statusResponse)
      setCandidates(candidateResponse.items || [])
      setRuns(runResponse.items || [])
      const nextSelected = (candidateResponse.items || []).find((item) => item.id === selectedIdRef.current)
        || candidateResponse.items?.[0]
      selectedIdRef.current = nextSelected?.id || ''
      setSelectedId(nextSelected?.id || '')
      setDraft(nextSelected ? candidateDraft(nextSelected) : EMPTY_DRAFT)
    } catch (requestError) {
      setError(requestError.message)
    } finally { setLoading(false) }
  }, [filter])

  useEffect(() => {
    const timer = window.setTimeout(() => { void loadData(filter) }, 0)
    return () => window.clearTimeout(timer)
  }, [filter, loadData])

  const selected = candidates.find((candidate) => candidate.id === selectedId)
  const sourceState = (sourceName) => status?.sources?.find((item) => item.source_name === sourceName)
  const formattedDate = (value) => value ? String(value).slice(0, 10) : 'Not verified'

  function selectCandidate(candidate) {
    selectedIdRef.current = candidate.id
    setSelectedId(candidate.id)
    setDraft(candidateDraft(candidate))
    setRejectionReason('')
  }

  async function saveReviewDraft() {
    if (!selected) return null
    setSaving(true)
    setError('')
    setNotice('')
    try {
      const payload = {
        ...draft,
        source_url: draft.source_url || null,
        ...Object.fromEntries(LEGAL_DATE_FIELDS.map((field) => [field, draft[field] || null])),
        ...Object.fromEntries(RECORD_FIELDS.map(([field]) => [field, draft[field] || null])),
        amendment_act_year: draft.amendment_act_year || null,
        publication_date: draft.gazette_publication_date || null,
        scheduled_publication_date: draft.scheduled_publication_date || null,
        affected_sections: draft.affected_sections.map((section) => ({
          ...section,
          section_number: section.section_number || '',
          chapter: section.chapter || '',
          section_title: section.section_title || '',
          change_description: section.change_description || '',
          section_id: section.section_id || null,
          previous_text: section.previous_text ?? '',
          proposed_text: section.proposed_text ?? '',
          section_action: section.section_action || 'amended',
          ...Object.fromEntries(LEGAL_DATE_FIELDS.map((field) => [field, section[field] || null])),
        })),
      }
      const updated = await authRequest(`/api/admin/law-updates/${selected.id}`, {
        method: 'PUT', body: JSON.stringify(payload),
      })
      setCandidates((items) => items.map((item) => item.id === updated.id ? updated : item))
      setDraft(candidateDraft(updated))
      setNotice('Review draft saved. Verification and public publication are separate administrator actions.')
      return updated
    } catch (requestError) {
      setError(requestError.message)
      return null
    } finally { setSaving(false) }
  }

  async function runAction(action) {
    if (!selected) return
    setSaving(true)
    setError('')
    setNotice('')
    try {
      if (action === 'approve' && !await saveReviewDraft()) return
      const result = await authRequest(`/api/admin/law-updates/${selected.id}/${action}`, {
        method: 'POST',
        ...(action === 'publish' ? { body: JSON.stringify({ scheduled_publication_date: draft.scheduled_publication_date || null }) } : {}),
      })
      setNotice(action === 'approve'
        ? 'Amendment verified. A separate publication approval and publication action are still required.'
        : action === 'approve-publication'
          ? 'Publication approved. The amendment remains private until an administrator publishes it.'
          : action === 'publish'
          ? `Publication ${result.publication_status}. Operative wording changes only from its explicit effective_from date.`
          : action === 'manual-verification' ? 'Candidate marked for manual verification.' : 'Source extraction retried. Check the extracted details against the original.')
      await loadData(filter)
    } catch (requestError) {
      setError(requestError.message)
      if (action === 'publish') await loadData(filter)
    } finally { setSaving(false) }
  }

  async function rejectCandidate() {
    if (!selected || rejectionReason.trim().length < 3) {
      setError('Enter a rejection reason of at least three characters.')
      return
    }
    setSaving(true)
    setError('')
    try {
      const action = selected.verification_status === 'verified' && selected.publication_status !== 'pending_approval' ? 'withdraw' : 'reject'
      await authRequest(`/api/admin/law-updates/${selected.id}/${action}`, {
        method: 'POST', body: JSON.stringify({ reason: rejectionReason.trim() }),
      })
      setNotice(action === 'withdraw' ? 'Publication approval withdrawn with the recorded reason.' : 'Candidate rejected with the recorded reason.')
      setRejectionReason('')
      await loadData(filter)
    } catch (requestError) { setError(requestError.message) }
    finally { setSaving(false) }
  }

  async function requestSourceCheck() {
    setSaving(true)
    setError('')
    try {
      await authRequest(`/api/admin/law-updates/run-check?source=${encodeURIComponent(source)}`, { method: 'POST' })
      setNotice(`A ${source} check was queued. Refresh the run history to see its result.`)
      await loadData(filter)
    } catch (requestError) { setError(requestError.message) }
    finally { setSaving(false) }
  }

  function updateSection(index, key, value) {
    setDraft((current) => ({
      ...current,
      affected_sections: current.affected_sections.map((section, sectionIndex) => sectionIndex === index ? { ...section, [key]: value } : section),
    }))
  }

  function addSection() {
    setDraft((current) => ({ ...current, affected_sections: [...current.affected_sections, {
      section_id: '', section_number: '', chapter: '', section_title: '', previous_text: '', proposed_text: '', change_description: '', section_action: 'amended', original_section_text: '',
    }] }))
  }

  return (
    <div className="workspace-page legal-review-page">
      <div className="page-heading">
        <span className="eyebrow">ADMINISTRATOR WORKSPACE</span>
        <h2>Legal data review<span>.</span></h2>
        <p>Verify official instruments, legal stage, statutory wording, and commencement dates before approving changes.</p>
      </div>
      {error && <p className="workspace-alert workspace-error" role="alert">{error}</p>}
      {notice && <p className="workspace-alert workspace-success" role="status">{notice}</p>}
      {loading ? <div className="content-card knowledge-state" role="status">Loading legal review data…</div> : <>
        <section className="knowledge-term-grid" aria-label="Legal data status">
          <article className="content-card knowledge-term"><span className="eyebrow">IMPORTED ACTS</span><h3>{status?.counts?.acts ?? '—'}</h3><p>Acts and regulations in the library</p></article>
          <article className="content-card knowledge-term"><span className="eyebrow">PROVISIONS</span><h3>{status?.counts?.sections ?? '—'}</h3><p>Source records imported</p></article>
          <article className="content-card knowledge-term"><span className="eyebrow">REVIEW QUEUE</span><h3>{status?.counts?.pending_candidates ?? '—'}</h3><p>Candidates awaiting administrator review</p></article>
          <article className="content-card knowledge-term"><span className="eyebrow">APPROVED UPDATES</span><h3>{status?.counts?.approved_updates ?? '—'}</h3><p>Verified updates, including future-effective changes</p></article>
          <article className="content-card knowledge-term"><span className="eyebrow">PUBLICATION APPROVAL QUEUE</span><h3>{status?.counts?.pending_publication_approval ?? '—'}</h3><p>Verified amendments awaiting separate publication approval</p></article>
          <article className="content-card knowledge-term"><span className="eyebrow">REJECTED CANDIDATES</span><h3>{status?.counts?.rejected_candidates ?? '—'}</h3><p>Rejected with an administrator reason</p></article>
          <article className="content-card knowledge-term"><span className="eyebrow">FAILED OR PARTIAL RUNS</span><h3>{status?.counts?.failed_runs ?? '—'}</h3><p>Jobs needing attention</p></article>
          <article className="content-card knowledge-term"><span className="eyebrow">LAST INDIA CODE SYNC</span><h3>{formattedDate(sourceState('indiacode')?.last_successful_at)}</h3><p>{sourceState('indiacode')?.status || 'Not run'}</p></article>
          <article className="content-card knowledge-term"><span className="eyebrow">LAST GAZETTE CHECK</span><h3>{formattedDate(sourceState('egazette')?.last_successful_at)}</h3><p>{sourceState('egazette')?.status || 'Not run'}</p></article>
        </section>

        <section className="content-card knowledge-panel">
          <div className="knowledge-term-title"><div><span className="eyebrow">SOURCE MONITORS</span><h3>Latest source status</h3></div><button className="secondary-button" disabled={saving} onClick={() => { setLoading(true); setError(''); void loadData(filter) }} type="button">Refresh</button></div>
          <p>Active dataset: {status?.dataset_version || 'No complete initial import yet'}{status?.dataset_imported_at ? ` · imported ${String(status.dataset_imported_at).slice(0, 10)}` : ''}</p>
          <div className="knowledge-results">{(status?.sources || []).map((item) => <article className="content-card knowledge-result" key={`${item.source_name}-${item.region}`}><h4>{item.source_name} · {item.region}</h4><p>Status: <strong>{item.status}</strong></p><p>Last successful check: {item.last_successful_at ? String(item.last_successful_at).slice(0, 19).replace('T', ' ') : 'Not verified'}</p>{item.latest_version && <p>Latest version: {item.latest_version}</p>}{item.last_error && <p className="workspace-alert workspace-error">{item.last_error}</p>}</article>)}</div>
          <div className="knowledge-search-form"><label className="workspace-field">Run source check<select onChange={(event) => setSource(event.target.value)} value={source}><option value="egazette">eGazette</option><option value="indiacode">India Code</option><option value="dataset">Open India Law snapshot</option></select></label><button className="compact-button" disabled={saving} onClick={requestSourceCheck} type="button">Queue source check</button></div>
        </section>

        <section className="content-card knowledge-panel">
          <div className="knowledge-term-title"><div><span className="eyebrow">REVIEW QUEUE</span><h3>Detected legal updates</h3></div><label className="knowledge-select">Status<select onChange={(event) => { setLoading(true); setError(''); setFilter(event.target.value) }} value={filter}>{REVIEW_STATES.map((value) => <option key={value || 'all'} value={value}>{value ? value.replaceAll('_', ' ') : 'All statuses'}</option>)}</select></label></div>
          {!candidates.length ? <div className="knowledge-state">No candidates in this status.</div> : <div className="knowledge-results">{candidates.map((candidate) => <button className={`content-card knowledge-result legal-candidate${candidate.id === selectedId ? ' is-active' : ''}`} key={candidate.id} onClick={() => selectCandidate(candidate)} type="button"><span className="knowledge-badge">Verification: {candidate.verification_status || candidate.review_status}</span><span className="knowledge-badge">Publication: {candidate.publication_status || 'pending_approval'}</span><h4>{candidate.document_title || candidate.act_title || candidate.source_document_id || 'Unmatched source item'}</h4><p>{candidate.source_type} · detected {String(candidate.detected_at || '').slice(0, 10)}</p><p>{candidate.detection_confidence || 'Unverified source item'}</p></button>)}</div>}
        </section>

        {selected && <section className="content-card knowledge-panel">
          <span className="eyebrow">CANDIDATE REVIEW</span>
          <h3>{selected.document_title || selected.act_title || 'Legal update candidate'}</h3>
          <p>Source type: {selected.source_type} · Confidence: {selected.detection_confidence || 'unverified'}</p>
          <p>Verification status: <strong>{selected.verification_status || selected.review_status || 'detected'}</strong> · Publication status: <strong>{selected.publication_status || 'pending_approval'}</strong></p>
          {selected.source_url && <p><a className="knowledge-source-link" href={selected.source_url} rel="noreferrer" target="_blank">Open original Government source ↗</a></p>}
          {selected.legal_stage_flags && <dl className="knowledge-metadata">{Object.entries(selected.legal_stage_flags).map(([key, value]) => <div key={key}><dt>{key.replaceAll('_', ' ')}</dt><dd>{value ? 'Mentioned in source; verify manually' : 'Not detected'}</dd></div>)}</dl>}
          {selected.document_text_excerpt && <details><summary>Extracted source text (review only)</summary><pre className="knowledge-provision-text">{selected.document_text_excerpt}</pre></details>}
          {selected.review_note && <p className="privacy-note">{selected.review_note}</p>}
          <div className="knowledge-search-form">
            <label className="workspace-field">Act ID<input maxLength={160} onChange={(event) => setDraft((current) => ({ ...current, act_id: event.target.value }))} value={draft.act_id} /></label>
            <label className="workspace-field">Act title<input maxLength={500} onChange={(event) => setDraft((current) => ({ ...current, act_title: event.target.value }))} value={draft.act_title} /></label>
            <label className="workspace-field">Amendment instrument<input maxLength={500} onChange={(event) => setDraft((current) => ({ ...current, amendment_act: event.target.value, amendment_act_title: current.amendment_act_title || event.target.value }))} value={draft.amendment_act} /></label>
            <label className="workspace-field">Official HTTPS source URL<input maxLength={2000} onChange={(event) => setDraft((current) => ({ ...current, source_url: event.target.value }))} placeholder="https://egazette.gov.in/..." type="url" value={draft.source_url} /></label>
            {RECORD_FIELDS.map(([field, label]) => <label className="workspace-field" key={field}>{label}<input maxLength={field.includes('url') ? 2000 : field.includes('hash') ? 128 : 500} onChange={(event) => setDraft((current) => ({ ...current, [field]: event.target.value }))} type={field.includes('url') ? 'url' : 'text'} value={draft[field] ?? ''} /></label>)}
            {LEGAL_DATE_FIELDS.map((field) => <label className="workspace-field" key={field}>{field.replaceAll('_', ' ')}<input onChange={(event) => setDraft((current) => ({ ...current, [field]: event.target.value }))} type="date" value={draft[field] || ''} /></label>)}
            <label className="workspace-field">Scheduled public release (optional)<input onChange={(event) => setDraft((current) => ({ ...current, scheduled_publication_date: event.target.value }))} type="datetime-local" value={draft.scheduled_publication_date || ''} /></label>
            <label className="workspace-field">Review note<textarea maxLength={4000} onChange={(event) => setDraft((current) => ({ ...current, review_note: event.target.value }))} rows={3} value={draft.review_note} /></label>
          </div>
          <div className="knowledge-term-title"><h4>Statutory text changes</h4><button className="secondary-button" onClick={addSection} type="button">Add provision</button></div>
          {!draft.affected_sections.length && <p>No provisions extracted. Add and verify the complete text before approval.</p>}
          {draft.affected_sections.map((section, index) => <article className="content-card knowledge-result" key={`${section.section_id || section.section_number || 'new'}-${index}`}>
            <div className="knowledge-search-form">
              <label className="workspace-field">Legal section action<select onChange={(event) => updateSection(index, 'section_action', event.target.value)} value={section.section_action || 'amended'}><option value="amended">Amended</option><option value="added">Added</option><option value="replaced">Replaced</option><option value="repealed">Repealed</option></select></label>
              <label className="workspace-field">Section number<input maxLength={80} onChange={(event) => updateSection(index, 'section_number', event.target.value)} value={section.section_number || ''} /></label>
              <label className="workspace-field">Chapter<input maxLength={120} onChange={(event) => updateSection(index, 'chapter', event.target.value)} value={section.chapter || ''} /></label>
              <label className="workspace-field">Section heading<input maxLength={300} onChange={(event) => updateSection(index, 'section_title', event.target.value)} value={section.section_title || ''} /></label>
            </div>
            <DiffPreview previousText={section.previous_text || ''} proposedText={section.proposed_text || ''} />
            <label className="workspace-field">Original statutory wording (preserved)<textarea maxLength={100000} onChange={(event) => updateSection(index, 'original_section_text', event.target.value)} rows={4} value={section.original_section_text ?? ''} /></label>
            <label className="workspace-field">Previous statutory text (leave empty only for a verified new provision)<textarea maxLength={100000} onChange={(event) => updateSection(index, 'previous_text', event.target.value)} rows={6} value={section.previous_text || ''} /></label>
            <label className="workspace-field">Amended statutory text (empty only for repeal)<textarea maxLength={100000} onChange={(event) => updateSection(index, 'proposed_text', event.target.value)} rows={6} value={section.proposed_text || ''} /></label>
            <label className="workspace-field">Change description<input maxLength={2000} onChange={(event) => updateSection(index, 'change_description', event.target.value)} value={section.change_description || ''} /></label>
            <div className="knowledge-search-form">{LEGAL_DATE_FIELDS.map((field) => <label className="workspace-field" key={field}>{field.replaceAll('_', ' ')} (provision-level)<input onChange={(event) => updateSection(index, field, event.target.value)} type="date" value={dateValue(section[field])} /></label>)}</div>
            <button className="knowledge-remove" onClick={() => setDraft((current) => ({ ...current, affected_sections: current.affected_sections.filter((_, sectionIndex) => sectionIndex !== index) }))} type="button">Remove provision</button>
          </article>)}
          <div className="knowledge-search-form legal-review-actions">
            <button className="secondary-button" disabled={saving || selected.verification_status === 'verified'} onClick={saveReviewDraft} type="button">Save review draft</button>
            <button className="secondary-button" disabled={saving || selected.verification_status === 'verified'} onClick={() => runAction('retry-extraction')} type="button">Retry extraction</button>
            <button className="secondary-button" disabled={saving || selected.verification_status === 'verified'} onClick={() => runAction('manual-verification')} type="button">Mark for manual verification</button>
            {selected.verification_status !== 'verified' && <button className="compact-button" disabled={saving} onClick={() => runAction('approve')} type="button">Verify amendment</button>}
            {selected.verification_status === 'verified' && selected.publication_status === 'pending_approval' && <button className="compact-button" disabled={saving} onClick={() => runAction('approve-publication')} type="button">Approve for publication</button>}
            {selected.verification_status === 'verified' && selected.publication_status === 'approved' && <button className="compact-button" disabled={saving} onClick={() => runAction('publish')} type="button">Publish verified amendment</button>}
          </div>
          <label className="workspace-field">Rejection reason<input maxLength={2000} onChange={(event) => setRejectionReason(event.target.value)} value={rejectionReason} /></label>
          <button className="knowledge-remove" disabled={saving} onClick={rejectCandidate} type="button">{selected.verification_status === 'verified' && selected.publication_status !== 'pending_approval' ? 'Withdraw publication approval' : 'Reject candidate'}</button>
          <p className="privacy-note">Verification and public publication are separate administrator actions. Unknown legal dates remain empty. Each published version preserves the original wording and takes effect only on its explicit provision-level effective_from date. Bill, assent, Gazette publication, and commencement dates are recorded separately.</p>
        </section>}

        <section className="content-card knowledge-panel">
          <span className="eyebrow">IMPORT AND MONITOR RUNS</span><h3>Recent job history</h3>
          {runs.length ? <div className="knowledge-results">{runs.map((run) => <article className="content-card knowledge-result" key={run.id || `${run.source_name}-${run.started_at}`}><h4>{run.source_name} · {run.status}</h4><p>Started {String(run.started_at || '').slice(0, 19).replace('T', ' ')} · scanned {run.records_scanned ?? 0} · candidates {run.changes_detected ?? 0}</p>{run.message && <p>{run.message}</p>}{run.errors?.length > 0 && <p className="workspace-alert workspace-error">{run.errors.join('; ')}</p>}</article>)}</div> : <p>No runs have been recorded.</p>}
        </section>
      </>}
    </div>
  )
}
