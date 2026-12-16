import { useEffect, useState } from 'react'
import { authRequest } from '../../Auth/authApi.js'

let dictionaryLanguageCache = null
let dictionaryLanguageRequest = null

function loadDictionaryLanguages() {
  if (dictionaryLanguageCache) return Promise.resolve(dictionaryLanguageCache)
  if (!dictionaryLanguageRequest) {
    dictionaryLanguageRequest = authRequest('/api/dictionary/english/translations/languages')
      .then((response) => {
        if (!Array.isArray(response.languages)) throw new Error('The dictionary service returned an invalid language list.')
        dictionaryLanguageCache = response.languages.filter((item) => item && item.language && item.name)
        return dictionaryLanguageCache
      })
      .finally(() => { dictionaryLanguageRequest = null })
  }
  return dictionaryLanguageRequest
}

export default function DictionaryEnglishEntry({ entry, copied, onCopy }) {
  const [isSpeaking, setIsSpeaking] = useState(false)
  const [failedAudioUrls, setFailedAudioUrls] = useState([])
  const [speechError, setSpeechError] = useState('')
  const [selectedLanguage, setSelectedLanguage] = useState('en')
  const [translatedMeanings, setTranslatedMeanings] = useState({})
  const [translationLoading, setTranslationLoading] = useState(false)
  const [translationError, setTranslationError] = useState('')
  const [dictionaryLanguages, setDictionaryLanguages] = useState([])
  const [languagesLoading, setLanguagesLoading] = useState(true)
  const [languageError, setLanguageError] = useState('')
  const audioItems = entry.phonetics?.filter((item) => item.audio) || []
  const playableAudioItems = audioItems.filter((item) => !failedAudioUrls.includes(item.audio))
  const displayedMeanings = selectedLanguage === 'en'
    ? entry.meanings
    : translatedMeanings[selectedLanguage] || entry.meanings
  const definitionText = displayedMeanings
    .flatMap((meaning) => meaning.definitions.map((definition) => definition.definition))
    .join('\n')

  useEffect(() => {
    let active = true
    loadDictionaryLanguages()
      .then((languages) => { if (active) setDictionaryLanguages(languages) })
      .catch((error) => { if (active) setLanguageError(error.message) })
      .finally(() => { if (active) setLanguagesLoading(false) })
    return () => {
      active = false
      if (typeof window !== 'undefined') window.speechSynthesis?.cancel()
    }
  }, [])

  function speakWord() {
    if (typeof window === 'undefined' || !window.speechSynthesis || !window.SpeechSynthesisUtterance) {
      setSpeechError('Device speech is not available in this browser.')
      return
    }

    const speech = window.speechSynthesis
    if (speech.speaking) {
      speech.cancel()
      setIsSpeaking(false)
      return
    }

    setSpeechError('')
    const utterance = new window.SpeechSynthesisUtterance(entry.word)
    utterance.lang = 'en-US'
    utterance.onstart = () => setIsSpeaking(true)
    utterance.onend = () => setIsSpeaking(false)
    utterance.onerror = () => {
      setIsSpeaking(false)
      setSpeechError('Could not play the word with device speech.')
    }
    speech.cancel()
    speech.speak(utterance)
  }

  async function selectMeaningLanguage(event) {
    const targetLanguage = event.target.value
    setTranslationError('')
    setSelectedLanguage(targetLanguage)
    if (targetLanguage === 'en' || translatedMeanings[targetLanguage]) return

    setTranslationLoading(true)
    try {
      const response = await authRequest(`/api/dictionary/english/${encodeURIComponent(entry.word)}/translation`, {
        method: 'POST',
        body: JSON.stringify({ target_language: targetLanguage }),
      })
      if (!Array.isArray(response.meanings) || !response.meanings.length) {
        throw new Error('The translation service returned no translated definitions.')
      }
      setTranslatedMeanings((current) => ({ ...current, [targetLanguage]: response.meanings }))
    } catch (error) {
      setSelectedLanguage('en')
      setTranslationError(error.message)
    } finally {
      setTranslationLoading(false)
    }
  }

  return (
    <article className="content-card dictionary-word-card">
      <header className="dictionary-word-heading">
        <div>
          <span className="eyebrow">ENGLISH ENTRY</span>
          <h3>{entry.word}</h3>
          {entry.phonetic && <span className="dictionary-phonetic">{entry.phonetic}</span>}
        </div>
        <button className="secondary-button" disabled={translationLoading} onClick={() => onCopy(definitionText)} type="button">
          {copied ? 'Copied' : 'Copy definitions'}
        </button>
      </header>
      <div aria-busy={translationLoading} className="dictionary-translation-controls">
        {languagesLoading && <span role="status">Checking available languages...</span>}
        <label className="workspace-field">
          Meaning language
          <select aria-label="Meaning language" disabled={languagesLoading || translationLoading} onChange={selectMeaningLanguage} value={selectedLanguage}>
            <option value="en">English</option>
            {dictionaryLanguages.map(({ language, name }) => <option key={language} value={language}>{name}</option>)}
          </select>
        </label>
        {translationLoading && <span role="status">Translating definitions…</span>}
      </div>
      {languageError && <p className="workspace-alert workspace-error" role="alert">{languageError}</p>}
      {!languagesLoading && !languageError && dictionaryLanguages.length === 0 && <p className="dictionary-translation-note">No other languages are currently available.</p>}
      {translationError && <p className="workspace-alert workspace-error" role="alert">{translationError}</p>}
      <div className="dictionary-audio-list">
        {playableAudioItems.map((item, index) => <div key={`${item.audio}-${index}`}>
          {item.text && <span>{item.text}</span>}
          <audio
            aria-label={`Recorded pronunciation ${index + 1}`}
            controls
            onError={() => setFailedAudioUrls((urls) => urls.includes(item.audio) ? urls : [...urls, item.audio])}
            onLoadedMetadata={(event) => {
              if (event.currentTarget.duration === 0) {
                setFailedAudioUrls((urls) => urls.includes(item.audio) ? urls : [...urls, item.audio])
              }
            }}
            preload="metadata"
            src={item.audio}
          />
        </div>)}
        <div className="dictionary-speech-fallback">
          <span>{playableAudioItems.length ? 'Or use device voice' : 'Device voice pronunciation'}</span>
          <button aria-pressed={isSpeaking} className="secondary-button" onClick={speakWord} type="button">
            {isSpeaking ? 'Stop speaking' : 'Speak word'}
          </button>
        </div>
        {failedAudioUrls.length > 0 && <span className="dictionary-audio-error" role="status">A recorded pronunciation could not be loaded. Try device voice.</span>}
      </div>
      {speechError && <p className="workspace-alert workspace-error" role="status">{speechError}</p>}
      {entry.origin && <p className="dictionary-origin"><strong>Origin</strong> {entry.origin}</p>}
      {translationLoading
        ? <p className="dictionary-translation-loading" role="status">Translating definitions…</p>
        : <div className="dictionary-meanings" lang={selectedLanguage} dir={['ar', 'ur'].includes(selectedLanguage) ? 'rtl' : 'ltr'}>{displayedMeanings.map((meaning, index) => <section className="dictionary-meaning" key={`${meaning.part_of_speech}-${index}`}>
        <span className="knowledge-badge">{meaning.part_of_speech || 'Meaning'}</span>
        <ol>{meaning.definitions.map((definition, definitionIndex) => <li key={`${definition.definition}-${definitionIndex}`}>
          <p>{definition.definition}</p>
          {definition.example && <blockquote>{definition.example}</blockquote>}
          {(definition.synonyms.length > 0 || definition.antonyms.length > 0) && <div className="dictionary-word-relations">
            {definition.synonyms.length > 0 && <span><strong>Synonyms:</strong> {definition.synonyms.join(', ')}</span>}
            {definition.antonyms.length > 0 && <span><strong>Antonyms:</strong> {definition.antonyms.join(', ')}</span>}
          </div>}
        </li>)}</ol>
      </section>)}</div>}
      {selectedLanguage !== 'en' && translatedMeanings[selectedLanguage] && <>
        <p className="dictionary-translation-note">Machine translation is approximate. Review important meanings against the English original.</p>
        <details className="dictionary-original-meaning">
          <summary>Show English original</summary>
          <ol>{entry.meanings.flatMap((meaning) => meaning.definitions.map((definition) => <li key={definition.definition}>{definition.definition}</li>))}</ol>
        </details>
      </>}
      <p className="dictionary-attribution">
        Source: <a href={entry.source.url} rel="noreferrer" target="_blank">{entry.source.name}</a>
        {' · '}<a href={entry.source.entry_url} rel="noreferrer" target="_blank">View source entry</a>
        {entry.source.license && <>{' · '}License: <a href={entry.source.license.url} rel="noreferrer" target="_blank">{entry.source.license.name}</a></>}
        {entry.cached && <span>{' · '}Cached for up to 7 days</span>}
      </p>
    </article>
  )
}
