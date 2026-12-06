import { useCallback, useEffect, useRef, useState } from 'react'
import { Navigate, Route, Routes, useLocation, useNavigate } from 'react-router-dom'
import { useAuth } from '../../Auth/useAuth.js'
import { authRequest, fetchAllPages } from '../../Auth/authApi.js'
import CasesPage from './CasesPage.jsx'
import CasePaymentDialog from './CasePaymentDialog.jsx'
import CaseUsageBanner from './CaseUsageBanner.jsx'
import ClientsPage from './ClientsPage.jsx'
import CreateCasePage from './CreateCasePage.jsx'
import DashboardHome from './DashboardHome.jsx'
import KnowledgeHubPage from './KnowledgeHubPage.jsx'
import LegalDataReviewPage from './LegalDataReviewPage.jsx'
import PaymentsPage from './PaymentsPage.jsx'
import PdfTranslatorPage from './PdfTranslatorPage.jsx'
import SettingsPage from './SettingsPage.jsx'
import { formatUserDate } from './formatUserDate.js'
import Sidebar from './Sidebar.jsx'
import ThemeToggle from '../ThemeToggle.jsx'
import './dashboard.css'

const pageTitles = {
  '': 'Overview',
  overview: 'Overview',
  'create-case': 'Create a case',
  'edit-case': 'Edit case',
  cases: 'All cases',
  payments: 'Payments & billing',
  clients: 'All clients',
  knowledge: 'Legal knowledge hub',
  'legal-review': 'Legal data review',
  'translate-pdf': 'Translate legal documents',
  settings: 'Settings',
}

const validDashboardPages = new Set([
  'overview', 'create-case', 'cases', 'payments', 'clients', 'knowledge',
  'legal-review', 'translate-pdf', 'settings',
])

