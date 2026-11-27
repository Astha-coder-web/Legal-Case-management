import { useEffect, useMemo, useState } from 'react'
import { authBlobRequest, authRequest } from '../../Auth/authApi.js'
import CasePaymentDialog from './CasePaymentDialog.jsx'
import { formatUserDate } from './formatUserDate.js'
import './payments.css'

const INR = new Intl.NumberFormat('en-IN', { style: 'currency', currency: 'INR' })
const paise = (value = 0) => INR.format(Number(value || 0) / 100)
const rupeesToPaise = (value) => Math.round(Number(value) * 100)
const localDateValue = (value = new Date()) => {
  const date = new Date(value)
  date.setMinutes(date.getMinutes() - date.getTimezoneOffset())
  return date.toISOString().slice(0, 10)
}
const localDateTimeIso = (value) => new Date(`${value}T12:00:00`).toISOString()
const newIdempotencyKey = () => globalThis.crypto?.randomUUID?.()
  || `${Date.now().toString(36)}-${Math.random().toString(36).slice(2)}`

function downloadBlob(blob, filename) {
  const url = URL.createObjectURL(blob)
  const anchor = document.createElement('a')
  anchor.href = url
  anchor.download = filename
  anchor.click()
  URL.revokeObjectURL(url)
}

function Stat({ label, value, detail, icon }) {
  return <article className="finance-stat"><span aria-hidden="true" className="finance-stat-icon">{icon}</span><span className="finance-stat-label">{label}</span><strong>{value}</strong><small>{detail}</small></article>
}

function invoiceStatus(invoice) {
  if (invoice.outstanding_amount_paise <= 0) return 'Paid'
  if (invoice.amount_paid_paise > 0) return 'Partially paid'
  if (invoice.invoice_status === 'authorized' || invoice.invoice_status === 'payment_pending') return 'Payment pending'
  if (invoice.invoice_status === 'overdue') return 'Overdue'
  if (invoice.invoice_status === 'draft') return 'Draft'
  return 'Sent'
}

function statusLabel(value = '') {
  return String(value || 'recorded').replaceAll('_', ' ')
}

