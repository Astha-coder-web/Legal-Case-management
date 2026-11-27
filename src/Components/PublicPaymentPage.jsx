import { useCallback, useEffect, useState } from 'react'
import { authBlobRequest, authRequest } from '../Auth/authApi.js'
import './PublicPaymentPage.css'

const money = (amount) => new Intl.NumberFormat('en-IN', { style: 'currency', currency: 'INR' }).format(Number(amount || 0) / 100)

function ensureCheckoutScript() {
  if (window.Razorpay) return Promise.resolve()
  const current = document.querySelector('script[data-razorpay-checkout]')
  if (current) return new Promise((resolve, reject) => { current.addEventListener('load', resolve, { once: true }); current.addEventListener('error', reject, { once: true }) })
  return new Promise((resolve, reject) => {
    const script = document.createElement('script')
    script.src = 'https://checkout.razorpay.com/v1/checkout.js'
    script.async = true
    script.dataset.razorpayCheckout = 'true'
    script.onload = resolve
    script.onerror = () => reject(new Error('Secure checkout could not load. Check your connection and try again.'))
    document.body.appendChild(script)
  })
}

export default function PublicPaymentPage({ token }) {
  const [invoice, setInvoice] = useState(null)
  const [loading, setLoading] = useState(true)
  const [working, setWorking] = useState(false)
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')

  const loadInvoice = useCallback(async () => {
    setError('')
    try {
      setInvoice(await authRequest(`/api/public/invoices/${encodeURIComponent(token)}`))
    } catch (loadError) {
      setError(loadError.message)
    } finally {
      setLoading(false)
    }
  }, [token])

  useEffect(() => {
    let mounted = true
    authRequest(`/api/public/invoices/${encodeURIComponent(token)}`).then((result) => {
      if (mounted) setInvoice(result)
    }).catch((loadError) => {
      if (mounted) setError(loadError.message)
    }).finally(() => {
      if (mounted) setLoading(false)
    })
    return () => { mounted = false }
  }, [token])
  useEffect(() => { document.title = invoice ? `${invoice.invoice_number} | LegalSmart` : 'Secure invoice | LegalSmart' }, [invoice])

  async function payInvoice() {
    setWorking(true)
    setError('')
    setNotice('')
    try {
      const order = await authRequest(`/api/public/invoices/${encodeURIComponent(token)}/order`, {
        method: 'POST', headers: { 'X-Public-Payment-Token': token }, body: JSON.stringify({}),
      })
      await ensureCheckoutScript()
      if (!window.Razorpay) throw new Error('Secure checkout is unavailable. Try again shortly.')
      const checkout = new window.Razorpay({
        key: order.key_id,
        amount: order.amount_paise,
        currency: order.currency,
        name: order.merchant_name,
        description: `Invoice ${order.invoice_number}`,
        order_id: order.order_id,
        image: '/favicon.svg',
        theme: { color: '#a77c49' },
        modal: { ondismiss: () => setWorking(false) },
        handler: async (response) => {
          try {
            const verification = await authRequest(`/api/public/invoices/${encodeURIComponent(token)}/verify`, {
              method: 'POST', headers: { 'X-Public-Payment-Token': token },
              body: JSON.stringify({
                razorpay_order_id: response.razorpay_order_id,
                razorpay_payment_id: response.razorpay_payment_id,
                razorpay_signature: response.razorpay_signature,
              }),
            })
            if (verification.payment_status === 'captured') setNotice('Payment captured and confirmed. You can download your receipt below.')
            else setNotice('Payment was received by the checkout and is being confirmed by Razorpay. Your invoice will update after confirmation.')
            await loadInvoice()
          } catch (verifyError) {
            setError(`${verifyError.message} The invoice will update when Razorpay confirms the payment.`)
          } finally {
            setWorking(false)
          }
        },
      })
      checkout.on('payment.failed', (failure) => {
        setError(failure?.error?.description || 'The payment did not complete. You can try again.')
        setWorking(false)
        loadInvoice()
      })
      checkout.open()
    } catch (paymentError) {
      setError(paymentError.message)
      setWorking(false)
    }
  }

  async function downloadInvoice() {
    try {
      const blob = await authBlobRequest(`/api/public/invoices/${encodeURIComponent(token)}/pdf`)
      saveBlob(blob, `${invoice.invoice_number}.pdf`)
    } catch (downloadError) { setError(downloadError.message) }
  }

  async function downloadReceipt(payment) {
    try {
      const blob = await authBlobRequest(`/api/public/invoices/${encodeURIComponent(token)}/receipt/${encodeURIComponent(payment.id)}`)
      saveBlob(blob, `${invoice.invoice_number}-receipt.pdf`)
    } catch (downloadError) { setError(downloadError.message) }
  }

  return (
    <main className="public-payment-page">
      <header className="public-payment-top"><a className="public-payment-brand" href="/" aria-label="LegalSmart"><span className="public-brand-mark">L</span>Legal<span>Smart</span></a><span className="public-secure-note"><i aria-hidden="true">⌑</i> Secure invoice</span></header>
      {loading ? <section className="public-payment-card public-loading" aria-live="polite">Loading secure invoice…</section> : error && !invoice ? <section className="public-payment-card public-payment-error"><span className="eyebrow">LINK UNAVAILABLE</span><h1>This invoice link can’t be opened.</h1><p>{error}</p><a href="/">Return to LegalSmart</a></section> : invoice && <div className="public-payment-layout">
        <section className="public-payment-main">
          <div className="public-invoice-title"><span className="eyebrow">FEE STATEMENT</span><h1>Invoice <em>{invoice.invoice_number}</em></h1><p>Issued by {invoice.lawyer_name}</p></div>
          <article className="public-payment-card">
            <div className="public-invoice-parties"><div><span>Prepared for</span><strong>{invoice.client_name}</strong>{invoice.case_name && <small>{invoice.case_name}{invoice.case_number ? ` · ${invoice.case_number}` : ''}</small>}</div><div><span>Due date</span><strong>{invoice.due_date ? new Date(invoice.due_date).toLocaleDateString('en-IN', { day: 'numeric', month: 'short', year: 'numeric' }) : 'On receipt'}</strong></div></div>
            <div className="public-invoice-description"><span>Service</span><strong>{invoice.description}</strong></div>
            <div className="public-invoice-line"><span>Subtotal</span><span>{money(invoice.subtotal_paise)}</span></div>
            {invoice.tax_paise > 0 && <div className="public-invoice-line"><span>{invoice.tax_label || 'Tax'}</span><span>{money(invoice.tax_paise)}</span></div>}
            <div className="public-invoice-line public-invoice-total"><strong>Total invoice</strong><strong>{money(invoice.total_amount_paise)}</strong></div>
            {invoice.amount_paid_paise > 0 && <div className="public-invoice-line"><span>Payments received</span><span>− {money(invoice.amount_paid_paise)}</span></div>}
            <div className="public-invoice-line public-invoice-balance"><strong>Balance due</strong><strong>{money(invoice.outstanding_amount_paise)}</strong></div>
            <div className="public-invoice-actions"><button className="public-outline-button" onClick={downloadInvoice} type="button">Download invoice</button>{invoice.gateway_available && invoice.outstanding_amount_paise > 0 && <button className="public-pay-button" disabled={working} onClick={payInvoice} type="button">{working ? 'Opening secure checkout…' : `Pay ${money(invoice.outstanding_amount_paise)}`}</button>}</div>
            {!invoice.gateway_available && invoice.outstanding_amount_paise > 0 && <div className="public-provider-note"><span className="public-provider-icon" aria-hidden="true">i</span><p>{invoice.gateway_unavailable_reason || 'Online payment is not available for this invoice. Contact the issuing lawyer to arrange payment.'}</p></div>}
            {notice && <div className="public-notice" role="status">{notice}</div>}
            {error && <div className="public-error" role="alert">{error}</div>}
          </article>
          {invoice.payments?.length > 0 && <section className="public-receipts"><h2>Confirmed payments</h2>{invoice.payments.map((payment) => <article key={payment.id}><div><strong>{money(payment.amount_paise)}</strong><span>{new Date(payment.captured_at).toLocaleDateString('en-IN', { dateStyle: 'medium' })}</span></div><button className="public-outline-button" onClick={() => downloadReceipt(payment)} type="button">Download receipt</button></article>)}</section>}
        </section>
        <aside className="public-payment-side"><div className="public-side-lock" aria-hidden="true">⌑</div><h2>Payment details stay protected.</h2><p>Payments are confirmed with the payment provider before this invoice balance changes. A checkout response alone does not mark the invoice as paid.</p><div className="public-side-rule"></div><span>Questions about this fee statement?</span><strong>Contact {invoice.lawyer_name}</strong><small>LegalSmart provides the secure invoice page. Fees are payable to the issuing lawyer or firm.</small></aside>
      </div>}
      <footer className="public-payment-footer"><span>LegalSmart · Secure client invoice</span><span>Invoice / fee statement · Not a tax invoice</span></footer>
    </main>
  )
}

function saveBlob(blob, filename) {
  const url = URL.createObjectURL(blob)
  const anchor = document.createElement('a')
  anchor.href = url
  anchor.download = filename
  anchor.click()
  window.setTimeout(() => URL.revokeObjectURL(url), 1000)
}
