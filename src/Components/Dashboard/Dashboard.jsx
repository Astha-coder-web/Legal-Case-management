import { useCallback, useEffect, useRef, useState } from 'react'
import { Navigate, Route, Routes, useLocation, useNavigate } from 'react-router-dom'
import { useAuth } from '../../Auth/useAuth.js'
import { authRequest, fetchAllPages } from '../../Auth/authApi.js'
import CasesPage from './CasesPage.jsx'
import CaseUsageBanner from './CaseUsageBanner.jsx'
import ClientsPage from './ClientsPage.jsx'
import CreateCasePage from './CreateCasePage.jsx'
import DashboardHome from './DashboardHome.jsx'
import DictionaryPage from './DictionaryPage.jsx'
import KnowledgeHubPage from './KnowledgeHubPage.jsx'
import LegalDataReviewPage from './LegalDataReviewPage.jsx'
import PaymentsPage from './PaymentsPage.jsx'
import PlansPage from './PlansPage.jsx'
import PlanPurchaseDialog from './PlanPurchaseDialog.jsx'
import PlanUpgradePrompt from './PlanUpgradePrompt.jsx'
import PdfTranslatorPage from './PdfTranslatorPage.jsx'
import SettingsPage from './SettingsPage.jsx'
import { formatUserDate } from './formatUserDate.js'
import Sidebar from './Sidebar.jsx'
import ThemeToggle from '../ThemeToggle.jsx'
import ProfileTeamDialog from './ProfileTeamDialog.jsx'
import {
  getFirebaseWebConfigurationError,
  isWebPushSupported,
  requestMessagingToken,
} from '../../notifications/firebaseClient.js'
import './dashboard.css'

const FCM_DEVICE_ID_STORAGE_KEY = 'legalsmart-fcm-device-id'
const workspaceShellClassName = [
  'workspace-shell min-h-screen',
  'px-[clamp(22px,6vw,86px)] max-[1100px]:px-[clamp(18px,4vw,44px)]',
  'max-[620px]:px-4 max-[370px]:px-3',
].join(' ')
const workspaceHeaderClassName = [
  'workspace-header flex min-h-[114px] items-center justify-between gap-6',
  'max-[1100px]:min-h-0 max-[1100px]:items-start max-[1100px]:flex-col',
  'max-[1100px]:gap-4 max-[1100px]:py-[22px]',
  'max-[620px]:min-h-[92px] max-[620px]:py-4',
].join(' ')
const workspaceHeaderActionsClassName = [
  'workspace-header-actions flex min-w-0 items-center justify-end gap-[19px]',
  'max-[1100px]:w-full max-[1100px]:flex-wrap max-[1100px]:justify-start max-[1100px]:gap-[9px]',
  'max-[620px]:grid max-[620px]:grid-cols-2 max-[620px]:items-stretch max-[620px]:gap-2',
].join(' ')
const workspaceLayoutClassName = [
  'workspace-layout grid min-w-0 min-h-[calc(100vh-175px)]',
  'grid-cols-[minmax(178px,1fr)_minmax(0,5fr)]',
  'max-[800px]:grid-cols-1 max-[620px]:flex max-[620px]:flex-col',
].join(' ')
const workspaceMainClassName = [
  'workspace-main min-w-0 px-[clamp(22px,4.5vw,65px)] pt-[37px] pb-[46px]',
  'max-[1100px]:px-[clamp(0px,2vw,16px)] max-[800px]:px-0 max-[800px]:pt-[25px]',
  'max-[800px]:pb-[38px] max-[620px]:pb-[32px]',
].join(' ')

const pageTitles = {
  '': 'Overview',
  overview: 'Overview',
  'create-case': 'Create a case',
  'edit-case': 'Edit case',
  cases: 'All cases',
  payments: 'Payments & billing',
  plans: 'Plans & pricing',
  clients: 'All clients',
  dictionary: 'Dictionary',
  knowledge: 'Legal knowledge hub',
  'legal-review': 'Legal data review',
  'translate-pdf': 'Translate legal documents',
  settings: 'Settings',
}

const validDashboardPages = new Set([
  'overview', 'create-case', 'cases', 'payments', 'plans', 'clients', 'dictionary', 'knowledge',
  'legal-review', 'translate-pdf', 'settings',
])

