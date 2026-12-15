import assert from 'node:assert/strict'
import test from 'node:test'
import {
  consumeCourtDirectoryReturnState,
  COURT_DIRECTORY_RETURN_KEY,
  COURT_REGIONS,
  COURT_STATES,
  HIGH_COURT_SERVICES_URL,
  INDIAN_HIGH_COURTS,
  filterIndianHighCourts,
  getCourtServiceLinks,
  saveCourtDirectoryReturnState,
} from './indianHighCourts.js'

test('directory includes all 25 distinct High Courts', () => {
  assert.equal(INDIAN_HIGH_COURTS.length, 25)
  assert.equal(new Set(INDIAN_HIGH_COURTS.map(({ id }) => id)).size, 25)
  assert.deepEqual(filterIndianHighCourts(INDIAN_HIGH_COURTS).map(({ id }) => id), INDIAN_HIGH_COURTS.map(({ id }) => id))
})

test('search matches court names, states, cities, benches, and aliases', () => {
  assert.deepEqual(filterIndianHighCourts(INDIAN_HIGH_COURTS, 'bombay').map(({ id }) => id), ['bombay'])
  assert.deepEqual(filterIndianHighCourts(INDIAN_HIGH_COURTS, 'Goa').map(({ id }) => id), ['bombay'])
  assert.deepEqual(filterIndianHighCourts(INDIAN_HIGH_COURTS, 'Kalaburagi').map(({ id }) => id), ['karnataka'])
  assert.deepEqual(filterIndianHighCourts(INDIAN_HIGH_COURTS, 'Uttar Pradesh Lucknow').map(({ id }) => id), ['allahabad'])
  assert.deepEqual(filterIndianHighCourts(INDIAN_HIGH_COURTS, 'no matching court').map(({ id }) => id), [])
})

test('region and state filters combine correctly', () => {
  assert.deepEqual(
    filterIndianHighCourts(INDIAN_HIGH_COURTS, '', 'northeast').map(({ id }) => id),
    ['gauhati', 'manipur', 'meghalaya', 'sikkim', 'tripura'],
  )
  assert.deepEqual(filterIndianHighCourts(INDIAN_HIGH_COURTS, '', 'state', 'Chandigarh').map(({ id }) => id), ['punjab-haryana'])
  assert.deepEqual(filterIndianHighCourts(INDIAN_HIGH_COURTS, 'goa', 'state', 'Goa').map(({ id }) => id), ['bombay'])
  assert.deepEqual(filterIndianHighCourts(INDIAN_HIGH_COURTS, 'Delhi', 'state', 'Gujarat'), [])
  assert.deepEqual(COURT_REGIONS.map(({ id }) => id), ['all', 'state', 'north', 'south', 'east', 'west', 'central', 'northeast'])
  assert.ok(COURT_STATES.includes('Puducherry'))
})

test('every court exposes five service categories and unavailable boards are explicit', () => {
  for (const court of INDIAN_HIGH_COURTS) {
    const services = getCourtServiceLinks(court)
    assert.deepEqual(services.map(({ id }) => id), ['live-board', 'cause-list', 'case-status', 'orders-judgments', 'official-website'])
    assert.equal(services[1].links[0].url, HIGH_COURT_SERVICES_URL)
    assert.equal(services[2].links[0].url, HIGH_COURT_SERVICES_URL)
    assert.equal(services[3].links[0].url, HIGH_COURT_SERVICES_URL)
    assert.equal(services[4].links[0].url, court.officialWebsite)
  }
  assert.deepEqual(getCourtServiceLinks(INDIAN_HIGH_COURTS.find(({ id }) => id === 'kerala'))[0].links, [])
})

