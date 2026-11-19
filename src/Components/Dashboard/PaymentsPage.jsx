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
    onUpdate(paymentId, readPaymentForm(new FormData(event.currentTarget)), () =>
      setEditingId(null),
    )
  }

  return (
    <div className="workspace-page">
      <div className="page-heading page-heading-row">
        <div>
          <span className="eyebrow">A CLEARER VIEW OF YOUR FEES</span>
          <h2>Payment ledger<span>.</span></h2>
          <p>Track payment records. This ledger does not process card payments.</p>
        </div>
        <button
          className="primary-button compact-button"
          onClick={() => { setIsAdding((v) => !v); setEditingId(null) }}
          type="button"
        >
          <span>{isAdding ? 'Close form' : 'Add payment'}</span>
          <span aria-hidden="true">{isAdding ? '−' : '+'}</span>
        </button>
      </div>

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
        )
      )}
    </div>
  )
}
