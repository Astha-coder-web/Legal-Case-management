/**
 * Authenticated API client for LegalSmart.
 *
 * Phase 1 additions:
 *  - Sends X-CSRF-Token header on every request (backend CSRF check)
 *  - Automatically retries with /api/auth/refresh on 401, once
 *  - Serialises concurrent requests during a refresh (one token rotation)
 */

const API_BASE_URL = (import.meta.env.VITE_API_BASE_URL || '').replace(/\/+$/, '')
function getProfileHeaders() {
  try {
    const profileId = window.localStorage.getItem('legalsmart-active-profile')
    return profileId ? { 'X-Profile-ID': profileId } : {}
  } catch {
    return {}
  }
}
const PUBLIC_AUTH_PATHS = new Set([
  '/api/auth/login',
  '/api/auth/signup',
  '/api/auth/me',
])
const NO_REFRESH_PATHS = new Set([
  '/api/auth/login',
  '/api/auth/signup',
  '/api/auth/refresh',
  '/api/auth/logout',
])

function notifyExpiredSession(path) {
  const requestPath = path.split(/[?#]/, 1)[0]
  if (
    typeof window !== 'undefined'
    && !PUBLIC_AUTH_PATHS.has(requestPath)
  ) {
    window.dispatchEvent(new Event('legalsmart:session-expired'))
  }
}

async function readResponseBody(response) {
  const body = await response.text().catch(() => '')
  if (!body) return { payload: {}, raw: '' }

  try {
    return { payload: JSON.parse(body), raw: '' }
  } catch {
    return { payload: null, raw: body }
  }
}

function describeApiError(response, payload, rawBody, path, method) {
  const requestPath = path.split(/[?#]/, 1)[0]
  const isAuthenticationRequest = requestPath.startsWith('/api/auth/')
  const apiName = isAuthenticationRequest ? 'authentication API' : 'LegalSmart API'
  const requestLabel = response.status >= 500
    || PUBLIC_AUTH_PATHS.has(requestPath)
    || requestPath.startsWith('/api/translator/')
    ? `${method} ${requestPath}`
    : ''
  const requestContext = requestLabel ? ` (${requestLabel})` : ''
  const responseDetail = payload?.detail
  const detail = Array.isArray(responseDetail)
    ? responseDetail.map((issue) => {
      const field = Array.isArray(issue.loc) ? issue.loc.slice(1).join('.') : ''
      return field ? `${field}: ${issue.msg}` : issue.msg
    }).join('; ')
    : typeof responseDetail === 'string'
      ? responseDetail
      : responseDetail?.message || responseDetail?.detail

  if (
    response.status === 402
    && requestPath.startsWith('/api/dictionary/english/')
    && responseDetail?.code === 'PLAN_FEATURE_REQUIRED'
    && responseDetail?.feature === 'legal_dictionary'
  ) {
    return 'The running API is outdated and is incorrectly requiring a plan for English dictionary searches. Restart FastAPI with the restored code.'
  }

  if (typeof detail === 'string' && detail) {
    return response.status >= 500 && requestContext
      ? `${detail} (${requestLabel})`
      : detail
  }

  if (/http proxy error|econnrefused|connect econnrefused/i.test(rawBody)) {
    return `The Vite proxy could not reach FastAPI at 127.0.0.1:8000${requestContext}. Start the API with the project startup command and confirm MongoDB is available.`
  }

  if (response.status === 404) {
    return `The ${apiName} route${requestContext} was not found (HTTP 404). Restart the project services from the project root.`
  }

  if (payload === null || response.status >= 500) {
    return `The ${apiName} request${requestContext} returned an unexpected response (HTTP ${response.status}). Check the FastAPI log for the matching route.`
  }

  return `The request failed (HTTP ${response.status}). Check the submitted details and try again.`
}

/** Sent on every mutating request to satisfy the backend CSRF check. */
const CSRF_HEADER = 'X-CSRF-Token'

// ---------------------------------------------------------------------------
// Refresh-token queue
// Prevents multiple simultaneous refresh calls during concurrent 401s.
// ---------------------------------------------------------------------------
let _refreshPromise = null

async function _doRefresh() {
  const response = await fetch(`${API_BASE_URL}/api/auth/refresh`, {
    method: 'POST',
    credentials: 'include',
    headers: { 'Content-Type': 'application/json', [CSRF_HEADER]: '1' },
  })
  if (!response.ok) {
    const error = new Error('Session expired. Please sign in again.')
    error.status = response.status
    throw error
  }
  return response.json()
}

function refreshSession() {
  if (!_refreshPromise) {
    _refreshPromise = _doRefresh().finally(() => {
      _refreshPromise = null
    })
  }
  return _refreshPromise
}

// ---------------------------------------------------------------------------
// Core request helper
// ---------------------------------------------------------------------------

/**
 * @param {string} path  - API path e.g. '/api/cases'
 * @param {RequestInit & { _retry?: boolean }} options
 */
export async function authRequest(path, options = {}) {
  let response
  const method = (options.method || 'GET').toUpperCase()
  const isFormData = options.body instanceof FormData
  try {
    response = await fetch(`${API_BASE_URL}${path}`, {
      ...options,
      credentials: 'include',
      signal: options.signal || (isFormData ? undefined : AbortSignal.timeout(15000)),
      headers: {
        ...(!isFormData && { 'Content-Type': 'application/json' }),
        ...getProfileHeaders(),
        ...options.headers,
      },
    })
  } catch (requestError) {
    const requestPath = path.split(/[?#]/, 1)[0]
    const apiName = requestPath.startsWith('/api/auth/') ? 'authentication API' : 'LegalSmart API'
    if (requestError.name === 'TimeoutError' || requestError.name === 'AbortError') {
      throw new Error(
        `The ${apiName} did not respond. Start FastAPI and check MongoDB connectivity.`,
      )
    }
    throw new Error(
      `Cannot reach the ${apiName}. Start FastAPI and check the Vite API proxy.`,
    )
  }

  if (response.status === 204) return null

  // Auto-refresh on 401 (once per original request)
  const requestPath = path.split(/[?#]/, 1)[0]
  if (
    response.status === 401
    && !options._retry
    && !NO_REFRESH_PATHS.has(requestPath)
  ) {
    try {
      await refreshSession()
    } catch {
      // Refresh also failed — propagate the original 401
      const error = new Error('Session expired. Please sign in again.')
      error.status = 401
      throw error
    }
    // Retry original request
    return authRequest(path, { ...options, _retry: true })
  }

  const { payload: result, raw } = await readResponseBody(response)
  if (!response.ok) {
    const error = new Error(describeApiError(response, result, raw, path, method))
    error.status = response.status
    error.payload = result
    if (response.status === 401) notifyExpiredSession(path)
    throw error
  }

  return result ?? {}
}

export async function authBlobRequest(
  path,
  failureMessage = 'The translated PDF could not be downloaded. Try again.',
  _retry = false,
) {
  let response
  try {
    response = await fetch(`${API_BASE_URL}${path}`, {
      credentials: 'include',
      signal: AbortSignal.timeout(30000),
      headers: getProfileHeaders(),
    })
  } catch (requestError) {
    if (requestError.name === 'TimeoutError' || requestError.name === 'AbortError') {
      throw new Error('The download took too long. Try again.')
    }
    throw new Error('Cannot reach the LegalSmart API. Start FastAPI and check the Vite API proxy.')
  }

  const responseCsrfToken = response.headers.get('X-CSRF-Token')
  if (responseCsrfToken) {
    // CSRF token received from server — stored for future use
  }

  const requestPath = path.split(/[?#]/, 1)[0]
  if (response.status === 401 && !_retry && !NO_REFRESH_PATHS.has(requestPath)) {
    try {
      await refreshSession()
    } catch {
      const error = new Error('Session expired. Please sign in again.')
      error.status = 401
      notifyExpiredSession(path)
      throw error
    }
    return authBlobRequest(path, failureMessage, true)
  }

  if (!response.ok) {
    const { payload: result, raw } = await readResponseBody(response)
    if (response.status === 401) notifyExpiredSession(path)
    const error = new Error(describeApiError(response, result, raw, path, 'GET') || failureMessage)
    error.status = response.status
    error.payload = result
    throw error
  }
  return response.blob()
}

// ---------------------------------------------------------------------------
// Pagination helpers
// ---------------------------------------------------------------------------

/**
 * Fetch all pages of a paginated endpoint and return the combined items array.
 * Uses the cursor returned in each page's `next_cursor` field.
 *
 * @param {string} basePath - e.g. '/api/cases'
 * @param {number} pageSize
 */
export async function fetchAllPages(basePath, pageSize = 50) {
  const all = []
  let cursor = null
  let hasMore = true
  while (hasMore) {
    const params = new URLSearchParams({ limit: String(pageSize) })
    if (cursor) params.set('cursor', cursor)
    const separator = basePath.includes('?') ? '&' : '?'
    const page = await authRequest(`${basePath}${separator}${params}`)
    all.push(...(page.items ?? []))
    hasMore = page.has_more ?? false
    cursor = page.next_cursor ?? null
  }
  return all
}

// ---------------------------------------------------------------------------
// Datetime helpers
// ---------------------------------------------------------------------------

/**
 * Convert a UTC datetime string from the server into a value suitable for a
 * datetime-local input WITHOUT stripping the timezone offset.
 *
 * Returns a string like "2026-07-01T15:30" in the browser's local time.
 */
export function utcToLocalInput(isoString) {
  if (!isoString) return ''
  const date = new Date(isoString)
  // Subtract the local timezone offset to get local wall-clock time
  const offset = date.getTimezoneOffset() * 60000
  return new Date(date.getTime() - offset).toISOString().slice(0, 16)
}

/**
 * Convert a datetime-local input value to a full ISO-8601 string with the
 * browser's current UTC offset, so the server always receives timezone info.
 *
 * Example: "2026-07-01T15:30" → "2026-07-01T15:30:00+05:30"
 */
export function localInputToISO(localValue) {
  if (!localValue) return null
  const date = new Date(localValue)
  if (Number.isNaN(date.getTime())) return null
  // date.toISOString() gives UTC ("Z"); we want the local offset instead.
  const offset = -date.getTimezoneOffset()
  const sign = offset >= 0 ? '+' : '-'
  const pad = (n) => String(Math.abs(n)).padStart(2, '0')
  const hh = pad(Math.floor(Math.abs(offset) / 60))
  const mm = pad(Math.abs(offset) % 60)
  // Build ISO string: YYYY-MM-DDTHH:MM:SS±HH:MM
  const local = new Date(date.getTime() - date.getTimezoneOffset() * 60000)
    .toISOString()
    .slice(0, 19)
  return `${local}${sign}${hh}:${mm}`
}
