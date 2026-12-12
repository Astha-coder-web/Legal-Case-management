import assert from 'node:assert/strict'
import test from 'node:test'
import { createElement } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { createServer } from 'vite'
import { normalizeEnglishEntry } from './dictionaryUtils.js'

let vite
let DictionaryEnglishEntry

test.before(async () => {
  vite = await createServer({
    appType: 'custom',
    logLevel: 'silent',
    server: { middlewareMode: true },
  })
  ;({ default: DictionaryEnglishEntry } = await vite.ssrLoadModule('/src/Components/Dashboard/DictionaryEnglishEntry.jsx'))
})

test.after(async () => {
  await vite?.close()
})

test('React renders normalized definitions for contract, jurisdiction, and agreement', () => {
  const entries = [
    ['contract', 'An agreement between two or more parties, to perform a specific job or work order, often temporary or of fixed duration and usually governed by a written agreement.'],
    ['jurisdiction', 'The power, right, or authority to interpret and apply the law.'],
    ['agreement', 'An understanding between entities to follow a specific course of conduct.'],
  ]

  for (const [word, definition] of entries) {
    const entry = normalizeEnglishEntry({
      word,
      meanings: [{ partOfSpeech: 'noun', definitions: [{ definition }] }],
      source: {
        name: 'Wiktionary',
        url: 'https://en.wiktionary.org/',
        entry_url: `https://en.wiktionary.org/wiki/${word}`,
      },
    }, word)
    const html = renderToStaticMarkup(createElement(DictionaryEnglishEntry, {
      entry,
      copied: false,
      onCopy: () => {},
    }))

    assert.ok(html.includes(`<h3>${word}</h3>`))
    assert.ok(html.includes(definition), `${word} definition should be rendered`)
    assert.match(html, /class="dictionary-meanings"/)
    assert.match(html, /Wiktionary/)
  }
})
