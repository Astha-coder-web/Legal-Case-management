export function normalizeEnglishEntry(response, searchedWord) {
  const rawMeanings = response?.meanings ?? response?.meaning ?? []
  const meaningEntries = Array.isArray(rawMeanings)
    ? rawMeanings
    : Object.entries(rawMeanings).map(([partOfSpeech, definitions]) => ({ partOfSpeech, definitions }))
  const meanings = meaningEntries.flatMap((meaning) => {
    if (!meaning || typeof meaning !== 'object') return []
    const rawDefinitions = Array.isArray(meaning.definitions)
      ? meaning.definitions
      : typeof meaning.definition === 'string'
        ? [meaning]
        : []
    const definitions = rawDefinitions.flatMap((definition) => {
      const text = typeof definition === 'string' ? definition : definition?.definition
      if (typeof text !== 'string' || !text.trim()) return []
      return [{
        definition: text.trim(),
        example: typeof definition.example === 'string' ? definition.example : '',
        synonyms: Array.isArray(definition.synonyms) ? definition.synonyms.filter((item) => typeof item === 'string') : [],
        antonyms: Array.isArray(definition.antonyms) ? definition.antonyms.filter((item) => typeof item === 'string') : [],
      }]
    })
    return definitions.length ? [{
      part_of_speech: meaning.part_of_speech || meaning.partOfSpeech || '',
      definitions,
    }] : []
  })

  if (!meanings.length) {
    throw new Error(`No definition was returned for “${searchedWord}”. Try another spelling or use the Indian Legal tab.`)
  }

  const phonetics = Array.isArray(response?.phonetics) ? response.phonetics : []
  const source = response?.source || {}
  const encodedWord = encodeURIComponent(response?.word || searchedWord)
  return {
    ...response,
    word: response?.word || searchedWord,
    phonetic: response?.phonetic || phonetics.find((item) => typeof item?.text === 'string' && item.text)?.text || '',
    phonetics: phonetics.filter((item) => item && typeof item === 'object'),
    origin: typeof response?.origin === 'string' ? response.origin : '',
    meanings,
    source: {
      name: source.name || 'Free Dictionary API',
      url: source.url || 'https://dictionaryapi.dev/',
      entry_url: source.entry_url || `https://api.dictionaryapi.dev/api/v2/entries/en/${encodedWord}`,
      license: source.license || null,
    },
  }
}
