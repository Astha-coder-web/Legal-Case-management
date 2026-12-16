import { useCallback, useEffect, useRef, useState } from 'react'
import { authBlobRequest, authRequest } from '../../Auth/authApi.js'
import './payments.css'

const money = new Intl.NumberFormat('en-IN', { style: 'currency', currency: 'INR' })
const today = () => {
  const date = new Date()
  date.setMinutes(date.getMinutes() - date.getTimezoneOffset())
  return date.toISOString().slice(0, 10)
}
const emptyRecord = () => ({
  payment_type: 'received', person_name: '', amount: '', date: today(),
  payment_method: 'upi', description: '',
})
const emptyInvoice = (lawyerName) => ({
  lawyer_name: lawyerName || '', client_name: '', invoice_number: '', date: today(),
  description: '', amount: '', notes: '',
})
const rupees = (paise) => money.format(Number(paise || 0) / 100)
const dateLabel = (value) => value ? new Date(value).toLocaleDateString('en-IN') : '—'
const toPaise = (value) => Math.round(Number(value) * 100)

function saveBlob(blob, filename) {
  const url = URL.createObjectURL(blob)
  const link = document.createElement('a')
  link.href = url
  link.download = filename
  link.click()
  URL.revokeObjectURL(url)
}

export default function PaymentsPage({
  clients = [], teamMembers = [], profile, lawyerName = '',
  canReadPayments = true, canWritePayments = true,
}) {
  const [view, setView] = useState('records')
  const [query, setQuery] = useState('')
  const [records, setRecords] = useState([])
  const [invoices, setInvoices] = useState([])
  const cursorRef = useRef(null)
  const loadRequestRef = useRef(0)
  const [hasMore, setHasMore] = useState(false)
  const [loading, setLoading] = useState(false)
  const [working, setWorking] = useState(false)
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')
  const [modal, setModal] = useState('')
  const [recordForm, setRecordForm] = useState(emptyRecord)
  const [invoiceForm, setInvoiceForm] = useState(() => emptyInvoice(lawyerName || profile?.name))
  const [editingRecord, setEditingRecord] = useState(null)
  const [selectedInvoice, setSelectedInvoice] = useState(null)

  const loadRecords = useCallback(async ({ append = false, search = '' } = {}) => {
    const requestId = ++loadRequestRef.current
    setLoading(true)
    setError('')
    try {
      const params = new URLSearchParams({ limit: '40' })
      if (search.trim()) params.set('q', search.trim())
      if (append && cursorRef.current) params.set('cursor', cursorRef.current)
      const result = await authRequest(`/api/payment-records?${params}`)
      if (requestId !== loadRequestRef.current) return
      setRecords((current) => append ? [...current, ...(result.items || [])] : result.items || [])
      cursorRef.current = result.next_cursor || null
      setHasMore(Boolean(result.has_more))
    } catch (loadError) {
      if (requestId === loadRequestRef.current) setError(loadError.message)
    } finally {
      if (requestId === loadRequestRef.current) setLoading(false)
    }
  }, [])

  const loadInvoices = useCallback(async (search = '') => {
    const requestId = ++loadRequestRef.current
    setLoading(true)
    setError('')
    try {
      const params = new URLSearchParams()
      if (search.trim()) params.set('q', search.trim())
      const result = await authRequest(`/api/payment-records/invoices?${params}`)
      if (requestId !== loadRequestRef.current) return
      setInvoices(result.items || [])
    } catch (loadError) {
      if (requestId === loadRequestRef.current) setError(loadError.message)
    } finally {
      if (requestId === loadRequestRef.current) setLoading(false)
    }
  }, [])

  useEffect(() => {
    if (!canReadPayments) return
    const timer = window.setTimeout(() => {
      if (view === 'records') void loadRecords({ search: query })
      else void loadInvoices(query)
    }, 200)
    return () => window.clearTimeout(timer)
  }, [view, query, canReadPayments, profile?.id, loadRecords, loadInvoices])

  function openRecord(record = null) {
    setSelectedInvoice(null)
    setEditingRecord(record)
    setRecordForm(record ? {
      payment_type: record.payment_type,
      person_name: record.person_name,
      amount: (record.amount_paise / 100).toFixed(2),
      date: record.date,
      payment_method: record.payment_method,
      description: record.description || '',
    } : emptyRecord())
    setModal('record')
  }

  function openInvoice() {
    setSelectedInvoice(null)
    setInvoiceForm(emptyInvoice(lawyerName || profile?.name))
    setModal('invoice')
  }

  async function submitRecord(event) {
    event.preventDefault()
    setWorking(true)
    setError('')
    try {
      const body = {
        ...recordForm,
        amount_paise: toPaise(recordForm.amount),
      }
      await authRequest(editingRecord?.id
        ? `/api/payment-records/${editingRecord.id}`
        : '/api/payment-records', {
        method: editingRecord?.id ? 'PUT' : 'POST',
        body: JSON.stringify(body),
      })
      setModal('')
      setNotice(editingRecord?.id ? 'Payment record updated.' : 'Payment record saved.')
      setEditingRecord(null)
      await loadRecords({ search: query })
    } catch (saveError) {
      setError(saveError.message)
    } finally {
      setWorking(false)
    }
  }

  async function removeRecord(record) {
    if (!window.confirm('Delete this payment record?')) return
    setError('')
    setNotice('')
    try {
      await authRequest(`/api/payment-records/${record.id}`, { method: 'DELETE' })
      setNotice('Payment record deleted.')
      await loadRecords({ search: query })
    } catch (deleteError) {
      setError(deleteError.message)
    }
  }

  async function submitInvoice(event) {
    event.preventDefault()
    setWorking(true)
    setError('')
    try {
      const invoice = await authRequest('/api/payment-records/invoices', {
        method: 'POST',
        body: JSON.stringify({ ...invoiceForm, amount_paise: toPaise(invoiceForm.amount) }),
      })
      setModal('')
      setNotice(`Invoice ${invoice.invoice_number} saved.`)
      if (view === 'invoices') await loadInvoices(query)
      else setView('invoices')
    } catch (saveError) {
      setError(saveError.message)
    } finally {
      setWorking(false)
    }
  }

  async function downloadInvoice(invoice) {
    try {
      const pdf = await authBlobRequest(
        `/api/payment-records/invoices/${invoice.id}/pdf`,
        'Invoice PDF could not be downloaded.',
      )
      saveBlob(pdf, `LegalSmart-${invoice.invoice_number || 'invoice'}.pdf`)
    } catch (downloadError) {
      setError(downloadError.message)
    }
  }

  const setRecordField = (event) => setRecordForm((form) => ({ ...form, [event.target.name]: event.target.value }))
  const setInvoiceField = (event) => setInvoiceForm((form) => ({ ...form, [event.target.name]: event.target.value }))
  const people = [...new Set([
    ...clients.map((client) => client.name),
    ...teamMembers.map((member) => member.name),
  ].filter(Boolean))]

  if (!canReadPayments) {
    return <section className="content-card payment-records-access"><h2>Payment Records</h2><p>You do not have permission to view records for this profile.</p></section>
  }

  return (
    <section className="payment-records">
      <header className="page-heading payment-records-heading">
        <div><span className="eyebrow">PRACTICE NOTEBOOK</span><h2>Payment Records<span>.</span></h2></div>
        {canWritePayments && <div className="payment-records-actions">
          <button className="secondary-button" onClick={openRecord} type="button">Add Record</button>
          <button className="primary-button compact-button" onClick={openInvoice} type="button">Create Invoice</button>
        </div>}
      </header>

      <div className="payment-records-toolbar">
        <div aria-label="Payment records views" className="payment-records-tabs" role="tablist">
          <button aria-selected={view === 'records'} className={view === 'records' ? 'active' : ''} onClick={() => setView('records')} role="tab" type="button">Records</button>
          <button aria-selected={view === 'invoices'} className={view === 'invoices' ? 'active' : ''} onClick={() => setView('invoices')} role="tab" type="button">Invoices</button>
        </div>
        <label className="payment-records-search"><span aria-hidden="true">⌕</span><input aria-label="Search payment records" onChange={(event) => setQuery(event.target.value)} placeholder="Search records" type="search" value={query} /></label>
      </div>

      {notice && <p className="payment-records-notice" role="status">{notice}</p>}
      {error && <p className="payment-records-error" role="alert">{error}</p>}

      {view === 'records' ? (
        <div className="payment-records-list content-card">
          {loading && !records.length ? <p className="payment-records-empty">Loading records…</p> : records.length ? <>
            <div className="payment-records-table-wrap"><table className="payment-records-table">
              <thead><tr><th>Date</th><th>Person</th><th>Description</th><th>Amount</th><th>Type</th><th>Method</th>{canWritePayments && <th><span className="sr-only">Actions</span></th>}</tr></thead>
              <tbody>{records.map((record) => <tr key={record.id}>
                <td data-label="Date">{dateLabel(record.date)}</td><td data-label="Person">{record.person_name}</td>
                <td data-label="Description">{record.description || '—'}</td><td className="payment-record-amount" data-label="Amount">{rupees(record.amount_paise)}</td>
                <td data-label="Type"><span className={`payment-record-type is-${record.payment_type}`}>{record.payment_type === 'paid' ? 'Paid' : 'Received'}</span></td>
                <td data-label="Method">{record.payment_method.replaceAll('_', ' ')}</td>
                {canWritePayments && <td className="payment-record-row-actions"><button className="payment-record-link" onClick={() => openRecord(record)} type="button">Edit</button><button className="payment-record-link is-danger" onClick={() => removeRecord(record)} type="button">Delete</button></td>}
              </tr>)}</tbody>
            </table></div>
            {hasMore && <button className="secondary-button payment-records-more" disabled={loading} onClick={() => void loadRecords({ append: true, search: query })} type="button">{loading ? 'Loading…' : 'Load more'}</button>}
          </> : <p className="payment-records-empty">{query ? 'No matching records.' : 'No payment records yet. Add a record to start your notebook.'}</p>}
        </div>
      ) : (
        <div className="payment-records-invoices content-card">
          {loading && !invoices.length ? <p className="payment-records-empty">Loading invoices…</p> : invoices.length ? invoices.map((invoice) => <article className="payment-invoice-row" key={invoice.id}>
            <div><strong>{invoice.invoice_number || 'Invoice'}</strong><span>{invoice.client_name || 'Client not listed'} · {dateLabel(invoice.date || invoice.created_at)}</span><small>{invoice.description || 'Service description not available'}</small></div>
            <div className="payment-invoice-amount">{rupees(invoice.amount_paise ?? invoice.total_amount_paise ?? invoice.subtotal_paise)}<small>{invoice.record_source === 'legacy' ? 'Historical invoice' : 'Manual invoice'}</small></div>
            <div className="payment-invoice-actions"><button className="payment-record-link" onClick={() => setSelectedInvoice(invoice)} type="button">View</button><button className="payment-record-link" onClick={() => void downloadInvoice(invoice)} type="button">PDF</button></div>
          </article>) : <p className="payment-records-empty">{query ? 'No matching invoices.' : 'No invoices yet.'}</p>}
        </div>
      )}

      <p className="payment-records-footnote">These are manually maintained records. LegalSmart does not send, process or verify payments.</p>

      {modal && <div className="payment-record-modal-backdrop" onMouseDown={(event) => event.target === event.currentTarget && !working && setModal('')}>
        <section aria-modal="true" className="payment-record-modal" role="dialog">
          <header><div><span className="eyebrow">PAYMENT RECORDS</span><h3>{modal === 'record' ? editingRecord?.id ? 'Edit record' : 'Add record' : 'Create invoice'}</h3></div><button aria-label="Close" disabled={working} onClick={() => { setModal(''); setEditingRecord(null) }} type="button">×</button></header>
          {modal === 'record' ? <form className="payment-record-form" onSubmit={submitRecord}>
            <label>Payment type<select name="payment_type" onChange={setRecordField} value={recordForm.payment_type}><option value="paid">Paid</option><option value="received">Received</option></select></label>
            <label>Person's name<input autoComplete="off" list="payment-record-people" maxLength={160} name="person_name" onChange={setRecordField} required value={recordForm.person_name} /><datalist id="payment-record-people">{people.map((person) => <option key={person} value={person} />)}</datalist></label>
            <div className="payment-record-form-row"><label>Amount (INR)<input min="0.01" name="amount" onChange={setRecordField} required step="0.01" type="number" value={recordForm.amount} /></label><label>Date<input name="date" onChange={setRecordField} required type="date" value={recordForm.date} /></label></div>
            <label>Payment method<select name="payment_method" onChange={setRecordField} value={recordForm.payment_method}><option value="cash">Cash</option><option value="upi">UPI</option><option value="bank_transfer">Bank Transfer</option><option value="cheque">Cheque</option><option value="other">Other</option></select></label>
            <label>Description or notes<textarea maxLength={1000} name="description" onChange={setRecordField} rows={3} value={recordForm.description} /></label>
            <div className="payment-record-modal-actions"><button className="secondary-button" disabled={working} onClick={() => setModal('')} type="button">Cancel</button><button className="primary-button compact-button" disabled={working} type="submit">{working ? 'Saving…' : 'Save Record'}</button></div>
          </form> : <form className="payment-record-form" onSubmit={submitInvoice}>
            <label>Lawyer or law firm name<input maxLength={180} name="lawyer_name" onChange={setInvoiceField} required value={invoiceForm.lawyer_name} /></label>
            <label>Client name<input autoComplete="off" list="payment-record-people" maxLength={160} name="client_name" onChange={setInvoiceField} required value={invoiceForm.client_name} /><datalist id="payment-record-people">{clients.map((client) => <option key={client.id} value={client.name} />)}</datalist></label>
            <label>Invoice number <span>(optional; auto-generated if blank)</span><input maxLength={80} name="invoice_number" onChange={setInvoiceField} value={invoiceForm.invoice_number} /></label>
            <label>Date<input name="date" onChange={setInvoiceField} required type="date" value={invoiceForm.date} /></label>
            <label>Service description<textarea maxLength={1000} name="description" onChange={setInvoiceField} required rows={3} value={invoiceForm.description} /></label>
            <label>Amount (INR)<input min="0.01" name="amount" onChange={setInvoiceField} required step="0.01" type="number" value={invoiceForm.amount} /></label>
            <label>Additional notes<textarea maxLength={1000} name="notes" onChange={setInvoiceField} rows={2} value={invoiceForm.notes} /></label>
            <div className="payment-record-modal-actions"><button className="secondary-button" disabled={working} onClick={() => setModal('')} type="button">Cancel</button><button className="primary-button compact-button" disabled={working} type="submit">{working ? 'Saving…' : 'Save Invoice'}</button></div>
          </form>}
        </section>
      </div>}

      {selectedInvoice && !modal && <div className="payment-record-modal-backdrop" onMouseDown={(event) => event.target === event.currentTarget && setSelectedInvoice(null)}>
        <section aria-modal="true" className="payment-record-modal" role="dialog"><header><div><span className="eyebrow">{selectedInvoice.record_source === 'legacy' ? 'HISTORICAL INVOICE' : 'INVOICE'}</span><h3>{selectedInvoice.invoice_number || 'Invoice details'}</h3></div><button aria-label="Close" onClick={() => setSelectedInvoice(null)} type="button">×</button></header>
          <dl className="payment-invoice-detail"><dt>Lawyer or firm</dt><dd>{selectedInvoice.lawyer_name || '—'}</dd><dt>Client</dt><dd>{selectedInvoice.client_name || '—'}</dd><dt>Date</dt><dd>{dateLabel(selectedInvoice.date || selectedInvoice.created_at)}</dd><dt>Service</dt><dd>{selectedInvoice.description || '—'}</dd><dt>Amount</dt><dd>{rupees(selectedInvoice.amount_paise ?? selectedInvoice.total_amount_paise ?? selectedInvoice.subtotal_paise)}</dd>{selectedInvoice.notes && <><dt>Notes</dt><dd>{selectedInvoice.notes}</dd></>}</dl>
          {selectedInvoice.record_source === 'legacy' && <p className="payment-records-footnote">This invoice is retained from the previous billing system. Its original record has not been changed.</p>}
          <div className="payment-record-modal-actions"><button className="secondary-button" onClick={() => setSelectedInvoice(null)} type="button">Close</button><button className="primary-button compact-button" onClick={() => void downloadInvoice(selectedInvoice)} type="button">Download PDF</button></div>
        </section>
      </div>}
    </section>
  )
}
