import { useState } from 'react'
import { authRequest } from '../../Auth/authApi.js'
import { ensureRazorpayCheckout } from './caseBilling.js'

export default function PlanPurchaseDialog({ plan, usage, pendingCase, onClose, onComplete }) {
  const [working, setWorking] = useState(false)
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')
  const [verifiedPurchase, setVerifiedPurchase] = useState(null)

  const selectedPlan = usage?.plans?.find((item) => item.key === plan)
  const carryingGoQuota = plan === 'pro' && usage?.plan === 'go' && usage?.plan_status === 'active'

  async function startCheckout() {
    setWorking(true)
    setError('')
    setNotice('')
    if (verifiedPurchase) {
      try {
        await onComplete?.(verifiedPurchase, pendingCase)
        onClose()
      } catch (retryError) {
        setError(retryError.message)
      } finally {
        setWorking(false)
      }
      return
    }
    try {
      const order = await authRequest('/api/billing/plans/create-order', {
        method: 'POST',
        body: JSON.stringify({ plan }),
      })
      await ensureRazorpayCheckout()
      if (!window.Razorpay) throw new Error('Secure checkout is unavailable. Try again shortly.')

      const checkout = new window.Razorpay({
        key: order.key_id,
        order_id: order.order_id,
        amount: order.amount_paise,
        currency: order.currency,
        name: 'LegalSmart',
        description: `${order.plan_name} · ${selectedPlan?.case_limit || ''} case quota`,
        image: '/favicon.svg',
        theme: { color: '#a77c49' },
        modal: {
          ondismiss: () => {
            setNotice('Checkout was closed. No plan was activated; you can retry when ready.')
            setWorking(false)
          },
        },
        handler: async (response) => {
          setError('')
          setNotice('')
          try {
            const result = await authRequest('/api/billing/plans/verify', {
              method: 'POST',
              body: JSON.stringify({
                plan,
                razorpay_order_id: response.razorpay_order_id,
                razorpay_payment_id: response.razorpay_payment_id,
                razorpay_signature: response.razorpay_signature,
              }),
            })
            if (!result.plan_activated) {
              setNotice(result.message || 'Razorpay has not confirmed the payment yet. Your plan remains unchanged.')
              setWorking(false)
              return
            }
            setVerifiedPurchase(result)
            await onComplete?.(result, pendingCase)
            onClose()
          } catch (verificationError) {
            setError(verificationError.message)
            setNotice('If checkout completed, do not pay again until the payment status has been checked.')
          } finally {
            setWorking(false)
          }
        },
      })
      checkout.on('payment.failed', (failure) => {
        setError(failure?.error?.description || 'The payment did not complete. Your plan was not changed; you can retry.')
        setWorking(false)
      })
      checkout.open()
    } catch (checkoutError) {
      setError(checkoutError.message)
      setWorking(false)
    }
  }

  if (!selectedPlan) return null

  return (
    <div className="plan-upgrade-backdrop" onMouseDown={(event) => event.target === event.currentTarget && !working && onClose()}>
      <section aria-labelledby="plan-purchase-title" aria-modal="true" className="plan-purchase-dialog" role="dialog">
        <button aria-label="Close" className="plan-upgrade-close" disabled={working} onClick={onClose} type="button">×</button>
        <span className="eyebrow">SECURE ONE-TIME CHECKOUT</span>
        <h2 id="plan-purchase-title">Get {selectedPlan.name}</h2>
        <p>{carryingGoQuota
          ? `Your unused Go cases carry forward. Pro allows up to ${selectedPlan.case_limit} case creations in total for this quota, across all profiles.`
          : `Pay once for up to ${selectedPlan.case_limit} case creations across all your profiles. Renew only after the quota is used; there is no monthly charge.`}</p>
        <div className="plan-purchase-price">
          <strong>₹{Number(selectedPlan.price_paise / 100).toLocaleString('en-IN')}</strong>
          <span>{carryingGoQuota ? 'Pro quota · unused Go cases carry forward' : `${selectedPlan.case_limit} case creations · one-time payment`}</span>
        </div>
        {error && <p className="workspace-alert workspace-error" role="alert">{error}</p>}
        {notice && <p className="workspace-alert workspace-reminder" role="status">{notice}</p>}
        <div className="plan-purchase-actions">
          <button className="secondary-button" disabled={working} onClick={onClose} type="button">Cancel</button>
          <button className="primary-button compact-button" disabled={working} onClick={startCheckout} type="button">{working ? 'Checking payment…' : verifiedPurchase ? pendingCase ? 'Retry case save' : 'Refresh plan details' : `Pay ₹${Number(selectedPlan.price_paise / 100).toLocaleString('en-IN')}`}</button>
        </div>
      </section>
    </div>
  )
}
