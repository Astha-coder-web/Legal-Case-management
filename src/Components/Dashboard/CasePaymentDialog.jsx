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
  const [subscriptionPayment, setSubscriptionPayment] = useState(null)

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
  const price = usage?.subscription_price_paise
  const canPay = usage?.subscription_payment_configured && Number.isInteger(price)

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

  async function verifySubscription(response) {
    setWorking(true)
    setError('')
    setNotice('')
    setSubscriptionPayment(response)
    try {
      const verification = await authRequest('/api/billing/subscription/verify', {
        method: 'POST',
        body: JSON.stringify({
          razorpay_subscription_id: response.razorpay_subscription_id,
          razorpay_payment_id: response.razorpay_payment_id,
          razorpay_signature: response.razorpay_signature,
        }),
      })
      if (!verification.subscription_active || !verification.case_created) {
        setRequest((current) => ({ ...current, status: verification.subscription_status || 'subscription_pending' }))
        setNotice(verification.message || 'Razorpay is confirming the first monthly charge. Premium access stays locked until confirmation.')
        setWorking(false)
        return
      }
      setSaved({ case: verification.case, paymentId: verification.payment_id })
      setRequest((current) => ({ ...current, status: 'created' }))
      await onComplete?.(verification.case, verification.payment_id)
    } catch (verificationError) {
      setError(verificationError.message)
      setNotice('If checkout completed, do not subscribe again. Retry the verification safely or wait for Razorpay to confirm your subscription.')
    } finally {
      setWorking(false)
    }
  }

  async function continuePayment() {
    setWorking(true)
    setError('')
    setNotice('')
    if (subscriptionPayment) {
      await verifySubscription(subscriptionPayment)
      return
    }
    if (paymentCaptured) {
      await fulfillCapturedPayment(paymentId)
      return
    }
    if (!subscriptionPayment && ['subscription_pending', 'authenticated', 'pending', 'halted'].includes(request?.status)) {
      try {
        const status = await authRequest(`/api/billing/subscription/status/${encodeURIComponent(pendingCase.id)}`)
        if (status.subscription_active && status.case_created) {
          setSaved({ case: status.case, paymentId: null })
          setRequest((current) => ({ ...current, status: 'created' }))
          await onComplete?.(status.case, null)
        } else {
          setRequest((current) => ({ ...current, status: status.subscription_status }))
          setNotice('Razorpay has not activated the monthly plan yet. We will not unlock case creation until its status is confirmed.')
        }
      } catch (statusError) {
        setError(statusError.message)
      } finally {
        setWorking(false)
      }
      return
    }
    if (!canPay && !usage?.subscription?.active) {
      setError(usage?.subscription_configuration_message || 'Razorpay subscription checkout is not configured yet.')
      setWorking(false)
      return
    }
    try {
      const subscription = await authRequest('/api/billing/subscription/create', {
        method: 'POST',
        body: JSON.stringify({ pending_case_request_id: pendingCase.id }),
      })
      if (subscription.case_created) {
        setSaved({ case: subscription.case, paymentId: null })
        await onComplete?.(subscription.case, null)
        return
      }
      setRequest((current) => ({ ...current, status: subscription.subscription_status || current.status }))
      if (subscription.awaiting_confirmation) {
        setNotice(subscription.message || 'Razorpay is confirming your subscription. Premium access remains locked until activation.')
        setWorking(false)
        return
      }
      await ensureRazorpayCheckout()
      if (!window.Razorpay) throw new Error('Secure checkout is unavailable. Try again shortly.')
      const checkout = new window.Razorpay({
        key: subscription.key_id,
        subscription_id: subscription.subscription_id,
        name: 'LegalSmart',
        description: 'Unlimited cases · ₹599 per month',
        image: '/favicon.svg',
        theme: { color: '#a77c49' },
        modal: {
          ondismiss: () => {
            setNotice('Checkout was closed. No payment was made; you can try again when you are ready.')
            setRequest((current) => ({ ...current, status: subscription.subscription_status || 'created' }))
            setWorking(false)
          },
        },
        handler: verifySubscription,
      })
      checkout.on('payment.failed', (failure) => {
        setError(failure?.error?.description || 'The subscription payment did not complete. You can retry.')
        setRequest((current) => ({ ...current, status: subscription.subscription_status || 'created' }))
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
      downloadBillingReceipt(receipt, `LegalSmart-subscription-${saved.paymentId}.pdf`)
    } catch (downloadError) {
      setError(downloadError.message)
    }
  }

  return (
    <div className="case-billing-backdrop" onMouseDown={(event) => event.target === event.currentTarget && onClose()}>
      <section aria-labelledby="case-billing-title" aria-modal="true" className="case-billing-dialog" role="dialog">
        <button aria-label="Close" className="case-billing-close" disabled={working} onClick={onClose} type="button">×</button>
        {saved ? (
          <div className="case-billing-success-view">
            <span aria-hidden="true" className="case-billing-success-mark">✓</span>
            <span className="eyebrow">SUBSCRIPTION ACTIVE</span>
            <h2 id="case-billing-title">Your case is saved.</h2>
            <p><strong>{saved.case?.case_name || name}</strong> is now in your case list.</p>
            <div className="case-billing-actions">
              <button className="secondary-button" onClick={downloadReceipt} type="button">Download payment receipt</button>
              <button className="primary-button compact-button" onClick={onClose} type="button">Done</button>
            </div>
          </div>
        ) : (
          <div className="case-billing-content">
            <header className="case-billing-brand">
              <span aria-hidden="true" className="case-billing-brand-mark">L</span>
              <span>Legal<span>Smart</span></span>
              <span className="case-billing-secure"><span aria-hidden="true">⌑</span> SECURE CHECKOUT</span>
            </header>

            <div className="case-billing-intro">
              <span className="eyebrow">KEEP YOUR PRACTICE MOVING</span>
              <h2 id="case-billing-title">You've used your {usage?.free_case_limit ?? 5} free cases!</h2>
              <p>Upgrade this case save to continue managing your legal matters with LegalSmart.</p>
            </div>

            <div className="case-billing-plan">
              <div className="case-billing-plan-heading">
                <div>
                  <span className="case-billing-plan-label">MONTHLY UNLIMITED PLAN</span>
                  <strong>LegalSmart Unlimited</strong>
                </div>
                <span aria-hidden="true" className="case-billing-plan-icon">§</span>
              </div>
              <div className="case-billing-price">
                {money(price, usage?.subscription_currency || 'INR')}
                <span>per month · auto-renews · cancel anytime</span>
              </div>
              <p className="case-billing-case-note">One verified subscription unlocks unlimited case creation while your plan is active. Your pending case is saved after Razorpay confirms the first monthly charge.</p>
              {!canPay && !usage?.subscription?.active && usage?.subscription_configuration_message && (
                <p className="case-billing-config-note">{usage.subscription_configuration_message}</p>
              )}
            </div>

            <ul className="case-billing-benefits">
              <li><span aria-hidden="true">✓</span> Unlimited case creation while subscribed</li>
              <li><span aria-hidden="true">✓</span> Keep case details, hearings, and reminders organized</li>
              <li><span aria-hidden="true">✓</span> Track and manage your legal matters in one place</li>
            </ul>

            {paymentCaptured && <p className="case-billing-success" role="status">Payment captured. Complete the case save without paying again.</p>}
            {error && <p className="workspace-alert workspace-error" role="alert">{error}</p>}
            {notice && <p className="workspace-alert workspace-reminder" role="status">{notice}</p>}

            <div className="case-billing-actions">
              <button className="secondary-button" disabled={working} onClick={onClose} type="button">Not now</button>
              <button className="primary-button compact-button case-billing-upgrade" disabled={working} onClick={continuePayment} type="button">
                {working ? 'Opening secure checkout…' : paymentCaptured ? 'Retry case save' : subscriptionPayment || ['subscription_pending', 'authenticated', 'pending', 'halted'].includes(request?.status) ? 'Check subscription' : 'Upgrade Now'}
                {!working && !paymentCaptured && <span aria-hidden="true">→</span>}
              </button>
            </div>
            <p className="case-billing-footnote"><span aria-hidden="true">⌑</span> Payments are securely processed by Razorpay. LegalSmart verifies every payment before saving your case.</p>
          </div>
        )}
      </section>
    </div>
  )
}
