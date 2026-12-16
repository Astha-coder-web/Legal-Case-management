export const HIGH_COURT_SERVICES_URL = 'https://hcservices.ecourts.gov.in/ecourtindiaHC/'

export const COURT_DIRECTORY_SOURCES = {
  courtList: 'https://ecommitteesci.gov.in/high-courts/',
  seatsAndJurisdiction: 'https://www.sci.gov.in/jurisdiction/',
  courtServices: HIGH_COURT_SERVICES_URL,
}

export const COURT_REGIONS = [
  { id: 'all', label: 'All Courts' },
  { id: 'state', label: 'State' },
  { id: 'north', label: 'North India' },
  { id: 'south', label: 'South India' },
  { id: 'east', label: 'East India' },
  { id: 'west', label: 'West India' },
  { id: 'central', label: 'Central India' },
  { id: 'northeast', label: 'Northeast India' },
]

const highCourt = (id, name, states, region, officialWebsite, principalSeat, benches = [], liveBoards = [], aliases = []) => ({
  id,
  name,
  states,
  region,
  officialWebsite,
  principalSeat,
  benches,
  liveBoards,
  aliases,
})

export const INDIAN_HIGH_COURTS = [
  highCourt('allahabad', 'Allahabad High Court', ['Uttar Pradesh'], 'north', 'https://allahabadhighcourt.in/', 'Prayagraj', ['Lucknow'], [
    { label: 'Prayagraj', url: 'https://courtview.allahabadhighcourt.in/courtview/CourtViewAllahabad.do' },
    { label: 'Lucknow Bench', url: 'https://courtview2.allahabadhighcourt.in/courtview/CourtViewLucknow.do' },
  ], ['High Court of Judicature at Allahabad', 'Allahabad', 'Prayagraj']),
  highCourt('andhra-pradesh', 'Andhra Pradesh High Court', ['Andhra Pradesh'], 'south', 'https://aphc.gov.in/', 'Amaravati', [], [
    { label: 'Display Board', url: 'https://aphc.gov.in/Hcdbs/displayboard.jsp' },
  ], ['AP High Court', 'Amravati']),
  highCourt('bombay', 'Bombay High Court', ['Maharashtra', 'Goa', 'Dadra and Nagar Haveli and Daman and Diu'], 'west', 'https://bombayhighcourt.gov.in/bhc/', 'Mumbai', ['Panaji (Goa)', 'Aurangabad (Chhatrapati Sambhajinagar)', 'Nagpur', 'Kolhapur'], [
    { label: 'Display Board', url: 'https://bombayhighcourt.gov.in/bhc/displayboard' },
  ], ['High Court of Bombay', 'Bombay', 'Mumbai', 'Aurangabad', 'Chhatrapati Sambhajinagar', 'Dadra and Nagar Haveli', 'Daman and Diu', 'Dadra & Nagar Haveli', 'Daman & Diu']),
  highCourt('calcutta', 'Calcutta High Court', ['West Bengal', 'Andaman and Nicobar Islands'], 'east', 'https://www.calcuttahighcourt.gov.in/', 'Kolkata', ['Port Blair', 'Jalpaiguri'], [
    { label: 'Online Display Board', url: 'https://display.calcuttahighcourt.gov.in/' },
  ], ['Kolkata', 'Andaman & Nicobar Islands']),
  highCourt('chhattisgarh', 'Chhattisgarh High Court', ['Chhattisgarh'], 'central', 'https://www.highcourt.cg.gov.in/', 'Bilaspur', [], [
    { label: 'Display Board', url: 'https://highcourt.cg.gov.in/hcbspcourtview/court1.php' },
  ]),
  highCourt('delhi', 'Delhi High Court', ['Delhi'], 'north', 'https://www.delhihighcourt.nic.in/web/', 'New Delhi', [], [
    { label: 'Physical Display Board', url: 'https://delhihighcourt.nic.in/app/physical-display-board' },
  ], ['New Delhi']),
  highCourt('gauhati', 'Gauhati High Court', ['Assam', 'Nagaland', 'Mizoram', 'Arunachal Pradesh'], 'northeast', 'https://ghconline.gov.in/', 'Guwahati', ['Kohima', 'Aizawl', 'Itanagar'], [], [
    'Gauhati', 'Guwahati', 'Kohima', 'Aizawl', 'Itanagar',
  ]),
  highCourt('gujarat', 'Gujarat High Court', ['Gujarat'], 'west', 'https://gujarathighcourt.nic.in/', 'Ahmedabad (Sola)', [], [
    { label: 'Online Display Board', url: 'https://gujarathighcourt.nic.in/boarddisplay' },
  ], ['Sola']),
  highCourt('himachal-pradesh', 'Himachal Pradesh High Court', ['Himachal Pradesh'], 'north', 'https://highcourt.hp.gov.in/', 'Shimla', [], [
    { label: 'Live Board', url: 'https://highcourt.hp.gov.in/liveboard/' },
  ], ['HP High Court']),
  highCourt('jammu-kashmir-ladakh', 'Jammu & Kashmir and Ladakh High Court', ['Jammu and Kashmir', 'Ladakh'], 'north', 'https://jkhighcourt.nic.in/', 'Jammu and Srinagar', ['Ladakh (Leh)'], [
    { label: 'Digital Display Board', url: 'https://jkhc.gov.in/dis/' },
  ], ['J&K High Court', 'Jammu & Kashmir High Court', 'Srinagar', 'Jammu']),
  highCourt('jharkhand', 'Jharkhand High Court', ['Jharkhand'], 'east', 'https://jharkhandhighcourt.nic.in/', 'Ranchi', [], [
    { label: 'Display Board', url: 'https://www.jharkhandhighcourt.nic.in/dpboard.php' },
  ]),
  highCourt('karnataka', 'Karnataka High Court', ['Karnataka'], 'south', 'https://judiciary.karnataka.gov.in/', 'Bengaluru', ['Dharwad', 'Kalaburagi'], [], [
    'Bangalore', 'Gulbarga',
  ]),
  highCourt('kerala', 'Kerala High Court', ['Kerala', 'Lakshadweep'], 'south', 'https://highcourt.kerala.gov.in/', 'Kochi', [], [], ['Ernakulam']),
  highCourt('madhya-pradesh', 'Madhya Pradesh High Court', ['Madhya Pradesh'], 'central', 'https://mphc.gov.in/', 'Jabalpur', ['Gwalior', 'Indore'], [
    { label: 'Display Board', url: 'https://www.mphc.gov.in/display-board' },
  ], ['MP High Court']),
  highCourt('madras', 'Madras High Court', ['Tamil Nadu', 'Puducherry'], 'south', 'https://hcmadras.tn.gov.in/', 'Chennai', ['Madurai'], [], [
    'Madras', 'Pondicherry',
  ]),
  highCourt('manipur', 'Manipur High Court', ['Manipur'], 'northeast', 'https://hcmimphal.nic.in/', 'Imphal', [], [], ['High Court of Manipur']),
  highCourt('meghalaya', 'Meghalaya High Court', ['Meghalaya'], 'northeast', 'https://meghalayahighcourt.nic.in/', 'Shillong', [], [
    { label: 'Display Board', url: 'https://meghalayahighcourt.nic.in/dboard' },
  ]),
  highCourt('odisha', 'Orissa High Court', ['Odisha'], 'east', 'https://www.orissahighcourt.nic.in/', 'Cuttack', [], [], [
    'Odisha High Court',
  ]),
  highCourt('patna', 'Patna High Court', ['Bihar'], 'east', 'https://patnahighcourt.bihar.gov.in/', 'Patna', [], [
    { label: 'Online Display Board (eSewa services)', url: 'https://patnahighcourt.bihar.gov.in/esewa' },
  ]),
  highCourt('punjab-haryana', 'Punjab & Haryana High Court', ['Punjab', 'Haryana', 'Chandigarh'], 'north', 'https://highcourtchd.gov.in/', 'Chandigarh', [], [
    { label: 'Display Board', url: 'https://new.phhc.gov.in/display-board' },
  ], ['High Court of Punjab and Haryana', 'Punjab and Haryana High Court']),
  highCourt('rajasthan', 'Rajasthan High Court', ['Rajasthan'], 'north', 'https://hcraj.nic.in/', 'Jodhpur', ['Jaipur'], [
    { label: 'Jodhpur', url: 'https://hcraj.nic.in/displayboard/jodhpur.php' },
    { label: 'Jaipur Bench', url: 'https://hcraj.nic.in/displayboard/jaipur.php' },
  ], ['Jaipur Bench']),
  highCourt('sikkim', 'Sikkim High Court', ['Sikkim'], 'northeast', 'https://hcs.gov.in/hcs/', 'Gangtok', [], []),
  highCourt('telangana', 'Telangana High Court', ['Telangana'], 'south', 'https://tshc.gov.in/', 'Hyderabad', [], [
    { label: 'Display Board', url: 'https://displayboard.tshc.gov.in/hcdbs/displayall' },
  ]),
  highCourt('tripura', 'Tripura High Court', ['Tripura'], 'northeast', 'https://thc.nic.in/', 'Agartala', [], [
    { label: 'Display Board', url: 'https://hctripura.in/' },
  ]),
  highCourt('uttarakhand', 'Uttarakhand High Court', ['Uttarakhand'], 'north', 'https://highcourtofuttarakhand.gov.in/', 'Nainital', [], [
    { label: 'Online Display Board', url: 'https://ehcr.uk.gov.in/' },
  ]),
]

