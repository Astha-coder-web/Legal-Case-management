import { useEffect, useState } from 'react'
import { authBlobRequest, authRequest } from '../../Auth/authApi.js'
import './pdfTranslator.css'

const initialLanguages = [
  { language: 'en', name: 'English' },
  { language: 'hi', name: 'Hindi' },
]
const MAX_FILE_BYTES = 15 * 1024 * 1024

function formatBytes(bytes) {
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`
}

function isRtlLanguage(language) {
  return ['ar', 'fa', 'he', 'ur', 'ps', 'yi'].includes(language.split('-')[0].toLowerCase())
}

export default function PdfTranslatorPage() {
  const [languages, setLanguages] = useState(initialLanguages)
  const [languagesReady, setLanguagesReady] = useState(false)
  const [languageError, setLanguageError] = useState('')
  const [languageRetry, setLanguageRetry] = useState(0)
  const [file, setFile] = useState(null)
  const [sourceLanguage, setSourceLanguage] = useState('auto')
  const [targetLanguage, setTargetLanguage] = useState('hi')
  const [consent, setConsent] = useState(false)
  const [dragging, setDragging] = useState(false)
  const [submitting, setSubmitting] = useState(false)
  const [job, setJob] = useState(null)
  const [jobError, setJobError] = useState('')
  const [currentPage, setCurrentPage] = useState(1)
  const [pageText, setPageText] = useState(null)
  const [view, setView] = useState('translated')
  const [fontSize, setFontSize] = useState(16)
  const [downloading, setDownloading] = useState(false)
  const [downloadError, setDownloadError] = useState('')

  useEffect(() => {
    let active = true
    async function loadLanguages() {
      setLanguageError('')
      try {
        const result = await authRequest('/api/translator/languages')
        const targetLanguages = Array.isArray(result.languages)
          ? result.languages.filter((item) => ['en', 'hi'].includes(item.language.toLowerCase()))
          : []
        if (!['en', 'hi'].every((code) => targetLanguages.some((item) => item.language === code))) {
          throw new Error('LibreTranslate must have English and Hindi language models installed.')
        }
        if (active) {
          setLanguages(targetLanguages)
          setLanguagesReady(true)
          setTargetLanguage((current) => targetLanguages.some((item) => item.language === current)
            ? current
            : targetLanguages.some((item) => item.language === 'hi') ? 'hi' : targetLanguages[0].language)
        }
      } catch (requestError) {
        if (active) setLanguageError(requestError.message)
      }
    }
    loadLanguages()
    return () => { active = false }
  }, [languageRetry])

  useEffect(() => {
    if (!job?.job_id) return undefined
    let active = true
    let timer

    async function refreshStatus() {
      try {
        const result = await authRequest(`/api/translator/jobs/${job.job_id}?page=${currentPage}`)
        if (!active) return
        setJob(result)
        setJobError('')
        if (result.page) setPageText(result.page)
        const finished = result.status === 'failed' || result.status === 'completed'
        if (!finished) timer = window.setTimeout(refreshStatus, 1200)
      } catch (requestError) {
        if (active) {
          setJobError(requestError.message)
          timer = window.setTimeout(refreshStatus, 2500)
        }
      }
    }

    refreshStatus()
    return () => {
      active = false
      window.clearTimeout(timer)
    }
  }, [job?.job_id, currentPage])

  function setSelectedFile(nextFile) {
    setJob(null)
    setPageText(null)
    setJobError('')
    setDownloadError('')
    setCurrentPage(1)
    setFile(nextFile || null)
    if (nextFile && nextFile.size > MAX_FILE_BYTES) {
      setJobError('This file is too large. Choose a PDF up to 15 MB.')
    } else if (nextFile && !nextFile.name.toLowerCase().endsWith('.pdf')) {
      setJobError('Choose a PDF file.')
    }
  }

  function handleDrop(event) {
    event.preventDefault()
    setDragging(false)
    setSelectedFile(event.dataTransfer.files?.[0])
  }

  async function submitTranslation(event) {
    event?.preventDefault()
    if (!file || file.size > MAX_FILE_BYTES || !file.name.toLowerCase().endsWith('.pdf')) return
    setSubmitting(true)
    setJob(null)
    setPageText(null)
    setJobError('')
    setDownloadError('')
    setCurrentPage(1)
    const form = new FormData()
    form.append('file', file)
    form.append('source_language', sourceLanguage)
    form.append('target_language', targetLanguage)
    form.append('confirm_external_processing', String(consent))
    try {
      const result = await authRequest('/api/translator/pdf', { method: 'POST', body: form })
      setJob({ job_id: result.job_id, status: result.status, stage: result.status, target_language: targetLanguage })
    } catch (requestError) {
      setJobError(requestError.message)
    } finally {
      setSubmitting(false)
    }
  }

  async function downloadPdf() {
    if (!job?.job_id) return
    setDownloading(true)
    setDownloadError('')
    try {
      const blob = await authBlobRequest(`/api/translator/jobs/${job.job_id}/download`)
      const url = URL.createObjectURL(blob)
      const anchor = document.createElement('a')
      anchor.href = url
      anchor.download = `translated_document_${job.target_language.toLowerCase()}.pdf`
      document.body.append(anchor)
      anchor.click()
      anchor.remove()
      window.setTimeout(() => URL.revokeObjectURL(url), 1000)
    } catch (requestError) {
      setDownloadError(requestError.message)
    } finally {
      setDownloading(false)
    }
  }

  const processing = job?.status === 'queued' || job?.status === 'processing'
  const pageCount = job?.page_count || 0
  const fileValid = Boolean(file && file.size <= MAX_FILE_BYTES && file.name.toLowerCase().endsWith('.pdf'))
  const shownText = view === 'translated' ? pageText?.translated_text : pageText?.original_text

  return (
    <div className="workspace-page pdf-translator-page">
      <div className="page-intro pdf-translator-intro">
        <div>
          <span className="eyebrow">DOCUMENT TRANSLATION</span>
          <h2>Translate Legal Documents</h2>
          <p>Translate an English or Hindi PDF, read each page here, and download the translated document.</p>
        </div>
      </div>

      <section className="content-card pdf-upload-panel" aria-label="Upload a legal document">
        <div className="pdf-panel-heading">
          <div><span className="eyebrow">1 · UPLOAD AND CHOOSE A LANGUAGE</span><h3>Prepare your document</h3></div>
          <span className="pdf-limit">PDF · up to 15 MB · up to 150 pages</span>
        </div>
        <div
          className={`pdf-dropzone${dragging ? ' is-dragging' : ''}${file ? ' has-file' : ''}`}
          onDragEnter={(event) => { event.preventDefault(); setDragging(true) }}
          onDragOver={(event) => event.preventDefault()}
          onDragLeave={(event) => { if (!event.currentTarget.contains(event.relatedTarget)) setDragging(false) }}
          onDrop={handleDrop}
        >
          <input
            accept="application/pdf,.pdf"
            aria-label="Select an English or Hindi PDF"
            id="pdf-translation-file"
            onChange={(event) => setSelectedFile(event.target.files?.[0])}
            type="file"
          />
          <label htmlFor="pdf-translation-file">
            <span className="pdf-upload-icon" aria-hidden="true">↑</span>
            <strong>{file?.name || 'Drop an English or Hindi PDF here'}</strong>
            <span>{file ? `${formatBytes(file.size)} · Select a different file` : 'or browse your files'}</span>
          </label>
        </div>

        <div className="pdf-language-fields">
          <label className="workspace-field">Source language
            <select
              aria-label="Source language"
              onChange={(event) => {
                const nextSource = event.target.value
                setSourceLanguage(nextSource)
                if (nextSource !== 'auto' && nextSource === targetLanguage) {
                  setTargetLanguage(nextSource === 'en' ? 'hi' : 'en')
                }
              }}
              value={sourceLanguage}
            >
              <option value="auto">Auto detect</option>
              <option value="en">English</option>
              <option value="hi">Hindi</option>
            </select>
          </label>
          <span className="pdf-language-arrow" aria-hidden="true">→</span>
          <label className="workspace-field">Translate into
            <select onChange={(event) => setTargetLanguage(event.target.value)} value={targetLanguage}>
              {languages.map((item) => (
                <option disabled={sourceLanguage !== 'auto' && item.language === sourceLanguage} key={item.language} value={item.language}>
                  {item.name}
                </option>
              ))}
            </select>
          </label>
        </div>

        {languageError && (
          <div className="pdf-inline-error" role="alert">
            <span>{languageError}</span>
            <button className="secondary-button" onClick={() => { setLanguagesReady(false); setLanguageRetry((count) => count + 1) }} type="button">Retry</button>
          </div>
        )}
        {jobError && <p className="pdf-inline-error" role="alert">{jobError}</p>}
        <label className="pdf-consent">
          <input checked={consent} onChange={(event) => setConsent(event.target.checked)} type="checkbox" />
          <span>I am authorized to send this document to our configured self-hosted LibreTranslate service for processing. I will not upload privileged or confidential client information without permission.</span>
        </label>
        <div className="pdf-submit-row">
          <p>Uploaded files are handled as temporary request files; results stay in server memory and expire after one hour. Refreshing this page clears your reader session.</p>
          <button className="compact-button" disabled={!fileValid || !consent || !languagesReady || submitting || processing} onClick={submitTranslation} type="button">
            {submitting ? 'Uploading…' : processing ? 'Translating…' : job?.status === 'failed' ? 'Retry translation' : 'Translate PDF'}
          </button>
        </div>
      </section>

      {(processing || job?.status === 'failed') && (
        <section className="content-card pdf-progress-panel" aria-live="polite">
          {processing ? <>
            <span className="pdf-progress-spinner" aria-hidden="true" />
            <div className="pdf-progress-copy">
              <strong>{job.stage === 'extracting' ? 'Reading PDF pages…' : job.stage === 'reading' ? 'Preparing the page reader…' : 'Translating your document…'}</strong>
              <span>{job.stage === 'extracting' ? 'Checking the document and extracting page text' : 'LibreTranslate is processing the PDF'}</span>
            </div>
          </> : <div><strong>Translation failed</strong><p>{job.error || jobError || 'Try the translation again.'}</p></div>}
        </section>
      )}

      {job?.status === 'completed' && pageText && (
        <section className="pdf-reader-section" aria-label="Translated document reader">
          <p className="pdf-success-note" role="status">Translation complete. Review the pages below or download the translated PDF.</p>
          <div className="pdf-reader-heading">
            <div><span className="eyebrow">2 · READ YOUR DOCUMENT</span><h3>Document reader</h3><p>{languages.find((item) => item.language === job.target_language)?.name || job.target_language}</p></div>
            {job.pdf_ready ? <button className="compact-button pdf-download-button" disabled={downloading} onClick={downloadPdf} type="button">{downloading ? 'Preparing download…' : 'Download Translated PDF ↓'}</button> : <span className="pdf-download-pending">PDF download is unavailable</span>}
          </div>
          {job.pdf_error && <p className="pdf-inline-error" role="alert">{job.pdf_error}</p>}
          {downloadError && <p className="pdf-inline-error" role="alert">{downloadError}</p>}
          {jobError && <p className="pdf-inline-error" role="alert">{jobError}</p>}
          <div className="content-card pdf-reader-card">
            <div className="pdf-reader-toolbar">
              <div className="pdf-view-toggle" role="group" aria-label="Document text view">
                <button aria-pressed={view === 'original'} className={view === 'original' ? 'is-active' : ''} onClick={() => setView('original')} type="button">Original {job.source_language === 'auto' ? 'document' : languages.find((item) => item.language === job.source_language)?.name}</button>
                <button aria-pressed={view === 'translated'} className={view === 'translated' ? 'is-active' : ''} onClick={() => setView('translated')} type="button">Translated Document</button>
              </div>
              <div className="pdf-font-controls" aria-label="Reader text size">
                <button aria-label="Decrease text size" disabled={fontSize <= 13} onClick={() => setFontSize((size) => Math.max(13, size - 1))} type="button">A−</button>
                <span>{fontSize}px</span>
                <button aria-label="Increase text size" disabled={fontSize >= 24} onClick={() => setFontSize((size) => Math.min(24, size + 1))} type="button">A+</button>
              </div>
            </div>
            <div className="pdf-page-label"><span>Page {currentPage} of {pageCount}</span><span>Page from uploaded PDF</span></div>
            <article className="pdf-reader-paper" lang={view === 'translated' ? job.target_language : (job.source_language === 'auto' ? undefined : job.source_language)} dir={view === 'translated' && isRtlLanguage(job.target_language) ? 'rtl' : 'ltr'}>
              <div className="pdf-reader-text" style={{ fontSize: `${fontSize}px` }}>{shownText || 'This page contains no selectable text.'}</div>
            </article>
            <div className="pdf-page-navigation">
              <button className="secondary-button" disabled={currentPage <= 1} onClick={() => setCurrentPage((number) => Math.max(1, number - 1))} type="button">← Previous page</button>
              <span>Page {currentPage} / {pageCount}</span>
              <button className="secondary-button" disabled={currentPage >= pageCount} onClick={() => setCurrentPage((number) => Math.min(pageCount, number + 1))} type="button">Next page →</button>
            </div>
          </div>
          <p className="pdf-legal-note">Machine translation can change legal meaning. Check important names, dates, amounts, sections, and citations against the English original. This is not a certified translation or legal advice.</p>
        </section>
      )}
    </div>
  )
}
