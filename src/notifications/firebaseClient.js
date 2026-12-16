import { getApps, initializeApp } from 'firebase/app'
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
const requiredConfig = {
  apiKey: 'VITE_FIREBASE_API_KEY',
  authDomain: 'VITE_FIREBASE_AUTH_DOMAIN',
  projectId: 'VITE_FIREBASE_PROJECT_ID',
  storageBucket: 'VITE_FIREBASE_STORAGE_BUCKET',
  messagingSenderId: 'VITE_FIREBASE_MESSAGING_SENDER_ID',
  appId: 'VITE_FIREBASE_APP_ID',
}

export function isFirebaseWebConfigured() {
  return getMissingFirebaseWebConfig().length === 0
}

export function getMissingFirebaseWebConfig() {
  const missing = Object.entries(requiredConfig)
    .filter(([key]) => !firebaseConfig[key]?.trim())
    .map(([, variable]) => variable)
  if (!vapidKey?.trim()) missing.push('VITE_FIREBASE_VAPID_KEY')
  return missing
}

export function getFirebaseWebConfigurationError() {
  const missing = getMissingFirebaseWebConfig()
  if (!missing.length) return ''

  const message = `Firebase Web Push configuration is missing: ${missing.join(', ')}.`
  if (missing.includes('VITE_FIREBASE_VAPID_KEY')) {
    return `${message} Copy the public Key pair from Firebase Console > Project settings > Cloud Messaging > Web Push certificates into VITE_FIREBASE_VAPID_KEY in the frontend .env, then restart Vite.`
  }
  return `${message} Add the missing values to the frontend .env and restart Vite.`
}

function getFirebaseApp() {
  const configurationError = getFirebaseWebConfigurationError()
  if (configurationError) throw new Error(configurationError)
  const defaultApp = getApps().find((app) => app.name === '[DEFAULT]')
  return defaultApp || initializeApp(firebaseConfig)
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
  const expectedScriptUrl = new URL(scriptUrl, window.location.origin).href
  const existingRegistration = await navigator.serviceWorker.getRegistration('/')
  if (existingRegistration?.active?.scriptURL === expectedScriptUrl) {
    return existingRegistration
  }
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
