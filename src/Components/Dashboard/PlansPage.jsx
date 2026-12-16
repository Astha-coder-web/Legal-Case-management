import { useState } from 'react'
import { authBlobRequest, authRequest } from '../../Auth/authApi.js'
import PlanPricingGrid from './PlanPricingGrid.jsx'

function dateLabel(value) {
  if (!value) return 'Not applicable'
  const date = new Date(value)
  return Number.isNaN(date.getTime()) ? 'Not available' : date.toLocaleDateString('en-IN')
}

function downloadBlob(blob, filename) {
  const url = URL.createObjectURL(blob)
  const link = document.createElement('a')
  link.href = url
  link.download = filename
  link.click()
  URL.revokeObjectURL(url)
}

export default function PlansPage({ usage, onSelectPlan, billingHistory = [], onRefresh }) {
  const [working, setWorking] = useState(false)
  const [message, setMessage] = useState('')
  const currentName = usage?.plan_name || 'Free'
  const casesUsed = usage?.plan_cases_used ?? usage?.free_cases_used ?? 0
  const caseLimit = usage?.plan_case_limit ?? usage?.free_case_limit ?? 5
  const remaining = usage?.plan_cases_remaining ?? usage?.free_cases_remaining ?? 0
  const legacyEnd = usage?.legacy_subscription?.current_period_end

  async function cancelRenewal() {
    if (!window.confirm('Cancel automatic renewal? Your current access will continue until the paid period ends.')) return
    setWorking(true)
    setMessage('')
    try {
      await authRequest('/api/billing/subscription/cancel', { method: 'POST' })
      setMessage('Automatic renewal is cancelled.')
      await onRefresh?.()
    } catch (error) {
      setMessage(error.message)
    } finally {
      setWorking(false)
    }
  }

  async function finishCase(item) {
    setWorking(true)
    setMessage('')
    try {
      await authRequest('/api/billing/case-payment/fulfill', {
        method: 'POST',
        body: JSON.stringify({ pending_case_request_id: item.id }),
      })
      setMessage('Your previously paid case has been saved.')
      await onRefresh?.()
    } catch (error) {
      setMessage(error.message)
    } finally {
      setWorking(false)
    }
  }

  async function downloadReceipt(payment) {
    try {
      const blob = await authBlobRequest(`/api/billing/history/${payment.id}/receipt`, 'Receipt could not be downloaded.')
      downloadBlob(blob, `LegalSmart-${payment.receipt_number || 'receipt'}.pdf`)
    } catch (error) {
      setMessage(error.message)
    }
  }

  return (
    <div className="plans-page">
      <header className="page-heading">
        <span className="eyebrow">SIMPLE CASE-QUOTA PLANS</span>
        <h2>Plans &amp; Pricing<span>.</span></h2>
        <p>Choose the case quota that fits your practice. Go and Pro are one-time purchases; renew only when the quota is used.</p>
      </header>

      <section aria-label="Current plan usage" className="plan-usage-summary">
        <div><span>Current plan</span><strong>{currentName}</strong></div>
        <div><span>Status</span><strong>{usage?.plan_status === 'exhausted' ? 'Quota used · renewal needed' : usage?.legacy_subscription?.status || usage?.plan_status || 'Active'}</strong></div>
        <div><span>Cases used</span><strong>{usage?.case_limit === null ? `${usage?.total_cases_created || 0} · Unlimited` : `${casesUsed} / ${caseLimit}`}</strong></div>
        <div><span>Cases remaining</span><strong>{usage?.case_limit === null ? 'Unlimited' : remaining}</strong></div>
        <div><span>Plan started</span><strong>{dateLabel(usage?.plan_started_at || usage?.subscription?.current_period_start)}</strong></div>
        <div><span>Expiry</span><strong>{dateLabel(legacyEnd)}</strong></div>
      </section>

      {usage?.plan_status === 'exhausted' && <p className="plan-exhausted-message" role="status">You have used all cases in this plan. Renew Go or Pro to create cases with another quota. Payment management and the Legal Knowledge Hub remain free. Your saved records are unchanged.</p>}
      {!usage?.plan_purchase_payment_configured && usage?.plan_purchase_configuration_message && (
        <p className="plan-configuration-message" role="status">{usage.plan_purchase_configuration_message}</p>
      )}
      <PlanPricingGrid onSelectPlan={onSelectPlan} usage={usage} />

      {message && <p className="plan-configuration-message" role="status">{message}</p>}
      {usage?.subscription?.active && <section className="content-card plan-subscription-card">
        <div><span className="eyebrow">EXISTING SUBSCRIPTION</span><h3>Unlimited plan</h3><p>{usage.subscription.cancel_at_cycle_end ? 'Renewal cancelled' : 'Active'} · Access through {dateLabel(usage.subscription.current_period_end)}.</p></div>
        {!usage.subscription.cancel_at_cycle_end && <button className="secondary-button" disabled={working} onClick={() => void cancelRenewal()} type="button">Cancel renewal</button>}
      </section>}

      {(usage?.pending_case_requests || []).length > 0 && <section className="content-card plan-pending-cases">
        <div><span className="eyebrow">PENDING CASE REQUESTS</span><h3>Finish a previous case</h3></div>
        {usage.pending_case_requests.map((item) => <article key={item.id}><div><strong>{item.case_name}</strong><small>Request created {dateLabel(item.created_at)}</small></div><span>{String(item.status).replaceAll('_', ' ')}</span>{item.status === 'paid_entitlement' && <button className="secondary-button" disabled={working} onClick={() => void finishCase(item)} type="button">Finish saving</button>}</article>)}
      </section>}

      <section className="content-card plan-billing-history">
        <div><span className="eyebrow">LEGALSMART PLAN BILLING</span><h3>Plan payment history</h3></div>
        {billingHistory.length ? billingHistory.map((payment) => <article key={payment.id}><div><strong>{payment.receipt_number || 'LegalSmart payment'}</strong><small>{payment.purpose === 'monthly_unlimited_subscription' ? 'Unlimited plan' : payment.plan ? `${payment.plan.toUpperCase()} case quota` : 'Additional case creation'} · {dateLabel(payment.verified_at || payment.created_at)}</small></div><strong>₹{(Number(payment.amount_paise || 0) / 100).toLocaleString('en-IN')}</strong><span>{String(payment.payment_status || '').replaceAll('_', ' ')}</span>{payment.payment_status === 'captured' && <button className="secondary-button" onClick={() => void downloadReceipt(payment)} type="button">Receipt</button>}</article>) : <p>No plan payments have been made.</p>}
      </section>
    </div>
  )
}
