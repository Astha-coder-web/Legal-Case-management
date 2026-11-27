import { useEffect, useState } from 'react'
import { authBlobRequest, authRequest } from '../../Auth/authApi.js'
import { downloadBillingReceipt, ensureRazorpayCheckout } from './caseBilling.js'

const money = (amount, currency = 'INR') => new Intl.NumberFormat('en-IN', {
  style: 'currency',
  currency,
}).format(Number(amount || 0) / 100)

export default function CasePaymentDialog({ pendingCase, usage, onClose, onComplete }) {
  const [request, setRequest] = useState(pendingCase || null)
  const [working, setWorking] = useState(false)
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')
  const [saved, setSaved] = useState(null)

  useEffect(() => {
    let active = true
    authRequest(`/api/billing/pending-cases/${encodeURIComponent(pendingCase.id)}`)
      .then((result) => { if (active) setRequest(result) })
      .catch((loadError) => { if (active) setError(loadError.message) })
    return () => { active = false }
  }, [pendingCase.id])

  const paymentId = request?.payment_id || pendingCase.payment_id
  const paymentCaptured = Boolean(paymentId || request?.status === 'paid_entitlement')
  const name = request?.case_data?.case_name || pendingCase.case_name || 'New case'
  const price = usage?.case_creation_price_paise
  const canPay = usage?.payment_configured && Number.isInteger(price)

  async function fulfillCapturedPayment(currentPaymentId) {
    setWorking(true)
    setError('')
    setNotice('')
    try {
      const result = await authRequest('/api/billing/case-payment/fulfill', {
        method: 'POST',
        body: JSON.stringify({ pending_case_request_id: pendingCase.id }),
      })
      if (!result.case_created) {
        setNotice('Your payment is confirmed. The case is still being saved; retry the save safely without paying again.')
        return
      }
      const confirmedPaymentId = result.payment_id || currentPaymentId
      setSaved({ case: result.case, paymentId: confirmedPaymentId })
      setRequest((current) => ({ ...current, status: 'created', payment_id: confirmedPaymentId }))
      await onComplete?.(result.case, confirmedPaymentId)
    } catch (saveError) {
      setNotice('Your payment is confirmed. The case save can be retried without another charge.')
      setError(saveError.message)
      setRequest((current) => ({ ...current, status: 'paid_entitlement', payment_id: currentPaymentId }))
    } finally {
      setWorking(false)
    }
  }

  async function verifyPayment(response) {
    setWorking(true)
    setError('')
    setNotice('')
    try {
      const verification = await authRequest('/api/billing/case-payment/verify', {
        method: 'POST',
        body: JSON.stringify({
          razorpay_order_id: response.razorpay_order_id,
          razorpay_payment_id: response.razorpay_payment_id,
          razorpay_signature: response.razorpay_signature,
        }),
      })
      if (verification.payment_status !== 'captured') {
        setNotice('Razorpay has not confirmed capture yet. Your case will stay pending until verification completes.')
        setWorking(false)
        return
      }
      setRequest((current) => ({ ...current, status: verification.case_created ? 'created' : 'paid_entitlement', payment_id: verification.payment_id }))
      if (verification.case_created && verification.case) {
        setSaved({ case: verification.case, paymentId: verification.payment_id })
        await onComplete?.(verification.case, verification.payment_id)
        setWorking(false)
      } else {
        await fulfillCapturedPayment(verification.payment_id)
      }
    } catch (verificationError) {
      setError(verificationError.message)
      setNotice('If checkout completed, do not pay again. LegalSmart will reconcile the signed payment with Razorpay; reopen this pending case to retry its save.')
      try {
        const latest = await authRequest(`/api/billing/pending-cases/${encodeURIComponent(pendingCase.id)}`)
        setRequest(latest)
      } catch {
        // The secure server side verification/webhook can still reconcile this request.
      }
      setWorking(false)
    }
  }

  async function continuePayment() {
    setWorking(true)
    setError('')
    setNotice('')
    if (paymentCaptured) {
      await fulfillCapturedPayment(paymentId)
      return
    }
    if (!canPay) {
      setError(usage?.configuration_message || 'Paid case creation is not configured yet.')
      setWorking(false)
      return
    }
    try {
      const order = await authRequest('/api/billing/case-payment/create-order', {
        method: 'POST',
        body: JSON.stringify({ pending_case_request_id: pendingCase.id }),
      })
      if (order.case_payment_status === 'captured') {
        setRequest((current) => ({ ...current, status: 'paid_entitlement', payment_id: order.payment_id }))
        await fulfillCapturedPayment(order.payment_id)
        return
      }
      await ensureRazorpayCheckout()
      if (!window.Razorpay) throw new Error('Secure checkout is unavailable. Try again shortly.')
      const checkout = new window.Razorpay({
        key: order.key_id,
        amount: order.amount_paise,
        currency: order.currency,
        name: 'LegalSmart',
        description: 'One-time additional case save',
        order_id: order.order_id,
        image: '/favicon.svg',
        theme: { color: '#a77c49' },
        modal: { ondismiss: () => setWorking(false) },
        handler: verifyPayment,
      })
      checkout.on('payment.failed', (failure) => {
        setError(failure?.error?.description || 'The payment did not complete. You can retry this case payment.')
        setWorking(false)
      })
      checkout.open()
    } catch (paymentError) {
      setError(paymentError.message)
      setWorking(false)
    }
  }

  async function downloadReceipt() {
    if (!saved?.paymentId) return
    try {
      const receipt = await authBlobRequest(`/api/billing/history/${encodeURIComponent(saved.paymentId)}/receipt`)
      downloadBillingReceipt(receipt, `LegalSmart-case-fee-${saved.paymentId}.pdf`)
    } catch (downloadError) {
      setError(downloadError.message)
    }
  }

  return (
    <div className="case-billing-backdrop" onMouseDown={(event) => event.target === event.currentTarget && onClose()}>
      <section aria-labelledby="case-billing-title" aria-modal="true" className="case-billing-dialog" role="dialog">
        <button aria-label="Close" className="case-billing-close" disabled={working} onClick={onClose} type="button">×</button>
        {saved ? (
          <>
            <span className="eyebrow">PAYMENT CONFIRMED</span>
            <h2 id="case-billing-title">Your case is saved.</h2>
            <p><strong>{saved.case?.case_name || name}</strong> is now in your case list.</p>
            <div className="case-billing-actions">
              <button className="secondary-button" onClick={downloadReceipt} type="button">Download payment receipt</button>
              <button className="primary-button compact-button" onClick={onClose} type="button">Done</button>
            </div>
          </>
        ) : (
          <>
            <span className="eyebrow">ONE-TIME CASE SAVE</span>
            <h2 id="case-billing-title">You have used all {usage?.free_case_limit ?? 5} free case saves.</h2>
            <p>Your details for <strong>{name}</strong> are saved securely and will be used after payment is verified.</p>
            {usage?.pricing_configured && <div className="case-billing-price">{money(price, usage.currency)} <span>one-time platform fee</span></div>}
            {!usage?.payment_configured && <p className="case-billing-config-note">{usage?.configuration_message || 'Paid case creation has not been configured yet.'}</p>}
            {paymentCaptured && <p className="case-billing-success" role="status">Payment captured. Complete the case save without paying again.</p>}
            {error && <p className="workspace-alert workspace-error" role="alert">{error}</p>}
            {notice && <p className="workspace-alert workspace-reminder" role="status">{notice}</p>}
            <div className="case-billing-actions">
              <button className="secondary-button" disabled={working} onClick={onClose} type="button">Cancel</button>
              <button className="primary-button compact-button" disabled={working || (!paymentCaptured && !canPay)} onClick={continuePayment} type="button">
                {working ? 'Please wait…' : paymentCaptured ? 'Retry case save' : 'Continue to payment'}
              </button>
            </div>
          </>
        )}
      </section>
    </div>
  )
}
