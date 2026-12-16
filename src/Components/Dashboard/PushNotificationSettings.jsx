import { useCallback, useEffect, useState } from 'react'
import { authRequest } from '../../Auth/authApi.js'
import {
  getFirebaseWebConfigurationError,
  isFirebaseWebConfigured,
  isWebPushSupported,
  removeMessagingToken,
  requestMessagingToken,
} from '../../notifications/firebaseClient.js'

const DEVICE_ID_STORAGE_KEY = 'legalsmart-fcm-device-id'

function isIosDevice() {
  return /iPad|iPhone|iPod/.test(navigator.userAgent)
    || (navigator.platform === 'MacIntel' && navigator.maxTouchPoints > 1)
}

function isStandaloneApp() {
  return navigator.standalone === true
    || window.matchMedia('(display-mode: standalone)').matches
}

function deviceName(deviceType) {
  return {
    ios: 'iPhone or iPad',
    android: 'Android device',
    web: 'Web browser',
  }[deviceType] || 'Web browser'
}

function deviceTypeForCurrentBrowser() {
  if (isIosDevice()) return 'ios'
  if (/Android/i.test(navigator.userAgent)) return 'android'
  return 'web'
}

export default function PushNotificationSettings({
  preferences,
  onPreferencesChange,
}) {
  const [serverConfigured, setServerConfigured] = useState(false)
  const [supported, setSupported] = useState(false)
  const [permission, setPermission] = useState(
    () => ('Notification' in window ? Notification.permission : 'unsupported'),
  )
  const [devices, setDevices] = useState([])
  const [notifications, setNotifications] = useState([])
  const [busy, setBusy] = useState('')
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')

  const refresh = useCallback(async () => {
    const [status, registeredDevices, recentNotifications] = await Promise.all([
      authRequest('/api/notifications/status'),
      authRequest('/api/notifications/devices'),
      authRequest('/api/notifications?limit=10'),
    ])
    setServerConfigured(status.configured)
    setDevices(registeredDevices)
    setNotifications(recentNotifications)
  }, [])

  useEffect(() => {
    let active = true
    Promise.all([
      authRequest('/api/notifications/status'),
      authRequest('/api/notifications/devices'),
      authRequest('/api/notifications?limit=10'),
      isWebPushSupported(),
    ]).then(([status, registeredDevices, recentNotifications, pushSupported]) => {
      if (!active) return
      setServerConfigured(status.configured)
      setDevices(registeredDevices)
      setNotifications(recentNotifications)
      setSupported(pushSupported)
    }).catch((loadError) => {
      if (active) setError(loadError.message)
    })
    return () => { active = false }
  }, [])

  async function savePreferences(nextPreferences) {
    const saved = await authRequest('/api/settings/notifications', {
      method: 'PUT',
      body: JSON.stringify(nextPreferences),
    })
    onPreferencesChange(saved)
  }

  async function enablePush() {
    setBusy('enable')
    setError('')
    setNotice('')
    try {
      if (!isFirebaseWebConfigured()) {
        throw new Error(getFirebaseWebConfigurationError())
      }
      if (!serverConfigured) {
        throw new Error('Firebase Admin is not configured on the backend yet.')
      }
      if (isIosDevice() && !isStandaloneApp()) {
        throw new Error('On iPhone or iPad, add LegalSmart to the Home Screen and open it there before enabling notifications.')
      }
      if (!supported) {
        throw new Error('This browser does not support Firebase Web Push. Use a supported browser over HTTPS.')
      }
      if (permission === 'denied') {
        throw new Error('Notifications are blocked by this browser. Allow them in the browser or device settings, then try again.')
      }
      const grantedPermission = permission === 'granted'
        ? permission
        : await Notification.requestPermission()
      setPermission(grantedPermission)
      if (grantedPermission !== 'granted') {
        throw new Error('Notification permission was not granted.')
      }

      const token = await requestMessagingToken()
      if (!token) throw new Error('Firebase did not return a registration token.')
      const device = await authRequest('/api/notifications/devices', {
        method: 'POST',
        body: JSON.stringify({
          fcm_token: token,
          device_type: deviceTypeForCurrentBrowser(),
        }),
      })
      window.localStorage.setItem(DEVICE_ID_STORAGE_KEY, device.id)
      await savePreferences({
        ...preferences,
        push_hearing_reminders: true,
      })
      await refresh()
      setNotice('Push notifications are enabled for this device.')
    } catch (enableError) {
      setError(enableError.message)
    } finally {
      setBusy('')
    }
  }

  async function deactivateDevice(device) {
    setBusy(device.id)
    setError('')
    setNotice('')
    try {
      await authRequest(`/api/notifications/devices/${encodeURIComponent(device.id)}`, {
        method: 'DELETE',
      })
      let cleanupWarning = ''
      if (window.localStorage.getItem(DEVICE_ID_STORAGE_KEY) === device.id) {
        try {
          await removeMessagingToken()
          window.localStorage.removeItem(DEVICE_ID_STORAGE_KEY)
        } catch (cleanupError) {
          cleanupWarning = ` Browser token cleanup failed: ${cleanupError.message}`
        }
      }
      await refresh()
      const hasActiveDevices = devices.some(
        (item) => item.id !== device.id && item.is_active,
      )
      if (!hasActiveDevices) {
        await savePreferences({
          ...preferences,
          push_hearing_reminders: false,
        })
      }
      setNotice(`This device is deactivated.${cleanupWarning}`)
    } catch (deactivationError) {
      setError(deactivationError.message)
    } finally {
      setBusy('')
    }
  }

  async function disablePush() {
    setBusy('disable')
    setError('')
    setNotice('')
    try {
      for (const device of devices.filter((item) => item.is_active)) {
        await authRequest(`/api/notifications/devices/${encodeURIComponent(device.id)}`, {
          method: 'DELETE',
        })
      }

      let cleanupWarning = ''
      const currentDeviceId = window.localStorage.getItem(DEVICE_ID_STORAGE_KEY)
      if (devices.some((device) => device.id === currentDeviceId && device.is_active)) {
        try {
          await removeMessagingToken()
          window.localStorage.removeItem(DEVICE_ID_STORAGE_KEY)
        } catch (cleanupError) {
          cleanupWarning = ` Browser token cleanup failed: ${cleanupError.message}`
        }
      }

      await savePreferences({
        ...preferences,
        push_hearing_reminders: false,
      })
      await refresh()
      setNotice(`Push notifications are disabled on all registered devices.${cleanupWarning}`)
    } catch (disableError) {
      setError(disableError.message)
    } finally {
      setBusy('')
    }
  }

  async function sendTestNotification() {
    setBusy('test')
    setError('')
    setNotice('')
    try {
      const notification = await authRequest('/api/notifications/test', {
        method: 'POST',
        body: JSON.stringify({}),
      })
      setNotifications((current) => [notification, ...current].slice(0, 10))
      setNotice('Test notification sent. Check the registered device.')
    } catch (sendError) {
      setError(sendError.message)
    } finally {
      setBusy('')
    }
  }

  async function markRead(notification) {
    try {
      await authRequest(`/api/notifications/${encodeURIComponent(notification.id)}/read`, {
        method: 'POST',
        body: JSON.stringify({}),
      })
      setNotifications((current) => current.map((item) => (
        item.id === notification.id ? { ...item, is_read: true } : item
      )))
    } catch (readError) {
      setError(readError.message)
    }
  }

  const activeDevices = devices.filter((device) => device.is_active)
  const clientConfigured = isFirebaseWebConfigured()
  const permissionLabel = permission === 'unsupported'
    ? 'Not supported'
    : permission[0].toUpperCase() + permission.slice(1)

  return (
    <section className="settings-card push-settings-card" aria-labelledby="push-settings-heading">
      <div className="push-settings-heading">
        <div>
          <strong id="push-settings-heading">Mobile and browser push</strong>
          <small>Receive scheduled case-hearing reminders when LegalSmart is closed.</small>
        </div>
        <span className={`settings-status ${serverConfigured && clientConfigured ? 'is-verified' : 'is-unavailable'}`}>
          {serverConfigured && clientConfigured ? 'Firebase ready' : 'Setup required'}
        </span>
      </div>

      <div className="push-settings-status">
        <span>Browser permission</span>
        <strong>{permissionLabel}</strong>
      </div>

      {isIosDevice() && !isStandaloneApp() && (
        <p className="settings-callout">
          On iPhone and iPad, install LegalSmart with Share → Add to Home Screen, then open the installed app to enable Web Push. iOS 16.4 or newer is required.
        </p>
      )}
      {permission === 'denied' && (
        <p className="settings-callout">
          Permission is blocked. Change LegalSmart&apos;s notification permission in your browser or device settings; this page will not repeatedly prompt you.
        </p>
      )}
      {!clientConfigured && (
        <p className="settings-callout">
          Add the Firebase Web app values and VAPID public key to the frontend environment, then rebuild the site.
        </p>
      )}
      {!serverConfigured && (
        <p className="settings-callout">
          Configure the Firebase Admin service-account file on the backend and restart FastAPI.
        </p>
      )}

      <div className="push-settings-actions">
        <button
          className="primary-button compact-button"
          disabled={busy !== '' || permission === 'denied' || !supported || !clientConfigured || !serverConfigured}
          onClick={enablePush}
          type="button"
        >
          <span>{busy === 'enable' ? 'Enabling…' : 'Enable push on this device'}</span>
        </button>
        <button
          className="secondary-button"
          disabled={busy !== '' || activeDevices.length === 0 || !serverConfigured}
          onClick={sendTestNotification}
          type="button"
        >
          {busy === 'test' ? 'Sending…' : 'Send test notification'}
        </button>
        <button
          className="secondary-button"
          disabled={busy !== '' || (activeDevices.length === 0 && !preferences?.push_hearing_reminders)}
          onClick={disablePush}
          type="button"
        >
          {busy === 'disable' ? 'Disabling…' : 'Disable push notifications'}
        </button>
      </div>

      {error && <p className="form-error" role="alert">{error}</p>}
      {notice && <p className="form-notice" role="status">{notice}</p>}

      <div className="push-device-list">
        <h4>Registered devices ({activeDevices.length} active)</h4>
        {devices.length ? devices.map((device) => (
          <div className="push-device-row" key={device.id}>
            <div>
              <strong>{deviceName(device.device_type)}</strong>
              <small>{device.is_active ? 'Active' : 'Deactivated'}</small>
            </div>
            {device.is_active && (
              <button
                className="settings-text-button"
                disabled={busy !== ''}
                onClick={() => deactivateDevice(device)}
                type="button"
              >
                {busy === device.id ? 'Deactivating…' : 'Deactivate'}
              </button>
            )}
          </div>
        )) : <p className="push-empty-state">No device has been registered yet.</p>}
      </div>

      <div className="push-notification-list">
        <h4>Recent notification records</h4>
        {notifications.length ? notifications.map((notification) => (
          <article className="push-notification-row" key={notification.id}>
            <div>
              <strong>{notification.title}</strong>
              <small>{notification.message}</small>
              <small>Delivery: {notification.delivery_status}</small>
            </div>
            {!notification.is_read && (
              <button
                className="settings-text-button"
                onClick={() => markRead(notification)}
                type="button"
              >
                Mark read
              </button>
            )}
          </article>
        )) : <p className="push-empty-state">No push notification records yet.</p>}
      </div>
    </section>
  )
}
