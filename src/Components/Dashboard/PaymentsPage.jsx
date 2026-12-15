import { useEffect, useMemo, useRef, useState } from 'react'
import { authBlobRequest, authRequest } from '../../Auth/authApi.js'
import { formatUserDate } from './formatUserDate.js'
import './payments.css'

const INR = new Intl.NumberFormat('en-IN', { style: 'currency', currency: 'INR' })
const EMPTY_PAYOUTS = []
const EMPTY_PAYOUT_GATEWAY = { connected: false, secure_storage_configured: false }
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
  const labels = {
    captured: 'Successful', paid: 'Successful', processed: 'Successful',
    queued: 'Pending', pending: 'Pending', processing: 'Pending', submitting: 'Pending',
    needs_reconciliation: 'Pending', payment_pending: 'Pending', authorized: 'Pending',
    captured_unapplied: 'Pending review', refund_pending: 'Pending',
    failed: 'Failed', rejected: 'Failed', reversed: 'Refunded', refunded: 'Refunded',
    cancelled: 'Cancelled', voided: 'Cancelled', recorded: 'Recorded',
  }
  return labels[value] || String(value || 'recorded').replaceAll('_', ' ')
}

export default function PaymentsPage({
  payments = [], invoices = [], transactions = [], expenses = [], providerStatus = {},
  clients = [], cases = [], teamMembers = [], profile = null,
  canReadPayments = true, canWritePayments = true, onRefresh, preferences = {}, region = {},
  billingUsage = null, billingHistory = [],
}) {
  const [tab, setTab] = useState('activity')
  const [query, setQuery] = useState('')
  const [directionFilter, setDirectionFilter] = useState('all')
  const [invoiceFilter, setInvoiceFilter] = useState('all')
  const [dateFilter, setDateFilter] = useState('')
  const [page, setPage] = useState(1)
  const [modal, setModal] = useState(null)
  const [detail, setDetail] = useState(null)
  const [working, setWorking] = useState(false)
  const [cancellingSubscription, setCancellingSubscription] = useState(false)
  const [message, setMessage] = useState('')
  const [error, setError] = useState('')
  const [receiptKey, setReceiptKey] = useState('')
  const [payoutKey, setPayoutKey] = useState('')
  const [payoutData, setPayoutData] = useState(null)
  const [payoutDestinationType, setPayoutDestinationType] = useState('bank_account')
  const [payoutEnvironment, setPayoutEnvironment] = useState('test')
  const [payoutRecipientType, setPayoutRecipientType] = useState('clients')
  const [payoutRecipientQuery, setPayoutRecipientQuery] = useState('')
  const [payoutRecipient, setPayoutRecipient] = useState(null)
  const [payoutManualName, setPayoutManualName] = useState('')
  const [requestRecipientType, setRequestRecipientType] = useState('client')
  const [payoutReview, setPayoutReview] = useState(null)
  const payoutSubmission = useRef(null)
  const [today] = useState(() => localDateValue())
  const payoutDataMatchesProfile = canReadPayments && payoutData?.profileId === profile?.id
  const payouts = payoutDataMatchesProfile ? payoutData.payouts : EMPTY_PAYOUTS
  const payoutGateway = payoutDataMatchesProfile ? payoutData.gateway : EMPTY_PAYOUT_GATEWAY
  const currency = preferences.default_currency || region.currency || 'INR'
  const pageSize = 12

  const invoiceById = useMemo(() => new Map(invoices.map((invoice) => [invoice.id, invoice])), [invoices])
  async function refreshPayoutData() {
    const [loadedPayouts, gateway] = await Promise.all([
      authRequest('/api/payments/payouts'),
      authRequest('/api/payments/payout-status'),
    ])
    setPayoutData({ profileId: profile?.id, payouts: loadedPayouts, gateway })
  }

  async function cancelSubscriptionRenewal() {
    if (!window.confirm('Cancel automatic renewal? Your unlimited plan remains active until the current paid period ends.')) return
    setCancellingSubscription(true)
    setError('')
    setMessage('')
    try {
      await authRequest('/api/billing/subscription/cancel', { method: 'POST' })
      setMessage('Automatic renewal is cancelled. Your unlimited plan remains active through the current paid period.')
      await onRefresh?.()
    } catch (cancelError) {
      setError(cancelError.message)
    } finally {
      setCancellingSubscription(false)
    }
  }

  async function finishPaidCase(pendingCase) {
    setWorking(true)
    setError('')
    setMessage('')
    try {
      await authRequest('/api/billing/case-payment/fulfill', {
        method: 'POST',
        body: JSON.stringify({ pending_case_request_id: pendingCase.id }),
      })
      await refresh()
      setMessage('Your previously paid case has been saved.')
    } catch (fulfillError) {
      setError(fulfillError.message)
    } finally {
      setWorking(false)
    }
  }

  useEffect(() => {
    if (!canReadPayments) return undefined
    let active = true
    Promise.all([authRequest('/api/payments/payouts'), authRequest('/api/payments/payout-status')])
      .then(([loadedPayouts, gateway]) => {
        if (!active) return
        setPayoutData({ profileId: profile?.id, payouts: loadedPayouts, gateway })
      })
      .catch((loadError) => { if (active) setError(loadError.message) })
    return () => { active = false }
  }, [canReadPayments, profile?.id])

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
        status: transaction.refunded_amount_paise >= transaction.amount_paise && transaction.amount_paise > 0
          ? 'refunded'
          : transaction.refund_pending_paise > 0 ? 'refund_pending'
            : transaction.verification_source === 'lawyer_confirmed_receipt' ? 'recorded'
              : transaction.payment_status || 'recorded',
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
    const requestRows = invoices.filter((invoice) => Number(invoice.outstanding_amount_paise || 0) > 0).map((invoice) => ({
      id: `invoice-${invoice.id}`,
      source: 'invoice',
      direction: 'received',
      contact: invoice.client_name || 'Recipient',
      description: invoice.description || 'Payment request',
      context: invoice.invoice_number,
      amount: invoice.outstanding_amount_paise,
      date: invoice.due_date || invoice.created_at,
      method: 'Payment request',
      reference: invoice.invoice_number,
      status: invoice.invoice_status === 'overdue' ? 'overdue' : 'pending',
      invoice,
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
    return [...receivedRows, ...paidRows, ...payoutRows, ...requestRows, ...earlierRows].sort((left, right) => (
      new Date(right.date || 0).getTime() - new Date(left.date || 0).getTime()
    ))
  }, [transactions, expenses, payouts, payments, invoices, invoiceById, currency])

  const receivedDirect = transactions
    .filter((item) => item.record_type === 'manual_receipt' && !item.invoice_id && ['paid', 'captured'].includes(item.payment_status))
    .reduce((total, item) => total + Number(item.amount_paise || 0), 0)
  const receivedByInvoice = invoices.reduce((total, item) => total + Number(item.amount_paid_paise || 0), 0)
  const receivedTotal = receivedDirect + receivedByInvoice
  const paidTotal = expenses.filter((item) => !item.voided_at).reduce((total, item) => total + Number(item.amount_paise || 0), 0)
    + payouts.filter((item) => item.gateway_status === 'processed').reduce((total, item) => total + Number(item.amount_paise || 0) + Number(item.fees_paise || 0) + Number(item.tax_paise || 0), 0)
  const pendingPayoutCount = payouts.filter((item) => ['queued', 'pending', 'processing', 'submitting', 'needs_reconciliation'].includes(item.gateway_status)).length
  const outstandingTotal = invoices.reduce((total, item) => total + Number(item.outstanding_amount_paise || 0), 0)
  const pendingTotal = outstandingTotal + payouts
    .filter((item) => ['queued', 'pending', 'processing', 'submitting', 'needs_reconciliation'].includes(item.gateway_status))
    .reduce((total, item) => total + Number(item.amount_paise || 0), 0)

  const visibleActivity = activity.filter((item) => {
    const text = `${item.contact} ${item.description} ${item.context} ${item.reference} ${item.method}`.toLowerCase()
    const isPending = ['queued', 'pending', 'processing', 'submitting', 'needs_reconciliation', 'payment_pending', 'authorized', 'partially_paid', 'overdue'].includes(item.status)
    return (!query || text.includes(query.toLowerCase()))
      && (!dateFilter || (item.date && localDateValue(item.date) === dateFilter))
      && (directionFilter === 'all' || (directionFilter === 'pending' ? isPending : item.direction === directionFilter))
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
        confirm_sent: form.get('confirm_sent') === 'on',
      }),
    }, 'Payment saved as a manual record.')
    if (result) setModal(null)
  }

  async function connectPayoutAccount(event) {
    event.preventDefault()
    const form = new FormData(event.currentTarget)
    setWorking(true)
    setError('')
    setMessage('')
    try {
      await authRequest('/api/payments/payout-account', {
        method: 'PUT',
        body: JSON.stringify({
          key_id: String(form.get('key_id')).trim(),
          key_secret: String(form.get('key_secret')),
          account_number: String(form.get('account_number')).trim(),
          webhook_secret: String(form.get('webhook_secret')),
        }),
      })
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
    const payload = {
      payee_name: String(form.get('payee_name') || '').trim(),
      description: String(form.get('description')).trim(),
      amount_paise: rupeesToPaise(form.get('amount')),
      destination_type: payoutDestinationType,
      environment: payoutEnvironment,
      bank_account_number: payoutDestinationType === 'bank_account' ? String(form.get('bank_account_number')) : null,
      bank_ifsc: payoutDestinationType === 'bank_account' ? String(form.get('bank_ifsc')).trim().toUpperCase() : null,
      vpa_address: payoutDestinationType === 'vpa' ? String(form.get('vpa_address')).trim() : null,
      payment_mode: form.get('payment_mode'),
      email: String(form.get('email') || payoutRecipient?.email || '').trim(),
      phone: String(form.get('phone') || payoutRecipient?.phone || '').trim(),
      case_id: form.get('case_id') || null,
      purpose: form.get('purpose'),
      reference: String(form.get('reference') || '').trim(),
      notes: String(form.get('notes') || '').trim(),
      confirm_payout: true,
      confirm_live_payout: form.get('confirm_live_payout') === 'on',
    }
    payoutSubmission.current = payload
    setPayoutReview({
      recipient: payload.payee_name,
      amount: payload.amount_paise,
      method: payoutDestinationType === 'vpa' ? `UPI · ${payload.vpa_address}` : `${payload.payment_mode} · account ending ${payload.bank_account_number.slice(-4)}`,
      environment: payoutEnvironment,
      caseName: cases.find((item) => item.id === payload.case_id)?.case_name || '',
    })
    setModal('payout-review')
  }

  async function confirmGatewayPayout() {
    if (!payoutSubmission.current) return
    setWorking(true)
    setError('')
    setMessage('')
    try {
      const result = await authRequest('/api/payments/payouts', {
        method: 'POST',
        headers: { 'Idempotency-Key': payoutKey },
        body: JSON.stringify(payoutSubmission.current),
      })
      await refresh()
      setModal(null)
      payoutSubmission.current = null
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

  async function requestPayment(event) {
    event.preventDefault()
    const form = new FormData(event.currentTarget)
    const type = requestRecipientType
    const selected = type === 'client'
      ? clients.find((item) => item.id === form.get('recipient_id'))
      : type === 'team'
        ? teamMembers.find((item) => item.user_id === form.get('recipient_id'))
        : null
    const body = {
      client_id: type === 'client' ? selected?.id || null : null,
      client_name: selected?.name || String(form.get('recipient_name') || '').trim(),
      client_email: selected?.email || String(form.get('recipient_email') || '').trim(),
      client_phone: selected?.phone || String(form.get('recipient_phone') || '').trim(),
      description: String(form.get('description')).trim(),
      subtotal_paise: rupeesToPaise(form.get('amount')),
      tax_paise: 0,
      due_date: form.get('due_date') ? new Date(`${form.get('due_date')}T23:59:00+05:30`).toISOString() : null,
      case_id: form.get('case_id') || null,
    }
    setWorking(true)
    setError('')
    setMessage('')
    try {
      const invoice = await authRequest('/api/payments/invoices', { method: 'POST', body: JSON.stringify(body) })
      const link = await authRequest(`/api/payments/invoices/${invoice.id}/share`, { method: 'POST' })
      let copied = false
      try {
        await navigator.clipboard.writeText(link.url)
        copied = true
      } catch { /* Keep the secure link available in the success message. */ }
      await refresh()
      setModal(null)
      setMessage(`${providerStatus.checkout_available ? 'Payment' : 'Invoice'} link ${copied ? 'copied' : 'created'} for ${invoice.invoice_number}. ${copied ? '' : link.url}`)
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

  function openPayoutForm() {
    if (!canWritePayments) return
    if (!payoutGateway.secure_storage_configured) {
      setModal('payout-unavailable')
      return
    }
    if (!payoutGateway.connected) {
      setModal('payout-unavailable')
      return
    }
    const available = payoutGateway.available_environments || [payoutGateway.environment || 'test']
    setPayoutEnvironment(available.includes('test') ? 'test' : 'live')
    setPayoutKey(newIdempotencyKey())
    setPayoutDestinationType('bank_account')
    setPayoutRecipientType('clients')
    setPayoutRecipientQuery('')
    setPayoutRecipient(null)
    setPayoutManualName('')
    payoutSubmission.current = null
    setModal('payout')
    setMessage('')
    setError('')
  }

  function openPayoutConnection() {
    if (!canWritePayments) return
    setModal('payout-account')
    setMessage('')
    setError('')
  }

  function openRequestPayment() {
    if (!canWritePayments) return
    setRequestRecipientType(clients.length ? 'client' : 'external')
    setModal('request')
    setMessage('')
    setError('')
  }

  if (!canReadPayments) {
    return <div className="workspace-page payments-workspace"><section className="content-card payment-access-message">
      <span className="eyebrow">PAYMENTS &amp; BILLING</span><h2>Payment access is restricted</h2>
      <p>Ask the profile owner to grant read access to this practice’s payment records.</p>
    </section></div>
  }

  return (
    <div className="workspace-page payments-workspace">
      <div className="page-heading page-heading-row">
        <div>
          <span className="eyebrow">{profile?.name || 'YOUR PRACTICE'}</span>
          <h2>Payments<span>.</span></h2>
          <p>Payments and invoices for this profile, in one place.</p>
        </div>
      </div>

      {error && <div className="finance-alert finance-alert-error" role="alert">{error}</div>}
      {message && <div className="finance-alert" role="status">{message}<button aria-label="Dismiss" onClick={() => setMessage('')} type="button">×</button></div>}

      <div className="money-movement-actions">
        <button className="money-movement-action money-movement-out" disabled={!canWritePayments} onClick={openPayoutForm} type="button">
          <span aria-hidden="true">↗</span><div><strong>Send Money</strong><small>{payoutGateway.connected ? 'Transfer through RazorpayX' : 'RazorpayX transfer or record a payment made'}</small></div><b aria-hidden="true">+</b>
        </button>
        <button className="money-movement-action money-movement-in" disabled={!canWritePayments} onClick={openRequestPayment} type="button">
          <span aria-hidden="true">↙</span><div><strong>Request Payment</strong><small>Create a secure client payment link</small></div><b aria-hidden="true">+</b>
        </button>
        <button className="money-movement-action money-movement-razorpayx" disabled={!canWritePayments} onClick={() => setModal('invoice')} type="button">
          <span aria-hidden="true">▤</span><div><strong>Create Invoice</strong><small>Prepare a professional PDF invoice</small></div><b aria-hidden="true">+</b>
        </button>
      </div>

      <section aria-label="Practice payment summary" className="finance-stats money-movement-stats">
        <Stat icon="↓" label="Total Received" value={paise(receivedTotal)} detail="Confirmed invoice payments and receipts" />
        <Stat icon="↑" label="Total Sent" value={paise(paidTotal)} detail="Recorded payments and processed payouts" />
        <Stat icon="◷" label="Pending Payments" value={paise(pendingTotal)} detail={`${invoices.filter((item) => item.outstanding_amount_paise > 0).length} unpaid invoice${invoices.filter((item) => item.outstanding_amount_paise > 0).length === 1 ? '' : 's'}${pendingPayoutCount ? ` · ${pendingPayoutCount} transfer${pendingPayoutCount === 1 ? '' : 's'}` : ''}`} />
      </section>

      <div className="money-records-note">Online payments update after provider verification. Manual entries are marked as recorded. LegalSmart subscription charges remain under <strong>Platform billing</strong>.</div>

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
            <option value="all">All transactions</option><option value="paid">Sent</option><option value="received">Received</option><option value="pending">Pending</option>
          </select>
          <label className="finance-date-filter"><span>Date</span><input aria-label="Filter transactions by date" onChange={(event) => { setDateFilter(event.target.value); setPage(1) }} type="date" value={dateFilter} /></label>
          {canWritePayments && <button className="finance-text-button" onClick={openReceivedForm} type="button">Record receipt</button>}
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
        {pageRows.length ? pageRows.map((item) => <article className={`money-activity-row money-activity-${item.direction}`} key={item.id} onClick={(event) => { if (!event.target.closest('button')) { setDetail(item); setModal('transaction-detail') } }} onKeyDown={(event) => { if (event.target === event.currentTarget && ['Enter', ' '].includes(event.key)) { event.preventDefault(); setDetail(item); setModal('transaction-detail') } }} tabIndex={0}>
          <div aria-hidden="true" className="money-activity-direction">{item.direction === 'received' ? '↓' : item.direction === 'paid' ? '↑' : '•'}</div>
          <div className="money-activity-main">
          <div className="money-activity-person"><strong>{item.contact}</strong><span className="finance-status finance-status-direction">{item.direction === 'received' ? 'Received' : item.direction === 'paid' ? 'Sent' : 'Historical'}</span></div>
            <span className="money-activity-description">{item.description}</span>
            <small>{item.context}{item.method ? ` · ${item.method.replaceAll('_', ' ')}` : ''}{item.reference ? ` · Ref ${item.reference}` : ''}{item.transaction?.notes || item.expense?.notes ? ` · ${item.transaction?.notes || item.expense?.notes}` : ''}</small>
          </div>
          <span className="money-activity-date">{formatUserDate(item.date, region)}</span>
          <div className="money-activity-amount"><strong>{item.direction === 'paid' ? '−' : item.direction === 'received' ? '+' : ''}{item.legacy ? new Intl.NumberFormat(region.number_format || 'en-IN', { style: 'currency', currency: item.legacyCurrency }).format(item.amount / 100) : paise(item.amount)}</strong><span className={`finance-status finance-status-${item.status}`}>{statusLabel(item.status)}</span></div>
          <div className="money-activity-actions">
            {item.invoice && <button className="finance-text-button" onClick={() => openInvoice(item.invoice)} type="button">Invoice</button>}
            {item.invoice && ['paid', 'captured'].includes(item.status) && <button className="finance-text-button" onClick={() => downloadPaymentReceipt(item.transaction, item.invoice)} type="button">Receipt</button>}
            {canWritePayments && item.transaction?.payment_status === 'captured' && item.transaction.razorpay_payment_id && <button className="finance-text-button" onClick={() => setModal({ type: 'refund', payment: item.transaction })} type="button">Refund</button>}
            {canWritePayments && item.expense && !item.expense.voided_at && <button className="finance-text-button" onClick={() => voidExpense(item.expense)} type="button">Void</button>}
            {canWritePayments && item.payout?.retry_available && <button className="finance-text-button" disabled={working} onClick={() => retryPayout(item.payout)} type="button">Retry safely</button>}
            {item.payout?.razorpay_payout_id && !['processed', 'reversed', 'failed', 'rejected', 'cancelled'].includes(item.payout.gateway_status) && <button className="finance-text-button" disabled={working} onClick={() => refreshPayoutStatus(item.payout)} type="button">Refresh status</button>}
          </div>
        </article>) : <div className="finance-empty"><span aria-hidden="true">⌕</span><h3>No payment activity found</h3><p>New payments and invoices will appear here.</p><div className="money-empty-actions"><button className="secondary-button" disabled={!canWritePayments} onClick={openRequestPayment} type="button">Request Payment</button><button className="secondary-button" disabled={!canWritePayments} onClick={() => setModal('invoice')} type="button">Create Invoice</button></div></div>}
        {pageCount > 1 && <div className="finance-pagination"><span>Showing {(page - 1) * pageSize + 1}–{Math.min(page * pageSize, visibleActivity.length)} of {visibleActivity.length}</span><div><button disabled={page === 1} onClick={() => setPage(page - 1)} type="button">Previous</button><span>{page} / {pageCount}</span><button disabled={page === pageCount} onClick={() => setPage(page + 1)} type="button">Next</button></div></div>}
      </section>}

      {tab === 'invoices' && <section aria-label="Invoices" className="content-card money-invoice-list">
        {visibleInvoices.length ? visibleInvoices.map((invoice) => <article className="money-invoice-row" key={invoice.id}>
          <div><span className="eyebrow">{invoice.invoice_number}</span><strong>{invoice.client_name}</strong><small>{invoice.case_name || invoice.description}</small></div>
          <span>{formatUserDate(invoice.created_at, region)}<small>{invoice.due_date ? `Due ${formatUserDate(invoice.due_date, region)}` : 'No due date'}</small></span>
          <div><strong>{paise(invoice.total_amount_paise)}</strong><small>{paise(invoice.outstanding_amount_paise)} outstanding</small></div>
          <span className={`finance-status finance-status-${invoice.invoice_status}`}>{invoiceStatus(invoice)}</span>
          <div className="money-invoice-actions"><button className="finance-text-button" onClick={() => openInvoice(invoice)} type="button">Details</button><button className="finance-text-button" onClick={() => downloadInvoice(invoice)} type="button">PDF</button>{canWritePayments && invoice.outstanding_amount_paise > 0 && <button className="finance-text-button" disabled={working} onClick={() => shareInvoice(invoice)} type="button">{providerStatus.checkout_available ? 'Payment link' : 'Share invoice'}</button>}</div>
        </article>) : <div className="finance-empty"><h3>No invoices found</h3><p>Create an invoice to track client fees that are still outstanding.</p><button className="secondary-button" disabled={!canWritePayments} onClick={() => setModal('invoice')} type="button">Create invoice</button></div>}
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
          </div>
          <p className="gateway-setup-footnote">Set the account webhook URL to your backend’s <code>/api/payments/razorpayx/webhook</code> endpoint and use the same webhook secret entered here. Test and live credentials are stored separately. Never share API secrets in chat.</p>
        </article>
      </section>}

      {tab === 'platform' && <section className="platform-billing-section">
        <div className="platform-billing-stats">
          <Stat label="Cases used" value={billingUsage?.case_limit === null ? `${billingUsage?.total_cases_created || 0} · Unlimited` : `${billingUsage?.cases_used ?? 0} / ${billingUsage?.case_limit ?? 5}`} detail={billingUsage?.plan_name || 'Free plan'} icon="＋" />
          <Stat label="Cases remaining" value={billingUsage?.admin_exempt || billingUsage?.case_limit === null ? 'Unlimited' : billingUsage?.cases_remaining ?? 0} detail="Across all profiles" icon="○" />
          <Stat label="Paid to LegalSmart" value={paise(billingUsage?.total_paid_to_legalsmart_paise)} detail="Plan and legacy subscription payments" icon="$" />
        </div>
        <div className="content-card platform-billing-card">
          <div className="platform-billing-heading">
            <div>
              <span className="eyebrow">LEGACY SUBSCRIPTION</span>
              <h3>Existing Unlimited plan</h3>
              <p>Existing ₹599/month subscribers keep access until expiry or cancellation. New subscriptions are no longer sold.</p>
            </div>
            <span className={`finance-status ${billingUsage?.subscription?.active ? 'finance-status-captured' : 'finance-status-draft'}`}>
              {billingUsage?.subscription?.active ? 'Active' : 'Not subscribed'}
            </span>
          </div>
          {billingUsage?.subscription?.active ? (
            <div className="platform-pending-list">
              <article>
                <div>
                  <strong>{billingUsage.subscription.cancel_at_cycle_end ? 'Renewal cancelled' : 'Next billing date'}</strong>
                  <small>Your current access is valid through {formatUserDate(billingUsage.subscription.current_period_end, region)}.</small>
                </div>
                {!billingUsage.subscription.cancel_at_cycle_end && (
                  <button className="secondary-button" disabled={cancellingSubscription} onClick={cancelSubscriptionRenewal} type="button">
                    {cancellingSubscription ? 'Cancelling…' : 'Cancel renewal'}
                  </button>
                )}
              </article>
            </div>
          ) : (
            <p className="finance-detail-empty">Choose a Go or Pro quota from Plans &amp; Pricing for additional case creations.</p>
          )}
        </div>
        <div className="content-card platform-billing-card">
          <div className="platform-billing-heading"><div><span className="eyebrow">PENDING CASE REQUESTS</span><h3>Case save status</h3><p>New cases use your plan quota. Previously captured payments remain available to complete.</p></div></div>
          {(billingUsage?.pending_case_requests || []).length ? <div className="platform-pending-list">{billingUsage.pending_case_requests.map((item) => <article key={item.id}><div><strong>{item.case_name}</strong><small>Request created {formatUserDate(item.created_at, region)}</small></div><span className={`finance-status finance-status-${item.status}`}>{statusLabel(item.status)}</span>{item.status === 'paid_entitlement' ? <button className="secondary-button" disabled={working} onClick={() => finishPaidCase(item)} type="button">Finish saving</button> : <span />}</article>)}</div> : <p className="finance-detail-empty">No pending case requests.</p>}
        </div>
        <div className="content-card platform-billing-card">
          <div className="platform-billing-heading"><div><span className="eyebrow">PLAN PAYMENT HISTORY</span><h3>Payments to LegalSmart</h3><p>Plan receipts are separate from professional payments shown in All activity.</p></div></div>
          {billingHistory.length ? <div className="platform-payment-list">{billingHistory.map((payment) => <article key={payment.id}><div><strong>{payment.receipt_number || 'LegalSmart payment'}</strong><small>{payment.purpose === 'monthly_unlimited_subscription' ? 'Legacy Unlimited subscription' : payment.plan ? `${payment.plan.toUpperCase()} case quota` : 'Additional case creation'} · {formatUserDate(payment.verified_at || payment.created_at, region)}</small></div><div><strong>{paise(payment.amount_paise)}</strong><small>Reference: {payment.razorpay_payment_id || 'Pending confirmation'}</small></div><span className={`finance-status finance-status-${payment.payment_status}`}>{statusLabel(payment.payment_status)}</span>{payment.payment_status === 'captured' ? <button className="finance-text-button" onClick={() => downloadPlatformReceipt(payment)} type="button">Receipt</button> : <span />}</article>)}</div> : <p className="finance-detail-empty">No plan payments have been made.</p>}
        </div>
      </section>}

      {modal === 'request' && <div className="finance-modal-backdrop" onMouseDown={(event) => event.target === event.currentTarget && !working && setModal(null)}><section aria-modal="true" aria-labelledby="request-title" className="finance-modal" role="dialog"><header><div><span className="eyebrow">CLIENT BILLING</span><h3 id="request-title">Request Payment</h3></div><button aria-label="Close" disabled={working} onClick={() => setModal(null)} type="button">×</button></header><form className="finance-form" onSubmit={requestPayment}>
        <label>Recipient type<select onChange={(event) => setRequestRecipientType(event.target.value)} value={requestRecipientType}><option value="client">Existing client</option><option value="team">Team member</option><option value="external">Other recipient</option></select></label>
        {requestRecipientType === 'client' ? <label>Client<select name="recipient_id" required defaultValue=""><option disabled value="">Choose a client</option>{clients.map((client) => <option key={client.id} value={client.id}>{client.name} · {client.email || client.phone || 'Client'}</option>)}</select></label> : requestRecipientType === 'team' ? <label>Team member<select name="recipient_id" required defaultValue=""><option disabled value="">Choose a team member</option>{teamMembers.map((member) => <option key={member.user_id} value={member.user_id}>{member.name} · {member.email}</option>)}</select></label> : <><label>Recipient name<input maxLength="160" name="recipient_name" required /></label><div className="finance-form-row"><label>Email (optional)<input maxLength="254" name="recipient_email" type="email" /></label><label>Mobile (optional)<input maxLength="40" name="recipient_phone" type="tel" /></label></div></>}
        <label>Payment description<input maxLength="500" name="description" placeholder="e.g. Consultation or legal service" required /></label>
        <div className="finance-form-row"><label>Amount (INR)<input min="1" name="amount" required step="0.01" type="number" /></label><label>Due date (optional)<input name="due_date" type="date" /></label></div>
        <label>Associated case (optional)<select defaultValue="" name="case_id"><option value="">No case</option>{cases.map((item) => <option key={item.id} value={item.id}>{item.case_name} · {item.client_name}</option>)}</select></label>
        <p className="finance-form-note">The recipient can open the secure link and pay without a LegalSmart account. Razorpay payment status is confirmed by the server.</p>
        <div className="finance-modal-actions"><button className="secondary-button" disabled={working} onClick={() => setModal(null)} type="button">Cancel</button><button className="primary-button compact-button" disabled={working || (requestRecipientType === 'client' && !clients.length) || (requestRecipientType === 'team' && !teamMembers.length)} type="submit">{working ? 'Creating…' : 'Create payment link'}</button></div>
      </form></section></div>}

      {modal === 'receive' && <div className="finance-modal-backdrop" onMouseDown={(event) => event.target === event.currentTarget && !working && setModal(null)}><section aria-modal="true" aria-labelledby="receive-title" className="finance-modal" role="dialog"><header><div><span className="eyebrow">MONEY IN</span><h3 id="receive-title">Record money received</h3></div><button aria-label="Close" disabled={working} onClick={() => setModal(null)} type="button">×</button></header><form className="finance-form" onSubmit={recordReceived}><label>Received from<input autoComplete="off" list="payment-contact-list" maxLength="160" name="payer_name" placeholder="Person or organization" required /></label><datalist id="payment-contact-list">{clients.map((client) => <option key={client.id} value={client.name} />)}</datalist><label>What was the payment for?<input maxLength="300" name="description" placeholder="e.g. Consultation fee or retainer" required /></label><div className="finance-form-row"><label>Amount received (INR)<input min="0.01" name="amount" placeholder="0.00" required step="0.01" type="number" /></label><label>Payment method<select name="payment_method"><option value="upi_manual">UPI</option><option value="bank_transfer">Bank transfer</option><option value="cash">Cash</option><option value="other">Other</option></select></label></div><div className="finance-form-row"><label>Date received<input defaultValue={today} name="received_at" required type="date" /></label><label>Related case (optional)<select defaultValue="" name="case_id"><option value="">No case</option>{cases.map((item) => <option key={item.id} value={item.id}>{item.case_name}</option>)}</select></label></div><label>Reference (optional)<input maxLength="120" name="reference" placeholder="Transaction or receipt number" /></label><label>Notes (optional)<textarea maxLength="500" name="notes" rows={2} /></label><label className="finance-confirm-check"><input name="confirm_received" required type="checkbox" /><span>I confirm this money has reached my account.</span></label><p className="finance-form-note">To apply a receipt to an invoice and update its balance, open that invoice and choose “Record received payment”.</p><div className="finance-modal-actions"><button className="secondary-button" disabled={working} onClick={() => setModal(null)} type="button">Cancel</button><button className="primary-button compact-button" disabled={working} type="submit">{working ? 'Saving…' : 'Save received payment'}</button></div></form></section></div>}

      {modal === 'expense' && <div className="finance-modal-backdrop" onMouseDown={(event) => event.target === event.currentTarget && !working && setModal(null)}><section aria-modal="true" aria-labelledby="expense-title" className="finance-modal" role="dialog"><header><div><span className="eyebrow">MANUAL PAYMENT RECORD</span><h3 id="expense-title">Record completed payment</h3></div><button aria-label="Close" disabled={working} onClick={() => setModal(null)} type="button">×</button></header><form className="finance-form" onSubmit={recordExpense}><p className="finance-form-note">This records a transfer you already made outside LegalSmart. It does not send or verify money.</p><label>Paid to<input autoComplete="off" maxLength="160" name="recipient" placeholder="Person or organization" required /></label><label>What was the payment for?<input maxLength="300" name="description" placeholder="e.g. Counsel fee or court filing" required /></label><div className="finance-form-row"><label>Amount paid (INR)<input min="0.01" name="amount" required step="0.01" type="number" /></label><label>Category<select name="category"><option value="court_fees">Court fees</option><option value="travel">Travel</option><option value="office">Office</option><option value="research">Research</option><option value="professional">Professional</option><option value="other">Other</option></select></label></div><div className="finance-form-row"><label>Payment method<select name="payment_method"><option value="upi_manual">UPI</option><option value="bank_transfer">Bank transfer</option><option value="cash">Cash</option><option value="other">Other</option></select></label><label>Date paid<input defaultValue={today} name="expense_date" required type="date" /></label></div><div className="finance-form-row"><label>Related case (optional)<select defaultValue="" name="case_id"><option value="">No case</option>{cases.map((item) => <option key={item.id} value={item.id}>{item.case_name}</option>)}</select></label><label>Reference (optional)<input maxLength="120" name="reference" placeholder="Transaction or receipt number" /></label></div><label>Notes (optional)<textarea maxLength="500" name="notes" rows={2} /></label><label className="finance-confirm-check"><input name="confirm_sent" required type="checkbox" /><span>I have already made this payment outside LegalSmart.</span></label><div className="finance-modal-actions"><button className="secondary-button" disabled={working} onClick={() => setModal(null)} type="button">Cancel</button><button className="primary-button compact-button" disabled={working} type="submit">{working ? 'Saving…' : 'Save manual record'}</button></div></form></section></div>}

      {modal === 'invoice' && <div className="finance-modal-backdrop" onMouseDown={(event) => event.target === event.currentTarget && !working && setModal(null)}><section aria-modal="true" aria-labelledby="invoice-title" className="finance-modal" role="dialog"><header><div><span className="eyebrow">CLIENT BILLING</span><h3 id="invoice-title">Create invoice</h3></div><button aria-label="Close" disabled={working} onClick={() => setModal(null)} type="button">×</button></header><form className="finance-form" onSubmit={createInvoice}><label>Client<select name="client_id" required defaultValue=""><option disabled value="">Choose a client</option>{clients.map((client) => <option key={client.id} value={client.id}>{client.name}</option>)}</select></label><label>Related case (optional)<select name="case_id" defaultValue=""><option value="">No case</option>{cases.map((item) => <option key={item.id} value={item.id}>{item.case_name} · {item.client_name}</option>)}</select></label><label>Service or work description<input maxLength="500" name="description" placeholder="e.g. Legal consultation" required /></label><div className="finance-form-row"><label>Amount (INR)<input min="1" name="amount" placeholder="0.00" required step="0.01" type="number" /></label><label>Tax amount (INR)<input min="0" name="tax" placeholder="0.00" step="0.01" type="number" /></label></div><div className="finance-form-row"><label>Tax label<input maxLength="80" name="tax_label" placeholder="Optional" /></label><label>Due date<input name="due_date" type="date" /></label></div><p className="finance-form-note">Invoices track what clients owe. Record a received payment from an invoice’s details to reduce its balance.</p><div className="finance-modal-actions"><button className="secondary-button" disabled={working} onClick={() => setModal(null)} type="button">Cancel</button><button className="primary-button compact-button" disabled={working || !clients.length} type="submit">{working ? 'Saving…' : 'Create invoice'}</button></div></form></section></div>}

      {modal === 'transaction-detail' && detail && <div className="finance-modal-backdrop" onMouseDown={(event) => event.target === event.currentTarget && setModal(null)}><section aria-modal="true" aria-labelledby="transaction-title" className="finance-modal" role="dialog"><header><div><span className="eyebrow">TRANSACTION</span><h3 id="transaction-title">Payment details</h3></div><button aria-label="Close" onClick={() => setModal(null)} type="button">×</button></header><div className="finance-detail-summary"><div><span>Sender</span><strong>{detail.direction === 'received' ? detail.contact : profile?.name || 'This practice'}</strong></div><div><span>Recipient</span><strong>{detail.direction === 'received' ? profile?.name || 'This practice' : detail.contact}</strong></div><div><span>Amount</span><strong>{paise(detail.amount)}</strong></div><div><span>Payment method</span><strong>{detail.method || 'Not provided'}</strong></div><div><span>Date</span><strong>{formatUserDate(detail.date, region)}</strong></div><div><span>Status</span><strong>{statusLabel(detail.status)}</strong></div><div><span>Transaction ID</span><strong>{detail.transaction?.razorpay_payment_id || detail.payout?.razorpay_payout_id || detail.transaction?.reference || detail.payout?.utr || detail.transaction?.id || detail.payout?.id || '—'}</strong></div><div><span>Purpose</span><strong>{detail.description || '—'}</strong></div><div><span>Case</span><strong>{detail.invoice?.case_name || detail.transaction?.case_name || detail.payout?.case_name || detail.expense?.case_name || '—'}</strong></div><div><span>Provider reference</span><strong>{detail.transaction?.razorpay_payment_id || detail.payout?.razorpay_payout_id || detail.payout?.utr || detail.reference || '—'}</strong></div></div>{detail.transaction && detail.invoice && ['captured', 'paid'].includes(detail.status) && <div className="finance-detail-actions"><button className="secondary-button" onClick={() => downloadPaymentReceipt(detail.transaction, detail.invoice)} type="button">Download receipt</button></div>}</section></div>}

      {modal === 'invoice-detail' && detail && <div className="finance-modal-backdrop" onMouseDown={(event) => event.target === event.currentTarget && !working && setModal(null)}><section aria-modal="true" className="finance-modal finance-modal-wide" role="dialog"><header><div><span className="eyebrow">INVOICE DETAILS</span><h3>{detail.invoice.invoice_number}</h3></div><button aria-label="Close" disabled={working} onClick={() => setModal(null)} type="button">×</button></header><div className="finance-detail-summary"><div><span>Received from</span><strong>{detail.invoice.client_name}</strong></div><div><span>Invoice total</span><strong>{paise(detail.invoice.total_amount_paise)}</strong></div><div><span>Received / outstanding</span><strong>{paise(detail.invoice.amount_paid_paise)} / {paise(detail.invoice.outstanding_amount_paise)}</strong></div></div><div className="finance-detail-actions"><button className="secondary-button" onClick={() => downloadInvoice(detail.invoice)} type="button">Download invoice</button>{canWritePayments && detail.invoice.outstanding_amount_paise > 0 && <button className="secondary-button" onClick={() => shareInvoice(detail.invoice)} type="button">Copy payment link</button>}</div><h4>Recorded payments</h4>{detail.transactions.length ? <div className="finance-detail-list">{detail.transactions.map((item) => <article key={item.id}><div><strong>{item.razorpay_payment_id || item.reference || item.payment_method}</strong><small>{String(item.payment_method || item.provider || 'Payment').replaceAll('_', ' ')} · {formatUserDate(item.captured_at || item.created_at, region)}</small></div><span>{paise(item.amount_paise)}<small>{statusLabel(item.payment_status)}</small></span><div className="finance-inline-actions">{canWritePayments && item.payment_status === 'captured' && item.razorpay_payment_id && <button onClick={() => setModal({ type: 'refund', payment: item })} type="button">Refund</button>}{['captured', 'paid'].includes(item.payment_status) && <button onClick={() => downloadPaymentReceipt(item, detail.invoice)} type="button">Receipt</button>}</div></article>)}</div> : <p className="finance-detail-empty">No money has been recorded against this invoice.</p>}{canWritePayments && <><h4>Record a payment received against this invoice</h4>{detail.invoice.outstanding_amount_paise > 0 ? <form className="finance-form invoice-receipt-form" onSubmit={recordInvoicePayment}><label>Amount received (up to {paise(detail.invoice.outstanding_amount_paise)})<input max={(detail.invoice.outstanding_amount_paise / 100).toFixed(2)} min="0.01" name="amount" required step="0.01" type="number" /></label><label>Payment method<select name="payment_method"><option value="upi_manual">UPI</option><option value="bank_transfer">Bank transfer</option><option value="cash">Cash</option><option value="other">Other</option></select></label><label>Reference (optional)<input maxLength="120" name="reference" /></label><label>Notes (optional)<textarea maxLength="500" name="notes" rows={2} /></label><label className="finance-confirm-check"><input name="confirm_received" required type="checkbox" /><span>I confirm this money has reached my account.</span></label><button className="primary-button compact-button" disabled={working} type="submit">{working ? 'Saving…' : 'Record received payment'}</button></form> : <p className="finance-detail-empty">This invoice is fully paid.</p>}</>}{detail.refunds.length > 0 && <><h4>Refund history</h4><div className="finance-detail-list">{detail.refunds.map((item) => <article key={item.id}><div><strong>{item.razorpay_refund_id}</strong><small>{item.reason || 'Razorpay refund'} · {formatUserDate(item.created_at, region)}</small></div><span>{paise(item.amount_paise)}<small>{statusLabel(item.refund_status)}</small></span></article>)}</div></>}</section></div>}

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

      {modal === 'payout-unavailable' && <div className="finance-modal-backdrop"><section aria-modal="true" aria-labelledby="payout-unavailable-title" className="finance-modal" role="dialog"><header><div><span className="eyebrow">OUTGOING PAYMENTS</span><h3 id="payout-unavailable-title">RazorpayX setup required</h3></div><button aria-label="Close" onClick={() => setModal(null)} type="button">×</button></header><p className="finance-form-note">Standard Razorpay Checkout collects payments; it does not send money. Automated transfers require an activated RazorpayX account, payout access, KYC approval, sufficient funds, and secure backend credential storage.</p>{!payoutGateway.secure_storage_configured && <p className="gateway-setup-message">Secure credential storage is not configured on the backend. Ask your administrator to configure it before connecting RazorpayX.</p>}<div className="finance-modal-actions"><button className="secondary-button" onClick={() => setModal('expense')} type="button">Record a payment already sent</button>{payoutGateway.secure_storage_configured && <button className="primary-button compact-button" onClick={openPayoutConnection} type="button">Connect RazorpayX</button>}</div></section></div>}

      {modal === 'payout-review' && payoutReview && <div className="finance-modal-backdrop"><section aria-modal="true" aria-labelledby="payout-review-title" className="finance-modal payout-review-card" role="dialog"><header><div><span className="eyebrow">FINAL CHECK</span><h3 id="payout-review-title">Confirm transfer</h3></div><button aria-label="Close" disabled={working} onClick={() => { setModal(null); payoutSubmission.current = null }} type="button">×</button></header><div className="finance-detail-summary"><div><span>Recipient</span><strong>{payoutReview.recipient}</strong></div><div><span>Amount</span><strong>{paise(payoutReview.amount)}</strong></div><div><span>Payment method</span><strong>{payoutReview.method}</strong></div>{payoutReview.caseName && <div><span>Case</span><strong>{payoutReview.caseName}</strong></div>}</div><p className="finance-form-note">This will initiate a real RazorpayX transfer from your {payoutReview.environment} account. Status remains pending until RazorpayX confirms it.</p><div className="finance-modal-actions"><button className="secondary-button" disabled={working} onClick={() => { payoutSubmission.current = null; setPayoutKey(newIdempotencyKey()); setModal('payout') }} type="button">Edit</button><button className="primary-button compact-button" disabled={working} onClick={confirmGatewayPayout} type="button">{working ? 'Sending securely…' : 'Confirm & send'}</button></div></section></div>}

      {modal === 'payout' && <div className="finance-modal-backdrop" onMouseDown={(event) => event.target === event.currentTarget && !working && setModal(null)}><section aria-modal="true" aria-labelledby="payout-title" className="finance-modal finance-modal-wide" role="dialog"><header><div><span className="eyebrow">RAZORPAYX PAYOUT</span><h3 id="payout-title">Pay someone</h3></div><button aria-label="Close" disabled={working} onClick={() => setModal(null)} type="button">×</button></header><form className="finance-form" onSubmit={recordGatewayPayout}>
        <p className="finance-form-note">The payout uses the selected lawyer’s RazorpayX account. Check the payee and bank or UPI details carefully; the gateway may queue a payout until funds are available.</p>
        {(payoutGateway.available_environments || []).length > 1 && <label>Pay from<select onChange={(event) => setPayoutEnvironment(event.target.value)} value={payoutEnvironment}>{payoutGateway.available_environments.map((environment) => <option key={environment} value={environment}>{environment === 'live' ? 'Live RazorpayX account' : 'Test RazorpayX account'}</option>)}</select></label>}
        <div className="finance-form-row"><label>Recipient type<select onChange={(event) => { setPayoutRecipientType(event.target.value); setPayoutRecipient(null); setPayoutRecipientQuery(''); setPayoutManualName('') }} value={payoutRecipientType}><option value="clients">Existing client</option><option value="team">Team member</option><option value="other">Other recipient</option></select></label><label>Search recipients<input autoComplete="off" list="payout-recipient-options" onChange={(event) => { const value = event.target.value; setPayoutRecipientQuery(value); const rows = payoutRecipientType === 'clients' ? clients : payoutRecipientType === 'team' ? teamMembers : []; const selected = rows.find((item) => [item.name, item.email, item.phone].some((part) => part && String(part).toLowerCase() === value.toLowerCase())); setPayoutRecipient(selected || null); if (selected) setPayoutManualName(selected.name) }} placeholder="Name, email or phone" value={payoutRecipientQuery} /></label></div>
        <datalist id="payout-recipient-options">{(payoutRecipientType === 'clients' ? clients : payoutRecipientType === 'team' ? teamMembers : []).flatMap((item) => [item.name, item.email, item.phone].filter(Boolean).map((value) => <option key={`${item.user_id || item.id}-${value}`} label={item.email || item.phone || ''} value={value} />))}</datalist>
        <div className="finance-form-row"><label>Recipient name<input autoComplete="off" maxLength="160" name="payee_name" onChange={(event) => { setPayoutManualName(event.target.value); if (event.target.value !== payoutRecipient?.name) setPayoutRecipient(null) }} required value={payoutManualName || payoutRecipient?.name || ''} /></label><label>Amount (INR)<input inputMode="decimal" max="1000000" min="1" name="amount" placeholder="0.00" required step="0.01" type="number" /></label></div>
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

    </div>
  )
}