export default function Dashboard({ theme, themeMode, onToggleTheme, onAppearanceChange, settings, settingsLoaded, settingsError, onSettingsChange, onRetrySettings }) {
  const { user, error: authError, setPage, logout, busy: authBusy } = useAuth()
  const navigate = useNavigate()
  const location = useLocation()
  const [cases, setCases] = useState([])
  const [editingCase, setEditingCase] = useState(null)
  const [clients, setClients] = useState([])
  const [payments, setPayments] = useState([])
  const [invoices, setInvoices] = useState([])
  const [transactions, setTransactions] = useState([])
  const [expenses, setExpenses] = useState([])
  const [paymentProviderStatus, setPaymentProviderStatus] = useState({})
  const [caseBillingUsage, setCaseBillingUsage] = useState(null)
  const [caseBillingHistory, setCaseBillingHistory] = useState([])
  const [casePaymentRequest, setCasePaymentRequest] = useState(null)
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

  useEffect(() => {
    document.title = `${pageTitles[currentPage] || 'Dashboard'} | LegalSmart`
  }, [currentPage])

  const loadWorkspace = useCallback(async () => {
    // Load all pages for each collection
    const [loadedCases, loadedClients, loadedPayments, loadedInvoices, loadedTransactions, loadedExpenses, providerStatus, billingUsage, billingHistory] = await Promise.all([
      fetchAllPages('/api/cases'),
      fetchAllPages('/api/clients'),
      fetchAllPages('/api/payments'),
      authRequest('/api/payments/invoices'),
      authRequest('/api/payments/transactions'),
      authRequest('/api/payments/expenses?include_voided=true'),
      authRequest('/api/payments/provider-status'),
      authRequest('/api/billing/usage'),
      authRequest('/api/billing/history'),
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
    return { billingUsage }
  }, [])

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

  async function enableNotifications() {
    if (settings?.notification_preferences?.hearing_reminders_in_app === false) {
      setPage('settings')
      return
    }
    if (!('Notification' in window)) {
      setNotificationPermission('unsupported')
      return
    }
    const permission = await Notification.requestPermission()
    setNotificationPermission(permission)
    if (permission === 'granted') {
      setNotice('Browser reminders are enabled while this dashboard is open.')
      setError('')
    } else {
      setError('Notifications were not enabled. Keep this dashboard open to see reminder alerts here.')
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
      const paymentRequired = saveError.status === 402 && saveError.payload?.detail?.code === 'CASE_PAYMENT_REQUIRED'
      if (paymentRequired) {
        setCasePaymentRequest({
          id: saveError.payload.detail.pending_case_request_id,
          case_name: caseFields.case_name,
          attachments,
        })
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
      const freeQuotaUsed = !activeEditingCase
        && !billingUsage.admin_exempt
        && billingUsage.free_cases_remaining === 0
      setNotice(activeEditingCase
        ? 'Case updated.'
        : freeQuotaUsed
          ? 'Your fifth free case was saved. You can continue with an additional case after its payment is confirmed.'
          : 'Case saved with its hearing reminder.')
      setEditingCase(null)
      navigate('/dashboard/cases')
    } catch (saveError) {
      try { await loadWorkspace() } catch { /* ignore reload errors */ }
      setEditingCase(null)
      navigate('/dashboard/cases')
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
      setNotice(`Payment verified and case saved.${attachmentError}`)
      setError('')
      setEditingCase(null)
      setPage('cases')
    } catch (reloadError) {
      setError(`The case was saved, but workspace refresh failed: ${reloadError.message}${attachmentError}`)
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
            cases={cases}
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
      case 'knowledge':
        return <KnowledgeHubPage isAdmin={user?.is_admin} />
      case 'legal-review':
        return user?.is_admin ? <LegalDataReviewPage /> : <DashboardHome cases={cases} clients={clients} invoices={invoices} onNavigate={setPage} payments={payments} region={settings?.language_preferences} />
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
            onEditCase={(item) => {
              setEditingCase(item)
              setPage('create-case')
            }}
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
    navigate(`/dashboard/${page === 'overview' ? '' : page}`)
  }

  // Determine active page key from pathname
  function getActivePage() {
    const path = window.location.pathname
    if (path.endsWith('/cases')) return 'cases'
    if (path.endsWith('/create-case')) return 'create-case'
    if (path.endsWith('/clients')) return 'clients'
    if (path.endsWith('/payments')) return 'payments'
    if (path.endsWith('/knowledge') || path.endsWith('/dictionary')) return 'knowledge'
    if (path.endsWith('/translate-pdf')) return 'translate-pdf'
    if (path.endsWith('/legal-review')) return 'legal-review'
    if (path.endsWith('/settings')) return 'settings'
    return 'overview'
  }

  const activePage = getActivePage()

  if (loading) {
    return (
      <main className="workspace-shell">
        <div className="workspace-loading" aria-live="polite">Loading your workspace…</div>
      </main>
    )
  }

  return (
    <main className="workspace-shell">
      <header className="workspace-header">
        <div>
          <span className="workspace-brand">
            <span className="brand-mark" aria-hidden="true">L</span> Legal<span>Smart</span>
          </span>
          <h1>Welcome, {user?.name || 'there'}</h1>
        </div>
        <div className="workspace-header-actions">
          <span className="header-page-label">{pageTitles[activePage] || 'Dashboard'}</span>
          {activePage !== 'settings' && <ThemeToggle onToggle={onToggleTheme} theme={theme} />}
          <button
            className={`notification-button${notificationPermission === 'granted' && settings?.notification_preferences?.hearing_reminders_in_app !== false ? ' notification-enabled' : ''}`}
            disabled={settingsLoaded && settings?.notification_preferences?.hearing_reminders_in_app !== false && (notificationPermission === 'granted' || notificationPermission === 'unsupported')}
            onClick={enableNotifications}
            type="button"
          >
            <span aria-hidden="true">♧</span>
            {settings?.notification_preferences?.hearing_reminders_in_app === false
              ? 'Reminders off in Settings'
              : notificationPermission === 'granted' ? 'Reminders on' : 'Enable reminders'}
            <span aria-hidden="true">{notificationPermission === 'granted' ? '🔔' : '🔕'}</span>
            {notificationPermission === 'granted' ? 'Reminders on' : 'Enable reminders'}
          </button>
          <button
            className="text-button dashboard-logout"
            disabled={authBusy}
            onClick={logout}
            type="button"
          >
            {authBusy ? 'Signing out…' : 'Sign out'}
          </button>
        </div>
      </header>

      <div className="workspace-layout">
        <Sidebar isAdmin={user?.is_admin} onNavigate={handleNavigate} page={activePage} />
        <section className="workspace-main" aria-label={pageTitles[activePage] || 'Dashboard'}>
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
          <CaseUsageBanner usage={caseBillingUsage} onOpenBilling={() => setPage('payments')} />

          <Routes>
            <Route index element={
              <DashboardHome
                cases={cases}
                clients={clients}
                payments={payments}
                onEditCase={(item) => {
                  setEditingCase(item)
                  navigate('/dashboard/create-case')
                }}
                onNavigate={handleNavigate}
              />
            } />
            <Route path="overview" element={<Navigate to="/dashboard" replace />} />
            <Route path="create-case" element={
              linkedEditCaseId && !linkedEditCaseItem
                ? <Navigate to={`/dashboard/cases?caseId=${encodeURIComponent(linkedEditCaseId)}`} replace />
                : <CreateCasePage
                    busy={saving}
                    caseItem={activeEditingCase}
                    clients={clients}
                    onCancel={() => {
                      setEditingCase(null)
                      navigate('/dashboard')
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
                    cases={cases}
                    onCreate={() => {
                      setEditingCase(null)
                      navigate('/dashboard/create-case')
                    }}
                    onDelete={deleteCase}
                    onEdit={(item) => {
                      setEditingCase(item)
                      navigate('/dashboard/create-case')
                    }}
                  />
            } />
            <Route path="payments" element={
              <PaymentsPage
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
              />
            } />
            <Route path="clients" element={
              <ClientsPage
                busy={saving}
                clients={clients}
                onSave={saveClient}
                onUpdate={updateClient}
                onDelete={deleteClient}
              />
            } />
            <Route path="knowledge" element={<KnowledgeHubPage isAdmin={user?.is_admin} />} />
            <Route path="dictionary" element={<Navigate to="/dashboard/knowledge" replace />} />
            <Route path="translate-pdf" element={<PdfTranslatorPage />} />
            <Route path="legal-review" element={
              user?.is_admin
                ? <LegalDataReviewPage />
                : <Navigate to="/dashboard" replace />
            } />
            <Route path="settings" element={
              <SettingsPage
                onAppearanceChange={onAppearanceChange}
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
      {casePaymentRequest && <CasePaymentDialog
        onClose={() => setCasePaymentRequest(null)}
        onComplete={completePaidCase}
        pendingCase={casePaymentRequest}
        usage={caseBillingUsage}
      />}

      <footer className="workspace-footer">
        <span>Legal practice management</span>
        <span>© 2026 LegalSmart</span>
      </footer>
    </main>
  )
}
