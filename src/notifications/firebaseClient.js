import { getApp, getApps, initializeApp } from 'firebase/app'
import {
  deleteToken,
  getMessaging,
  getToken,
  isSupported,
  onMessage,
} from 'firebase/messaging'

const firebaseConfig = {
  apiKey: import.meta.env.VITE_FIREBASE_API_KEY,
  authDomain: import.meta.env.VITE_FIREBASE_AUTH_DOMAIN,
  projectId: import.meta.env.VITE_FIREBASE_PROJECT_ID,
  storageBucket: import.meta.env.VITE_FIREBASE_STORAGE_BUCKET,
  messagingSenderId: import.meta.env.VITE_FIREBASE_MESSAGING_SENDER_ID,
  appId: import.meta.env.VITE_FIREBASE_APP_ID,
}

const vapidKey = import.meta.env.VITE_FIREBASE_VAPID_KEY
const requiredConfigKeys = ['apiKey', 'projectId', 'messagingSenderId', 'appId']

export function isFirebaseWebConfigured() {
  return requiredConfigKeys.every((key) => Boolean(firebaseConfig[key])) && Boolean(vapidKey)
}

function getFirebaseApp() {
  if (!isFirebaseWebConfigured()) {
    throw new Error('Firebase Web Push configuration is incomplete.')
  }
  return getApps().length ? getApp() : initializeApp(firebaseConfig)
}

export async function isWebPushSupported() {
  if (!isFirebaseWebConfigured() || !('serviceWorker' in navigator)) return false
  try {
    return await isSupported()
  } catch {
    return false
  }
}

export async function registerMessagingServiceWorker() {
  if (!window.isSecureContext && window.location.hostname !== 'localhost') {
    throw new Error('Push notifications require HTTPS.')
  }
  const encodedConfig = btoa(JSON.stringify(firebaseConfig))
  const scriptUrl = `/firebase-messaging-sw.js?config=${encodeURIComponent(encodedConfig)}`
  return navigator.serviceWorker.register(scriptUrl, { scope: '/' })
}

export async function requestMessagingToken() {
  const app = getFirebaseApp()
  const serviceWorkerRegistration = await registerMessagingServiceWorker()
  const messaging = getMessaging(app)
  return getToken(messaging, {
    vapidKey,
    serviceWorkerRegistration,
  })
}

export async function removeMessagingToken() {
  if (!await isWebPushSupported()) return false
  return deleteToken(getMessaging(getFirebaseApp()))
}

export async function onForegroundMessage(callback) {
  if (!await isWebPushSupported()) return () => {}
  return onMessage(getMessaging(getFirebaseApp()), callback)
}