test('directory destinations use official court and eCourts hosts', () => {
  const allowedHosts = new Set([new URL(HIGH_COURT_SERVICES_URL).hostname])
  for (const court of INDIAN_HIGH_COURTS) {
    allowedHosts.add(new URL(court.officialWebsite).hostname)
    for (const { url } of court.liveBoards) allowedHosts.add(new URL(url).hostname)
  }

  for (const court of INDIAN_HIGH_COURTS) {
    for (const service of getCourtServiceLinks(court)) {
      for (const link of service.links) {
        const destination = new URL(link.url)
        assert.equal(destination.protocol, 'https:')
        assert.ok(destination.hostname.endsWith('.in'))
        assert.ok(allowedHosts.has(destination.hostname), destination.hostname + ' is not an approved court or eCourts host')
      }
    }
  }
})

test('court return state stores and restores scroll position once for the same URL', () => {
  const values = new Map()
  const storage = {
    getItem: (key) => values.get(key) || null,
    setItem: (key, value) => values.set(key, value),
    removeItem: (key) => values.delete(key),
  }
  const url = '/dashboard/knowledge?hub=courts&courtRegion=central&courtQuery=Madhya+Pradesh&court=madhya-pradesh'

  saveCourtDirectoryReturnState(storage, url, 742)
  assert.ok(values.has(COURT_DIRECTORY_RETURN_KEY))
  assert.deepEqual(consumeCourtDirectoryReturnState(storage, url), { url, scrollY: 742 })
  assert.equal(consumeCourtDirectoryReturnState(storage, url), null)

  saveCourtDirectoryReturnState(storage, url, 900)
  assert.equal(consumeCourtDirectoryReturnState(storage, '/dashboard/knowledge?hub=courts'), null)
  assert.equal(values.has(COURT_DIRECTORY_RETURN_KEY), false)
})

test('rendered court links use same-tab navigation and URL state restores the selected board', async () => {
  const { default: React } = await import('react')
  const { renderToStaticMarkup } = await import('react-dom/server')
  const { MemoryRouter } = await import('react-router-dom')
  const { createServer } = await import('vite')
  const vite = await createServer({
    appType: 'custom',
    logLevel: 'silent',
    server: { middlewareMode: true },
  })

  try {
    const { default: IndianCourtDirectory } = await vite.ssrLoadModule('/src/Components/Dashboard/IndianCourtDirectory.jsx')
    const initialEntries = ['/dashboard/knowledge?hub=courts&courtRegion=central&courtQuery=Madhya+Pradesh&court=madhya-pradesh']
    const markup = renderToStaticMarkup(React.createElement(MemoryRouter, { initialEntries }, React.createElement(IndianCourtDirectory)))
    const anchorCount = (markup.match(/<a\b/g) || []).length
    const newTabCount = (markup.match(/target="_blank"/g) || []).length

    assert.ok(anchorCount > 0)
    assert.equal(newTabCount, 0)
    assert.match(markup, /value="Madhya Pradesh"/)
    assert.match(markup, /class="content-card court-card is-selected"/)
    assert.match(markup, /href="https:\/\/www\.mphc\.gov\.in\/display-board"/)
  } finally {
    await vite.close()
  }
})

test('Knowledge Hub restores its active Live Court Boards tab from the URL', async () => {
  const { default: React } = await import('react')
  const { renderToStaticMarkup } = await import('react-dom/server')
  const { MemoryRouter } = await import('react-router-dom')
  const { createServer } = await import('vite')
  const vite = await createServer({ appType: 'custom', logLevel: 'silent', server: { middlewareMode: true } })

  try {
    const { default: KnowledgeHubPage } = await vite.ssrLoadModule('/src/Components/Dashboard/KnowledgeHubPage.jsx')
    const markup = renderToStaticMarkup(React.createElement(
      MemoryRouter,
      { initialEntries: ['/dashboard/knowledge?hub=courts&courtRegion=central'] },
      React.createElement(KnowledgeHubPage),
    ))
    assert.match(markup, /aria-selected="true"[^>]*>Live Court Boards<\/button>/)
    assert.match(markup, /aria-label="Indian Court Directory"/)
  } finally {
    await vite.close()
  }
})