export default function Dashboard({ theme, themeMode, onToggleTheme, onAppearanceChange, settings, settingsLoaded, settingsError, onSettingsChange, onRetrySettings }) {
  const { user, error: authError, setPage, logout, busy: authBusy } = useAuth()
  const navigate = useNavigate()
  const location = useLocation()
  const [cases, setCases] = useState([])
  const [editingCase, setEditingCase] = useState(null)
  const [editingReturnPath, setEditingReturnPath] = useState('')
  const [reportReturnState, setReportReturnState] = useState(null)
  const [clients, setClients] = useState([])
  const [payments, setPayments] = useState([])
  const [invoices, setInvoices] = useState([])
  const [transactions, setTransactions] = useState([])
  const [expenses, setExpenses] = useState([])
  const [profiles, setProfiles] = useState([])
  const [allProfileCases, setAllProfileCases] = useState([])
  const [allProfileClients, setAllProfileClients] = useState([])
  const [profileOverview, setProfileOverview] = useState([])
  const [activeProfileId, setActiveProfileId] = useState('')
  const [profileMembers, setProfileMembers] = useState([])
  const [editingProfileMembers, setEditingProfileMembers] = useState([])
  const [profileTeamOpen, setProfileTeamOpen] = useState(false)
  const [paymentProviderStatus, setPaymentProviderStatus] = useState({})
  const [caseBillingUsage, setCaseBillingUsage] = useState(null)
  const [caseBillingHistory, setCaseBillingHistory] = useState([])
  const [casePaymentRequest, setCasePaymentRequest] = useState(null)
  const [planPurchase, setPlanPurchase] = useState(null)
  const [upgradePrompt, setUpgradePrompt] = useState(null)
  const [loading, setLoading] = useState(true)
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')
  const [reminderMessage, setReminderMessage] = useState('')
  const routePage = location.pathname.split('/')[2] || 'overview'
  const currentPage = validDashboardPages.has(routePage) ? routePage : 'overview'
  const notificationCaseId = location.pathname.endsWith('/cases')
    ? new URLSearchParams(location.search).get('caseId')
    : null
  const notificationCaseItem = notificationCaseId
    && /^[a-f\d]{24}$/i.test(notificationCaseId)
    ? cases.find((caseItem) => caseItem.id === notificationCaseId)
    : null
  const linkedEditCaseId = location.pathname.endsWith('/create-case')
    ? location.state?.notificationCaseId
    : null
  const linkedEditCaseItem = linkedEditCaseId
    ? cases.find((caseItem) => caseItem.id === linkedEditCaseId)
    : null
  const activeEditingCase = editingCase || linkedEditCaseItem
  const notificationLinkError = !loading && notificationCaseId
    ? (!/^[a-f\d]{24}$/i.test(notificationCaseId)
      ? 'The notification link is invalid.'
      : notificationCaseItem
        ? ''
        : 'This case is unavailable or you do not have access.')
    : !loading && linkedEditCaseId && !linkedEditCaseItem
      ? 'This case is unavailable or you do not have access.'
      : ''
  const [notificationPermission, setNotificationPermission] = useState(
    () => ('Notification' in window ? Notification.permission : 'unsupported'),
  )
  const handledReminders = useRef(new Set())
  const activeProfile = profiles.find((profile) => profile.id === activeProfileId)
  const isActiveProfileOwner = activeProfile?.owner_id === user?.id
  const canCreateCase = isActiveProfileOwner || activeProfile?.case_permission === 'read_write'
  const canReadClients = isActiveProfileOwner || ['read_only', 'read_write'].includes(activeProfile?.client_permission)
  const canWriteClients = isActiveProfileOwner || activeProfile?.client_permission === 'read_write'
  const canDeleteClients = isActiveProfileOwner || activeProfile?.role === 'administrator'

  useEffect(() => {
    document.title = `${pageTitles[currentPage] || 'Dashboard'} | LegalSmart`
  }, [currentPage])

  const loadWorkspace = useCallback(async () => {
    const billingUsage = await authRequest('/api/billing/usage')
    const paymentManagementAvailable = billingUsage.admin_exempt || billingUsage.feature_access?.payment_management
    const profileData = await authRequest('/api/profiles')
    const activeProfileData = (profileData.items || []).find(
      (profile) => profile.id === profileData.active_profile_id,
    )
    const canReadActiveClients = activeProfileData?.owner_id === user?.id
      || ['read_only', 'read_write'].includes(activeProfileData?.client_permission)
    const [loadedCases, loadedClients, loadedPayments, loadedInvoices, loadedTransactions, loadedExpenses, providerStatus, billingHistory, accountCases, accountClients, profileOverviewData] = await Promise.all([
      fetchAllPages('/api/cases'),
      canReadActiveClients ? fetchAllPages('/api/clients') : Promise.resolve([]),
      paymentManagementAvailable ? fetchAllPages('/api/payments') : Promise.resolve([]),
      paymentManagementAvailable ? authRequest('/api/payments/invoices') : Promise.resolve([]),
      paymentManagementAvailable ? authRequest('/api/payments/transactions') : Promise.resolve([]),
      paymentManagementAvailable ? authRequest('/api/payments/expenses?include_voided=true') : Promise.resolve([]),
      paymentManagementAvailable ? authRequest('/api/payments/provider-status') : Promise.resolve({}),
      authRequest('/api/billing/history'),
      fetchAllPages('/api/cases?all_profiles=true'),
      fetchAllPages('/api/clients?all_profiles=true'),
      authRequest('/api/profiles/overview'),
    ])
    setCases(loadedCases)
    setClients(loadedClients)
    setPayments(loadedPayments)
    setInvoices(loadedInvoices)
    setTransactions(loadedTransactions)
    setExpenses(loadedExpenses)
    setPaymentProviderStatus(providerStatus)
    setCaseBillingUsage(billingUsage)
    setCaseBillingHistory(billingHistory)
    setProfiles(profileData.items || [])
    setAllProfileCases(accountCases)
    setAllProfileClients(accountClients)
    setProfileOverview(profileOverviewData.items || [])
    setActiveProfileId(profileData.active_profile_id || '')
    if (profileData.active_profile_id) {
      window.localStorage.setItem('legalsmart-active-profile', profileData.active_profile_id)
    }
    if (activeProfileData?.owner_id === user?.id) {
      try {
        const memberData = await authRequest(`/api/profiles/${profileData.active_profile_id}/members`)
        setProfileMembers(memberData.items || [])
      } catch {
        setProfileMembers([])
      }
    } else {
      setProfileMembers([])
    }
    return { billingUsage }
  }, [user?.id])

  useEffect(() => {
    let mounted = true
    async function load() {
      try {
        await loadWorkspace()
      } catch (loadError) {
        if (mounted) setError(loadError.message)
      } finally {
        if (mounted) setLoading(false)
      }
    }
    load()
    return () => { mounted = false }
  }, [loadWorkspace])

  // Reminder polling
  useEffect(() => {
    let mounted = true
    if (!settingsLoaded || !settings || settings.notification_preferences?.hearing_reminders_in_app === false) {
      return () => { mounted = false }
    }
    async function checkReminders() {
      try {
        const reminders = await authRequest('/api/reminders/pending')
        if (!Array.isArray(reminders)) return
        for (const reminder of reminders) {
          if (!mounted || handledReminders.current.has(reminder.id)) continue
          handledReminders.current.add(reminder.id)
          const title = `Hearing reminder: ${reminder.case_name}`
          const time = formatUserDate(reminder.hearing_at, settings?.language_preferences, {
            dateStyle: 'medium',
            timeStyle: 'short',
          })
          const message = `${reminder.client_name} · ${time}`
          setReminderMessage(`${title} — ${message}`)
          if ('Notification' in window && Notification.permission === 'granted') {
            new Notification(title, { body: message, tag: reminder.id })
          }
          try {
            await authRequest(`/api/reminders/${reminder.id}/delivered`, { method: 'POST' })
          } catch {
            // Don't block other reminders if one delivery mark fails
          }
        }
      } catch (reminderError) {
        if (mounted) console.error('Reminder check failed:', reminderError.message)
      }
    }
    checkReminders()
    const interval = window.setInterval(checkReminders, 10000)
    return () => {
      mounted = false
      window.clearInterval(interval)
    }
  }, [settingsLoaded, settings])

  async function switchProfile(profileId) {
    if (!profileId || profileId === activeProfileId) return
    setSaving(true)
    setError('')
    try {
      await authRequest(`/api/profiles/${profileId}/switch`, { method: 'POST' })
      window.localStorage.setItem('legalsmart-active-profile', profileId)
      setActiveProfileId(profileId)
      await loadWorkspace()
      setNotice('Profile switched.')
    } catch (switchError) {
      setError(switchError.message)
    } finally {
      setSaving(false)
    }
  }

  async function createProfile() {
    const name = window.prompt('Profile name')
    if (!name?.trim()) return
    const category = window.prompt('Practice area / category', 'General')?.trim() || 'General'
    setSaving(true)
    setError('')
    try {
      const profile = await authRequest('/api/profiles', {
        method: 'POST',
        body: JSON.stringify({
          name: name.trim(),
          description: '',
          category,
          image_url: '',
        }),
      })
      window.localStorage.setItem('legalsmart-active-profile', profile.id)
      setActiveProfileId(profile.id)
      await loadWorkspace()
      setNotice('Profile created and selected.')
    } catch (createError) {
      setError(createError.message)
    } finally {
      setSaving(false)
    }
  }

  function openCaseEditor(item, returnPath, summaryState = null) {
    setEditingCase(item)
    setEditingReturnPath(returnPath)
    setReportReturnState(summaryState)
    const targetProfile = profiles.find((profile) => profile.id === item.profile_id)
    if (targetProfile?.owner_id === user?.id) {
      authRequest(`/api/profiles/${targetProfile.id}/members`)
        .then((memberData) => setEditingProfileMembers(memberData.items || []))
        .catch(() => setEditingProfileMembers([]))
    } else {
      setEditingProfileMembers([])
    }
    navigate('/dashboard/create-case')
  }

  async function enableNotifications() {
    setSaving(true)
    setError('')
    setNotice('')
    try {
      if (!('Notification' in window)) {
        setNotificationPermission('unsupported')
        throw new Error('This browser does not support notifications.')
      }
      const configurationError = getFirebaseWebConfigurationError()
      if (configurationError) throw new Error(configurationError)
      if (!await isWebPushSupported()) {
        setNotificationPermission('unsupported')
        throw new Error('This browser does not support Firebase Web Push over its current connection.')
      }
      if (notificationPermission === 'denied') {
        throw new Error('Notifications are blocked. Allow notifications in browser settings, then try again.')
      }

      const isIos = /iPad|iPhone|iPod/.test(navigator.userAgent)
        || (navigator.platform === 'MacIntel' && navigator.maxTouchPoints > 1)
      const isStandalone = navigator.standalone === true
        || window.matchMedia('(display-mode: standalone)').matches
      if (isIos && !isStandalone) {
        throw new Error('On iPhone or iPad, add LegalSmart to the Home Screen before enabling notifications.')
      }

      const pushStatus = await authRequest('/api/notifications/status')
      if (!pushStatus.configured) {
        throw new Error('Firebase Admin notifications are not configured on the server.')
      }

      const permission = notificationPermission === 'granted'
        ? 'granted'
        : await Notification.requestPermission()
      setNotificationPermission(permission)
      if (permission !== 'granted') {
        throw new Error('Notification permission was not granted.')
      }

      const token = await requestMessagingToken()
      if (!token) {
        throw new Error('Firebase did not return a notification registration token.')
      }

      const deviceType = /iPad|iPhone|iPod/.test(navigator.userAgent)
        ? 'ios'
        : /Android/i.test(navigator.userAgent)
          ? 'android'
          : 'web'
      const device = await authRequest('/api/notifications/devices', {
        method: 'POST',
        body: JSON.stringify({ fcm_token: token, device_type: deviceType }),
      })
      window.localStorage.setItem(FCM_DEVICE_ID_STORAGE_KEY, device.id)

      const savedPreferences = await authRequest('/api/settings/notifications', {
        method: 'PUT',
        body: JSON.stringify({
          ...(settings?.notification_preferences || {}),
          hearing_reminders_in_app: true,
          push_hearing_reminders: true,
        }),
      })
      setNotice('FCM push notifications are enabled for this device.')
      setError('')
      onSettingsChange({ notification_preferences: savedPreferences })
      return savedPreferences
    } catch (enableError) {
      setError(enableError.message)
      return null
    } finally {
      setSaving(false)
    }
  }

  async function saveRecord(path, data, successMessage) {
    setSaving(true)
    setError('')
    setNotice('')
    try {
      await authRequest(path, { method: 'POST', body: JSON.stringify(data) })
      await loadWorkspace()
      setNotice(successMessage)
      return true
    } catch (saveError) {
      setError(saveError.message)
      return false
    } finally {
      setSaving(false)
    }
  }

  async function saveCase(data) {
    setSaving(true)
    setError('')
    setNotice('')
    const { attachments = [], creation_idempotency_key, ...caseFields } = data
    let savedCase
    try {
      savedCase = await authRequest(
        activeEditingCase ? `/api/cases/${activeEditingCase.id}` : '/api/cases',
        {
          method: activeEditingCase ? 'PUT' : 'POST',
          body: JSON.stringify(caseFields),
          ...(activeEditingCase ? {} : { headers: { 'Idempotency-Key': creation_idempotency_key } }),
        },
        { method: activeEditingCase ? 'PUT' : 'POST', body: JSON.stringify(caseFields) },
      )
    } catch (saveError) {
      const paymentRequired = saveError.status === 402 && saveError.payload?.detail?.code === 'CASE_PLAN_REQUIRED'
      if (paymentRequired) {
        const pendingCase = {
          id: saveError.payload.detail.pending_case_request_id,
          case_name: caseFields.case_name,
          attachments,
        }
        setCasePaymentRequest(pendingCase)
        setUpgradePrompt({ feature: 'case_limit', pendingCase })
        setSaving(false)
        return
      }
      setError(saveError.message)
      setSaving(false)
      return
    }

    try {
      if (attachments && attachments.length) {
        const formData = new FormData()
        attachments.forEach((file) => formData.append('files', file))
        await authRequest(`/api/cases/${savedCase.id}/attachments`, {
          method: 'POST',
          body: formData,
        })
      }
      const { billingUsage } = await loadWorkspace()
      const quotaUsed = !activeEditingCase
        && !billingUsage.admin_exempt
        && billingUsage.plan !== 'legacy_unlimited'
        && billingUsage.plan_cases_remaining === 0
      setNotice(activeEditingCase
        ? 'Case updated.'
        : quotaUsed
          ? `Your ${billingUsage.plan_name} case quota is used. Renew or upgrade your plan to create more cases.`
          : 'Case saved with its hearing reminder.')
      setEditingCase(null)
      navigate(editingReturnPath || '/dashboard/cases')
      setEditingReturnPath('')
    } catch (saveError) {
      try { await loadWorkspace() } catch { /* ignore reload errors */ }
      setEditingCase(null)
      navigate(editingReturnPath || '/dashboard/cases')
      setEditingReturnPath('')
      setError(`Case details saved, but the file upload failed: ${saveError.message}`)
    } finally {
      setSaving(false)
    }
  }

  async function completePaidCase(savedCase) {
    let attachmentError = ''
    if (casePaymentRequest?.attachments?.length) {
      try {
        const formData = new FormData()
        casePaymentRequest.attachments.forEach((file) => formData.append('files', file))
        await authRequest(`/api/cases/${savedCase.id}/attachments`, {
          method: 'POST',
          body: formData,
        })
      } catch (uploadError) {
        attachmentError = ` The case is saved, but image upload failed: ${uploadError.message}`
      }
    }
    try {
      await loadWorkspace()
      setNotice(`Plan payment verified and case saved.${attachmentError}`)
      setError('')
      setEditingCase(null)
      setCasePaymentRequest(null)
      setPage('cases')
    } catch (reloadError) {
      setError(`The case was saved, but workspace refresh failed: ${reloadError.message}${attachmentError}`)
    }
  }

  async function completePlanPurchase(purchase, pendingCase) {
    try {
      await loadWorkspace()
      if (pendingCase) {
        const fulfilled = await authRequest(
          `/api/billing/pending-cases/${encodeURIComponent(pendingCase.id)}/fulfill`,
          { method: 'POST', body: JSON.stringify({}) },
        )
        await completePaidCase(fulfilled.case)
        return
      }
      setNotice(`${purchase.plan_name} is active with ${purchase.cases_remaining} case creations remaining. Renew only after the quota is used.`)
      setError('')
    } catch (purchaseError) {
      setError(purchaseError.message)
      throw purchaseError
    }
  }
  async function deleteCase(item) {
    if (!window.confirm(`Delete "${item.case_name}" and its attached files and reminder?`)) return
    setError('')
    setNotice('')
    try {
      await authRequest(`/api/cases/${item.id}`, { method: 'DELETE' })
      await loadWorkspace()
      setNotice('Case, attachments, and reminder deleted.')
    } catch (deleteError) {
      setError(deleteError.message)
    }
  }

  async function saveClient(data, onSaved) {
    if (await saveRecord('/api/clients', data, 'Client added to your directory.')) onSaved?.()
  }

  async function updateClient(clientId, data, onSaved) {
    setSaving(true)
    setError('')
    setNotice('')
    try {
      await authRequest(`/api/clients/${clientId}`, {
        method: 'PUT',
        body: JSON.stringify(data),
      })
      await loadWorkspace()
      setNotice('Client updated.')
      onSaved?.()
      return true
    } catch (saveError) {
      setError(saveError.message)
      return false
    } finally {
      setSaving(false)
    }
  }

  async function deleteClient(clientId, onDeleted) {
    setSaving(true)
    setError('')
    setNotice('')
    try {
      await authRequest(`/api/clients/${clientId}`, { method: 'DELETE' })
      await loadWorkspace()
      setNotice('Client removed from your directory.')
      onDeleted?.()
    } catch (deleteError) {
      setError(deleteError.message)
    } finally {
      setSaving(false)
    }
  }

  async function savePayment(data, onSaved) {
    if (await saveRecord('/api/payments', data, 'Payment record saved.')) onSaved?.()
  }

  async function saveDictionaryBookmark(itemType, itemId) {
    setError('')
    setNotice('')
    try {
      await authRequest('/api/knowledge/bookmarks', {
        method: 'POST',
        body: JSON.stringify({ item_type: itemType, item_id: itemId }),
      })
      setNotice('Saved to your personal knowledge list.')
    } catch (saveError) {
      setError(saveError.message)
    }
  }

  function renderPage() {
    if (loading) {
      return <div className="workspace-loading" aria-live="polite">Loading your workspace…</div>
    }
    switch (page) {
      case 'create-case':
        return (
          <CreateCasePage
            key={editingCase?.id || 'new-case'}
            busy={saving}
            caseItem={editingCase}
            clients={clients}
            members={profileMembers}
            onCancel={() => {
              setEditingCase(null)
              setPage('overview')
            }}
            onSave={saveCase}
          />
        )
      case 'cases':
        return (
          <CasesPage
            cases={allProfileCases}
            clients={allProfileClients}
            profiles={profileOverview}
            region={settings?.language_preferences}
            onCreate={() => {
              setEditingCase(null)
              setPage('create-case')
            }}
            onDelete={deleteCase}
            onEdit={(item) => {
              setEditingCase(item)
              setPage('create-case')
            }}
          />
        )
      case 'payments':
        return <PaymentsPage
          busy={saving}
          billingHistory={caseBillingHistory}
          billingUsage={caseBillingUsage}
          cases={cases}
          clients={clients}
          expenses={expenses}
          invoices={invoices}
          onSave={savePayment}
          onRefresh={loadWorkspace}
          payments={payments}
          providerStatus={paymentProviderStatus}
          preferences={settings?.payment_preferences}
          region={settings?.language_preferences}
          transactions={transactions}
        />
      case 'clients':
        return <ClientsPage busy={saving} clients={clients} onSave={saveClient} />
      case 'dictionary':
        return <DictionaryPage
          isAdmin={user?.is_admin}
          onSaveBookmark={saveDictionaryBookmark}
        />
      case 'knowledge':
        return <KnowledgeHubPage
          adminExempt={caseBillingUsage?.admin_exempt}
          featureAccess={caseBillingUsage?.feature_access}
          onUpgrade={(feature) => setUpgradePrompt({ feature })}
        />
      case 'legal-review':
        return user?.is_admin ? <LegalDataReviewPage /> : <DashboardHome cases={cases} clients={clients} invoices={invoices} initialReportState={reportReturnState} onNavigate={setPage} payments={payments} profiles={profiles} region={settings?.language_preferences} />
      case 'translate-pdf':
        return <PdfTranslatorPage />
      case 'settings':
        if (!settingsLoaded) return <div className="workspace-loading" aria-live="polite">Loading your settings…</div>
        if (!settings && settingsError) return <div className="content-card settings-load-failure"><span className="eyebrow">SETTINGS</span><h2>Settings could not be loaded</h2><p>Reload your account preferences before editing them.</p><button className="primary-button compact-button" onClick={onRetrySettings} type="button">Try again</button></div>
        return <SettingsPage
          onAppearanceChange={onAppearanceChange}
          onSettingsChange={onSettingsChange}
          settings={settings}
          settingsLoaded={settingsLoaded}
          themeMode={themeMode}
          user={user}
        />
      default:
        return (
          <DashboardHome
            cases={cases}
            clients={clients}
            invoices={invoices}
            initialReportState={reportReturnState}
            profiles={profiles}
                onEditCase={(item, reportState) => openCaseEditor(item, '/dashboard', reportState)}
            onNavigate={setPage}
            payments={payments}
            region={settings?.language_preferences}
          />
        )
    }
  }

  async function updatePayment(paymentId, data, onSaved) {
    setSaving(true)
    setError('')
    setNotice('')
    try {
      await authRequest(`/api/payments/${paymentId}`, {
        method: 'PUT',
        body: JSON.stringify(data),
      })
      await loadWorkspace()
      setNotice('Payment record updated.')
      onSaved?.()
      return true
    } catch (saveError) {
      setError(saveError.message)
      return false
    } finally {
      setSaving(false)
    }
  }

  async function deletePayment(paymentId) {
    if (!window.confirm('Remove this payment record?')) return
    setError('')
    setNotice('')
    try {
      await authRequest(`/api/payments/${paymentId}`, { method: 'DELETE' })
      await loadWorkspace()
      setNotice('Payment record voided.')
    } catch (err) {
      setError(err.message)
    }
  }

  // Determine active sidebar page from current route
  function handleNavigate(page) {
    if (page === 'create-case') {
      setEditingCase(null)
      setEditingReturnPath('')
      setReportReturnState(null)
    }
    navigate(`/dashboard/${page === 'overview' ? '' : page}`)
  }

  // Determine active page key from pathname
  function getActivePage() {
    const path = window.location.pathname
    if (path.endsWith('/cases')) return 'cases'
    if (path.endsWith('/create-case')) return 'create-case'
    if (path.endsWith('/clients')) return 'clients'
    if (path.endsWith('/payments')) return 'payments'
    if (path.endsWith('/plans')) return 'plans'
    if (path.endsWith('/dictionary')) return 'dictionary'
    if (path.endsWith('/knowledge')) return 'knowledge'
    if (path.endsWith('/translate-pdf')) return 'translate-pdf'
    if (path.endsWith('/legal-review')) return 'legal-review'
    if (path.endsWith('/settings')) return 'settings'
    return 'overview'
  }

  const activePage = getActivePage()
  const canAccessFeature = (feature) => Boolean(
    caseBillingUsage?.admin_exempt || caseBillingUsage?.feature_access?.[feature],
  )
  const beginPlanPurchase = (plan, pendingCase = null) => setPlanPurchase({ plan, pendingCase })

  if (loading) {
    return (
      <main className={workspaceShellClassName}>
        <div className="workspace-loading" aria-live="polite">Loading your workspace…</div>
      </main>
    )
  }

  return (
    <main className={workspaceShellClassName}>
      <header className={workspaceHeaderClassName}>
        <div className="min-w-0">
          <span className="workspace-brand">
            <span className="brand-mark" aria-hidden="true">L</span> Legal<span>Smart</span>
          </span>
          <h1>Welcome, {user?.name || 'there'}</h1>
        </div>
        <div className={workspaceHeaderActionsClassName}>
          <label className="profile-selector min-w-0 flex-[1_1_190px] max-[620px]:col-span-2 max-[620px]:w-full">
            <span className="sr-only">Active profile</span>
            <select
              aria-label="Active profile"
              className="w-full min-w-[150px] max-w-[220px] max-[1100px]:max-w-none"
              disabled={saving}
              onChange={(event) => switchProfile(event.target.value)}
              value={activeProfileId}
            >
              <optgroup label="My Profiles">
                {profiles.filter((profile) => profile.owner_id === user?.id).map((profile) => (
                  <option key={profile.id} value={profile.id}>
                    {profile.name} · {profile.category}
                  </option>
                ))}
              </optgroup>
              {profiles.some((profile) => profile.owner_id !== user?.id) && (
                <optgroup label="Shared Profiles">
                  {profiles.filter((profile) => profile.owner_id !== user?.id).map((profile) => (
                    <option key={profile.id} value={profile.id}>
                      {profile.name} · shared by {profile.owner_name || 'Profile owner'}
                    </option>
                  ))}
                </optgroup>
              )}
            </select>
          </label>
          <button
            className="secondary-button profile-create-button max-[620px]:w-full"
            disabled={saving}
            onClick={createProfile}
            type="button"
          >
            + Profile
          </button>
          {isActiveProfileOwner && (
            <button
              className="secondary-button profile-create-button max-[620px]:w-full"
              disabled={saving}
              onClick={() => setProfileTeamOpen(true)}
              type="button"
            >
              Manage team
            </button>
          )}
          <span className="header-page-label">{pageTitles[activePage] || 'Dashboard'}</span>
          {activePage !== 'settings' && <ThemeToggle className="max-[620px]:w-full" onToggle={onToggleTheme} theme={theme} />}
          <button
            className={`notification-button max-[620px]:col-span-2 max-[620px]:w-full${notificationPermission === 'granted' && settings?.notification_preferences?.hearing_reminders_in_app !== false ? ' notification-enabled' : ''}`}
            disabled={saving}
            onClick={enableNotifications}
            type="button"
          >
            <span aria-hidden="true">♧</span>
            {settings?.notification_preferences?.hearing_reminders_in_app === false
              ? 'Enable reminders'
              : notificationPermission === 'granted' ? 'Reminders on' : 'Enable reminders'}
            <span aria-hidden="true">{notificationPermission === 'granted' ? '🔔' : '🔕'}</span>
          </button>
          <button
            className="text-button dashboard-logout max-[620px]:col-span-2 max-[620px]:justify-self-end"
            disabled={authBusy}
            onClick={logout}
            type="button"
          >
            {authBusy ? 'Signing out…' : 'Sign out'}
          </button>
        </div>
      </header>

      <div className={workspaceLayoutClassName}>
        <Sidebar
          canCreateCase={canCreateCase}
          featureAccess={caseBillingUsage?.feature_access}
          isAdmin={user?.is_admin}
          onNavigate={handleNavigate}
          page={activePage}
        />
        <section className={workspaceMainClassName} aria-label={pageTitles[activePage] || 'Dashboard'}>
          {(error || notificationLinkError || settingsError || authError) && (
            <p className="workspace-alert workspace-error" role="alert">{authError || error || notificationLinkError || settingsError}</p>
          )}
          {notice && (
            <p className="workspace-alert workspace-success" role="status">{notice}</p>
          )}
          {reminderMessage && settings?.notification_preferences?.hearing_reminders_in_app !== false && (
            <div className="workspace-alert workspace-reminder" role="status">
              <span aria-hidden="true">✳</span>
              <span>{reminderMessage}</span>
              <button aria-label="Dismiss reminder" onClick={() => setReminderMessage('')} type="button">×</button>
            </div>
          )}
          <CaseUsageBanner usage={caseBillingUsage} onOpenBilling={() => handleNavigate('plans')} />

          <Routes>
            <Route index element={
              <DashboardHome
                cases={cases}
                clients={clients}
                canCreateCase={canCreateCase}
                initialReportState={reportReturnState}
                profiles={profiles}
                payments={payments}
                onEditCase={(item, reportState) => openCaseEditor(item, '/dashboard', reportState)}
                onNavigate={handleNavigate}
              />
            } />
            <Route path="overview" element={<Navigate to="/dashboard" replace />} />
            <Route path="create-case" element={
              linkedEditCaseId && !linkedEditCaseItem
                ? <Navigate to={`/dashboard/cases?caseId=${encodeURIComponent(linkedEditCaseId)}`} replace />
                : activeEditingCase?.can_edit === false
                  ? <div className="content-card empty-state"><h4>You have read-only access to this case.</h4><p>Ask the profile owner to change your case permissions.</p></div>
                  : !activeEditingCase && !canCreateCase
                    ? <div className="content-card empty-state"><h4>You cannot create cases in this profile.</h4><p>Ask the profile owner for case write access.</p></div>
                : <CreateCasePage
                    busy={saving}
                    caseItem={activeEditingCase}
                    clients={activeEditingCase
                      ? allProfileClients.filter((clientItem) => clientItem.profile_id === activeEditingCase.profile_id)
                      : clients}
                    members={activeEditingCase ? editingProfileMembers : profileMembers}
                    canManageAccess={activeEditingCase
                      ? profiles.find((profile) => profile.id === activeEditingCase.profile_id)?.owner_id === user?.id
                      : isActiveProfileOwner}
                    onCancel={() => {
                      setEditingCase(null)
                      navigate(editingReturnPath || '/dashboard')
                      setEditingReturnPath('')
                    }}
                    onSave={saveCase}
                  />
            } />
            <Route path="cases" element={
              notificationCaseItem
                ? <Navigate
                    to="/dashboard/create-case"
                    replace
                    state={{ notificationCaseId: notificationCaseItem.id }}
                  />
                : <CasesPage
                    cases={allProfileCases}
                    clients={allProfileClients}
                    canCreateCase={canCreateCase}
                    profiles={profileOverview}
                    onCreate={() => {
                      setEditingCase(null)
                      setEditingReturnPath('/dashboard/cases')
                      setReportReturnState(null)
                      navigate('/dashboard/create-case')
                    }}
                    onDelete={deleteCase}
                    onEdit={(item) => {
                      openCaseEditor(item, '/dashboard/cases')
                    }}
                  />
            } />
            <Route path="payments" element={
              canAccessFeature('payment_management') ? <PaymentsPage
                busy={saving}
                billingHistory={caseBillingHistory}
                billingUsage={caseBillingUsage}
                cases={cases}
                clients={clients}
                expenses={expenses}
                invoices={invoices}
                onRefresh={loadWorkspace}
                preferences={settings?.payment_preferences}
                providerStatus={paymentProviderStatus}
                region={settings?.language_preferences}
                onSave={savePayment}
                onUpdate={updatePayment}
                onDelete={deletePayment}
                payments={payments}
                transactions={transactions}
              /> : <PlanUpgradePrompt
                feature="payment_management"
                onClose={() => handleNavigate('overview')}
                onSelectPlan={(plan) => beginPlanPurchase(plan)}
                usage={caseBillingUsage}
              />
            } />
            <Route path="plans" element={<PlansPage onSelectPlan={(plan) => beginPlanPurchase(plan)} usage={caseBillingUsage} />} />
            <Route path="clients" element={
              <ClientsPage
                busy={saving}
                canDelete={canDeleteClients}
                canRead={canReadClients}
                canWrite={canWriteClients}
                clients={clients}
                onSave={saveClient}
                onUpdate={updateClient}
                onDelete={deleteClient}
              />
            } />
            <Route path="knowledge" element={
              <KnowledgeHubPage
                adminExempt={caseBillingUsage?.admin_exempt}
                featureAccess={caseBillingUsage?.feature_access}
                onUpgrade={(feature) => setUpgradePrompt({ feature })}
              />
            } />
            <Route path="dictionary" element={<DictionaryPage
              isAdmin={user?.is_admin}
              onSaveBookmark={saveDictionaryBookmark}
            />} />
            <Route path="translate-pdf" element={<PdfTranslatorPage />} />
            <Route path="legal-review" element={
              user?.is_admin
                ? <LegalDataReviewPage />
                : <Navigate to="/dashboard" replace />
            } />
            <Route path="settings" element={
              <SettingsPage
                billingHistory={caseBillingHistory}
                billingUsage={caseBillingUsage}
                onOpenPlans={() => handleNavigate('plans')}
                onAppearanceChange={onAppearanceChange}
                onSelectPlan={(plan) => beginPlanPurchase(plan)}
                onSettingsChange={onSettingsChange}
                settings={settings}
                settingsLoaded={settingsLoaded}
                theme={theme}
                themeMode={themeMode}
                user={user}
              />
            } />
            <Route path="*" element={<Navigate to="/dashboard" replace />} />
          </Routes>
        </section>
      </div>
      {upgradePrompt && <PlanUpgradePrompt
        feature={upgradePrompt.feature}
        onClose={() => setUpgradePrompt(null)}
        onSelectPlan={(plan) => {
          beginPlanPurchase(plan, upgradePrompt.pendingCase)
          setUpgradePrompt(null)
        }}
        usage={caseBillingUsage}
      />}
      {planPurchase && <PlanPurchaseDialog
        onClose={() => setPlanPurchase(null)}
        onComplete={completePlanPurchase}
        pendingCase={planPurchase.pendingCase}
        plan={planPurchase.plan}
        usage={caseBillingUsage}
      />}
      <ProfileTeamDialog
        open={profileTeamOpen}
        profileId={activeProfileId}
        profileName={activeProfile?.name}
        onClose={() => setProfileTeamOpen(false)}
        onChanged={loadWorkspace}
      />

      <footer className="workspace-footer">
        <span>Legal practice management</span>
        <span>© 2026 LegalSmart</span>
      </footer>
    </main>
  )
}
