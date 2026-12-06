importScripts('https://www.gstatic.com/firebasejs/13.4.0/firebase-app-compat.js')
importScripts('https://www.gstatic.com/firebasejs/13.4.0/firebase-messaging-compat.js')

function dashboardTarget(value) {
  const fallback = new URL('/dashboard', self.location.origin)
  try {
    const target = new URL(value || fallback.pathname, self.location.origin)
    if (target.origin !== self.location.origin) return fallback
    if (target.pathname === '/dashboard/settings') return target
    if (target.pathname !== '/dashboard/cases') return fallback
    const caseId = target.searchParams.get('caseId')
    if (!caseId || !/^[a-f\d]{24}$/i.test(caseId)) return fallback
    return new URL(`/dashboard/cases?caseId=${caseId}`, self.location.origin)
  } catch {
    return fallback
  }
}

const encodedConfig = new URL(self.location.href).searchParams.get('config')
if (encodedConfig) {
  try {
    const firebaseConfig = JSON.parse(atob(encodedConfig))
    if (!firebase.apps.length) firebase.initializeApp(firebaseConfig)
    const messaging = firebase.messaging()
    messaging.onBackgroundMessage((payload) => {
      const title = payload.notification?.title || 'LegalSmart Reminder'
      const options = {
        body: payload.notification?.body || 'Open LegalSmart to view your reminder.',
        icon: '/favicon.svg',
        tag: `legalsmart-${payload.data?.notification_id || 'reminder'}`,
        data: { targetPath: payload.data?.target_path || '/dashboard' },
      }
      return self.registration.showNotification(title, options)
    })
  } catch (error) {
    console.error('Firebase messaging service worker initialization failed:', error.message)
  }
}

self.addEventListener('notificationclick', (event) => {
  event.notification.close()
  const target = dashboardTarget(event.notification.data?.targetPath)
  event.waitUntil((async () => {
    const windows = await self.clients.matchAll({
      type: 'window',
      includeUncontrolled: true,
    })
    for (const client of windows) {
      if (new URL(client.url).origin !== self.location.origin) continue
      await client.focus()
      if (client.navigate) await client.navigate(target.href)
      return
    }
    await self.clients.openWindow(target.href)
  })())
})