export const COURT_STATES = [...new Set(INDIAN_HIGH_COURTS.flatMap(({ states }) => states))]
  .sort((left, right) => left.localeCompare(right))

export const COURT_DIRECTORY_RETURN_KEY = 'legalsmart-court-directory-return-v1'

export function saveCourtDirectoryReturnState(storage, url, scrollY) {
  if (!storage || typeof url !== 'string' || !Number.isFinite(scrollY)) return
  storage.setItem(COURT_DIRECTORY_RETURN_KEY, JSON.stringify({ url, scrollY: Math.max(0, scrollY) }))
}

export function consumeCourtDirectoryReturnState(storage, url) {
  if (!storage) return null
  const raw = storage.getItem(COURT_DIRECTORY_RETURN_KEY)
  if (!raw) return null
  storage.removeItem(COURT_DIRECTORY_RETURN_KEY)
  try {
    const saved = JSON.parse(raw)
    return saved?.url === url && Number.isFinite(saved.scrollY) ? saved : null
  } catch {
    return null
  }
}

export function filterIndianHighCourts(courts, query = '', region = 'all', stateName = '') {
  const tokens = query.trim().toLocaleLowerCase().split(/\s+/).filter(Boolean)
  const normalizedState = stateName.trim().toLocaleLowerCase()

  return courts.filter((court) => {
    if (region !== 'all' && region !== 'state' && court.region !== region) return false
    if (region === 'state' && normalizedState && !court.states.some((state) => state.toLocaleLowerCase() === normalizedState)) return false

    if (!tokens.length) return true
    const searchableText = [
      court.name,
      ...court.states,
      court.region,
      court.principalSeat,
      ...court.benches,
      ...court.aliases,
    ].join(' ').toLocaleLowerCase()

    return tokens.every((token) => searchableText.includes(token))
  })
}

export function getCourtServiceLinks(court) {
  return [
    {
      id: 'live-board',
      label: 'Live Court Board',
      links: court.liveBoards,
    },
    {
      id: 'cause-list',
      label: 'Daily Cause List',
      links: [{ label: 'Open eCourts High Court Services', url: HIGH_COURT_SERVICES_URL }],
    },
    {
      id: 'case-status',
      label: 'Case Status',
      links: [{ label: 'Open eCourts High Court Services', url: HIGH_COURT_SERVICES_URL }],
    },
    {
      id: 'orders-judgments',
      label: 'Orders and Judgments',
      links: [{ label: 'Open eCourts High Court Services', url: HIGH_COURT_SERVICES_URL }],
    },
    {
      id: 'official-website',
      label: 'Official Court Website',
      links: [{ label: 'Visit Court Website', url: court.officialWebsite }],
    },
  ]
}
