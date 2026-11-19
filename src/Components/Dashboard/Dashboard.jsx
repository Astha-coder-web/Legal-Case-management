import { useCallback, useEffect, useRef, useState } from 'react'
import { Navigate, Route, Routes, useNavigate } from 'react-router-dom'
import { useAuth } from '../../Auth/useAuth.js'
import { authRequest, fetchAllPages } from '../../Auth/authApi.js'
import CasesPage from './CasesPage.jsx'
import ClientsPage from './ClientsPage.jsx'
import CreateCasePage from './CreateCasePage.jsx'
import DashboardHome from './DashboardHome.jsx'
import DictionaryPage from './DictionaryPage.jsx'
import PaymentsPage from './PaymentsPage.jsx'
import Sidebar from './Sidebar.jsx'
import ThemeToggle from '../ThemeToggle.jsx'
import './dashboard.css'

const pageTitles = {
  '': 'Overview',
  overview: 'Overview',
  'create-case': 'Create a case',
  'edit-case': 'Edit case',
  cases: 'All cases',
  payments: 'Payment ledger',
  clients: 'All clients',
  dictionary: 'Legal dictionary',
}

export default function Dashboard({ theme, onToggleTheme }) {
  const { user, error: authError, busy: authBusy, logout } = useAuth()
  const navigate = useNavigate()
  const [cases, setCases] = useState([])
  const [editingCase, setEditingCase] = useState(null)
  const [clients, setClients] = useState([])
  const [payments, setPayments] = useState([])
  const [loading, setLoading] = useState(true)
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')
  const [reminderMessage, setReminderMessage] = useState('')
  const [currentPage, setCurrentPage] = useState('overview')
  const [notificationPermission, setNotificationPermission] = useState(
    () => ('Notification' in window ? Notification.permission : 'unsupported'),
  )
  const handledReminders = useRef(new Set())

  useEffect(() => {
    document.title = `${pageTitles[currentPage] || 'Dashboard'} | LegalSmart`
  }, [currentPage])

  const loadWorkspace = useCallback(async () => {
    // Load all pages for each collection
    const [loadedCases, loadedClients, loadedPayments] = await Promise.all([
      fetchAllPages('/api/cases'),
      fetchAllPages('/api/clients'),
      fetchAllPages('/api/payments'),
    ])
    setCases(loadedCases)
    setClients(loadedClients)
    setPayments(loadedPayments)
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
    async function checkReminders() {
      try {
        const reminders = await authRequest('/api/reminders/pending')
        if (!Array.isArray(reminders)) return
        for (const reminder of reminders) {
          if (!mounted || handledReminders.current.has(reminder.id)) continue
          handledReminders.current.add(reminder.id)
          const title = `Hearing reminder: ${reminder.case_name}`
          const time = new Intl.DateTimeFormat(undefined, {
            dateStyle: 'medium',
            timeStyle: 'short',
          }).format(new Date(reminder.hearing_at))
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
  }, [])

  async function enableNotifications() {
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
    const { attachments, ...caseFields } = data
    let savedCase
    try {
      savedCase = await authRequest(
        editingCase ? `/api/cases/${editingCase.id}` : '/api/cases',
        { method: editingCase ? 'PUT' : 'POST', body: JSON.stringify(caseFields) },
      )
    } catch (saveError) {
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
      await loadWorkspace()
      setNotice(editingCase ? 'Case updated.' : 'Case saved with its hearing reminder.')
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
    setCurrentPage(page)
    navigate(`/dashboard/${page === 'overview' ? '' : page}`)
  }

  // Determine active page key from pathname
  function getActivePage() {
    const path = window.location.pathname
    if (path.endsWith('/cases')) return 'cases'
    if (path.endsWith('/create-case')) return 'create-case'
    if (path.endsWith('/clients')) return 'clients'
    if (path.endsWith('/payments')) return 'payments'
    if (path.endsWith('/dictionary')) return 'dictionary'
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
          <ThemeToggle onToggle={onToggleTheme} theme={theme} />
          <button
            className={`notification-button${notificationPermission === 'granted' ? ' notification-enabled' : ''}`}
            disabled={notificationPermission === 'granted' || notificationPermission === 'unsupported'}
            onClick={enableNotifications}
            type="button"
          >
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
        <Sidebar onNavigate={handleNavigate} page={activePage} />
        <section className="workspace-main" aria-label={pageTitles[activePage] || 'Dashboard'}>
          {(error || authError) && (
            <p className="workspace-alert workspace-error" role="alert">{authError || error}</p>
          )}
          {notice && (
            <p className="workspace-alert workspace-success" role="status">{notice}</p>
          )}
          {reminderMessage && (
            <div className="workspace-alert workspace-reminder" role="status">
              <span aria-hidden="true">✳</span>
              <span>{reminderMessage}</span>
              <button aria-label="Dismiss reminder" onClick={() => setReminderMessage('')} type="button">×</button>
            </div>
          )}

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
              <CreateCasePage
                busy={saving}
                caseItem={editingCase}
                clients={clients}
                onCancel={() => {
                  setEditingCase(null)
                  navigate('/dashboard')
                }}
                onSave={saveCase}
              />
            } />
            <Route path="cases" element={
              <CasesPage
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
                onSave={savePayment}
                onUpdate={updatePayment}
                onDelete={deletePayment}
                payments={payments}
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
            <Route path="dictionary" element={<DictionaryPage />} />
            <Route path="*" element={<Navigate to="/dashboard" replace />} />
          </Routes>
        </section>
      </div>

      <footer className="workspace-footer">
        <span>Legal practice management</span>
        <span>© 2026 LegalSmart</span>
      </footer>
    </main>
  )
}