export default function PaymentsPage({
  payments = [], invoices = [], transactions = [], expenses = [], providerStatus = {},
  clients = [], cases = [], onRefresh, preferences = {}, region = {},
  billingUsage = null, billingHistory = [],
}) {
  const [tab, setTab] = useState('activity')
  const [query, setQuery] = useState('')
  const [directionFilter, setDirectionFilter] = useState('all')
  const [invoiceFilter, setInvoiceFilter] = useState('all')
  const [page, setPage] = useState(1)
  const [modal, setModal] = useState(null)
  const [detail, setDetail] = useState(null)
  const [working, setWorking] = useState(false)
  const [message, setMessage] = useState('')
  const [error, setError] = useState('')
  const [receiptKey, setReceiptKey] = useState('')
  const [payoutKey, setPayoutKey] = useState('')
  const [payouts, setPayouts] = useState([])
  const [payoutGateway, setPayoutGateway] = useState({ connected: false, secure_storage_configured: false })
  const [payoutDestinationType, setPayoutDestinationType] = useState('bank_account')
  const [payoutEnvironment, setPayoutEnvironment] = useState('test')
  const [today] = useState(() => localDateValue())
  const currency = preferences.default_currency || region.currency || 'INR'
  const pageSize = 12

  const invoiceById = useMemo(() => new Map(invoices.map((invoice) => [invoice.id, invoice])), [invoices])
  async function refreshPayoutData() {
    const [loadedPayouts, gateway] = await Promise.all([
      authRequest('/api/payments/payouts'),
      authRequest('/api/payments/payout-status'),
    ])
    setPayouts(loadedPayouts)
    setPayoutGateway(gateway)
  }

  useEffect(() => {
    let active = true
    Promise.all([authRequest('/api/payments/payouts'), authRequest('/api/payments/payout-status')])
      .then(([loadedPayouts, gateway]) => {
        if (!active) return
        setPayouts(loadedPayouts)
        setPayoutGateway(gateway)
      })
      .catch((loadError) => { if (active) setError(loadError.message) })
    return () => { active = false }
  }, [])

  const activity = useMemo(() => {
    const receivedRows = transactions.map((transaction) => {
      const invoice = invoiceById.get(transaction.invoice_id)
      const directReceipt = transaction.record_type === 'manual_receipt'
      return {
        id: `receipt-${transaction.id}`,
        source: 'transaction',
        direction: 'received',
        contact: directReceipt ? transaction.payer_name : invoice?.client_name || transaction.payer_name || 'Client',
        description: directReceipt ? transaction.description : invoice?.description || transaction.description || 'Invoice payment',
        context: invoice ? invoice.invoice_number : transaction.case_name || (directReceipt ? 'Direct payment' : 'Payment record'),
        amount: transaction.amount_paise || 0,
        date: transaction.captured_at || transaction.created_at,
        method: transaction.payment_method || transaction.provider || 'Payment',
        reference: transaction.razorpay_payment_id || transaction.reference || '',
        status: transaction.payment_status || 'recorded',
        transaction,
        invoice,
      }
    })
    const paidRows = expenses.map((expense) => ({
      id: `expense-${expense.id}`,
      source: 'expense',
      direction: 'paid',
      contact: expense.recipient || 'Recipient not listed',
      description: expense.description,
      context: [expense.case_name, String(expense.category || 'Practice expense').replaceAll('_', ' ')].filter(Boolean).join(' | '),
      amount: expense.amount_paise || 0,
      date: expense.expense_date || expense.created_at,
      method: expense.payment_method || 'Recorded payment',
      reference: expense.reference || '',
      status: expense.voided_at ? 'voided' : 'recorded',
      expense,
    }))
    const payoutRows = payouts.map((payout) => ({
      id: `payout-${payout.id}`,
      source: 'payout',
      direction: 'paid',
      contact: payout.payee_name,
      description: payout.description,
      context: [payout.case_name, payout.destination_masked].filter(Boolean).join(' | ') || 'RazorpayX payout',
      amount: payout.amount_paise || 0,
      date: payout.created_at,
      method: `RazorpayX ${payout.environment || 'test'} ${payout.payment_mode || ''}`.trim(),
      reference: payout.utr || payout.reference || payout.razorpay_payout_id || '',
      status: payout.gateway_status || 'processing',
      payout,
    }))
    const earlierRows = payments.map((record) => ({
      id: `earlier-${record.id}`,
      source: 'legacy',
      direction: 'legacy',
      contact: 'Earlier payment entry',
      description: record.description,
      context: 'Historical record',
      amount: record.amount_cents || 0,
      date: record.due_at || record.created_at,
      method: 'Earlier format',
      reference: '',
      status: record.status || 'recorded',
      legacy: record,
      legacyCurrency: record.currency || currency,
    }))
    return [...receivedRows, ...paidRows, ...payoutRows, ...earlierRows].sort((left, right) => (
      new Date(right.date || 0).getTime() - new Date(left.date || 0).getTime()
    ))
  }, [transactions, expenses, payouts, payments, invoiceById, currency])

  const receivedDirect = transactions
    .filter((item) => item.record_type === 'manual_receipt' && !item.invoice_id && item.payment_status === 'paid')
    .reduce((total, item) => total + Number(item.amount_paise || 0), 0)
  const receivedByInvoice = invoices.reduce((total, item) => total + Number(item.amount_paid_paise || 0), 0)
  const receivedTotal = receivedDirect + receivedByInvoice
  const paidTotal = expenses.filter((item) => !item.voided_at).reduce((total, item) => total + Number(item.amount_paise || 0), 0)
    + payouts.filter((item) => item.gateway_status === 'processed').reduce((total, item) => total + Number(item.amount_paise || 0) + Number(item.fees_paise || 0) + Number(item.tax_paise || 0), 0)
  const activeExpenseCount = expenses.filter((item) => !item.voided_at).length
  const processedPayoutCount = payouts.filter((item) => item.gateway_status === 'processed').length
  const pendingPayoutCount = payouts.filter((item) => ['queued', 'pending', 'processing', 'submitting', 'needs_reconciliation'].includes(item.gateway_status)).length
  const outstandingTotal = invoices.reduce((total, item) => total + Number(item.outstanding_amount_paise || 0), 0)
  const capturedCount = transactions.filter((item) => item.payment_status === 'captured').length

  const visibleActivity = activity.filter((item) => {
    const text = `${item.contact} ${item.description} ${item.context} ${item.reference} ${item.method}`.toLowerCase()
    return (!query || text.includes(query.toLowerCase()))
      && (directionFilter === 'all' || item.direction === directionFilter)
  })
  const pageCount = Math.max(1, Math.ceil(visibleActivity.length / pageSize))
  const pageRows = visibleActivity.slice((page - 1) * pageSize, page * pageSize)
  const visibleInvoices = invoices.filter((invoice) => {
    const text = `${invoice.invoice_number} ${invoice.client_name} ${invoice.case_name} ${invoice.description}`.toLowerCase()
    return (!query || text.includes(query.toLowerCase()))
      && (invoiceFilter === 'all' || invoiceStatus(invoice).toLowerCase() === invoiceFilter)
  })

  async function refresh() {
    setPage(1)
    await onRefresh?.()
    await refreshPayoutData()
  }

  async function saveRequest(path, options, successMessage) {
    setWorking(true)
    setError('')
    setMessage('')
    try {
      const result = await authRequest(path, options)
      await refresh()
      setMessage(successMessage)
      return result
    } catch (requestError) {
      setError(requestError.message)
      return null
    } finally {
      setWorking(false)
    }
  }

  async function recordReceived(event) {
    event.preventDefault()
    const form = new FormData(event.currentTarget)
    const result = await saveRequest('/api/payments/received', {
      method: 'POST',
      headers: { 'Idempotency-Key': receiptKey },
      body: JSON.stringify({
        payer_name: String(form.get('payer_name')).trim(),
        description: String(form.get('description')).trim(),
        amount_paise: rupeesToPaise(form.get('amount')),
        payment_method: form.get('payment_method'),
        received_at: localDateTimeIso(form.get('received_at')),
        case_id: form.get('case_id') || null,
        reference: String(form.get('reference') || '').trim(),
        notes: String(form.get('notes') || '').trim(),
        confirm_received: form.get('confirm_received') === 'on',
      }),
    }, 'Money received and added to your records.')
    if (result) setModal(null)
  }

  async function recordExpense(event) {
    event.preventDefault()
    const form = new FormData(event.currentTarget)
    const result = await saveRequest('/api/payments/expenses', {
      method: 'POST',
      body: JSON.stringify({
        description: String(form.get('description')).trim(),
        category: form.get('category'),
        amount_paise: rupeesToPaise(form.get('amount')),
        expense_date: localDateTimeIso(form.get('expense_date')),
        case_id: form.get('case_id') || null,
        recipient: String(form.get('recipient') || '').trim(),
        payment_method: form.get('payment_method'),
        reference: String(form.get('reference') || '').trim(),
        notes: String(form.get('notes') || '').trim(),
      }),
    }, 'Money paid and added to your records.')
    if (result) setModal(null)
  }

  async function connectPayoutAccount(event) {
    event.preventDefault()
    const form = new FormData(event.currentTarget)
    setWorking(true)
    setError('')
    setMessage('')
    try {
      const saved = await authRequest('/api/payments/payout-account', {
        method: 'PUT',
        body: JSON.stringify({
          key_id: String(form.get('key_id')).trim(),
          key_secret: String(form.get('key_secret')),
          account_number: String(form.get('account_number')).trim(),
          webhook_secret: String(form.get('webhook_secret')),
        }),
      })
      setPayoutGateway(saved)
      setModal(null)
      setMessage('Your RazorpayX payout account is connected securely.')
      await refreshPayoutData()
    } catch (requestError) {
      setError(requestError.message)
    } finally {
      setWorking(false)
    }
  }

  async function recordGatewayPayout(event) {
    event.preventDefault()
    const form = new FormData(event.currentTarget)
    setWorking(true)
    setError('')
    setMessage('')
    try {
      const result = await authRequest('/api/payments/payouts', {
        method: 'POST',
        headers: { 'Idempotency-Key': payoutKey },
        body: JSON.stringify({
          payee_name: String(form.get('payee_name')).trim(),
          description: String(form.get('description')).trim(),
          amount_paise: rupeesToPaise(form.get('amount')),
          destination_type: payoutDestinationType,
          environment: payoutEnvironment,
          bank_account_number: payoutDestinationType === 'bank_account' ? String(form.get('bank_account_number')) : null,
          bank_ifsc: payoutDestinationType === 'bank_account' ? String(form.get('bank_ifsc')).trim().toUpperCase() : null,
          vpa_address: payoutDestinationType === 'vpa' ? String(form.get('vpa_address')).trim() : null,
          payment_mode: form.get('payment_mode'),
          email: String(form.get('email') || '').trim(),
          phone: String(form.get('phone') || '').trim(),
          case_id: form.get('case_id') || null,
          purpose: form.get('purpose'),
          reference: String(form.get('reference') || '').trim(),
          notes: String(form.get('notes') || '').trim(),
          confirm_payout: form.get('confirm_payout') === 'on',
          confirm_live_payout: form.get('confirm_live_payout') === 'on',
        }),
      })
      await refresh()
      setModal(null)
      if (result.gateway_status === 'processed') setMessage('RazorpayX confirms the payout was processed.')
      else if (result.gateway_status === 'needs_reconciliation') setMessage('RazorpayX response is still being reconciled. Use the same record’s safe retry or refresh action; do not create a second payout.')
      else if (result.gateway_status === 'failed' || result.gateway_status === 'reversed' || result.gateway_status === 'rejected') setError(`RazorpayX status: ${statusLabel(result.gateway_status)}. The record was retained in All activity.`)
      else setMessage(`RazorpayX accepted the request. Current status: ${statusLabel(result.gateway_status)}.`)
    } catch (requestError) {
      setError(requestError.message)
    } finally {
      setWorking(false)
    }
  }

  async function refreshPayoutStatus(payout) {
    setWorking(true)
    setError('')
    try {
      await authRequest(`/api/payments/payouts/${payout.id}/refresh`)
      await refreshPayoutData()
      setMessage('RazorpayX payout status refreshed.')
    } catch (requestError) {
      setError(requestError.message)
    } finally {
      setWorking(false)
    }
  }

  async function retryPayout(payout) {
    setWorking(true)
    setError('')
    try {
      const result = await authRequest(`/api/payments/payouts/${payout.id}/retry`, { method: 'POST' })
      await refreshPayoutData()
      setMessage(`Payout retry checked using its original idempotency key. Current status: ${statusLabel(result.gateway_status)}.`)
    } catch (requestError) {
      setError(requestError.message)
    } finally {
      setWorking(false)
    }
  }

  async function createInvoice(event) {
    event.preventDefault()
    const form = new FormData(event.currentTarget)
    const result = await saveRequest('/api/payments/invoices', {
      method: 'POST',
      body: JSON.stringify({
        client_id: form.get('client_id'),
        case_id: form.get('case_id') || null,
        description: String(form.get('description')).trim(),
        subtotal_paise: rupeesToPaise(form.get('amount')),
        tax_paise: rupeesToPaise(form.get('tax') || 0),
        tax_label: String(form.get('tax_label') || '').trim(),
        due_date: form.get('due_date') ? new Date(`${form.get('due_date')}T23:59:00+05:30`).toISOString() : null,
      }),
    }, 'Invoice created.')
    if (result) setModal(null)
  }

  async function recordInvoicePayment(event) {
    event.preventDefault()
    if (!detail) return
    const form = new FormData(event.currentTarget)
    const result = await saveRequest(`/api/payments/invoices/${detail.invoice.id}/manual-payment`, {
      method: 'POST',
      body: JSON.stringify({
        amount_paise: rupeesToPaise(form.get('amount')),
        payment_method: form.get('payment_method'),
        reference: String(form.get('reference') || '').trim(),
        notes: String(form.get('notes') || '').trim(),
        confirm_received: form.get('confirm_received') === 'on',
      }),
    }, 'Payment received and applied to the invoice.')
    if (result) {
      setDetail(await authRequest(`/api/payments/invoices/${detail.invoice.id}`).catch(() => detail))
    }
  }

  async function openInvoice(invoice) {
    setWorking(true)
    setError('')
    try {
      setDetail(await authRequest(`/api/payments/invoices/${invoice.id}`))
      setModal('invoice-detail')
    } catch (requestError) {
      setError(requestError.message)
    } finally {
      setWorking(false)
    }
  }

  async function shareInvoice(invoice) {
    const result = await saveRequest(`/api/payments/invoices/${invoice.id}/share`, { method: 'POST' }, '')
    if (!result) return
    try {
      await navigator.clipboard.writeText(result.url)
      setMessage(`${providerStatus.checkout_available ? 'Payment' : 'Invoice'} link for ${result.invoice_number} copied.`)
    } catch {
      window.prompt('Copy this secure client link:', result.url)
    }
  }

  async function downloadInvoice(invoice) {
    try {
      const blob = await authBlobRequest(`/api/payments/invoices/${invoice.id}/pdf`)
      downloadBlob(blob, `${invoice.invoice_number}.pdf`)
    } catch (requestError) {
      setError(requestError.message)
    }
  }

  async function downloadPaymentReceipt(transaction, invoice) {
    try {
      const blob = await authBlobRequest(`/api/payments/transactions/${transaction.id}/receipt`)
      downloadBlob(blob, `${invoice.invoice_number}-receipt.pdf`)
    } catch (requestError) {
      setError(requestError.message)
    }
  }

  async function downloadPlatformReceipt(payment) {
    try {
      const blob = await authBlobRequest(`/api/billing/history/${payment.id}/receipt`)
      downloadBlob(blob, `${payment.receipt_number || 'LegalSmart-platform-receipt'}.pdf`)
    } catch (requestError) {
      setError(requestError.message)
    }
  }

  async function voidExpense(expense) {
    if (!window.confirm(`Mark “${expense.description}” as voided? It will remain in your payment history.`)) return
    const result = await saveRequest(`/api/payments/expenses/${expense.id}`, { method: 'DELETE' }, 'Payment record marked as voided and retained in history.')
    if (result === null) return
  }

  async function requestRefund(event) {
import { useState } from 'react'
import { localInputToISO, utcToLocalInput } from '../../Auth/authApi.js'

function money(cents, currency) {
  return new Intl.NumberFormat(undefined, {
    style: 'currency',
    currency: currency || 'USD',
  }).format(cents / 100)
}

function PaymentForm({ initial, onSubmit, onCancel, busy, submitLabel }) {
  return (
    <form className="workspace-form content-card compact-form" onSubmit={onSubmit}>
      <label className="workspace-field">
        <span>Description</span>
        <input
          defaultValue={initial?.description || ''}
          maxLength={160}
          name="description"
          placeholder="e.g. Initial consultation"
          required
        />
      </label>
      <div className="form-field-row">
        <label className="workspace-field">
          <span>Amount (USD)</span>
          <input
            defaultValue={initial ? (initial.amount_cents / 100).toFixed(2) : ''}
            min="0.01"
            name="amount"
            placeholder="0.00"
            required
            step="0.01"
            type="number"
          />
        </label>
        <label className="workspace-field">
          {/* Fix: use utcToLocalInput so the stored UTC due_at is correctly
              pre-filled in the user's local time, not silently converted wrong */}
          <span>Due date <small>Optional</small></span>
          <input
            defaultValue={utcToLocalInput(initial?.due_at)}
            name="due-at"
            type="datetime-local"
          />
        </label>
      </div>
      <label className="workspace-field">
        <span>Status</span>
        <select defaultValue={initial?.status || 'pending'} name="status">
          <option value="pending">Pending</option>
          <option value="paid">Paid</option>
        </select>
      </label>
      <div className="form-actions">
        {onCancel && (
          <button className="secondary-button" onClick={onCancel} type="button">Cancel</button>
        )}
        <button className="primary-button compact-button" disabled={busy} type="submit">
          <span>{busy ? 'Saving…' : submitLabel}</span>
          <span aria-hidden="true">↗</span>
        </button>
      </div>
    </form>
  )
}

function readPaymentForm(form) {
  const dueAt = form.get('due-at')
  return {
    description:  form.get('description').trim(),
    // Use integer arithmetic: round to avoid floating-point errors
    amount_cents: Math.round(Number(form.get('amount')) * 100),
    currency:     'USD',
    // Fix: send due_at with timezone offset so the backend receives a
    // timezone-aware datetime — not a naive local timestamp
    due_at:       dueAt ? localInputToISO(dueAt) : null,
    status:       form.get('status'),
  }
}

export default function PaymentsPage({ payments, onSave, onUpdate, onDelete, busy }) {
  const [isAdding, setIsAdding]     = useState(false)
  const [editingId, setEditingId]   = useState(null)

  function handleAdd(event) {
    event.preventDefault()
    onSave(readPaymentForm(new FormData(event.currentTarget)), () => setIsAdding(false))
  }

  function handleEdit(event, paymentId) {
    event.preventDefault()
    const form = new FormData(event.currentTarget)
    const payment = modal.payment
    const result = await saveRequest(`/api/payments/transactions/${payment.id}/refund`, {
      method: 'POST',
      body: JSON.stringify({ amount_paise: rupeesToPaise(form.get('amount')), reason: String(form.get('reason')).trim() }),
    }, 'Refund request sent to Razorpay.')
    if (result) setModal(null)
  }

  async function exportActivity() {
    const rows = [
      ['Direction', 'Date', 'From / to', 'Description', 'Method', 'Amount paise', 'Status', 'Reference'],
      ...visibleActivity.map((item) => [item.direction, item.date, item.contact, item.description, item.method, item.amount, item.status, item.reference]),
    ]
    const csv = rows.map((row) => row.map((value) => `"${String(value ?? '').replaceAll('"', '""')}"`).join(',')).join('\r\n')
    downloadBlob(new Blob([csv], { type: 'text/csv;charset=utf-8' }), 'legalsmart-payment-activity.csv')
  }

  function openReceivedForm() {
    setReceiptKey(newIdempotencyKey())
    setModal('receive')
    setMessage('')
    setError('')
  }

  function openExpenseForm() {
    setModal('expense')
    setMessage('')
    setError('')
  }

  function openPayoutForm() {
    if (!payoutGateway.secure_storage_configured) {
      setTab('gateway')
      setMessage('Secure RazorpayX credential storage must be configured on the backend before making payouts.')
      return
    }
    if (!payoutGateway.connected) {
      setTab('gateway')
      setMessage('Connect your own RazorpayX account before paying a recipient through the gateway.')
      return
    }
    const available = payoutGateway.available_environments || [payoutGateway.environment || 'test']
    setPayoutEnvironment(available.includes('test') ? 'test' : 'live')
    setPayoutKey(newIdempotencyKey())
    setPayoutDestinationType('bank_account')
    setModal('payout')
    setMessage('')
    setError('')
  }

  function openPayoutConnection() {
    setModal('payout-account')
    setMessage('')
    setError('')
    onUpdate(paymentId, readPaymentForm(new FormData(event.currentTarget)), () =>
      setEditingId(null),
    )
  }

  return (
    <div className="workspace-page payments-workspace">
      <div className="page-heading page-heading-row">
        <div>
          <span className="eyebrow">YOUR PRACTICE MONEY</span>
          <h2>Payments<span>.</span></h2>
          <p>Record money received, record money paid, and review every entry in one activity list.</p>
        </div>
        <button className="secondary-button" onClick={() => setModal('invoice')} type="button">Create invoice</button>
      </div>

      {error && <div className="finance-alert finance-alert-error" role="alert">{error}</div>}
      {message && <div className="finance-alert" role="status">{message}<button aria-label="Dismiss" onClick={() => setMessage('')} type="button">×</button></div>}

      <div className="money-movement-actions">
        <button className="money-movement-action money-movement-in" onClick={openReceivedForm} type="button">
          <span aria-hidden="true">↓</span><div><strong>Record money received</strong><small>Client fee, retainer, reimbursement, or other income</small></div><b aria-hidden="true">＋</b>
        </button>
        <button className="money-movement-action money-movement-out" onClick={openExpenseForm} type="button">
          <span aria-hidden="true">↑</span><div><strong>Record money paid</strong><small>Payee, practice costs, court fees, or other outgoing money</small></div><b aria-hidden="true">＋</b>
        </button>
        <button className="money-movement-action money-movement-razorpayx" onClick={openPayoutForm} type="button">
          <span aria-hidden="true">₹</span><div><strong>{payoutGateway.connected ? 'Pay someone via RazorpayX' : 'Set up RazorpayX payouts'}</strong><small>{payoutGateway.connected ? `Your own ${payoutGateway.environment === 'live' ? 'live' : 'test'} account · bank transfer or UPI` : 'Connect your RazorpayX account to send a payment'}</small></div><b aria-hidden="true">+</b>
        <button
          className="primary-button compact-button"
          onClick={() => { setIsAdding((v) => !v); setEditingId(null) }}
          type="button"
        >
          <span>{isAdding ? 'Close form' : 'Add payment'}</span>
          <span aria-hidden="true">{isAdding ? '−' : '+'}</span>
        </button>
      </div>

      <section aria-label="Practice payment summary" className="finance-stats money-movement-stats">
        <Stat icon="↓" label="Money received" value={paise(receivedTotal)} detail={`${capturedCount} Razorpay capture${capturedCount === 1 ? '' : 's'} plus recorded receipts`} />
        <Stat icon="↑" label="Money paid" value={paise(paidTotal)} detail={`${activeExpenseCount + processedPayoutCount} recorded or completed payment${activeExpenseCount + processedPayoutCount === 1 ? '' : 's'}${pendingPayoutCount ? ` · ${pendingPayoutCount} payout${pendingPayoutCount === 1 ? '' : 's'} pending` : ''}`} />
        <Stat icon="◷" label="Unpaid invoices" value={paise(outstandingTotal)} detail={`${invoices.filter((item) => item.outstanding_amount_paise > 0).length} invoice${invoices.filter((item) => item.outstanding_amount_paise > 0).length === 1 ? '' : 's'} still outstanding`} />
        <Stat icon="=" label="Net movement" value={paise(receivedTotal - paidTotal)} detail="Received minus paid; platform fees shown separately" />
      </section>

      <div className="money-records-note">Professional money received from clients and money paid by your practice are shown here. LegalSmart platform fees stay separate under <strong>Platform billing</strong>.</div>

      <div className="finance-toolbar money-records-toolbar">
        <div aria-label="Payment sections" className="finance-tabs" role="tablist">
          {[
            ['activity', 'All activity', activity.length],
            ['invoices', 'Invoices', invoices.length],
            ['gateway', 'Razorpay gateway', null],
            ['platform', 'Platform billing', billingHistory.length],
          ].map(([key, label, count]) => <button
            aria-selected={tab === key}
            className={tab === key ? 'finance-tab active' : 'finance-tab'}
            key={key}
            onClick={() => { setTab(key); setPage(1) }}
            role="tab"
            type="button"
          >{label}<span>{count}</span></button>)}
        </div>
        {tab === 'activity' && <div className="finance-filters">
          <label className="finance-search"><span aria-hidden="true">⌕</span><input aria-label="Search payment activity" onChange={(event) => { setQuery(event.target.value); setPage(1) }} placeholder="Search person, payment, case, or reference" value={query} /></label>
          <select aria-label="Filter payment direction" onChange={(event) => { setDirectionFilter(event.target.value); setPage(1) }} value={directionFilter}>
            <option value="all">All activity</option><option value="received">Money received</option><option value="paid">Money paid</option><option value="legacy">Earlier records</option>
          </select>
          <button className="secondary-button" onClick={exportActivity} type="button">Export activity</button>
        </div>}
        {tab === 'invoices' && <div className="finance-filters">
          <label className="finance-search"><span aria-hidden="true">⌕</span><input aria-label="Search invoices" onChange={(event) => { setQuery(event.target.value); setPage(1) }} placeholder="Search client, invoice, or case" value={query} /></label>
          <select aria-label="Filter invoices" onChange={(event) => { setInvoiceFilter(event.target.value); setPage(1) }} value={invoiceFilter}>
            <option value="all">All invoice statuses</option><option value="sent">Sent</option><option value="payment pending">Payment pending</option><option value="partially paid">Partially paid</option><option value="paid">Paid</option><option value="overdue">Overdue</option><option value="draft">Draft</option>
          </select>
          <span className={`finance-status ${providerStatus.checkout_available ? 'finance-status-captured' : 'finance-status-draft'}`}>{providerStatus.checkout_available ? 'Online payments available' : 'Invoice and manual payments available'}</span>
        </div>}
      </div>

      {tab === 'activity' && <section aria-label="All payment activity" className="content-card money-activity-list">
        {pageRows.length ? pageRows.map((item) => <article className={`money-activity-row money-activity-${item.direction}`} key={item.id}>
          <div aria-hidden="true" className="money-activity-direction">{item.direction === 'received' ? '↓' : item.direction === 'paid' ? '↑' : '•'}</div>
          <div className="money-activity-main">
          <div className="money-activity-person"><strong>{item.contact}</strong><span className={`finance-status finance-status-${item.direction === 'received' ? 'paid' : item.direction === 'paid' ? item.status : 'draft'}`}>{item.direction === 'received' ? 'Received' : item.direction === 'paid' ? item.status === 'voided' ? 'Voided' : item.payout ? statusLabel(item.status) : 'Paid' : 'Earlier record'}</span></div>
            <span className="money-activity-description">{item.description}</span>
            <small>{item.context}{item.method ? ` · ${item.method.replaceAll('_', ' ')}` : ''}{item.reference ? ` · Ref ${item.reference}` : ''}{item.transaction?.notes || item.expense?.notes ? ` · ${item.transaction?.notes || item.expense?.notes}` : ''}</small>
          </div>
          <span className="money-activity-date">{formatUserDate(item.date, region)}</span>
          <div className="money-activity-amount"><strong>{item.direction === 'paid' ? '−' : item.direction === 'received' ? '+' : ''}{item.legacy ? new Intl.NumberFormat(region.number_format || 'en-IN', { style: 'currency', currency: item.legacyCurrency }).format(item.amount / 100) : paise(item.amount)}</strong><span className={`finance-status finance-status-${item.status}`}>{statusLabel(item.status)}</span></div>
          <div className="money-activity-actions">
            {item.invoice && <button className="finance-text-button" onClick={() => openInvoice(item.invoice)} type="button">Invoice</button>}
            {item.invoice && ['paid', 'captured'].includes(item.status) && <button className="finance-text-button" onClick={() => downloadPaymentReceipt(item.transaction, item.invoice)} type="button">Receipt</button>}
            {item.transaction?.payment_status === 'captured' && item.transaction.razorpay_payment_id && <button className="finance-text-button" onClick={() => setModal({ type: 'refund', payment: item.transaction })} type="button">Refund</button>}
            {item.expense && !item.expense.voided_at && <button className="finance-text-button" onClick={() => voidExpense(item.expense)} type="button">Void</button>}
            {item.payout?.retry_available && <button className="finance-text-button" disabled={working} onClick={() => retryPayout(item.payout)} type="button">Retry safely</button>}
            {item.payout?.razorpay_payout_id && !['processed', 'reversed', 'failed', 'rejected', 'cancelled'].includes(item.payout.gateway_status) && <button className="finance-text-button" disabled={working} onClick={() => refreshPayoutStatus(item.payout)} type="button">Refresh status</button>}
          </div>
        </article>) : <div className="finance-empty"><span aria-hidden="true">⌕</span><h3>No payment activity found</h3><p>Record money you received or paid, or change the search.</p><div className="money-empty-actions"><button className="secondary-button" onClick={openReceivedForm} type="button">Record money received</button><button className="secondary-button" onClick={openExpenseForm} type="button">Record money paid</button></div></div>}
        {pageCount > 1 && <div className="finance-pagination"><span>Showing {(page - 1) * pageSize + 1}–{Math.min(page * pageSize, visibleActivity.length)} of {visibleActivity.length}</span><div><button disabled={page === 1} onClick={() => setPage(page - 1)} type="button">Previous</button><span>{page} / {pageCount}</span><button disabled={page === pageCount} onClick={() => setPage(page + 1)} type="button">Next</button></div></div>}
      </section>}

      {tab === 'invoices' && <section aria-label="Invoices" className="content-card money-invoice-list">
        {visibleInvoices.length ? visibleInvoices.map((invoice) => <article className="money-invoice-row" key={invoice.id}>
          <div><span className="eyebrow">{invoice.invoice_number}</span><strong>{invoice.client_name}</strong><small>{invoice.case_name || invoice.description}</small></div>
          <span>{formatUserDate(invoice.created_at, region)}<small>{invoice.due_date ? `Due ${formatUserDate(invoice.due_date, region)}` : 'No due date'}</small></span>
          <div><strong>{paise(invoice.total_amount_paise)}</strong><small>{paise(invoice.outstanding_amount_paise)} outstanding</small></div>
          <span className={`finance-status finance-status-${invoice.invoice_status}`}>{invoiceStatus(invoice)}</span>
          <div className="money-invoice-actions"><button className="finance-text-button" onClick={() => openInvoice(invoice)} type="button">Details</button><button className="finance-text-button" onClick={() => downloadInvoice(invoice)} type="button">PDF</button>{invoice.outstanding_amount_paise > 0 && <button className="finance-text-button" disabled={working} onClick={() => shareInvoice(invoice)} type="button">{providerStatus.checkout_available ? 'Payment link' : 'Share invoice'}</button>}</div>
        </article>) : <div className="finance-empty"><h3>No invoices found</h3><p>Create an invoice to track client fees that are still outstanding.</p><button className="secondary-button" onClick={() => setModal('invoice')} type="button">Create invoice</button></div>}
      </section>}

      {tab === 'gateway' && <section aria-label="Razorpay gateway" className="gateway-setup-section">
        <article className="content-card gateway-setup-card">
          <div className="gateway-setup-heading">
            <div><span className="eyebrow">CLIENT PAYMENT GATEWAY</span><h3>Razorpay</h3><p>Clients can pay outstanding invoices through Razorpay Checkout when the gateway is configured.</p></div>
            <span className={`finance-status ${providerStatus.checkout_available ? 'finance-status-captured' : 'finance-status-draft'}`}>{providerStatus.checkout_available ? 'Checkout ready' : 'Setup required'}</span>
          </div>
          <div className="gateway-status-grid">
            <div><span>Environment</span><strong>{providerStatus.environment === 'live' ? 'Live' : 'Test'}</strong></div>
            <div><span>Account setup</span><strong>{providerStatus.account_mode === 'single_firm' ? 'Single firm' : 'Multi-lawyer'}</strong></div>
            <div><span>API credentials</span><strong>{providerStatus.credentials_configured ? 'Configured on backend' : 'Not configured'}</strong></div>
            <div><span>Webhook secret</span><strong>{providerStatus.webhook_configured ? 'Configured' : 'Not configured'}</strong></div>
          </div>
          {!providerStatus.checkout_available && <div className="gateway-setup-message" role="status">
            <strong>{providerStatus.reason || 'Online checkout is not configured.'}</strong>
            {providerStatus.account_mode === 'multi_lawyer' && <p>Each lawyer needs an approved Razorpay Route linked account. Route transfers are not implemented in this app yet, so online collection stays disabled in multi-lawyer mode.</p>}
            {providerStatus.account_mode === 'single_firm' && !providerStatus.credentials_configured && <p>Add the Razorpay Key ID, Key Secret, and webhook secret to the backend environment. Keep secret values on the server; this page never requests or stores them.</p>}
          </div>}
          {providerStatus.checkout_available && <p className="gateway-setup-message gateway-setup-ready">Razorpay Checkout is enabled. In single-firm mode, client payments settle to the one configured merchant account.</p>}
          <div className="gateway-setup-actions">
            <a className="secondary-button" href="https://dashboard.razorpay.com/" rel="noreferrer" target="_blank">Open Razorpay Dashboard</a>
            {providerStatus.account_mode === 'multi_lawyer' && <a className="finance-text-button" href="https://razorpay.com/route/" rel="noreferrer" target="_blank">Razorpay Route details</a>}
          </div>
          <p className="gateway-setup-footnote">This gateway collects client invoice payments. The RazorpayX connection below handles outgoing payments from each lawyer’s own RazorpayX account.</p>
        </article>
        <article className="content-card gateway-setup-card payout-gateway-card">
          <div className="gateway-setup-heading">
            <div><span className="eyebrow">OUTGOING PAYMENT GATEWAY</span><h3>RazorpayX Payouts</h3><p>Send a bank transfer or UPI payment from the connected lawyer’s own RazorpayX account. Payment status is recorded in All activity.</p></div>
            <span className={`finance-status ${payoutGateway.connected ? 'finance-status-captured' : 'finance-status-draft'}`}>{payoutGateway.connected ? 'Account connected' : 'Setup required'}</span>
          </div>
          <div className="gateway-status-grid payout-account-grid">
            {['test', 'live'].map((environment) => {
              const account = payoutGateway.accounts?.[environment]
              return <div key={environment}><span>{environment === 'live' ? 'Live account' : 'Test account'}</span><strong>{account?.connected ? `Connected · ${account.account_number_masked}` : 'Not connected'}</strong></div>
            })}
            <div><span>Encrypted storage</span><strong>{payoutGateway.secure_storage_configured ? 'Ready' : 'Backend setup required'}</strong></div>
            <div><span>Webhook verification</span><strong>{payoutGateway.accounts?.test?.webhook_configured || payoutGateway.accounts?.live?.webhook_configured ? 'Configured' : 'Not configured'}</strong></div>
          </div>
          {!payoutGateway.secure_storage_configured && <div className="gateway-setup-message" role="status"><strong>Secure credential storage is not configured.</strong><p>The server operator must set RAZORPAYX_CREDENTIAL_ENCRYPTION_KEY before a lawyer can connect an account. The key encrypts API credentials and temporary recipient details at rest.</p></div>}
          {payoutGateway.connected && <div className="gateway-setup-message payout-gateway-info"><strong>Check each payout before sending.</strong><p>RazorpayX may queue a payout if the connected account does not have sufficient funds. A payout counts as paid only after RazorpayX reports it as processed. Razorpay may charge fees and taxes separately.</p></div>}
          <div className="gateway-setup-actions">
            <button className="secondary-button" disabled={!payoutGateway.secure_storage_configured} onClick={openPayoutConnection} type="button">{payoutGateway.connected ? 'Connect or update account' : 'Connect RazorpayX account'}</button>
            <button className="primary-button compact-button" disabled={!payoutGateway.connected || !payoutGateway.secure_storage_configured} onClick={openPayoutForm} type="button">Pay someone</button>
            <a className="finance-text-button" href="https://dashboard.razorpay.com/" rel="noreferrer" target="_blank">Open Razorpay Dashboard</a>

      {isAdding && (
        <PaymentForm
          busy={busy}
          onCancel={() => setIsAdding(false)}
          onSubmit={handleAdd}
          submitLabel="Save payment record"
        />
      )}

      {payments.length > 0 ? (
        <div className="content-card ledger-card">
          <div className="ledger-header">
            <span>DESCRIPTION</span>
            <span>DATE</span>
            <span>AMOUNT</span>
            <span>STATUS</span>
            <span></span>
          </div>

          {payments.map((payment) =>
            editingId === payment.id ? (
              <div key={payment.id} style={{ padding: '12px 0' }}>
                <PaymentForm
                  busy={busy}
                  initial={payment}
                  onCancel={() => setEditingId(null)}
                  onSubmit={(e) => handleEdit(e, payment.id)}
                  submitLabel="Save changes"
                />
              </div>
            ) : (
              <article className="ledger-row" key={payment.id}>
                <strong>{payment.description}</strong>
                <time dateTime={payment.due_at || payment.created_at}>
                  {new Intl.DateTimeFormat(undefined, { dateStyle: 'medium' }).format(
                    new Date(payment.due_at || payment.created_at),
                  )}
                </time>
                <span>{money(payment.amount_cents, payment.currency)}</span>
                <span className={`payment-status payment-${payment.status}`}>
                  {payment.status}
                </span>
                {/* Only allow editing/deleting manual payments */}
                {payment.payment_type !== 'razorpay' && (
                  <span className="ledger-actions">
                    <button
                      className="secondary-button"
                      onClick={() => { setEditingId(payment.id); setIsAdding(false) }}
                      style={{ minHeight: 28, padding: '0 8px', fontSize: 9 }}
                      type="button"
                    >
                      Edit
                    </button>
                    <button
                      className="case-delete-button"
                      onClick={() => onDelete(payment.id)}
                      style={{ minHeight: 28, padding: '0 8px', fontSize: 9 }}
                      type="button"
                    >
                      Void
                    </button>
                  </span>
                )}
                {payment.payment_type === 'razorpay' && (
                  <span style={{ fontSize: 8, color: '#92734b' }}>Razorpay</span>
                )}
              </article>
            ),
          )}
        </div>
      ) : (
        !isAdding && (
          <div className="content-card empty-state">
            <span className="empty-mark" aria-hidden="true">$</span>
            <h4>Your ledger, at a glance.</h4>
            <p>Add a record to keep track of payments and outstanding fees.</p>
            <button
              className="primary-button compact-button"
              onClick={() => setIsAdding(true)}
              type="button"
            >
              <span>Add a payment record</span>
              <span aria-hidden="true">↗</span>
            </button>
          </div>
          <p className="gateway-setup-footnote">Set the account webhook URL to your backend’s <code>/api/payments/razorpayx/webhook</code> endpoint and use the same webhook secret entered here. Test and live credentials are stored separately. Never share API secrets in chat.</p>
        </article>
      </section>}

      {tab === 'platform' && <section className="platform-billing-section">
        <div className="platform-billing-stats">
          <Stat label="Free case saves used" value={`${billingUsage?.free_cases_used || 0} / ${billingUsage?.free_case_limit || 5}`} detail="One-time lifetime allowance" icon="＋" />
          <Stat label="Free case saves remaining" value={billingUsage?.admin_exempt ? 'Exempt' : billingUsage?.free_cases_remaining ?? 0} detail="Existing cases are grandfathered" icon="○" />
          <Stat label="Paid case saves" value={billingUsage?.paid_cases_count || 0} detail="Additional cases saved" icon="§" />
          <Stat label="Paid to LegalSmart" value={paise(billingUsage?.total_paid_to_legalsmart_paise)} detail="Platform fees only" icon="$" />
        </div>
        <div className="content-card platform-billing-card">
          <div className="platform-billing-heading"><div><span className="eyebrow">PENDING CASE REQUESTS</span><h3>Continue case creation</h3><p>Payment is verified before an additional case is saved.</p></div></div>
          {(billingUsage?.pending_case_requests || []).length ? <div className="platform-pending-list">{billingUsage.pending_case_requests.map((item) => <article key={item.id}><div><strong>{item.case_name}</strong><small>Request created {formatUserDate(item.created_at, region)}</small></div><span className={`finance-status finance-status-${item.status}`}>{statusLabel(item.status)}</span><button className="secondary-button" onClick={() => setModal({ type: 'case-payment', pendingCase: item })} type="button">{item.status === 'paid_entitlement' ? 'Finish saving' : 'Continue'}</button></article>)}</div> : <p className="finance-detail-empty">No pending case requests.</p>}
          {!billingUsage?.payment_configured && billingUsage?.configuration_message && <p className="finance-form-note">{billingUsage.configuration_message}</p>}
        </div>
        <div className="content-card platform-billing-card">
          <div className="platform-billing-heading"><div><span className="eyebrow">PLATFORM PAYMENT HISTORY</span><h3>Payments to LegalSmart</h3><p>These one-time platform fees are separate from professional payments shown in All activity.</p></div></div>
          {billingHistory.length ? <div className="platform-payment-list">{billingHistory.map((payment) => <article key={payment.id}><div><strong>{payment.receipt_number || 'Case creation payment'}</strong><small>Additional case creation · {formatUserDate(payment.verified_at || payment.created_at, region)}</small></div><div><strong>{paise(payment.amount_paise)}</strong><small>Reference: {payment.razorpay_payment_id || 'Pending confirmation'}</small></div><span className={`finance-status finance-status-${payment.payment_status}`}>{statusLabel(payment.payment_status)}</span>{payment.payment_status === 'captured' ? <button className="finance-text-button" onClick={() => downloadPlatformReceipt(payment)} type="button">Receipt</button> : <span />}</article>)}</div> : <p className="finance-detail-empty">No platform fees have been paid.</p>}
        </div>
      </section>}

      {modal === 'receive' && <div className="finance-modal-backdrop" onMouseDown={(event) => event.target === event.currentTarget && !working && setModal(null)}><section aria-modal="true" aria-labelledby="receive-title" className="finance-modal" role="dialog"><header><div><span className="eyebrow">MONEY IN</span><h3 id="receive-title">Record money received</h3></div><button aria-label="Close" disabled={working} onClick={() => setModal(null)} type="button">×</button></header><form className="finance-form" onSubmit={recordReceived}><label>Received from<input autoComplete="off" list="payment-contact-list" maxLength="160" name="payer_name" placeholder="Person or organization" required /></label><datalist id="payment-contact-list">{clients.map((client) => <option key={client.id} value={client.name} />)}</datalist><label>What was the payment for?<input maxLength="300" name="description" placeholder="e.g. Consultation fee or retainer" required /></label><div className="finance-form-row"><label>Amount received (INR)<input min="0.01" name="amount" placeholder="0.00" required step="0.01" type="number" /></label><label>Payment method<select name="payment_method"><option value="upi_manual">UPI</option><option value="bank_transfer">Bank transfer</option><option value="cash">Cash</option><option value="other">Other</option></select></label></div><div className="finance-form-row"><label>Date received<input defaultValue={today} name="received_at" required type="date" /></label><label>Related case (optional)<select defaultValue="" name="case_id"><option value="">No case</option>{cases.map((item) => <option key={item.id} value={item.id}>{item.case_name}</option>)}</select></label></div><label>Reference (optional)<input maxLength="120" name="reference" placeholder="Transaction or receipt number" /></label><label>Notes (optional)<textarea maxLength="500" name="notes" rows={2} /></label><label className="finance-confirm-check"><input name="confirm_received" required type="checkbox" /><span>I confirm this money has reached my account.</span></label><p className="finance-form-note">To apply a receipt to an invoice and update its balance, open that invoice and choose “Record received payment”.</p><div className="finance-modal-actions"><button className="secondary-button" disabled={working} onClick={() => setModal(null)} type="button">Cancel</button><button className="primary-button compact-button" disabled={working} type="submit">{working ? 'Saving…' : 'Save received payment'}</button></div></form></section></div>}

      {modal === 'expense' && <div className="finance-modal-backdrop" onMouseDown={(event) => event.target === event.currentTarget && !working && setModal(null)}><section aria-modal="true" aria-labelledby="expense-title" className="finance-modal" role="dialog"><header><div><span className="eyebrow">MONEY OUT</span><h3 id="expense-title">Record money paid</h3></div><button aria-label="Close" disabled={working} onClick={() => setModal(null)} type="button">×</button></header><form className="finance-form" onSubmit={recordExpense}><label>Paid to<input autoComplete="off" maxLength="160" name="recipient" placeholder="Person or organization" required /></label><label>What was the payment for?<input maxLength="300" name="description" placeholder="e.g. Court filing fee" required /></label><div className="finance-form-row"><label>Amount paid (INR)<input min="0.01" name="amount" required step="0.01" type="number" /></label><label>Category<select name="category"><option value="court_fees">Court fees</option><option value="travel">Travel</option><option value="office">Office</option><option value="research">Research</option><option value="professional">Professional</option><option value="other">Other</option></select></label></div><div className="finance-form-row"><label>Payment method<select name="payment_method"><option value="upi_manual">UPI</option><option value="bank_transfer">Bank transfer</option><option value="cash">Cash</option><option value="other">Other</option></select></label><label>Date paid<input defaultValue={today} name="expense_date" required type="date" /></label></div><div className="finance-form-row"><label>Related case (optional)<select defaultValue="" name="case_id"><option value="">No case</option>{cases.map((item) => <option key={item.id} value={item.id}>{item.case_name}</option>)}</select></label><label>Reference (optional)<input maxLength="120" name="reference" placeholder="Transaction or receipt number" /></label></div><label>Notes (optional)<textarea maxLength="500" name="notes" rows={2} /></label><div className="finance-modal-actions"><button className="secondary-button" disabled={working} onClick={() => setModal(null)} type="button">Cancel</button><button className="primary-button compact-button" disabled={working} type="submit">{working ? 'Saving…' : 'Save payment'}</button></div></form></section></div>}

      {modal === 'invoice' && <div className="finance-modal-backdrop" onMouseDown={(event) => event.target === event.currentTarget && !working && setModal(null)}><section aria-modal="true" aria-labelledby="invoice-title" className="finance-modal" role="dialog"><header><div><span className="eyebrow">CLIENT BILLING</span><h3 id="invoice-title">Create invoice</h3></div><button aria-label="Close" disabled={working} onClick={() => setModal(null)} type="button">×</button></header><form className="finance-form" onSubmit={createInvoice}><label>Client<select name="client_id" required defaultValue=""><option disabled value="">Choose a client</option>{clients.map((client) => <option key={client.id} value={client.id}>{client.name}</option>)}</select></label><label>Related case (optional)<select name="case_id" defaultValue=""><option value="">No case</option>{cases.map((item) => <option key={item.id} value={item.id}>{item.case_name} · {item.client_name}</option>)}</select></label><label>Service or work description<input maxLength="500" name="description" placeholder="e.g. Legal consultation" required /></label><div className="finance-form-row"><label>Amount (INR)<input min="1" name="amount" placeholder="0.00" required step="0.01" type="number" /></label><label>Tax amount (INR)<input min="0" name="tax" placeholder="0.00" step="0.01" type="number" /></label></div><div className="finance-form-row"><label>Tax label<input maxLength="80" name="tax_label" placeholder="Optional" /></label><label>Due date<input name="due_date" type="date" /></label></div><p className="finance-form-note">Invoices track what clients owe. Record a received payment from an invoice’s details to reduce its balance.</p><div className="finance-modal-actions"><button className="secondary-button" disabled={working} onClick={() => setModal(null)} type="button">Cancel</button><button className="primary-button compact-button" disabled={working || !clients.length} type="submit">{working ? 'Saving…' : 'Create invoice'}</button></div></form></section></div>}

      {modal === 'invoice-detail' && detail && <div className="finance-modal-backdrop" onMouseDown={(event) => event.target === event.currentTarget && !working && setModal(null)}><section aria-modal="true" className="finance-modal finance-modal-wide" role="dialog"><header><div><span className="eyebrow">INVOICE DETAILS</span><h3>{detail.invoice.invoice_number}</h3></div><button aria-label="Close" disabled={working} onClick={() => setModal(null)} type="button">×</button></header><div className="finance-detail-summary"><div><span>Received from</span><strong>{detail.invoice.client_name}</strong></div><div><span>Invoice total</span><strong>{paise(detail.invoice.total_amount_paise)}</strong></div><div><span>Received / outstanding</span><strong>{paise(detail.invoice.amount_paid_paise)} / {paise(detail.invoice.outstanding_amount_paise)}</strong></div></div><div className="finance-detail-actions"><button className="secondary-button" onClick={() => downloadInvoice(detail.invoice)} type="button">Download invoice</button>{detail.invoice.outstanding_amount_paise > 0 && <button className="secondary-button" onClick={() => shareInvoice(detail.invoice)} type="button">Copy payment link</button>}</div><h4>Recorded payments</h4>{detail.transactions.length ? <div className="finance-detail-list">{detail.transactions.map((item) => <article key={item.id}><div><strong>{item.razorpay_payment_id || item.reference || item.payment_method}</strong><small>{String(item.payment_method || item.provider || 'Payment').replaceAll('_', ' ')} · {formatUserDate(item.captured_at || item.created_at, region)}</small></div><span>{paise(item.amount_paise)}<small>{statusLabel(item.payment_status)}</small></span><div className="finance-inline-actions">{item.payment_status === 'captured' && item.razorpay_payment_id && <button onClick={() => setModal({ type: 'refund', payment: item })} type="button">Refund</button>}{['captured', 'paid'].includes(item.payment_status) && <button onClick={() => downloadPaymentReceipt(item, detail.invoice)} type="button">Receipt</button>}</div></article>)}</div> : <p className="finance-detail-empty">No money has been recorded against this invoice.</p>}<h4>Record a payment received against this invoice</h4>{detail.invoice.outstanding_amount_paise > 0 ? <form className="finance-form invoice-receipt-form" onSubmit={recordInvoicePayment}><label>Amount received (up to {paise(detail.invoice.outstanding_amount_paise)})<input max={(detail.invoice.outstanding_amount_paise / 100).toFixed(2)} min="0.01" name="amount" required step="0.01" type="number" /></label><label>Payment method<select name="payment_method"><option value="upi_manual">UPI</option><option value="bank_transfer">Bank transfer</option><option value="cash">Cash</option><option value="other">Other</option></select></label><label>Reference (optional)<input maxLength="120" name="reference" /></label><label>Notes (optional)<textarea maxLength="500" name="notes" rows={2} /></label><label className="finance-confirm-check"><input name="confirm_received" required type="checkbox" /><span>I confirm this money has reached my account.</span></label><button className="primary-button compact-button" disabled={working} type="submit">{working ? 'Saving…' : 'Record received payment'}</button></form> : <p className="finance-detail-empty">This invoice is fully paid.</p>}{detail.refunds.length > 0 && <><h4>Refund history</h4><div className="finance-detail-list">{detail.refunds.map((item) => <article key={item.id}><div><strong>{item.razorpay_refund_id}</strong><small>{item.reason || 'Razorpay refund'} · {formatUserDate(item.created_at, region)}</small></div><span>{paise(item.amount_paise)}<small>{statusLabel(item.refund_status)}</small></span></article>)}</div></>}</section></div>}

      {modal?.type === 'refund' && <div className="finance-modal-backdrop" onMouseDown={(event) => event.target === event.currentTarget && !working && setModal(null)}><section aria-modal="true" className="finance-modal" role="dialog"><header><div><span className="eyebrow">RAZORPAY REFUND</span><h3>Request a refund</h3></div><button aria-label="Close" disabled={working} onClick={() => setModal(null)} type="button">×</button></header><form className="finance-form" onSubmit={requestRefund}><p>The refund request is sent to Razorpay. Your invoice balance updates after confirmation.</p><label>Amount (up to {paise(modal.payment.amount_paise - (modal.payment.refunded_amount_paise || 0) - (modal.payment.refund_pending_paise || 0))})<input min="1" max={((modal.payment.amount_paise - (modal.payment.refunded_amount_paise || 0) - (modal.payment.refund_pending_paise || 0)) / 100).toFixed(2)} name="amount" required step="0.01" type="number" /></label><label>Reason<input maxLength="300" name="reason" required /></label><div className="finance-modal-actions"><button className="secondary-button" disabled={working} onClick={() => setModal(null)} type="button">Cancel</button><button className="primary-button compact-button" disabled={working} type="submit">{working ? 'Requesting…' : 'Request refund'}</button></div></form></section></div>}

      {modal === 'payout-account' && <div className="finance-modal-backdrop" onMouseDown={(event) => event.target === event.currentTarget && !working && setModal(null)}><section aria-modal="true" aria-labelledby="payout-account-title" className="finance-modal" role="dialog"><header><div><span className="eyebrow">YOUR RAZORPAYX ACCOUNT</span><h3 id="payout-account-title">Connect payout account</h3></div><button aria-label="Close" disabled={working} onClick={() => setModal(null)} type="button">×</button></header><form className="finance-form" onSubmit={connectPayoutAccount}>
        <p className="finance-form-note">Connect your own RazorpayX account. Use test credentials first. API secrets are sent to the backend over the authenticated connection and encrypted before storage; they are never returned to the page.</p>
        <label>RazorpayX Key ID<input autoComplete="off" maxLength="80" name="key_id" placeholder="rzp_test_… or rzp_live_…" required /></label>
        <label>RazorpayX API Key Secret<input autoComplete="new-password" maxLength="300" name="key_secret" required type="password" /></label>
        <label>RazorpayX customer identifier<input autoComplete="off" inputMode="numeric" maxLength="32" name="account_number" placeholder="From RazorpayX Dashboard → My Account & Settings → Banking" required /></label>
        <label>Webhook secret<input autoComplete="new-password" maxLength="300" name="webhook_secret" required type="password" /></label>
        <p className="finance-form-note">Configure a webhook at <code>/api/payments/razorpayx/webhook</code> and subscribe to payout status events. For live payouts, allowlist this backend’s outbound IP in RazorpayX if your account requires it.</p>
        <div className="finance-modal-actions"><button className="secondary-button" disabled={working} onClick={() => setModal(null)} type="button">Cancel</button><button className="primary-button compact-button" disabled={working || !payoutGateway.secure_storage_configured} type="submit">{working ? 'Verifying…' : 'Verify and connect'}</button></div>
      </form></section></div>}

      {modal === 'payout' && <div className="finance-modal-backdrop" onMouseDown={(event) => event.target === event.currentTarget && !working && setModal(null)}><section aria-modal="true" aria-labelledby="payout-title" className="finance-modal finance-modal-wide" role="dialog"><header><div><span className="eyebrow">RAZORPAYX PAYOUT</span><h3 id="payout-title">Pay someone</h3></div><button aria-label="Close" disabled={working} onClick={() => setModal(null)} type="button">×</button></header><form className="finance-form" onSubmit={recordGatewayPayout}>
        <p className="finance-form-note">The payout uses the selected lawyer’s RazorpayX account. Check the payee and bank or UPI details carefully; the gateway may queue a payout until funds are available.</p>
        {(payoutGateway.available_environments || []).length > 1 && <label>Pay from<select onChange={(event) => setPayoutEnvironment(event.target.value)} value={payoutEnvironment}>{payoutGateway.available_environments.map((environment) => <option key={environment} value={environment}>{environment === 'live' ? 'Live RazorpayX account' : 'Test RazorpayX account'}</option>)}</select></label>}
        <div className="finance-form-row"><label>Payee name<input autoComplete="off" maxLength="160" name="payee_name" required /></label><label>Amount (INR)<input inputMode="decimal" max="1000000" min="1" name="amount" placeholder="0.00" required step="0.01" type="number" /></label></div>
        <label>Payment description<input maxLength="300" name="description" placeholder="e.g. Counsel fee or filing expense" required /></label>
        <div className="finance-form-row"><label>Send to<select onChange={(event) => setPayoutDestinationType(event.target.value)} value={payoutDestinationType}><option value="bank_account">Bank account</option><option value="vpa">UPI ID</option></select></label><label>Payment mode<select key={payoutDestinationType} defaultValue={payoutDestinationType === 'vpa' ? 'UPI' : 'IMPS'} name="payment_mode">{payoutDestinationType === 'vpa' ? <option value="UPI">UPI</option> : <><option value="IMPS">IMPS</option><option value="NEFT">NEFT</option><option value="RTGS">RTGS</option></>}</select></label></div>
        {payoutDestinationType === 'bank_account' ? <div className="finance-form-row"><label>Bank account number<input autoComplete="off" inputMode="numeric" maxLength="24" name="bank_account_number" required /></label><label>IFSC code<input autoComplete="off" autoCapitalize="characters" maxLength="11" name="bank_ifsc" placeholder="ABCD0123456" required /></label></div> : <label>UPI ID<input autoComplete="off" name="vpa_address" placeholder="name@bank" required /></label>}
        <div className="finance-form-row"><label>Payee email (optional)<input autoComplete="off" maxLength="254" name="email" type="email" /></label><label>Payee phone (optional)<input autoComplete="off" inputMode="tel" maxLength="20" name="phone" placeholder="+91…" type="tel" /></label></div>
        <div className="finance-form-row"><label>Purpose<select defaultValue="vendor bill" name="purpose"><option value="vendor bill">Vendor bill</option><option value="payout">Payout</option><option value="refund">Refund</option><option value="salary">Salary</option><option value="utility bill">Utility bill</option><option value="cashback">Cashback</option></select></label><label>Related case (optional)<select defaultValue="" name="case_id"><option value="">No case</option>{cases.map((item) => <option key={item.id} value={item.id}>{item.case_name}</option>)}</select></label></div>
        <div className="finance-form-row"><label>Reference (optional)<input maxLength="40" name="reference" /></label><label>Internal notes (optional)<input maxLength="500" name="notes" /></label></div>
        <label className="finance-confirm-check"><input name="confirm_payout" required type="checkbox" /><span>I confirm that I am authorized to send this payment and that the payee details and amount are correct.</span></label>
        {payoutEnvironment === 'live' && <label className="finance-confirm-check payout-live-confirm"><input name="confirm_live_payout" required type="checkbox" /><span>This is a live payout from my RazorpayX account. I understand this will initiate a real transfer.</span></label>}
        <p className="finance-form-note">A payout appears in All activity immediately with its actual RazorpayX status. It is counted as paid only when the status reaches processed. Beneficiary account details are encrypted temporarily for submission and are not shown in your activity records.</p>
        <div className="finance-modal-actions"><button className="secondary-button" disabled={working} onClick={() => setModal(null)} type="button">Cancel</button><button className="primary-button compact-button" disabled={working} type="submit">{working ? 'Sending securely…' : payoutEnvironment === 'live' ? 'Send live payout' : 'Send test payout'}</button></div>
      </form></section></div>}

      {modal?.type === 'case-payment' && <CasePaymentDialog onClose={() => setModal(null)} onComplete={async () => { setMessage('Payment verified and the case was saved.'); await refresh().catch((refreshError) => setError(refreshError.message)) }} pendingCase={modal.pendingCase} usage={billingUsage} />}
    </div>
  )
}
