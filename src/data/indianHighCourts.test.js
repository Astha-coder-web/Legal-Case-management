import assert from 'node:assert/strict'
import test from 'node:test'
import {
  COURT_REGIONS,
  COURT_STATES,
  EXTERNAL_LINK_ATTRIBUTES,
  HIGH_COURT_SERVICES_URL,
  INDIAN_HIGH_COURTS,
  filterIndianHighCourts,
  getCourtServiceLinks,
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

test('directory destinations use court/eCourts hosts and safe new-tab attributes', () => {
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

  assert.deepEqual(EXTERNAL_LINK_ATTRIBUTES, { target: '_blank', rel: 'noopener noreferrer' })
})

test('rendered court directory links open in a safe new browser tab', async () => {
  const { default: React } = await import('react')
  const { renderToStaticMarkup } = await import('react-dom/server')
  const { createServer } = await import('vite')
  const vite = await createServer({
    appType: 'custom',
    logLevel: 'silent',
    server: { middlewareMode: true },
  })

  try {
    const { default: IndianCourtDirectory } = await vite.ssrLoadModule('/src/Components/Dashboard/IndianCourtDirectory.jsx')
    const markup = renderToStaticMarkup(React.createElement(IndianCourtDirectory))
    const anchorCount = (markup.match(/<a\b/g) || []).length
    const newTabCount = (markup.match(/target="_blank"/g) || []).length
    const safeRelCount = (markup.match(/rel="noopener noreferrer"/g) || []).length

    assert.ok(anchorCount > 0)
    assert.equal(newTabCount, anchorCount)
    assert.equal(safeRelCount, anchorCount)
  } finally {
    await vite.close()
  }
})
