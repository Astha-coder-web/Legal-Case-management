const formatPrice = (paise) => new Intl.NumberFormat('en-IN', {
  style: 'currency',
  currency: 'INR',
  maximumFractionDigits: 0,
}).format(Number(paise || 0) / 100)

function planStateLabel(usage) {
  if (usage?.plan === 'admin_exempt') return 'Administrator access'
  if (usage?.plan === 'legacy_unlimited') return 'Legacy Unlimited'
  return usage?.plan_name || 'Free'
}

export default function PlanPricingGrid({ usage, onSelectPlan, compact = false }) {
  const plans = usage?.plans || []
  const currentPlan = usage?.plan
  const legacyActive = currentPlan === 'legacy_unlimited'
  const currentActive = usage?.plan_status === 'active'

  return (
    <div className={`plan-pricing-grid${compact ? ' is-compact' : ''}`}>
      {plans.map((plan) => {
        const isCurrent = currentPlan === plan.key
        const isPaid = plan.key !== 'free'
        const isUpgrade = isPaid && (
          currentPlan === 'free'
          || currentPlan === plan.key && !currentActive
          || currentPlan === 'go' && plan.key === 'pro'
          || currentPlan === 'pro' && !currentActive && plan.key === 'go'
        )
        const unavailable = legacyActive || usage?.admin_exempt || !isUpgrade
        const buttonLabel = isCurrent && currentActive
          ? 'Current plan'
          : isCurrent || isPaid && currentPlan === plan.key
            ? `Renew ${plan.name}`
            : currentPlan === 'go' && plan.key === 'pro'
              ? 'Upgrade to Pro'
              : currentPlan === 'pro' && plan.key === 'go'
                ? 'Choose Go'
                : plan.key === 'free'
                  ? 'Included'
                  : `Choose ${plan.name}`

        return (
          <article className={`plan-card${isCurrent ? ' is-current' : ''}${plan.key === 'pro' ? ' is-featured' : ''}`} key={plan.key}>
            <header className="plan-card-heading">
              <div><span className="eyebrow">{plan.key === 'pro' ? 'COMPLETE WORKSPACE' : plan.key === 'go' ? 'GROW YOUR PRACTICE' : 'START HERE'}</span><h3>{plan.name}</h3></div>
              {isCurrent && <span className="plan-current-badge">{legacyActive ? 'Legacy access' : 'Current plan'}</span>}
            </header>
            <p className="plan-card-description">{plan.description}</p>
            <div className="plan-card-price">{plan.price_paise === 0 ? '₹0' : formatPrice(plan.price_paise)}<small>{isPaid ? 'one-time · per case quota' : 'always free'}</small></div>
            <p className="plan-case-limit">{plan.case_limit === 5 ? 'Up to 5 cases' : `${plan.case_limit} cases per purchase`}</p>
            <ul className="plan-feature-list">
              {plan.features.map((feature) => <li key={feature}><span aria-hidden="true">✓</span>{feature}</li>)}
            </ul>
            <button
              className={isUpgrade ? 'primary-button compact-button plan-action' : 'secondary-button plan-action'}
              disabled={unavailable}
              onClick={() => isUpgrade && onSelectPlan?.(plan.key)}
              type="button"
            >{buttonLabel}</button>
          </article>
        )
      })}
      {legacyActive && <p className="plan-legacy-note">Your existing ₹599/month Unlimited plan remains active until its paid period ends or you cancel renewal. New quota plans are unavailable while this legacy plan is active.</p>}
      {usage?.admin_exempt && <p className="plan-legacy-note">Administrator access is exempt from plan limits and payments.</p>}
      <span className="sr-only">Current plan: {planStateLabel(usage)}</span>
    </div>
  )
}
