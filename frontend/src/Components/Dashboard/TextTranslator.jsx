import { useState } from 'react'
import { authRequest } from '../../Auth/authApi.js'
import './textTranslator.css'

const MAX_TEXT_LENGTH = 1000

const languageNames = {
  en: 'English',
  hi: 'Hindi',
}

export default function TextTranslator({ onUseTranslation, className = '' }) {
  const [text, setText] = useState('')
  const [source, setSource] = useState('auto')
  const [target, setTarget] = useState('en')
  const [translation, setTranslation] = useState(null)
  const [confirmNonSensitive, setConfirmNonSensitive] = useState(false)
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')

  function updateText(value) {
    setText(value)
    setTranslation(null)
    setConfirmNonSensitive(false)
    setError('')
    setNotice('')
  }

  function swapLanguages() {
    if (source === 'auto') return
    setSource(target)
    setTarget(source)
    setTranslation(null)
    setError('')
    setNotice('')
  }

  async function translate(event) {
    event.preventDefault()
    if (!text.trim()) {
      setError('Enter text to translate.')
      return
    }
    if (!confirmNonSensitive) {
      setError('Confirm that this text contains no confidential or personal case information.')
      return
    }

    setLoading(true)
    setError('')
    setNotice('')
    setTranslation(null)
    try {
      const result = await authRequest('/api/translate', {
        method: 'POST',
        body: JSON.stringify({
          text: text.trim(),
          source,
          target,
          confirm_non_sensitive: confirmNonSensitive,
        }),
      })
      if (typeof result.translatedText !== 'string' || !result.translatedText.trim()) {
        throw new Error('The translation service returned an empty result. Try again.')
      }
      setTranslation({
        originalText: text.trim(),
        translatedText: result.translatedText,
        source: result.source,
        target: result.target,
        detectedLanguage: result.detectedLanguage,
      })
    } catch (requestError) {
      setError(requestError.message)
    } finally {
      setLoading(false)
    }
  }

  async function copyTranslation() {
    try {
      await navigator.clipboard.writeText(translation.translatedText)
      setNotice('Translation copied.')
      setError('')
    } catch {
      setError('Clipboard access is unavailable in this browser.')
    }
  }

  function useTranslation() {
    onUseTranslation(translation.translatedText)
    setNotice('Translation selected. Your original text is unchanged.')
    setError('')
  }

  const sourceLabel = languageNames[source] || 'Auto detect'

  return (
    <div className={`text-translator ${className}`.trim()}>
      <div className="content-card translator-panel">
        <div className="translator-heading">
          <div>
            <span className="eyebrow">HINDI ↔ ENGLISH</span>
            <h3>Translate short text</h3>
            <p>Keep the original and translation separate. Nothing is saved to your case records.</p>
          </div>
        </div>

        <form onSubmit={translate}>
          <div className="translator-language-row">
            <label className="workspace-field">
              Translate from
              <select disabled={loading} onChange={(event) => { setSource(event.target.value); setTranslation(null); setError('') }} value={source}>
                <option value="auto">Auto detect</option>
                <option disabled={target === 'en'} value="en">English</option>
                <option disabled={target === 'hi'} value="hi">Hindi</option>
              </select>
            </label>
            <button
              aria-label="Swap languages"
              className="secondary-button translator-swap"
              disabled={loading || source === 'auto'}
              onClick={swapLanguages}
              type="button"
            >
              Swap languages ⇄
            </button>
            <label className="workspace-field">
              Translate to
              <select disabled={loading} onChange={(event) => { setTarget(event.target.value); setTranslation(null); setError('') }} value={target}>
                <option disabled={source === 'en'} value="en">English</option>
                <option disabled={source === 'hi'} value="hi">Hindi</option>
              </select>
            </label>
          </div>

          <label className="workspace-field translator-text-field">
            Original text
            <textarea
              disabled={loading}
              maxLength={MAX_TEXT_LENGTH}
              onChange={(event) => updateText(event.target.value)}
              placeholder={source === 'hi' ? 'हिंदी में छोटा पाठ लिखें या चिपकाएँ…' : source === 'en' ? 'Enter or paste short English text…' : 'Enter or paste short Hindi or English text…'}
              value={text}
            />
          </label>

          <div className="translator-submit-row">
            <small>{text.length}/{MAX_TEXT_LENGTH} characters</small>
            <button className="compact-button" disabled={loading || !text.trim() || !confirmNonSensitive} type="submit">
              {loading ? 'Translating…' : 'Translate'}
            </button>
          </div>

          <label className="knowledge-consent translator-consent">
            <input checked={confirmNonSensitive} disabled={loading} onChange={(event) => { setConfirmNonSensitive(event.target.checked); setError('') }} type="checkbox" />
            <span>I confirm this text contains no confidential, privileged, or personal case information. The text will be sent to the configured translation service.</span>
          </label>
        </form>
      </div>

      {error && <p className="workspace-alert workspace-error" role="alert">{error}</p>}
      {notice && <p className="workspace-alert workspace-success" role="status">{notice}</p>}

      {translation && (
        <article className="content-card translator-result" aria-live="polite">
          <div className="translator-result-heading">
            <div>
              <span className="eyebrow">APPROXIMATE MACHINE TRANSLATION</span>
              <p>{source === 'auto' ? `Detected source: ${languageNames[translation.source] || translation.source}` : `${sourceLabel} to ${languageNames[target]}`}</p>
            </div>
            <div className="translator-result-actions">
              <button className="secondary-button" onClick={copyTranslation} type="button">Copy translation</button>
              {onUseTranslation && <button className="secondary-button" onClick={useTranslation} type="button">Use translation</button>}
            </div>
          </div>
          <div className="translator-comparison">
            <section>
              <h4>Original text</h4>
              <p lang={translation.source}>{translation.originalText}</p>
            </section>
            <section>
              <h4>Translated text</h4>
              <p lang={translation.target}>{translation.translatedText}</p>
            </section>
          </div>
          <p className="translator-note">Review the result carefully. Machine translation is approximate and is not certified or legal advice.</p>
        </article>
      )}
    </div>
  )
}
