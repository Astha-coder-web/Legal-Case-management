import assert from 'node:assert/strict'
import test from 'node:test'
import { normalizeEnglishEntry } from './dictionaryUtils.js'

test('normalizes a searched word into definitions the dictionary card can render', () => {
  const entry = normalizeEnglishEntry({
    word: 'justice',
    meanings: [{
      partOfSpeech: 'noun',
      definitions: [{ definition: 'The quality of being fair and reasonable.' }],
    }],
  }, 'justice')

  assert.equal(entry.word, 'justice')
  assert.equal(entry.meanings[0].part_of_speech, 'noun')
  assert.equal(entry.meanings[0].definitions[0].definition, 'The quality of being fair and reasonable.')
  assert.deepEqual(entry.meanings[0].definitions[0].synonyms, [])
  assert.match(entry.source.entry_url, /\/justice$/)
})

test('normalizes the legacy meaning map returned by older dictionary providers', () => {
  const entry = normalizeEnglishEntry({
    word: 'appeal',
    meaning: { noun: [{ definition: 'An earnest request for help.' }] },
  }, 'appeal')

  assert.equal(entry.meanings[0].part_of_speech, 'noun')
  assert.equal(entry.meanings[0].definitions[0].definition, 'An earnest request for help.')
})

test('reports a clear error when the provider returns no definition', () => {
  assert.throws(
    () => normalizeEnglishEntry({ word: 'unknown' }, 'unknown'),
    /No definition was returned for “unknown”\./,
  )
})
