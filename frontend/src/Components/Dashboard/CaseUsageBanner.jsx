export default function CaseUsageBanner({ usage, onOpenBilling }) {
  if (!usage) return null
  const isQuotaPlan = ['go', 'pro'].includes(usage.plan)
  const limit = Math.max(0, Number(isQuotaPlan ? usage.plan_case_limit : usage.free_case_limit || 0))
  const used = Math.max(0, Number(isQuotaPlan ? usage.plan_cases_used : usage.free_cases_used || 0))
  const percent = limit ? Math.min(100, Math.round(used / limit * 100)) : 100
  const subscription = usage.subscription
  const subscriptionActive = Boolean(subscription?.active)
  const accessEnd = subscription?.current_period_end
    ? new Date(subscription.current_period_end).toLocaleDateString('en-IN')
    : null
  const remaining = isQuotaPlan ? usage.plan_cases_remaining : usage.free_cases_remaining

  return (
    <section aria-label="Case save allowance" className="case-usage-banner">
      <div className="case-usage-copy">
        <span className="eyebrow">YOUR PLAN</span>
        <strong>
          {usage.admin_exempt
            ? 'Administrator access'
            : subscriptionActive
              ? 'Legacy Unlimited plan active'
              : usage.plan_status === 'exhausted'
                ? `${usage.plan_name || 'Free'} quota used`
                : `${usage.plan_name || 'Free'} · ${used} of ${limit} cases used`}
        </strong>
        {!usage.admin_exempt && (subscriptionActive
          ? <span>{subscription?.cancel_at_cycle_end ? 'Access ends' : 'Renews'}{accessEnd ? ` ${accessEnd}` : ''}</span>
          : <span>{remaining} {remaining === 1 ? 'case' : 'cases'} remaining</span>)}
      </div>
      {!usage.admin_exempt && !subscriptionActive && <div aria-label={`${percent}% of case quota used`} className="case-usage-progress" role="progressbar" aria-valuemax={100} aria-valuemin={0} aria-valuenow={percent}>
        <span style={{ width: `${percent}%` }} />
      </div>}
      <button className="case-usage-link" onClick={onOpenBilling} type="button">View plans</button>
    </section>
  )
}
