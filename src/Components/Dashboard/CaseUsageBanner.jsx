export default function CaseUsageBanner({ usage, onOpenBilling }) {
  if (!usage) return null
  const limit = Math.max(0, Number(usage.free_case_limit || 0))
  const used = Math.max(0, Number(usage.free_cases_used || 0))
  const percent = limit ? Math.min(100, Math.round(used / limit * 100)) : 100

  return (
    <section aria-label="Case save allowance" className="case-usage-banner">
      <div className="case-usage-copy">
        <span className="eyebrow">CASE SAVES</span>
        <strong>{usage.admin_exempt ? 'Administrator case saves are exempt' : `${used} of ${limit} free case saves used`}</strong>
        {!usage.admin_exempt && <span>{usage.free_cases_remaining} free {usage.free_cases_remaining === 1 ? 'save' : 'saves'} remaining</span>}
      </div>
      {!usage.admin_exempt && <div aria-label={`${percent}% of free case saves used`} className="case-usage-progress" role="progressbar" aria-valuemax={100} aria-valuemin={0} aria-valuenow={percent}>
        <span style={{ width: `${percent}%` }} />
      </div>}
      <button className="case-usage-link" onClick={onOpenBilling} type="button">Billing details</button>
    </section>
  )
}
