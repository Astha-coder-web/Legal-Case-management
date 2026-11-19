/**
 * Authenticated API client for LegalSmart.
 *
 * Phase 1 additions:
 *  - Sends X-CSRF-Token header on every request (backend CSRF check)
 *  - Automatically retries with /api/auth/refresh on 401, once
 *  - Serialises concurrent requests during a refresh (one token rotation)
 */

const API_BASE_URL = (import.meta.env.VITE_API_BASE_URL || '').replace(/\/+$/, '')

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
  const isFormData = options.body instanceof FormData
  const isRetry = Boolean(options._retry)

  let response
  try {
    response = await fetch(`${API_BASE_URL}${path}`, {
      ...options,
      credentials: 'include',
      signal: options.signal ?? (!isFormData ? AbortSignal.timeout(20000) : undefined),
      headers: {
        ...(!isFormData && { 'Content-Type': 'application/json' }),
        // Always send the CSRF header — backend only checks on mutating endpoints
        // but it doesn't hurt on GET requests either.
        [CSRF_HEADER]: '1',
        ...options.headers,
      },
    })
  } catch (requestError) {
    if (requestError.name === 'TimeoutError' || requestError.name === 'AbortError') {
      throw new Error(
        'The API did not respond in time. Check that the backend is running.',
      )
    }
    throw new Error(
      'Cannot reach the API. Start the FastAPI backend and check the Vite proxy.',
    )
  }

  // 204 No Content
  if (response.status === 204) return null

  // Auto-refresh on 401 (once per original request)
  if (response.status === 401 && !isRetry) {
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

  const result = await response.json().catch(() => ({}))
  if (!response.ok) {
    const error = new Error(result.detail || 'The request could not be completed.')
    error.status = response.status
    throw error
  }

  return result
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
    const page = await authRequest(`${basePath}?${params}`)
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
