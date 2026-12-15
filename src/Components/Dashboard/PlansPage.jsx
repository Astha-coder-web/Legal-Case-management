import PlanPricingGrid from './PlanPricingGrid.jsx'

function dateLabel(value) {
  if (!value) return 'Not applicable'
  const date = new Date(value)
  return Number.isNaN(date.getTime()) ? 'Not available' : date.toLocaleDateString('en-IN')
}

export default function PlansPage({ usage, onSelectPlan }) {
  const currentName = usage?.plan_name || 'Free'
  const casesUsed = usage?.plan_cases_used ?? usage?.free_cases_used ?? 0
  const caseLimit = usage?.plan_case_limit ?? usage?.free_case_limit ?? 5
  const remaining = usage?.plan_cases_remaining ?? usage?.free_cases_remaining ?? 0
  const legacyEnd = usage?.legacy_subscription?.current_period_end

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
    </div>
  )
}
